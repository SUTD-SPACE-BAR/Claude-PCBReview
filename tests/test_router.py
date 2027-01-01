"""The router, on walls whose gaps are known, and its explanation when it fails."""

import dataclasses

import pytest
from shapely.geometry import box

from pcbreview import native, router
from tests.maker import TWO, Maker

REGION, BOTH = (0, 0, 40, 20), ["F.Cu", "B.Cu"]
needs_compiler = pytest.mark.skipif(native.find_compiler() is None,
                                    reason="no C++ compiler")


def walled(gap=None):
    """Two pads and a wall between them across the top layer. With `gap`, the
    bottom layer has one too, except for an opening that wide."""
    maker = (Maker(TWO).pad("U1", 1, "/N", 5, 10).pad("U2", 1, "/N", 35, 10)
             .track("/WALL", "F.Cu", (20, 0.6), (20, 19.4), w=0.4))
    if gap is not None:
        maker.track("/WALL2", "B.Cu", (20, 0.6), (20, 10 - gap / 2), w=0.4)
        maker.track("/WALL2", "B.Cu", (20, 10 + gap / 2), (20, 19.4), w=0.4)
    return maker


def view(maker, nets=("/N",), **kwargs):
    return router.Field(maker.board(), nets, REGION, BOTH, **kwargs)


@needs_compiler
def test_it_goes_under_the_wall_and_keeps_its_distance():
    field = view(walled())
    answer = router.solve(field)
    assert answer.solved, answer.faults
    [route] = answer.routes
    assert len(route.vias) == 2 and route.length_mm == pytest.approx(30, abs=2)
    # wall half width + clearance + via radius
    assert all(abs(x - 20) >= 0.2 + 0.2 + 0.225 - 0.003 for x, _ in route.vias)
    assert "Nothing was written" in router.text(field, answer)


@needs_compiler
def test_an_opening_that_is_too_narrow_is_explained_and_a_wide_one_is_used():
    field = view(walled(gap=0.5))
    answer = router.solve(field)
    assert not answer.routes[0].routed
    why = field.explain("/N")
    gap, x, _ = why.miss
    assert x == pytest.approx(20, abs=0.2) and gap < 1.2
    assert [r.pads for r in why.reaches] == [["U1.1"], ["U2.1"]]
    said = router.text(field, answer)
    assert "NO PATH" in said and "BLOCKS by" in said
    assert router.solve(view(walled(gap=1.4))).solved


@needs_compiler
def test_several_nets_make_room_for_each_other():
    maker = Maker(TWO)
    for k, (a, b) in enumerate(((4, 16), (10, 10), (16, 4))):
        maker.pad(f"U{k}", 1, f"/N{k}", 5, a).pad(f"J{k}", 1, f"/N{k}", 35, b)
    answer = router.solve(view(maker, ("/N0", "/N1", "/N2")))
    assert answer.solved, answer.faults


def test_the_check_does_not_trust_the_router():
    field = view(walled())
    through = router.Route("/N", True, [("F.Cu", 5, 10, 35, 10)])
    [fault] = router.check(field, [through])
    assert "0.000 mm from /WALL track on F.Cu" in fault


def test_what_blocks_a_via_and_by_how_much_needs_no_compiler(monkeypatch):
    monkeypatch.setattr(native, "find_compiler", lambda: None)
    worst = view(walled()).blockers(20, 10)[0]
    assert (worst.net, worst.room_mm) == ("/WALL", -0.425), \
        "dead centre on it: a via radius and a clearance short"
    beside = view(walled()).blockers(20.5, 10)[0]
    assert beside.room_mm == pytest.approx(0.3 - 0.425)


def test_no_compiler_is_a_sentence(monkeypatch, tmp_path):
    monkeypatch.setattr(native, "find_compiler", lambda: None)
    monkeypatch.setattr("pcbreview.solvestore._os_cache_dir", lambda: tmp_path)
    with pytest.raises(native.CompilerError, match="PCBREVIEW_CXX"):
        router.solve(view(walled()))


def test_a_pad_without_a_grid_point_is_refused_by_name():
    maker = (Maker(TWO).pad("U1", 1, "/N", 5, 10)
             .pad("J1", 1, "/N", 30, 10, 0.1, 0.1)
             .pad("J1", 2, "/X", 30, 10.15, 1, 0.1)
             .pad("J1", 3, "/X", 30, 9.85, 1, 0.1))
    with pytest.raises(router.NoStart, match="J1.1"):
        router.solve(view(maker))


def _reaches(field):
    first, second = field.reach("/N")
    return bool((first & second).any())


def test_a_rule_area_blocks_only_what_it_forbids():
    def board(forbids):
        return (Maker(TWO).pad("U1", 1, "/N", 5, 10).pad("U2", 1, "/N", 35, 10)
                .area(BOTH, box(18, 0, 22, 20), forbids, "coil"))

    assert not _reaches(view(board(("tracks", "vias"))))
    assert _reaches(view(board(("vias", "pours"))))
    assert not _reaches(view(board(None))), "not extracted is not permission"
    assert _reaches(view(board(None), ignore_areas=["coil"]))


def test_ground_gives_way_to_a_track_and_another_pour_does_not():
    def board(net):
        maker = Maker(TWO).pad("U1", 1, "/N", 5, 10).pad("U2", 1, "/N", 35, 10)
        for layer in BOTH:
            maker.pour(net, layer, box(15, 0, 25, 20))
        return maker

    assert _reaches(view(board("GND")))
    assert not _reaches(view(board("+5V")))
    assert _reaches(view(board("+5V"), through_pours=True))


def test_the_rules_come_from_the_net_class_and_can_be_overridden():
    board = walled().board()
    board.netclasses = {"Default": {"track_width_mm": 0.25, "clearance_mm": 0.15,
                                    "via_diameter_mm": 0.6, "via_drill_mm": 0.3}}
    rules = router.rules_for(board, ["/N"], track=0.3)
    assert (rules["track"], rules["clearance"], rules["via"]) == (0.3, 0.15, 0.6)
    assert rules["edge"] == router.RULES["edge"]


def test_a_wrong_net_a_wrong_layer_and_a_huge_region_are_refused():
    board = walled().board()
    for nets, region, layers, why in (
            (["/Q"], REGION, BOTH, "/Q"), (["/N"], REGION, ["In9.Cu"], "In9"),
            (["/N"], (0, 0, 4000, 2000), BOTH, "smaller")):
        with pytest.raises(router.RouterError, match=why):
            router.Field(board, nets, region, layers)


def test_routes_are_data_somebody_can_draw_from():
    route = router.Route("/N", True, [("F.Cu", 0, 0, 3, 4)], [(3, 4)])
    assert route.length_mm == 5
    assert dataclasses.asdict(route)["vias"] == [(3, 4)]


def test_a_board_at_negative_coordinates_can_be_asked_about(monkeypatch, capsys):
    from pcbreview import probe

    board = (Maker(TWO, (-20, -10, 20, 10))
             .track("/WALL", "F.Cu", (0, -9), (0, 9), w=0.4).board())
    monkeypatch.setattr(probe, "load", lambda path: board)
    assert router.main(["router", "b.kicad_pcb", "--why", "-0.2,-3",
                        "--region", "-8,-8,8,8"]) == 0
    assert "/WALL track on F.Cu" in capsys.readouterr().out
