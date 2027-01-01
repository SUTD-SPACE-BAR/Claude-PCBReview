"""Heat at several loads: energy balance, the anchor to `boardheat`, and time."""

import math

import numpy as np
import pytest
from shapely.geometry import box

from pcbreview import boardheat, heatlevels
from tests.maker import Maker


@pytest.fixture(scope="module")
def slab():
    """40 x 20 mm with a solid plane: as near one temperature as a board gets."""
    board = Maker().pour("GND", "In1.Cu", box(0, 0, 40, 20)).pad(
        "U1", 1, "GND", 8, 10, 3, 3).board(stackup=True)
    return board, boardheat.sheets_for(board, 1.0, cell_mm=1.0)


def _even(watts):
    return lambda model: model.zeros() + watts / model.zeros().size


def test_at_the_anchor_it_is_boardheats_own_coefficient():
    for environment in ("still_air", "enclosed"):
        assert heatlevels.coefficient(environment, heatlevels.ANCHOR_RISE_C,
                                      0.05, 25) == pytest.approx(
            boardheat.ENVIRONMENTS[environment])
    hot = heatlevels.coefficient("still_air", 100, 0.05, 25)
    assert 1.4 < hot / boardheat.ENVIRONMENTS["still_air"] < 1.7
    assert heatlevels.coefficient("forced_air", 100, 0.05, 25) == \
        boardheat.ENVIRONMENTS["forced_air"], "a fan does not care"


def test_what_goes_in_comes_out_and_the_coefficient_is_the_one_it_settled_at(slab):
    _, sheets = slab
    _, _, r = heatlevels.settle(sheets, _even(2.0), "still_air")
    area = 2 * 40e-3 * 20e-3
    # The mean is over every layer and only the two faces cool, so the inside
    # sits a hair warmer than what sheds the heat.
    assert r.h * area * r.mean_rise_c == pytest.approx(2.0, rel=5e-3)
    assert r.h == pytest.approx(heatlevels.coefficient(
        "still_air", r.mean_rise_c, math.sqrt(40e-3 * 20e-3), 25), rel=0.01)
    fixed = boardheat.HeatModel(boardheat.with_environment(
        sheets, boardheat.ENVIRONMENTS["still_air"]))
    too_hot = fixed.steady(_even(2.0)(fixed)).raw.mean()
    assert r.mean_rise_c < 0.75 * too_hot, "this is why it is worth settling"


def test_the_time_to_a_limit_is_the_exponentials_for_an_even_load(slab):
    _, sheets = slab
    # One temperature, one coefficient (held at half the limit's rise): the
    # rise is P/G (1 - exp(-t G/C)), which can be solved for t by hand.
    limit, watts = 40.0, 2.0
    h = heatlevels.coefficient("still_air", limit / 2, math.sqrt(8e-4), 25)
    conductance = h * 2 * 8e-4
    capacity = sum(float(c.sum()) for c in sheets.capacity.values())
    by_hand = -capacity / conductance * math.log(1 - limit * conductance / watts)
    got = heatlevels.seconds_to(sheets, _even(watts), limit, "still_air")
    assert got == pytest.approx(by_hand, rel=0.06)
    # A part's own mass has to warm too.
    heavy = heatlevels.seconds_to(
        sheets, _even(watts), limit, "still_air",
        capacity=lambda m: m.zeros() + capacity / m.zeros().size)
    assert heavy == pytest.approx(2 * got, rel=0.06)
    assert heatlevels.seconds_to(sheets, _even(0.1), limit, "still_air",
                                 longest_s=600) is None


def test_a_hot_spot_passes_the_limit_long_before_the_board_average_would(slab):
    board, sheets = slab

    def spot(model):
        q = model.zeros()
        boardheat.deposit_part(model, q, board, "U1", 4.0)
        return q

    at_spot = heatlevels.seconds_to(sheets, spot, 60, "still_air")
    spread = heatlevels.seconds_to(sheets, _even(4.0), 60, "still_air")
    assert at_spot < spread


def test_cropping_to_one_board_of_a_panel_keeps_the_heat_in_it(slab):
    _, sheets = slab
    half = heatlevels.crop(sheets, (0, 0, 20, 20))
    assert half.inside.sum() * 2 == sheets.inside.sum()
    _, _, r = heatlevels.settle(half, _even(1.0), "still_air")
    assert r.h * 2 * 20e-3 * 20e-3 * r.mean_rise_c == pytest.approx(1, rel=5e-3)
    with pytest.raises(heatlevels.LevelsError, match="no part of the board"):
        heatlevels.crop(sheets, (100, 100, 120, 120))


def test_a_declared_path_scales_with_the_square_of_the_current():
    from pcbreview.powerpaths import PowerPath, Sink

    board = (Maker().pour("+5V", "F.Cu", box(2, 5, 38, 15))
             .pad("U1", 1, "+5V", 3, 10, 1, 9)
             .pad("J1", 1, "+5V", 37, 10, 1, 9).board(stackup=True))
    path = PowerPath("rail", "+5V", ["U1.1"], [Sink(["J1.1"], 2.0)])
    spec = heatlevels.Levels([heatlevels.Level("a", paths={"rail": 5.0}),
                              heatlevels.Level("b", paths={"rail": 10.0})],
                             environment="still_air")
    a, b = heatlevels.evaluate(board, spec, [path], cell_mm=1.0)
    assert b.watts == pytest.approx(4 * a.watts) and a.watts > 0
    bad = heatlevels.Levels([heatlevels.Level("a", parts={"U9": 1})])
    with pytest.raises(heatlevels.LevelsError, match="U9"):
        heatlevels.evaluate(board, bad)


def test_a_levels_file_loads_and_a_typo_is_refused(tmp_path):
    path = tmp_path / "b.levels.yaml"
    path.write_text("limit_c: 90\nheat_capacity_j_per_k: 9\nlevels:\n"
                    "  5 A: {parts: {U1: 1.2}}\n")
    spec = heatlevels.load(path)
    assert (spec.limit_c, spec.heat_capacity) == (90, {"": 9.0})
    assert spec.levels[0].parts == {"U1": 1.2}
    for text, why in (("levels: {a: {part: {U1: 1}}}", "unknown key"),
                      ("levels: {a: {}}", "no heat"), ("x: 1", "no `levels:`"),
                      ("levels: {a: {copper_w: 1}}\nenvironment: vacuum",
                       "vacuum")):
        path.write_text(text)
        with pytest.raises(heatlevels.LevelsError, match=why):
            heatlevels.load(path)


def test_the_template_is_a_file_it_can_read(tmp_path, slab):
    path = tmp_path / "t.yaml"
    path.write_text(heatlevels.template(slab[0]).replace("0.0", "1.0"))
    assert [l.name for l in heatlevels.load(path).levels] == ["light", "full"]


def test_the_table_says_when_a_level_does_not_settle_below_the_limit():
    row = heatlevels.Settled("10 A", "still_air", 3.0, 90.0, 60.0, 1, 2, "F.Cu",
                             11.0, 8.1, 5, seconds_to_limit=42.0)
    said = heatlevels.text([row], heatlevels.Levels([], limit_c=85))
    assert "PASSES 85 C after 42 s" in said and "115 C" in said
    assert np.isfinite(row.h)
