"""One board of a panel as the subject of a review."""

import pytest
from shapely.geometry import box

from pcbreview.model import BoardError
from pcbreview.powerpaths import PowerPath, PowerPathManifest, Scenario, Sink
from tests.maker import Maker
from tests.test_nets_and_noise import schematic

LEFT = (0, 0, 20, 20)


def panel():
    return (Maker().pad("U1", 1, "/A", 5, 5).pad("U1", 2, "GND", 7, 5)
            .pad("U2", 1, "/A", 35, 5)
            .track("/A", "F.Cu", (5, 5), (15, 5)).track("/A", "F.Cu", (25, 5), (35, 5))
            .via("GND", 7, 8).via("GND", 33, 8)
            .pour("GND", "In1.Cu", box(1, 1, 39, 19)).board())


def test_only_what_is_in_the_box_is_left():
    one = panel().cropped(LEFT)
    assert [f.ref for f in one.footprints] == ["U1"]
    assert (len(one.tracks), len(one.vias)) == (1, 1)
    assert one.outline.area == pytest.approx(400)
    assert one.zone_fill("In1.Cu").area == pytest.approx(19 * 18)
    assert one.net("/A").name == "/A", "the net list is kept whole"
    assert one.region == LEFT and panel().region is None


def test_a_box_beside_the_board_is_refused():
    with pytest.raises(BoardError, match="holds no part"):
        panel().cropped((100, 100, 120, 120))


def test_the_schematic_loses_the_other_boards_parts_and_not_its_nets():
    circuit = schematic({"U1": {"1": ("A", "/A"), "2": ("G", "GND")},
                         "U2": {"1": ("A", "/A"), "2": ("X", "/FAR")}})
    one = circuit.without({"U2"})
    assert [c.reference for c in one.components] == ["U1"]
    assert {n.name for n in one.nets} == {"/A", "GND"}
    assert len(circuit.components) == 2, "the original is untouched"


def test_power_paths_that_leave_the_board_are_dropped_with_their_mentions():
    manifest = PowerPathManifest(
        [PowerPath("a", "+5V", ["U1.1"], [Sink(["J1.1"], 1)]),
         PowerPath("b", "+5V", ["U2.1"], [Sink(["J2.1"], 1)])],
        [Scenario("both", {"a": 1.0, "b": 1.0}), Scenario("only b", {"b": 1.0})])
    kept = manifest.without(["b"])
    assert [p.name for p in kept.paths] == ["a"]
    assert [(s.name, s.paths) for s in kept.scenarios] == [("both", {"a": 1.0})]


def test_kicads_messages_are_filtered_by_where_they_are(monkeypatch):
    from pcbreview import audit
    from pcbreview.drc import DrcItem, DrcReport, Violation

    def message(x):
        return Violation("clearance", "error", "too close",
                         [DrcItem("Track [/A]", (x, 5), None)])

    report = DrcReport([message(5), message(30)], [message(30)], [], "10", "b")
    monkeypatch.setitem(audit._DRC_CACHE, "b.kicad_pcb", (report, None))
    seen, _ = audit._drc_report("b.kicad_pcb", LEFT)
    assert len(seen.violations) == 1 and not seen.unconnected
    whole, _ = audit._drc_report("b.kicad_pcb")
    assert len(whole.violations) == 2, "the cached report is not cut"
