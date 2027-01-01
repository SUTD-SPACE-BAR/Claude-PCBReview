"""Two boards over each other, and two copies on one board."""

import subprocess

import pytest
from shapely.geometry import box

from pcbreview import stackclash, twins
from pcbreview.model import BoardError, find_kicad_python
from tests.maker import Maker


def lower():
    return (Maker().pad("C1", 1, "", 10, 10, lib="C_0805_2012")
            .pad("R1", 1, "", 30, 10, lib="R_0402").board())


def upper(**kwargs):
    return (Maker().pad("C2", 1, "", 10.5, 10, layer="B.Cu", lib="C_0805_2012")
            .pad("X1", 1, "", 30, 5, layer="B.Cu", lib="ODD", **kwargs)
            .pad("U9", 1, "", 20, 5, lib="TALL").board())


def stack(**kwargs):
    return stackclash.Stack(**{**dict(gap=2.5, gap_tolerance=0.15, solder=0.05,
                                      heights={"C_0805": 1.45, "R_0402": 0.4}),
                               **kwargs})


def test_room_is_the_gap_less_both_parts_at_their_worst():
    result = stackclash.clashes(lower(), upper(), stack())
    [touching] = result.touching
    assert (touching.lower, touching.upper) == ("C1", "C2")
    assert touching.room_mm == pytest.approx(2.5 - 0.15 - 2 * 1.45 - 2 * 0.05)
    assert any(m.lower == "R1" and "bare upper" in m.upper
               and m.room_mm == pytest.approx(2.35 - 0.4 - 0.05)
               for m in result.meetings)


def test_a_part_with_no_height_is_listed_and_never_passed():
    result = stackclash.clashes(lower(), upper(), stack())
    assert result.unknown == [("upper", "X1", "ODD")], \
        "U9 is on the side that faces away"
    assert "NOT CHECKED" in stackclash.text(result)


def test_the_footprints_own_height_and_body_are_used():
    result = stackclash.clashes(
        lower(), upper(height=1.0, body=box(28, 3, 32, 11)), stack())
    assert not result.unknown
    [met] = [m for m in result.meetings if m.lower == "R1"]
    assert met.upper == "X1", "its body reaches R1; its one pad does not"
    assert met.room_mm == pytest.approx(2.35 - 0.4 - 1.0 - 0.1)
    assert "X1" not in result.by_pads and "R1" in result.by_pads


def test_a_reference_wins_over_a_prefix_and_the_longest_prefix_wins():
    part = lower().footprints[0]
    assert stackclash._height(part, stack(parts={"C1": 9}))[0] == 9
    assert stackclash._height(part, stack(heights={
        "C": 1, "C_0805": 2, "C_08": 3}))[0] == 2


def test_one_file_can_be_both_boards():
    panel = (Maker(size=(0, 0, 100, 20))
             .pad("C1", 1, "", 10, 10, lib="C_0805")
             .pad("C2", 1, "", 70, 10, layer="B.Cu", lib="C_0805").board())
    result = stackclash.clashes(panel, panel, stack(
        lower_box=(0, 0, 40, 20), upper_box=(60, 0, 100, 20), shift=(60, 0)))
    assert [(m.lower, m.upper) for m in result.touching] == [("C1", "C2")]


def test_pins_of_a_part_on_the_far_side_count():
    pins = Maker().pad("J4", 1, "", 10, 10, layer="B.Cu", lib="HDR",
                       hole=1.0).board()
    result = stackclash.clashes(pins, upper(), stack(pins={"J4": 1.6}))
    assert result.touching[0].lower == "J4"


def test_a_stack_file_loads_and_a_typo_is_refused(tmp_path):
    path = tmp_path / "s.yaml"
    path.write_text("gap: 4\nheights: {R_0402: 0.4}\nignore: [J1]\n")
    assert stackclash.load(path).ignore == ("J1",)
    for text, why in (("heights: {}", "gap"), ("gap: 4\nheigths: {}", "heigths"),
                      ("gap: 4\nparts: {J1: tall}", "J1"),
                      ("gap: 4\nupper_side: top", "front or back")):
        path.write_text(text)
        with pytest.raises(stackclash.StackError, match=why):
            stackclash.load(path)
    path.write_text(stackclash.template([lower()]))
    assert stackclash.load(path).gap == 0


# -- twins, on a real KiCad ---------------------------------------------------

DRAW = """
import sys, pcbnew
b = pcbnew.BOARD()
V = lambda x, y: pcbnew.VECTOR2I(int(x * 1e6), int(y * 1e6))
def line(layer, x0, y0, x1, y1):
    s = pcbnew.PCB_SHAPE(b); s.SetShape(pcbnew.SHAPE_T_SEGMENT)
    s.SetLayer(layer); s.SetStart(V(x0, y0)); s.SetEnd(V(x1, y1))
    s.SetWidth(100000); b.Add(s)
for a in ((0, 0, 60, 0), (60, 0, 60, 20), (60, 20, 0, 20), (0, 20, 0, 0)):
    line(pcbnew.Edge_Cuts, *a)
extra, drill = float(sys.argv[2]), float(sys.argv[3])
for dx in (0, 30):
    t = pcbnew.PCB_TRACK(b); t.SetStart(V(5 + dx, 5))
    t.SetEnd(V(15 + dx + (extra if dx else 0), 5)); t.SetWidth(200000)
    t.SetLayer(pcbnew.F_Cu); b.Add(t)
    v = pcbnew.PCB_VIA(b); v.SetPosition(V(5 + dx, 12)); v.SetWidth(600000)
    v.SetDrill(int((drill if dx else 0.3) * 1e6)); b.Add(v)
    line(pcbnew.F_SilkS, 5 + dx, 8, 9 + dx, 8)
pcbnew.SaveBoard(sys.argv[1], b)
"""


@pytest.fixture(scope="module")
def kicad():
    try:
        return find_kicad_python()
    except BoardError:
        pytest.skip("KiCad is not installed")


def _drawn(tmp_path, kicad, extra=0, drill=0.3):
    (tmp_path / "draw.py").write_text(DRAW)
    board = tmp_path / "t.kicad_pcb"
    subprocess.run([kicad, tmp_path / "draw.py", board, str(extra), str(drill)],
                   capture_output=True, check=True)
    return board


def test_two_copies_and_two_that_drifted(tmp_path, kicad):
    board = _drawn(tmp_path, kicad)
    assert twins.compare(board, (1, 1, 29, 19), (30, 0), kicad).identical
    empty = twins.compare(board, (20, 14, 25, 18), (30, 0), kicad)
    assert empty.empty and "NOTHING COMPARED" in twins.text(empty)


def test_half_a_millimetre_of_track_and_a_drill_are_found(tmp_path, kicad):
    board = _drawn(tmp_path, kicad, extra=0.5, drill=0.25)
    result = twins.compare(board, (1, 1, 29, 19), (30, 0), kicad)
    [layer] = result.different_layers
    assert layer["layer"] == "F.Cu"
    assert layer["different_mm2"] == pytest.approx(0.5 * 0.2, rel=0.03)
    assert layer["places"][0]["only_in"] == "second"
    assert sorted(h["drill_mm"] for h in result.holes_different) == [0.25, 0.3]
    assert twins.text(result).startswith("NOT IDENTICAL")


def test_a_board_that_is_not_a_rectangle_is_several_boxes(tmp_path):
    """The scrap between two boards of a panel is inside the outline."""
    from pcbreview.stackclash import StackError, load

    path = tmp_path / "s.yaml"
    path.write_text("gap: 1.5\nlower_box: [[0, 0, 10, 20], [10, 0, 20, 5]]\n"
                    "upper_box: [0, 0, 20, 20]\n")
    stack = load(path)
    assert len(stack.lower_box) == 2 and len(stack.upper_box) == 1
    path.write_text("gap: 1.5\nlower_box: [[0, 0, 10], [1, 2, 3, 4]]\n")
    with pytest.raises(StackError, match="lower_box"):
        load(path)


def test_a_copy_that_is_turned(tmp_path, kicad):
    """One track along the first box, and the same one turned in the second."""
    script = DRAW.replace("(5 + dx, 5)", "((25 if dx else 5) + dx, 15 if dx else 5)")
    script = script.replace("(15 + dx + (extra if dx else 0), 5)",
                            "((15 if dx else 15) + dx, 15 if dx else 5)")
    script = script.replace("V(5 + dx, 12)", "V((25 if dx else 5) + dx, 8 if dx else 12)")
    script = script.replace("5 + dx, 8, 9 + dx, 8",
                            "(25 if dx else 5) + dx, 12 if dx else 8, "
                            "(21 if dx else 9) + dx, 12 if dx else 8")
    (tmp_path / "draw.py").write_text(script)
    board = tmp_path / "t.kicad_pcb"
    subprocess.run([kicad, tmp_path / "draw.py", board, "0", "0.3"],
                   capture_output=True, check=True)
    box_, shift = (1, 1, 29, 19), (30, 0)
    assert twins.compare(board, box_, shift, kicad, turn=180).identical
    assert not twins.compare(board, box_, shift, kicad).identical
    with pytest.raises(ValueError):
        twins.compare(board, box_, shift, kicad, turn=45)
