"""The goal-driven router: what it is asked, what it tries next, what it keeps."""

import json
import sys
import types
from pathlib import Path

import pytest
import yaml
from shapely.geometry import box

from pcbreview import autoroute, native, router, widen
from pcbreview.findings import share
from pcbreview.model import Board
from tests.maker import TWO, Maker

needs_compiler = pytest.mark.skipif(native.find_compiler() is None,
                                    reason="no C++ compiler")


def goals_file(tmp_path, maker, **goals) -> Path:
    (tmp_path / "board.json").write_text(json.dumps(maker.data()))
    path = tmp_path / "goals.yaml"
    path.write_text(yaml.safe_dump({"board": "board.json", "layers": list(TWO), **goals}))
    return path


def pair(**kw):
    """Two nets side by side with nothing in the way."""
    maker = Maker(TWO)
    for k, net in enumerate(("/A", "/B")):
        maker.pad("U1", k + 1, net, 5, 8 + 2 * k).pad("U2", k + 1, net, 35, 8 + 2 * k)
    return maker


def ask(tmp_path, maker, **goals):
    path = goals_file(tmp_path, maker, **{"tries": 8, "solutions": 1, **goals})
    job = autoroute.Job(autoroute.load_goals(path))
    return job, autoroute.Record(job, path)


# -- the goals ----------------------------------------------------------------

def test_a_word_it_does_not_know_is_refused_and_the_known_ones_are_named(tmp_path):
    path = goals_file(tmp_path, pair(), paralel=0.5)
    with pytest.raises(autoroute.GoalsError, match="paralel means nothing.*parallel"):
        autoroute.load_goals(path)
    path = goals_file(tmp_path, pair(), important={"/A": {"via": 2}})
    with pytest.raises(autoroute.GoalsError, match="via cannot be required.*vias"):
        autoroute.load_goals(path)


@pytest.mark.parametrize("written", ["60%", 0.6, 60])
def test_a_share_may_be_written_three_ways(tmp_path, written):
    path = goals_file(tmp_path, pair(), require={"parallel": written})
    assert autoroute.load_goals(path)["require"]["parallel"] == pytest.approx(0.6)


def test_one_wish_for_several_nets_and_a_comma_in_a_name(tmp_path):
    maker = pair().pad("U3", 1, "/IO18, ADC", 5, 15).pad("U4", 1, "/IO18, ADC", 9, 15)
    job, _ = ask(tmp_path, maker, important={"/A | /IO18, ADC": {"vias": 0}})
    assert set(job.asks) == {"/A", "/IO18, ADC"}


def test_a_net_that_is_not_there_is_an_error_and_ground_is_left_alone(tmp_path):
    maker = pair().pad("U3", 1, "GND", 5, 15).pad("U4", 1, "GND", 9, 15)
    job, _ = ask(tmp_path, maker)
    assert job.nets == ["/A", "/B"]
    with pytest.raises(autoroute.GoalsError, match="no net.*'/NOPE'"):
        ask(tmp_path, maker, important={"/NOPE": {"vias": 1}})


# -- the loop -----------------------------------------------------------------

@needs_compiler
def test_it_stops_at_a_solution_and_a_new_requirement_routes_nothing(tmp_path, monkeypatch):
    job, record = ask(tmp_path, pair(), require={"vias": 0})
    [best] = autoroute.run(job, record)
    assert best.good and best.total["vias"] == 0 and best.total["mm"] == pytest.approx(58.4, abs=1)
    assert best.total["parallel"] > 0.9
    tried = len(record.tries)

    monkeypatch.setattr(autoroute, "attempt", lambda *a: pytest.fail("it routed again"))
    job, again = ask(tmp_path, pair(), require={"vias": 0, "parallel": "80%"})
    assert len(again.tries) == tried
    assert autoroute.run(job, again)[0].number == best.number


@needs_compiler
def test_what_cannot_be_is_said_with_the_nearest_miss(tmp_path):
    """A wall on the front and a demand for no vias."""
    maker = pair().track("/WALL", "F.Cu", (20, 0.6), (20, 19.4), w=0.5)
    job, record = ask(tmp_path, maker, nets=["/A", "/B"], require={"vias": 0})
    found = autoroute.run(job, record)
    said = autoroute.text(job, record, found, 1.0)
    assert not found and len(record.tries) == 8
    assert "NO SOLUTION: 8 tries, 8 routed every net" in said
    assert "together: 4 vias, wanted at most 0" in said
    assert len(said.split("\n")) < 20
    # the next round made vias dearer because of it
    assert autoroute.plan(job, record.tries)[0]["via_mm"] > job.goals["via_mm"]


@needs_compiler
def test_a_net_keeps_to_its_layers(tmp_path):
    job, record = ask(tmp_path, pair(), important={"/A": {"layers": "B.Cu"}})
    [best] = autoroute.run(job, record)
    on = best.nets["/A"]["on"]
    assert on["B.Cu"] > 25 and on.get("F.Cu", 0) < 4 and best.nets["/A"]["vias"] == 2


@needs_compiler
def test_a_wish_for_width_is_met_where_there_is_room(tmp_path):
    job, record = ask(tmp_path, pair(), important={"/A": {"width": 1.0}})
    [best] = autoroute.run(job, record)
    assert best.nets["/A"]["average_width"] > 0.9
    assert not router.check(job.view, best.found())


@needs_compiler
def test_a_router_that_fails_is_a_try_and_not_the_end(tmp_path, monkeypatch):
    def broken(*args, **kw):
        raise router.RouterError("the router stopped: bad luck")
    monkeypatch.setattr(router, "solve", broken)
    job, record = ask(tmp_path, pair())
    assert autoroute.run(job, record) == []
    assert "the router failed: the router stopped: bad luck" in autoroute.text(
        job, record, [], 1.0)


def a_try(number=1, y=0.0, layer="F.Cu", **kw):
    return autoroute.Try(number, {"seed": 1, "parallel": 0.7, "via_mm": 5.0,
                                  "seconds": 1, "first": 0.0, "weigh": {}},
                         "solved", score=float(number),
                         total={"mm": 10.0, "vias": 3, "parallel": 0.5,
                                "in_ground_mm": 0.0, "ground": 1.0},
                         routes=[["/A", [[layer, 0, y, 10, y]], []]], **kw)


def test_solutions_have_to_be_different():
    same, shifted, other = a_try(1), a_try(2, y=0.1), a_try(3, layer="B.Cu")
    assert autoroute.differ(shifted, same) == 0 and autoroute.differ(other, same) == 1
    assert [t.number for t in autoroute.solutions([other, shifted, same])] == [1, 3]


def test_a_miss_moves_the_weight_that_causes_it():
    knobs = a_try().knobs
    new = autoroute.corrected(knobs, [["/A", "vias", 2, 3, 0.3],
                                      ["/B", "mm", 20, 30, 0.5],
                                      ["/C", "ground", 0.9, 0.5, 0.4],
                                      ["everything", "parallel", 0.8, 0.5, 0.4]], [])
    assert new["weigh"] == {"/A": [2.0, 1.0, 1.0], "/B": [0.7, 1.0, 0.5],
                            "/C": [1.0, 2.0, 1.0]}
    assert new["parallel"] == 0.78 and knobs["weigh"] == {}


def test_an_error_kicad_finds_makes_it_a_near_miss():
    good, bad = a_try(1), a_try(2, kicad=["clearance: Track and Pad"])
    assert good.good and not bad.good
    assert autoroute.near_misses([good, bad]) == [bad]


def test_the_board_itself_is_refused(tmp_path, monkeypatch):
    fake = types.ModuleType("pcbnew")
    fake.LoadBoard = lambda path: pytest.fail("it opened the board")
    monkeypatch.setitem(sys.modules, "pcbnew", fake)
    from pcbreview import kicadwrite
    board, plan = tmp_path / "b.kicad_pcb", tmp_path / "plan.json"
    board.write_text("")
    plan.write_text(json.dumps({"copy_of": str(board)}))
    with pytest.raises(SystemExit, match="refusing"):
        kicadwrite.main(str(board), str(plan))


# -- around the grid ----------------------------------------------------------

def test_widening_stops_at_its_neighbours():
    """A pad 1 mm from the line halfway: full width at the ends, less beside it."""
    maker = Maker(TWO).pad("U1", 1, "/A", 5, 10).pad("U2", 1, "/A", 35, 10)
    maker.pad("U3", 1, "/X", 20, 11.5)
    view = router.Field(maker.board(), ["/A"], (0, 0, 40, 20), list(TWO), grounds=[])
    route = router.Route("/A", True, [("F.Cu", 5, 10, 35, 10)], [])
    widen.widen(view, [route], {"/A": 3.0})
    mean, narrowest, _ = widen.widths(route, 0.2)
    assert max(t[5] for t in route.tracks) == 3.0
    assert narrowest == pytest.approx(2 * (1.0 - 0.2), abs=0.06)     # 1 mm less 0.2
    assert not router.check(view, [route])


def test_a_neck_goes_round_what_is_in_front_of_the_pin():
    maker = Maker(TWO)
    for k, net in enumerate(("/X", "/A", "/Y")):
        maker.pad("U1", k + 1, net, 10 + 0.4 * k, 10, w=0.22, h=0.7)
    maker.pad("U2", 1, "/A", 30, 10)
    maker.track("/W", "F.Cu", (9.4, 9.15), (11.6, 9.15))
    view = router.Field(maker.board(), ["/A"], (0, 0, 40, 20), list(TWO), grounds=[])
    assert not all(cells for _, cells in view.pieces("/A"))
    made, left = widen.necks(view, ["U1.2"], 0.1)
    assert not left and made[0][6] == 0.1
    bare = view.board.with_routing(made)
    view = router.Field(bare, ["/A"], (0, 0, 40, 20), list(TWO), grounds=[])
    assert all(cells for _, cells in view.pieces("/A"))
    others = [s for net, _, s in view.copper[0] if net != "/A"]
    assert all(t.copper.distance(s) >= 0.198 for t in bare.tracks_on_net("/A") for s in others)


def test_a_track_that_leaves_the_region_can_be_started_from():
    maker = Maker(TWO).pad("U1", 1, "/A", 5, 10)
    maker.track("/A", "F.Cu", (16, 10.05), (39, 10.05))
    view = router.Field(maker.board(), ["/A"], (0, 0, 20, 20), list(TWO), grounds=[])
    assert all(cells for _, cells in view.pieces("/A"))


# -- saying things once ---------------------------------------------------------

def test_shared_lines_are_said_once_and_none_is_lost():
    basis = "basis: a 2D field solve of the cross-section along the run"
    blocks = [[f"[MAJOR] net {k}", f"     worst at ({k}, {k}), measured here alone",
               f"     {basis}"] for k in range(4)]
    notes, short = share(blocks)
    assert [n.strip().split("  ", 1)[1] for n in notes] == [basis]
    assert sum(basis in line for block in short for line in block) == 0
    for before, after in zip(blocks, short):
        assert after[:2] == before[:2] and after[2].strip() == "notes a"


def test_a_shared_end_of_a_line_keeps_its_own_beginning():
    why = "an upper bound, because copper sheds heat sideways in milliseconds"
    notes, short = share([[f"net {k}", f"  it would rise +{k} C \u2014 {why}"]
                          for k in range(5)])
    assert notes == [f"  a  {why}"]
    assert short[3] == ["net 3", "  it would rise +3 C (note a)"]
    # two are not several
    assert share([[f"net {k}", f"  +{k} C \u2014 {why}"] for k in range(2)])[0] == []


def test_the_holes_at_its_own_pins_are_no_miss_of_ground():
    job = types.SimpleNamespace(goals={"require": {}}, asks={"/A": {"ground": 0.9}})
    short = a_try(nets={"/A": {"ground": 0.5, "no_ground_mm": 1.4}})
    long = a_try(nets={"/A": {"ground": 0.5, "no_ground_mm": 14.0}})
    for tried in (short, long):
        autoroute.judge(job, tried)
    assert short.good and [m[1] for m in long.misses] == ["ground"]


@needs_compiler
def test_what_no_order_can_change_is_given_up_at_once_and_a_pour_is_named(tmp_path):
    maker = pair()
    for layer in TWO:
        maker.pour("+5V", layer, box(18, 0.5, 22, 19.5))
    job, record = ask(tmp_path, maker, tries=40, nets=["/A", "/B"])
    said = autoroute.text(job, record, autoroute.run(job, record), 1.0)
    assert len(record.tries) == autoroute.ROUND
    assert "no way past what stays" in said and "through_pours" in said


def test_an_open_connection_is_compared_by_its_net():
    """KiCad names one of two tracks, and another one the next time."""
    def report(*tracks):
        items = [[types.SimpleNamespace(description=f"Track [+3V3] on F.Cu, {t}",
                                        pos=(1.0, 2.0))] for t in tracks]
        return types.SimpleNamespace(violations=[], unconnected=[
            types.SimpleNamespace(type="unconnected_items", items=i) for i in items])
    before = autoroute._messages(report("length 1 mm"))
    assert not autoroute._messages(report("length 7 mm")) - before
    assert sum((autoroute._messages(report("length 7 mm", "length 1 mm"))
                - before).values()) == 1


def test_a_gap_a_hair_short_is_taken_off_the_piece_it_is_about():
    """Two pieces meet at (5, 0). The first version slimmed the wrong one."""
    tried = a_try()
    tried.routes = [["/A", [["F.Cu", 0, 0, 5, 0, 0.5], ["F.Cu", 5, 0, 6, 0, 0.5]], []]]
    item = types.SimpleNamespace(description="Track [/A] on F.Cu, length 1.0000 mm",
                                 pos=(5.0, 0.0))
    gap = types.SimpleNamespace(type="clearance", severity="error", items=[item],
                                description="(clearance 0.2000 mm; actual 0.1990 mm)")
    report = types.SimpleNamespace(violations=[gap], unconnected=[])
    judge = autoroute.Kicad.__new__(autoroute.Kicad)
    judge.job = types.SimpleNamespace(rules={"track": 0.2, "via": 0.6})
    assert judge._trim(tried, report, autoroute._messages(report))
    assert [t[5] for t in tried.routes[0][1]] == [0.5, 0.497]


def test_widening_keeps_the_larger_gap_a_hole_asks_for():
    """Beyond the copper clearance and within the hole's own, it was not seen."""
    maker = Maker(TWO).pad("U1", 1, "/A", 5, 10).pad("U2", 1, "/A", 35, 10)
    maker.pad("H1", "", "", 20, 11.3, w=1.2, h=1.2, hole=1.2)
    data = maker.data()
    data["footprints"][-1]["pads"][0].update(attribute="npth", copper_layers=[])
    view = router.Field(Board(data), ["/A"], (0, 0, 40, 20), list(TWO), grounds=[])
    route = router.Route("/A", True, [("F.Cu", 5, 10, 35, 10)], [])
    widen.widen(view, [route], {"/A": 1.0})
    assert widen.widths(route, 0.2)[1] == pytest.approx(2 * (0.7 - 0.256), abs=0.05)
    assert not router.check(view, [route])
    route.tracks = [("F.Cu", 5, 10, 35, 10, 1.0)]
    assert "from a hole of no net" in router.check(view, [route])[0]
