"""What an edit changed: the board, its ground, its pictures, KiCad's messages.

Every board is invented (`tests/maker.py`) and every number here can be worked
out by hand from the coordinates.
"""

import math

import pytest
from shapely.geometry import box

from pcbreview import boarddiff, grounddiff, kicaddiff, probe, sidebyside
from pcbreview.render import RenderError
from tests.maker import Maker

WHOLE = box(0, 0, 40, 20)


# -- the board ----------------------------------------------------------------

def test_a_track_drawn_the_other_way_round_is_not_a_change():
    a = Maker().track("/A", "F.Cu", (5, 5), (15, 5)).board()
    b = Maker().track("/A", "F.Cu", (15, 5), (5, 5)).board()
    assert not boarddiff.compare(a, b)


def test_new_copper_is_listed_with_its_length_and_a_via_on_another_net_apart():
    a = Maker().track("/A", "F.Cu", (5, 5), (15, 5)).via("GND", 20, 5).board()
    b = (Maker().track("/A", "F.Cu", (5, 5), (15, 5))
         .track("/B", "B.Cu", (5, 9), (15, 9)).via("/B", 20, 5).board())
    changes = boarddiff.compare(a, b)
    assert sum(changes.tracks_added.values()) == 1 and not changes.tracks_removed
    assert list(changes.vias_renamed.values()) == [("GND", "/B")]
    assert not changes.vias_added and not changes.vias_removed
    assert "/B: B.Cu 1, 10.0 mm" in boarddiff.text(changes)


def test_a_renamed_net_is_a_rename_and_not_every_track_replaced():
    def board(name):
        return (Maker().pad("U1", 1, name, 5, 5).pad("U2", 1, name, 15, 5)
                .track(name, "F.Cu", (5, 5), (15, 5)).board())

    changes = boarddiff.compare(board("/OLD"), board("/NEW"))
    assert changes.nets_renamed == {"/OLD": "/NEW"}
    assert not changes.tracks_added and not changes.pads_renamed


def test_a_moved_part_whose_pin_changed_net_is_caught_twice():
    a = Maker().pad("C1", 1, "+3V3", 5, 5).pad("U1", 1, "+3V3", 9, 9).board()
    b = Maker().pad("C1", 1, "+5V", 8, 5).pad("U1", 1, "+3V3", 9, 9).board()
    changes = boarddiff.compare(a, b)
    assert changes.pads_renamed == {"C1.1": ("+3V3", "+5V")}
    assert "C1: moved 3.00 mm" in boarddiff.text(changes)


def test_a_pour_is_listed_only_when_its_area_really_moved():
    a = Maker().pour("GND", "In1.Cu", box(0, 0, 20, 20)).board()
    same = Maker().pour("GND", "In1.Cu", box(0, 0, 20.001, 20)).board()
    less = Maker().pour("GND", "In1.Cu", box(0, 0, 18, 20)).board()
    assert not boarddiff.compare(a, same).pours_changed
    assert boarddiff.compare(a, less).pours_changed == {
        ("GND", "In1.Cu"): (pytest.approx(400), pytest.approx(360))}


# -- ground -------------------------------------------------------------------

def _over_ground(ground, stitch=(10, 12)):
    return (Maker().track("/CLK", "F.Cu", (5, 10), (35, 10))
            .pour("GND", "In1.Cu", ground).via("GND", *stitch)
            .via("/CLK", 10, 10))


def test_ground_lost_is_the_width_of_the_slot_and_says_what_is_there_now():
    slot = box(18, 0, 21, 20)
    a = _over_ground(WHOLE).board()
    b = _over_ground(WHOLE.difference(slot)).pour(
        "+VBAT", "In1.Cu", box(18.5, 0, 20.5, 20)).board()
    [row] = grounddiff.compare(a, b).lost
    assert (row.net, row.layer, row.ground_layer) == ("/CLK", "F.Cu", "In1.Cu")
    assert row.lost_mm == pytest.approx(3.0, abs=0.1)
    # first seen at x = 18, before the battery pour starts at 18.5
    assert row.x == pytest.approx(18, abs=0.1) and row.now is None


def test_a_new_track_did_not_lose_ground_it_never_had():
    a = Maker().pour("GND", "In1.Cu", box(0, 0, 10, 20)).board()
    b = (Maker().pour("GND", "In1.Cu", box(0, 0, 10, 20))
         .track("/NEW", "F.Cu", (12, 5), (30, 5)).board())
    diff = grounddiff.compare(a, b)
    assert not diff and diff.tracks_compared == 0


def test_a_stitching_via_that_moved_away_is_reported():
    a, b = _over_ground(WHOLE).board(), _over_ground(WHOLE, (10, 15)).board()
    [row] = grounddiff.compare(a, b).vias
    assert (row.net, row.was_mm, row.now_mm) == ("/CLK", 2.0, 5.0)


def test_a_connector_contact_further_from_ground_after_a_pin_swap():
    def board(order):
        maker = Maker()
        for k, net in enumerate(order):
            maker.pad("J1", k + 1, net, 5 + k, 5, 0.5, 0.5)
        return maker.board()

    a, b = board(["GND", "/CLK", "/D0"]), board(["GND", "/D0", "/CLK"])
    diff = grounddiff.compare(a, b, connectors=["J1"])
    assert [(r.net, r.was_mm, r.now_mm) for r in diff.contacts] == [
        ("/CLK", 1.0, 2.0)]
    with pytest.raises(ValueError, match="J9"):
        grounddiff.compare(a, b, connectors=["J9"])


def test_no_ground_anywhere_is_said_in_words():
    a = Maker().via("/A", 5, 5).via("GND", 6, 5).board()
    b = Maker().via("/A", 5, 5).board()
    diff = grounddiff.compare(a, b)
    assert math.isinf(diff.vias[0].now_mm)
    assert "none on the board" in grounddiff.text(diff)


# -- one point ----------------------------------------------------------------

def test_the_point_names_the_copper_and_not_the_layer():
    board = (Maker().pour("GND", "In1.Cu", box(0, 0, 18, 20))
             .pour("+VBAT", "In1.Cu", box(19, 0, 40, 20))
             .track("/CLK", "F.Cu", (5, 10), (35, 10))
             .area(["In1.Cu"], box(24, 5, 26, 15), ("vias",), "coil").board())
    assert probe.pour_names(board, 10, 10)["In1.Cu"] == "GND"
    assert probe.pour_names(board, 25, 10)["In1.Cu"] == "+VBAT"
    assert probe.pour_names(board, 18.5, 10)["In1.Cu"] is None
    said = probe.text(board, 25, 10)
    assert "track /CLK" in said and "coil (no vias)" in said
    assert "OFF THE BOARD" in probe.text(board, 99, 10)


def test_an_older_extraction_does_not_claim_a_rule_area_forbids_nothing():
    board = Maker().area(["F.Cu"], box(0, 0, 5, 5), forbids=None).board()
    assert "was not extracted" in probe.text(board, 1, 1)


# -- the picture --------------------------------------------------------------

def _pictured(tmp_path, a, b, **kwargs):
    made = sidebyside.draw(a, b, tmp_path, name="p", browser="/nonexistent",
                           **kwargs)
    return made, (tmp_path / "p.svg").read_text()


@pytest.fixture(autouse=True)
def _no_browser(monkeypatch):
    monkeypatch.setattr("pcbreview.sidebyside.rasterise", lambda *a, **k: False)


def test_what_is_new_is_outlined_and_what_is_gone_is_outlined_on_the_old(tmp_path):
    a = (Maker().track("/A", "F.Cu", (5, 5), (15, 5))
         .track("/OLD", "F.Cu", (5, 7), (15, 7)).board())
    b = (Maker().track("/A", "F.Cu", (5, 5), (15, 5))
         .track("/B", "F.Cu", (5, 9), (15, 9)).board())
    _, svg = _pictured(tmp_path, a, b)
    before, after = svg.split("After")
    assert before.count(f'stroke="{sidebyside.CHANGED}"') == 1
    assert after.count(f'stroke="{sidebyside.CHANGED}"') == 1


def test_a_pour_is_coloured_by_its_net_on_the_layer_below(tmp_path):
    ground = Maker().pour("GND", "In1.Cu", WHOLE).track(
        "/A", "F.Cu", (5, 5), (15, 5)).board()
    battery = Maker().pour("+VBAT", "In1.Cu", WHOLE).track(
        "/A", "F.Cu", (5, 6), (15, 6)).board()
    made, svg = _pictured(tmp_path, ground, battery, nets=["+VBAT"])
    before, after = svg.split("After")
    pour = 'fill="{}" fill-opacity'
    assert made.pour_layer == "In1.Cu"
    assert pour.format(sidebyside.GROUND) in before
    assert pour.format(sidebyside.COLOURS[0]) in after


def test_two_identical_boards_are_refused_rather_than_drawn(tmp_path):
    a = Maker().track("/A", "F.Cu", (5, 5), (15, 5)).board()
    with pytest.raises(RenderError, match="nothing with a position"):
        sidebyside.draw(a, a, tmp_path)
    with pytest.raises(RenderError, match="In7.Cu"):
        sidebyside.draw(a, a, tmp_path, layers=["In7.Cu"])


# -- KiCad's messages ---------------------------------------------------------

def _message(text, x=1.02):
    return dict(type="clearance", severity="error",
                items=[dict(description=text, pos=dict(x=x, y=2))])


def test_a_message_matches_itself_across_a_refill():
    a = kicaddiff.identity(_message("Track [A] on F.Cu, length 3.21 mm"))
    b = kicaddiff.identity(_message("Track [A] on F.Cu, length 3.20 mm"))
    assert a == b
    assert a != kicaddiff.identity(_message("Track [B] on F.Cu, length 3.21 mm"))


def test_an_open_is_the_same_open_whichever_two_pieces_kicad_names():
    def open_(x):
        return dict(type="unconnected_items", severity="error", items=[
            dict(description=f"Track [+5V] on F.Cu {x}", pos=dict(x=x, y=1)),
            dict(description="Pad 1 [+5V] of C3", pos=dict(x=2, y=2))])

    assert kicaddiff.identity(open_(1)) == kicaddiff.identity(open_(30))
    names = [{"type": "multiple_net_names", "severity": "warning",
              "items": [{"description": f"Label '{n}'", "pos": {"x": 1, "y": 1}}]}
             for n in ("AGND", "PRESENT")]
    assert kicaddiff.identity(names[0]) == kicaddiff.identity(names[1])


def test_the_netlist_is_read_pin_by_pin():
    text = ('(export (version "E") (nets (net (code "1") (name "/A") '
            '(node (ref "R1") (pin "2") (pintype "passive")))))')
    assert kicaddiff.netlist_pins(text) == {"R1.2": "/A"}


def test_only_new_messages_and_moved_pins_are_left():
    from collections import Counter

    one, two = (kicaddiff.identity(_message(t)) for t in ("old", "new"))
    a = kicaddiff.KicadState({"DRC violations": Counter([one, one])},
                             {"C1.1": "+3V3", "U1.1": "+3V3"})
    b = kicaddiff.KicadState({"DRC violations": Counter([one, two])},
                             {"C1.1": "+5V", "U1.1": "+3V3"},
                             {"ERC": "no schematic"})
    result = kicaddiff.diff(a, b)
    assert result.groups["DRC violations"][:2] == (2, 2)
    assert result.new_count == 1 and result.pins == {"C1.1": ("+3V3", "+5V")}
    said = kicaddiff.text(result)
    assert "1 gone, 1 NEW" in said and "ERC: NOT COMPARED" in said


# -- a pour that got narrower -------------------------------------------------

def _rail(cut=None, joined=True):
    shape = box(2, 5, 38, 15)
    if cut:
        shape = shape.difference(cut)
    maker = (Maker().pour("+5V", "F.Cu", shape)
             .pad("U1", 1, "+5V", 3, 10, 1, 9).pad("J1", 1, "+5V", 37, 10, 1, 9)
             .pad("C1", 1, "+5V", 20, 7, 0.5, 0.5))
    return maker.pad("R7", 1, "+5V", 37, 18, 0.5, 0.5).board(stackup=True)


def test_halving_a_strip_over_part_of_its_length_adds_what_ohms_law_says():
    from pcbreview import squeeze

    # 33 mm between the pads; half the width gone over 10 mm of it, so by
    # squares alone it is (23 + 20) / 33. The current also has to spread
    # around the notch, which can only add to that.
    a, b = _rail(), _rail(box(15, 5, 25, 10))
    done, not_done = squeeze.compare(
        a, b, boarddiff.compare(a, b).pours_changed)
    assert not not_done
    [found] = done
    assert (found.source, set(found.sinks)) == ("J1", {"U1"}), \
        "a capacitor is not a load"
    _, change = found.worst
    assert 43 / 33 - 1 < change < 0.55
    assert "R7 (open on the old board)" in found.left_out
    assert "+5V:" in squeeze.text(done, not_done)


def test_ground_and_a_board_with_no_stackup_are_said_and_not_skipped():
    from pcbreview import squeeze

    a, b = _rail(), _rail(box(15, 5, 25, 10))
    _, [ground] = squeeze.compare(a, b, {("GND", "F.Cu"): (1, 2)})
    assert "one of the boards" in ground.because
    bare = Maker().pour("+5V", "F.Cu", box(2, 5, 38, 15)).board()
    _, [no_stackup] = squeeze.compare(bare, bare, {("+5V", "F.Cu"): (1, 2)})
    assert "no stackup" in no_stackup.because


# -- findings, matched by what they are about ---------------------------------

def _finding(title, severity="major", score=2.0, nets=("/A",), check="return_path"):
    from pcbreview.findings import Finding

    return Finding(check=check, title=title, severity=severity, score=score,
                   nets=list(nets))


def test_a_finding_that_only_changed_its_number_is_not_new_and_gone():
    from pcbreview.against import compare_findings

    before = [_finding("/A — detours around 12.30 mm", score=6.1)]
    after = [_finding("/A — detours around 12.31 mm", score=6.2)]
    assert compare_findings(before, after) == []
    [worse] = compare_findings(before, [_finding("/A — detours around 30.0 mm",
                                                 score=15)])
    assert worse.verdict == "worse"


def test_a_finding_that_fell_to_info_got_better_and_did_not_vanish():
    from pcbreview.against import compare_findings

    [change] = compare_findings([_finding("/A — x 3 mm")],
                                [_finding("/A — x 0 mm", "info", 0.0)])
    assert change.verdict == "better" and change.now.severity == "info"


def test_the_same_statement_about_one_more_net_got_worse():
    from pcbreview.against import compare_findings

    [change] = compare_findings(
        [_finding("2 net(s) are left open: /A, /B", "minor", 1, ("/A", "/B"))],
        [_finding("3 net(s) are left open: /A, /B, /C", "minor", 1,
                  ("/A", "/B", "/C"))])
    assert change.verdict == "worse"


# -- the old version, from git ------------------------------------------------

def test_a_git_revision_is_read_without_touching_the_checkout(tmp_path):
    import subprocess

    from pcbreview import against

    def git(*arguments):
        subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c",
                        "user.email=t@example.invalid", *arguments],
                       check=True, capture_output=True)

    project = tmp_path / "hw"
    (project / "sheets").mkdir(parents=True)
    board = project / "b.kicad_pcb"
    board.write_text("one")
    (project / "sheets" / "s.kicad_sch").write_text("sheet")
    (project / "big.step").write_text("a model nobody needs")
    git("init", "-q")
    git("add", "-A")
    git("commit", "-qm", "one")
    board.write_text("two")
    out = tmp_path / "out"
    old = against.old_board("HEAD", board, out)
    assert old.read_text() == "one" and board.read_text() == "two"
    assert (out / "sheets" / "s.kicad_sch").exists()
    assert not (out / "big.step").exists()
    with pytest.raises(against.AgainstError, match="not a git revision"):
        against.old_board("no-such-thing", board, out)
    with pytest.raises(against.AgainstError, match="was not in"):
        against.old_board("HEAD", project / "other.kicad_pcb", out)


def test_erc_positions_are_put_right_when_they_are_a_hundred_times_too_small():
    def report(*points):
        return {"sheets": [{"violations": [{"items": [
            {"pos": {"x": x, "y": y}} for x, y in points]}]}]}

    def places(done):
        return [(round(i["pos"]["x"], 2), round(i["pos"]["y"], 2))
                for i in done["sheets"][0]["violations"][0]["items"]]

    assert places(kicaddiff._in_mm(report((1.524, 1.016), (0.5, 2)))) == [
        (152.4, 101.6), (50, 200)]
    right = report((152.4, 101.6), (5, 2))
    assert places(kicaddiff._in_mm(right)) == [(152.4, 101.6), (5, 2)]
