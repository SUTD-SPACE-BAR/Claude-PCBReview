"""The same finding in two copies of a block, and a footprint read back."""

from pathlib import Path

import pytest
from shapely import affinity
from shapely.geometry import box

from pcbreview import blocks, landpattern
from pcbreview.findings import Finding
from pcbreview.schematic import (Component, Net, PinRef, Schematic,
                                 SheetInstance)
from tests.maker import Maker, rings


def finding(title, nets, score=3.0, severity="major", check="return_path"):
    return Finding(check=check, title=title, severity=severity, score=score,
                   nets=list(nets))


def named_board():
    maker = Maker()
    for sheet in ("A", "B"):
        for leaf in ("GATE", "SENSE", "OUT"):
            maker.track(f"/{sheet}/{leaf}", "F.Cu", (1, 1), (2, 2))
    return maker.track("/OTHER/CLK", "F.Cu", (1, 1), (2, 2)).board()


def test_two_copies_by_name_and_the_finding_says_so():
    [block] = blocks.find(named_board())
    assert block.copies == ["A", "B"]
    pair = [finding("/A/GATE — detours around 3.10 mm", ["/A/GATE"], 3.10),
            finding("/B/GATE — detours around 3.12 mm", ["/B/GATE"], 3.12)]
    alone = finding("/A/OUT — detours around 9 mm", ["/A/OUT"], 9)
    assert blocks.mark([*pair, alone], [block]) == 2
    assert pair[0].measurement["same_in"] == ["A", "B"]
    assert "the same in both copies" in pair[1].detail[-1]
    assert "here in B, and in A" in pair[1].detail[-1]
    assert "same_in" not in alone.measurement


def test_copies_that_were_routed_differently_stay_two_findings():
    block = blocks.find(named_board())
    pair = [finding("/A/GATE — detours around 3 mm", ["/A/GATE"], 3),
            finding("/B/GATE — detours around 9 mm", ["/B/GATE"], 9)]
    assert blocks.mark(pair, block) == 0


def test_two_sheets_that_share_one_net_name_are_not_copies():
    board = (Maker().track("/CPU/CLK", "F.Cu", (1, 1), (2, 2))
             .track("/CPU/D0", "F.Cu", (1, 1), (2, 2))
             .track("/RADIO/CLK", "F.Cu", (1, 1), (2, 2))
             .track("/RADIO/ANT", "F.Cu", (1, 1), (2, 2)).board())
    assert blocks.find(board) == []


def test_a_sheet_placed_twice_matches_parts_with_other_designators():
    file = Path("drive.kicad_sch")
    sheets = [SheetInstance(0, Path("t.kicad_sch"), ("r",), (), None),
              SheetInstance(1, file, ("r", "a"), ("Left",), 0),
              SheetInstance(2, file, ("r", "b"), ("Right",), 0)]
    components, pins = [], {}
    for sheet, ref, net in ((1, "R12", "Net-(R12-Pad1)"),
                            (2, "R47", "Net-(R47-Pad1)")):
        pin = PinRef(ref, "1", "~", "passive", sheet)
        components.append(Component(ref, "1k", "", "x", 1, False, sheet,
                                    "same-uuid", [pin]))
        pins[net] = [pin]
    schematic = Schematic(root=sheets[0].path, sheets=sheets,
                          components=components, diagnostics=[],
                          nets=[Net(n, p, "auto") for n, p in pins.items()])
    board = (Maker().pad("R12", 1, "Net-(R12-Pad1)", 5, 5)
             .pad("R47", 1, "Net-(R47-Pad1)", 9, 5).board())
    [block] = blocks.find(board, schematic)
    assert block.copies == ["Left", "Right"]
    pair = [finding("R12 is 3 mm away", ["Net-(R12-Pad1)"]),
            finding("R47 is 3 mm away", ["Net-(R47-Pad1)"])]
    assert blocks.mark(pair, [block]) == 2


# -- land patterns ------------------------------------------------------------

def connector(turn=0):
    """Two rows of five 0.23 x 1.35 pads, mask over the inner half of each."""
    maker = Maker()
    at = (20, 10)
    for k in range(10):
        x, y = 20 + 0.4 * (k % 5 - 2), 10 + (1.8 if k < 5 else -1.8)
        half = y + (0.675 if k < 5 else -0.675)
        copper = box(x - 0.115, y - 0.675, x + 0.115, y + 0.675)
        opening = box(x - 0.115, min(y, half), x + 0.115, max(y, half))
        turned = [affinity.rotate(s, -turn, origin=at) for s in (copper, opening)]
        maker.pad("J3", k + 1, f"/N{k}", x, y, 0.23, 1.35, openings={
            "mask": {"front": rings(turned[1])}})
        maker.parts["J3"]["pads"][-1]["polygon"] = rings(turned[0])
    maker.parts["J3"].update(pos=at, orientation_deg=turn)
    return maker.board()


@pytest.mark.parametrize("turn", [0, 90, 30])
def test_a_footprint_reads_back_as_its_drawing_whichever_way_it_is_turned(turn):
    p = landpattern.measure(connector(turn), "J3")
    assert p.pad == pytest.approx((0.23, 1.35), abs=0.002)
    assert p.pitch == pytest.approx(0.4, abs=0.002)
    assert p.span == pytest.approx(3.6 + 1.35, abs=0.002)
    assert p.mask == pytest.approx((0.23, 0.675), abs=0.002)
    assert p.lands[0].mask_share == pytest.approx(0.5, abs=0.01)
    assert p.paste is None and "paste none" in landpattern.text(p)


def test_a_drawing_is_compared_number_by_number(tmp_path):
    path = tmp_path / "d.yaml"
    path.write_text("pitch: 0.4\npad: [0.23, 1.35]\nmask: [0.23, 1.35]\nspan: 4.95\n")
    rows = landpattern.compare(landpattern.measure(connector(), "J3"),
                               landpattern.load(path))
    assert {what: same for what, *_, same in rows} == {
        "pitch": True, "pad": True, "mask": False, "span": True}
    path.write_text("ptich: 0.4\npad: [1, 2]")
    with pytest.raises(landpattern.DrawingError, match="ptich"):
        landpattern.load(path)
    with pytest.raises(landpattern.DrawingError, match="J9"):
        landpattern.measure(connector(), "J9")
