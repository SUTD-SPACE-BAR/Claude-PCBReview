"""Which legal route: the ground under fast traces, and tracks that keep company.

Three fast lines cross a board, a slow one wants to cross under them, and what
the answer has to be is plain from the drawing.
"""

import pytest
from shapely.geometry import LineString, Point, box

from pcbreview import native, returns, router, routeview, tidy
from pcbreview.model import Board
from tests.maker import FOUR, TWO, Maker, rings

REGION = (0, 0, 40, 20)
WHOLE = box(0.5, 0.5, 39.5, 19.5)
needs_compiler = pytest.mark.skipif(native.find_compiler() is None,
                                    reason="no C++ compiler")


def planes(maker=None):
    """Signals on the outside, ground on both inner layers."""
    return ((maker or Maker(FOUR)).pour("GND", "In1.Cu", WHOLE)
            .pour("GND", "In2.Cu", WHOLE))


# -- what is ground, and what is fast -----------------------------------------

def test_a_ground_layer_is_covered_and_little_used():
    maker = planes().track("/A", "F.Cu", (1, 5), (39, 5))
    maker.pour("GND", "B.Cu", WHOLE).track("/B", "B.Cu", (1, 9), (39, 9))
    assert returns.ground_layers(maker.board()) == ["In1.Cu", "In2.Cu"], \
        "ground is poured on B.Cu too, and as much is routed there as on top"
    maker.track("/C", "In1.Cu", (1, 3), (39, 3))
    assert returns.ground_layers(maker.board()) == ["In2.Cu"]


@pytest.mark.parametrize("name, pin, fast", [
    ("/SPI1_SCK", "", True), ("/X", "SCK", True), ("/USB_D+", "", True),
    ("/SD_CLK", "", True), ("/Radio Shield/SPI_SCK", "", True), ("/LCD_R3", "", True), ("Net-(U1-A)", "CLK_13", True),
    ("/I2C_SCL", "SCK", False), ("/SPI1_CS", "", False), ("/GPS_RXD", "", False),
    ("/SD_DET", "", False), ("/USB_VBUS_EN", "", False), ("GND", "SCK", False),
    ("+3V3_SPI", "", False), ("/LED", "PA3", False)])
def test_what_counts_as_fast(name, pin, fast):
    board = Maker().pad("U1", 13, name, 5, 5, function=pin).board()
    assert (name in returns.fast_nets(board)) is fast


def test_the_users_word_on_fast_wins():
    board = (Maker().pad("U1", 1, "/LED", 5, 5).pad("U2", 1, "/SPI_SCK", 9, 5)
             .board())
    assert list(returns.fast_nets(board, fast=["/LED"], slow=["/SPI*"])) == ["/LED"]


def test_a_cut_under_a_fast_trace_is_measured():
    board = (planes().track("/SCK", "F.Cu", (5, 10), (35, 10))
             .track("/SLOW", "In1.Cu", (20, 4), (20, 16)).board())
    found = returns.measure(board)
    [(net, layer, by, mm, x, y)] = found.cuts
    assert (net, layer, by) == ("/SCK", "F.Cu", "/SLOW")
    assert x == pytest.approx(20) and y == pytest.approx(10, abs=1)
    # as wide as the corridor on both sides: half widths and three heights
    assert mm == pytest.approx(2 * (0.2 + 3 * returns.HEIGHT_MM), abs=0.05)
    assert found.in_ground_mm == pytest.approx(12)
    assert returns.measure(board, nets=["/SCK"]).in_ground_mm == 0


def test_the_far_one_of_two_grounds_carries_little(monkeypatch):
    """0.11 mm to one ground and 0.55 mm to the other, as six layers are built."""
    depth = {"F.Cu": 0.0, "In1.Cu": 0.55, "In2.Cu": 0.66, "B.Cu": 1.2}
    monkeypatch.setattr(returns, "height_mm",
                        lambda board, a, b: abs(depth[a] - depth[b]))
    board = Maker(FOUR).board()
    grounds = ["F.Cu", "In2.Cu"]
    assert returns.references(board, grounds) == {"In1.Cu": ["In2.Cu"],
                                                  "B.Cu": ["In2.Cu"]}
    depth["In1.Cu"] = 0.33
    assert returns.references(board, grounds)["In1.Cu"] == grounds


def test_a_fast_trace_over_a_hole_in_the_pour():
    holed = WHOLE.difference(box(10, 0, 16, 20))
    board = (Maker(TWO).pour("GND", "B.Cu", holed)
             .track("/SCK", "F.Cu", (5, 10), (35, 10)).board())
    found = returns.measure(board, grounds=["B.Cu"])
    assert found.over_gap_mm == pytest.approx(6, abs=0.15)
    assert found.fast_mm == pytest.approx(30)


# -- side by side -------------------------------------------------------------

def bus(*ys, x1=30.0):
    return [(f"/N{k}", "F.Cu", 5.0, y, x1, y) for k, y in enumerate(ys)]


def test_evenly_spaced_parallel_tracks_are_all_of_both():
    found = tidy.measure(bus(5, 5.6, 6.2))
    assert found.parallel == pytest.approx(1) and found.even == pytest.approx(1)


def test_a_track_far_away_or_across_is_not_beside():
    assert tidy.measure(bus(5, 9)).parallel == 0
    across = bus(5) + [("/X", "F.Cu", 10, 2, 10, 8)]
    assert tidy.measure(across).parallel == 0
    other = bus(5) + [("/X", "B.Cu", 5, 5.6, 30, 5.6)]
    assert tidy.measure(other).parallel == 0, "another layer is not beside"


def test_a_neighbour_that_wanders_is_parallel_and_not_even():
    wander = [("/B", "F.Cu", 5, 5.6, 15, 5.6), ("/B", "F.Cu", 15, 5.6, 15.4, 6.0),
              ("/B", "F.Cu", 15.4, 6.0, 30, 6.0)]
    found = tidy.measure(bus(5) + wander, nets=["/N0"])
    assert found.parallel > 0.97
    assert found.even == pytest.approx(14.6 / 25, abs=0.03), \
        "even for the longer of its two spacings"
    assert tidy.measure(bus(5) + wander).bends == 2


# -- the router's choice ------------------------------------------------------

def crossing(slow="/SLOW"):
    """A slow net with a wall on both outer layers, so it needs an inner one."""
    maker = planes().pad("U1", 1, slow, 20, 3).pad("U2", 1, slow, 20, 17)
    for layer in ("F.Cu", "B.Cu"):
        maker.track("/WALL", layer, (0.7, 10), (39.3, 10), w=0.4)
    return maker


@needs_compiler
def test_a_slow_net_may_use_a_ground_layer_and_a_fast_trace_over_it_forbids_it():
    everywhere = dict(layers=list(FOUR), region=REGION)
    free = router.Field(crossing().board(), ["/SLOW"], **everywhere)
    answer = router.solve(free)
    assert answer.solved and answer.score.ground.in_ground_mm > 0

    maker = crossing().track("/SCK", "F.Cu", (0.7, 9), (39.3, 9))
    maker.track("/MOSI", "B.Cu", (0.7, 9), (39.3, 9))
    barred = router.Field(maker.board(), ["/SLOW"], **everywhere)
    assert not router.solve(barred).routes[0].routed, \
        "both inner layers are somebody's return there"
    told = router.Field(maker.board(), ["/SLOW"], fast={}, **everywhere)
    assert router.solve(told).solved, "unless nobody there is fast"


@needs_compiler
def test_two_new_nets_keep_the_rule_between_them():
    """The fast one is new too, so the rule has to be negotiated."""
    maker = crossing().pad("U3", 1, "/SCK", 4, 8).pad("U4", 1, "/SCK", 36, 8)
    view = router.Field(maker.board(), ["/SLOW", "/SCK"], REGION, list(FOUR))
    answer = router.solve(view)
    fast = next(r for r in answer.routes if r.net == "/SCK")
    assert not {t[0] for t in fast.tracks} & {"In1.Cu", "In2.Cu"}
    if answer.solved:
        assert not answer.score.ground.cuts


@needs_compiler
def test_the_check_reports_a_cut_the_router_would_have_made():
    maker = planes().track("/SCK", "F.Cu", (5, 10), (35, 10))
    maker.pad("U1", 1, "/SLOW", 20, 3).pad("U2", 1, "/SLOW", 20, 17)
    view = router.Field(maker.board(), ["/SLOW"], REGION, list(FOUR))
    bad = router.Route("/SLOW", True, [("In1.Cu", 20, 3, 20, 17)])
    assert [c[2] for c in router.score(view, [bad]).ground.cuts] == ["/SLOW"]


def loose_bus():
    """One line that is there, and two that may run beside it or straight."""
    maker = Maker(TWO).track("/OLD", "F.Cu", (4, 4), (36, 4))
    for k, y in enumerate((8, 12)):
        maker.pad(f"U{k}", 1, f"/N{k}", 4, y).pad(f"J{k}", 1, f"/N{k}", 36, y)
    return maker


@needs_compiler
def test_a_low_weight_buys_company_with_little_length():
    view = router.Field(loose_bus().board(), ["/N0", "/N1"], REGION, ["F.Cu"],
                        grounds=[])
    (_, plain, _), (_, tidied, _) = router.compare(view, [0.0, 0.4], seconds=10)
    assert plain.solved and tidied.solved
    assert plain.score.tidiness.parallel < 0.1, "straight across, far apart"
    assert tidied.score.tidiness.parallel > 0.5
    assert tidied.score.tidiness.even > 0.5
    assert tidied.score.mm < 1.35 * plain.score.mm


@needs_compiler
def test_the_tidiness_weight_is_not_why_a_net_fails():
    maker = Maker(TWO).pad("U1", 1, "/N", 5, 10).pad("U2", 1, "/N", 35, 10)
    maker.track("/WALL", "F.Cu", (20, 0.6), (20, 19.4), w=0.4)
    view = router.Field(maker.board(), ["/N"], REGION, list(TWO), grounds=[])
    assert router.solve(view, seed=2, parallel=0.8).solved


@needs_compiler
def test_rerouting_takes_the_old_way_off_and_measures_both(tmp_path, monkeypatch):
    maker = (Maker(TWO).pad("U1", 1, "/N", 5, 10).pad("U2", 1, "/N", 35, 10)
             .track("/N", "F.Cu", (5, 10), (5, 18), (35, 18), (35, 10)))
    whole = maker.board()
    bare = whole.without_routing(["/N"], REGION)
    assert not bare.tracks_on_net("/N") and len(whole.tracks_on_net("/N")) == 3
    view = router.Field(bare, ["/N"], REGION, ["F.Cu"], grounds=[])
    answer = router.solve(view)
    now = router.on_board(whole, view)
    assert router.score(view, now).mm == pytest.approx(46)
    assert answer.score.mm == pytest.approx(30, abs=1)
    monkeypatch.setattr(routeview, "rasterise", lambda *a, **k: False)
    svg = routeview.draw(view, [("now", now, router.score(view, now)),
                                ("new", answer.routes, answer.score)],
                         tmp_path, "both").read_text()
    assert svg.count("<g transform") == 2 and "46 mm" in svg and "29 mm" in svg


def test_a_track_that_leaves_the_region_stays():
    board = Maker(TWO).track("/N", "F.Cu", (5, 5), (15, 5), (25, 5)).board()
    left = board.without_routing(["/N"], (0, 0, 20, 20)).tracks_on_net("/N")
    assert [t.start for t in left] == [(15, 5)]


def test_the_vias_and_tracks_are_the_ones_the_nets_have():
    board = (Maker(TWO).track("/N", "F.Cu", (5, 5), (15, 5), w=0.3)
             .track("/N", "F.Cu", (15, 5), (16, 5), w=0.8)
             .via("/N", 15, 5, w=0.5, drill=0.25).board())
    assert router.as_drawn(board, ["/N"]) == {"track": 0.3, "via": 0.5,
                                              "drill": 0.25}
    assert router.as_drawn(board, ["/OTHER"]) == {}


@needs_compiler
def test_vias_in_pads_only_where_the_board_has_them():
    def board(filled):
        maker = (Maker(TWO).pad("U1", 1, "/N", 5, 10).pad("U2", 1, "/N", 35, 10)
                 .pad("U3", 1, "/M", 5, 16))
        return maker.via("/M", 5 if filled else 9, 16).board()

    assert router.uses_via_in_pad(board(True))
    assert not router.uses_via_in_pad(board(False))
    for filled in (True, False):
        view = router.Field(board(filled), ["/N"], REGION, list(TWO), grounds=[])
        inside = view.via[round((5 - view.x0) / 0.1), round((10 - view.y0) / 0.1)]
        assert bool(inside > 0) is filled


@needs_compiler
def test_nets_that_never_settle_say_where():
    """Two nets and one opening with room for one of them."""
    maker = Maker(TWO)
    for layer in TWO:
        maker.track("/WALL", layer, (20, 0.6), (20, 9.5), w=0.4)
        maker.track("/WALL", layer, (20, 10.5), (20, 19.4), w=0.4)
    maker.track("/WALL", "B.Cu", (20, 9.4), (20, 10.6), w=0.4)
    for k, y in enumerate((9, 11)):
        maker.pad(f"U{k}", 1, f"/N{k}", 5, y).pad(f"J{k}", 1, f"/N{k}", 35, y)
    view = router.Field(maker.board(), ["/N0", "/N1"], REGION, list(TWO),
                        grounds=[])
    answer = router.solve(view, seconds=2)
    assert not answer.solved
    said = router.text(view, answer)
    assert "near (20, 10) on F.Cu" in said


@needs_compiler
def test_a_ground_pad_drops_to_its_plane_wherever_it_is_near():
    """No copper of its own to aim at: anywhere on the layer will do."""
    maker = (Maker(FOUR).pad("U1", 1, "GND#1", 10, 10).pad("U2", 1, "/A", 11.2, 10)
             .pour("GND", "In1.Cu", WHOLE))
    view = router.Field(maker.board(), ["GND#1"], REGION, ["F.Cu", "In1.Cu"],
                        planes={"GND#1": "In1.Cu"})
    layer = view.layers.index("In1.Cu")
    view.track[layer] = view.mid[layer] = -1            # no tracks in the plane
    answer = router.solve(view, seconds=5)
    [route] = answer.routes
    assert answer.solved and len(route.vias) == 1
    assert route.length_mm < 1.5 and route.vias[0][0] < 10.5, "away from /A"


@needs_compiler
def test_a_net_keeps_to_its_old_way_when_asked():
    maker = (Maker(TWO).pad("U1", 1, "/N", 5, 10).pad("U2", 1, "/N", 35, 10)
             .track("/N", "F.Cu", (5, 10), (8, 13), (32, 13), (35, 10)))
    whole = maker.board()

    def highest(keep):
        view = router.Field(whole.without_routing(["/N"], REGION), ["/N"], REGION,
                            ["F.Cu"], grounds=[], was=whole if keep else None)
        answer = router.solve(view, parallel=0, seconds=3, keep=keep)
        return max(t[4] for t in answer.routes[0].tracks)

    assert highest(0) == pytest.approx(10, abs=0.5), "straight across"
    assert highest(0.5) == pytest.approx(13, abs=0.2), "where it ran before"


@needs_compiler
def test_neighbours_move_together_into_a_bundle():
    """Four lines with the same ends and a wide board: nothing else pulls them
    together, and one at a time none of them gains by moving first."""
    maker = Maker(TWO, (0, 0, 40, 30))
    for k, y in enumerate((4, 11, 18, 25)):
        maker.pad(f"U{k}", 1, f"/N{k}", 3, y).pad(f"J{k}", 1, f"/N{k}", 37, 4 + 7 * k)
    view = router.Field(maker.board(), [f"/N{k}" for k in range(4)],
                        (0, 0, 40, 30), ["F.Cu"], grounds=[])
    answer = router.solve(view, parallel=0.6, seconds=8)
    assert answer.solved and answer.score.tidiness.parallel > 0.6


def test_the_grid_lines_up_with_fine_pins_on_all_four_sides():
    """0.4 mm pins above and beside a chip, off any round number."""
    maker = Maker(TWO)
    for k in range(3):
        maker.pad("U1", k, f"/T{k}", 20.033 + 0.4 * k, 5.071, w=0.2, h=0.6)
        maker.pad("U1", 9 + k, f"/S{k}", 18.512, 7.087 + 0.4 * k, w=0.6, h=0.2)
    nets = [f"/{s}{k}" for s in "TS" for k in range(3)]
    view = router.Field(maker.board(), nets, REGION, ["F.Cu"], grounds=[],
                        rules={**router.RULES, "track": 0.2, "clearance": 0.2})
    assert all(cells for net in nets for _, cells in view.pieces(net))


def test_corners_are_not_in_the_score():
    straight = [("/N", "F.Cu", 5, 5, 25, 5)]
    steps = [("/N", "F.Cu", 5 + k, 5, 6 + k, 5) for k in range(20)]
    assert str(tidy.measure(straight)) == str(tidy.measure(steps))
    assert "bend" not in str(tidy.measure(straight))


@needs_compiler
def test_one_net_does_not_drill_two_holes_side_by_side():
    """Under one wall and over the next: with little room between the walls the
    shortest way would come up and go down again in two holes that touch."""
    maker = Maker(TWO).pad("U1", 1, "/N", 5, 10).pad("U2", 1, "/N", 35, 10)
    maker.track("/W1", "F.Cu", (18, 0.6), (18, 19.4), w=0.4)
    maker.track("/W2", "B.Cu", (19.4, 0.6), (19.4, 19.4), w=0.4)
    maker.track("/W3", "F.Cu", (20.8, 0.6), (20.8, 19.4), w=0.4)
    view = router.Field(maker.board(), ["/N"], REGION, list(TWO), grounds=[])
    answer = router.solve(view, seconds=5)
    route = answer.routes[0]
    apart = [((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5
             for i, a in enumerate(route.vias) for b in route.vias[:i]]
    assert answer.solved and len(route.vias) == 4
    assert min(apart) >= 0.3 + 0.25 - 0.004


def test_two_holes_of_one_net_too_near_are_a_fault():
    view = router.Field(Maker(TWO).pad("U1", 1, "/N", 5, 10).board(), ["/N"],
                        REGION, list(TWO), grounds=[])
    bad = router.Route("/N", True, [], [(20, 10), (20.1, 10)])
    [fault] = router.check(view, [bad])
    assert "two vias of /N are drilled 0.100 mm apart" in fault


@needs_compiler
def test_going_on_from_an_answer_keeps_it_and_from_a_bad_one_repairs_it():
    """Two nets side by side. One earlier answer is fine; in the other the two
    lie on top of each other halfway, and only they have to move."""
    maker = Maker(TWO)
    for k, net in enumerate(("/A", "/B")):
        maker.pad("U1", k + 1, net, 5, 8 + 2 * k).pad("U2", k + 1, net, 35, 8 + 2 * k)
    view = router.Field(maker.board(), ["/A", "/B"], REGION, list(TWO), grounds=[])
    fine = router.solve(view, seconds=5)
    again = router.solve(view, seconds=5, tidy_seconds=0, begin=fine.routes)
    assert again.solved and again.score.total == pytest.approx(fine.score.total, abs=0.5)

    clashing = [router.Route("/A", True, [("F.Cu", 5, 8, 35, 8)], []),
                router.Route("/B", True, [("F.Cu", 5, 10, 7, 8), ("F.Cu", 7, 8, 33, 8),
                                          ("F.Cu", 33, 8, 35, 10)], [])]
    assert router.solve(view, seconds=5, begin=clashing).solved


@needs_compiler
def test_an_earlier_route_through_what_is_fixed_now_is_laid_again():
    maker = Maker(TWO).pad("U1", 1, "/N", 5, 10).pad("U2", 1, "/N", 35, 10)
    old = [router.Route("/N", True, [("F.Cu", 5, 10, 35, 10)], [])]
    maker.track("/WALL", "F.Cu", (20, 5), (20, 15), w=0.4)
    view = router.Field(maker.board(), ["/N"], REGION, list(TWO), grounds=[])
    assert router.solve(view, seconds=5, begin=old).solved


def test_an_answer_of_another_grid_is_not_gone_on_from():
    view = router.Field(Maker(TWO).pad("U1", 1, "/N", 5, 10).board(), ["/N"],
                        REGION, list(TWO), grounds=[])
    assert len(router._cells(view, router.Route("/N", True, [("F.Cu", 5, 10, 9, 10)], []))) == 1
    assert router._cells(view, router.Route("/N", True, [("F.Cu", 5.05, 10, 9.05, 10)], [])) == []
    assert router._cells(view, router.Route("/N", True, [("F.Cu", 5, 10, 9, 11)], [])) == []
    # widened, in pieces of 0.67 mm
    [path] = router._cells(view, router.Route("/N", True, [
        ("F.Cu", 5, 10, 5.6667, 10, 0.2), ("F.Cu", 5.6667, 10, 6.3333, 10, 0.5),
        ("F.Cu", 6.3333, 10, 7, 10, 0.2)], []))
    assert len(path) == 21


@needs_compiler
@pytest.mark.parametrize("off", [0.0, 0.013, 0.037, 0.05])
def test_a_diagonal_past_a_round_pad_keeps_its_whole_gap(off):
    """Each rounding was small and all leaned one way: 0.196 mm for 0.200."""
    maker = Maker(TWO).pad("U1", 1, "/N", 12, 4).pad("U2", 1, "/N", 26, 18)
    for k in range(6):
        maker.via("GND", 14.5 + 2 * k + off, 7.2 + 2 * k, w=0.6)
        maker.via("GND", 15.4 + 2 * k + off, 6.3 + 2 * k, w=0.6)
    view = router.Field(maker.board(), ["/N"], REGION, list(TWO), grounds=[])
    answer = router.solve(view, seconds=5)
    assert answer.solved and not router.check(view, answer.routes, slack=0.0025)


def test_ground_flows_back_where_a_track_was_taken_off():
    """A slow track cut a slot in the plane under a clock. Once it is rerouted
    the clock has its ground again, and the pad that stays keeps its hole."""
    slot = LineString([(5, 10), (35, 10)]).buffer(0.1 + returns.POUR_GAP_MM)
    hole = box(19.5, 4.5, 20.5, 5.5).buffer(returns.POUR_GAP_MM)
    maker = (Maker().pour("GND", "In1.Cu", WHOLE)
             .track("/SLOW", "In1.Cu", (5, 10), (35, 10))
             .track("/CLK", "F.Cu", (5, 10.1), (35, 10.1))
             .pad("J1", 1, "/P", 20, 5, hole=0.5))
    data = maker.data()
    data["zones"][0]["fills"] = {"In1.Cu": rings(WHOLE.difference(slot).difference(hole))}
    whole = Board(data)
    def over_gap(board):
        return returns.measure(board, ["/CLK"], grounds=["In1.Cu"],
                               fast={"/CLK": "clock"}).over_gap_mm
    bare = whole.without_routing(["/SLOW"], REGION)
    assert over_gap(whole) > 29 and over_gap(bare) == 0
    copper = returns.ground_copper(bare, "In1.Cu")
    assert copper.contains(Point(20, 10)) and not copper.contains(Point(20, 5.7))


def test_a_via_sees_the_tracks_of_a_layer_the_routes_do_not_use():
    """A ground track on a layer left out: vias were drilled straight through it."""
    maker = Maker().pad("U1", 1, "/N", 5, 10).track("GND", "In1.Cu", (20, 1), (20, 19))
    view = router.Field(maker.board(), ["/N"], REGION, list(TWO), grounds=[])
    i, j = round((20 - view.x0) / 0.1), round((10 - view.y0) / 0.1)
    assert view.via[i, j] == -1 and view.track[0, i, j] == 0
    [fault] = router.check(view, [router.Route("/N", True, [], [(20, 10)])])
    assert "GND track on In1.Cu" in fault
    assert view.blockers(20, 10)[0].layer == "In1.Cu"


def test_what_is_joined_on_a_layer_the_routes_do_not_use_is_joined():
    maker = (Maker().pad("U1", 1, "/N", 5, 10).pad("U2", 1, "/N", 35, 10)
             .via("/N", 5, 10).via("/N", 35, 10).track("/N", "In1.Cu", (5, 10), (35, 10)))
    view = router.Field(maker.board(), ["/N"], REGION, list(TWO), grounds=[])
    assert len(view.pieces("/N")) == 1
