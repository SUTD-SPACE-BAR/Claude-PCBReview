"""The error of a current-sense reading, against resistances worked by hand."""

import pytest
from shapely.geometry import box

from pcbreview import placement, sense
from pcbreview.dcflow import RHO_OHM_M, stack_geometry
from tests.maker import Maker
from tests.test_nets_and_noise import schematic


@pytest.mark.parametrize("text, ohms", [
    ("5mR", 0.005), ("20 mΩ", 0.020), ("0.005", 0.005), ("R005", 0.005),
    ("4m7", 0.0047), ("0R02 1%", 0.020), ("10k", 10e3), ("5mR 1% 2W", 0.005),
    ("500uR", 0.0005), ("10M", 10e6), ("1m 2512", 0.001), ("100", 100.0),
    ("shunt", None), ("", None), (None, None)])
def test_a_resistance_as_people_write_it(text, ohms):
    got = sense.parse_ohms(text)
    assert got is None if ohms is None else got == pytest.approx(ohms)


def strip(tap_at=24.8, shunt="5mR"):
    """A 2 mm strip of 30 mm from Q1 to the shunt, tapped before the shunt's pad.

    The other side is clean: its tap leaves from the shunt's own pad.
    """
    return (Maker(size=(0, 0, 80, 20))
            .pour("/HI", "F.Cu", box(5, 9, 35, 11))
            .pad("Q1", 1, "/HI", 5.1, 10, 0.2, 2)
            .pad("R1", 1, "/HI", 34.9, 10, 0.2, 2, value=shunt)
            .track("/HI", "F.Cu", (tap_at, 10.9), (tap_at, 14))
            .pad("U1", 3, "/HI", tap_at, 14, 0.4, 0.4)
            .pour("/LO", "F.Cu", box(38, 9, 70, 11))
            .pad("R1", 2, "/LO", 38.1, 10, 0.2, 2)
            .pad("J1", 1, "/LO", 69.9, 10, 0.2, 2)
            .track("/LO", "F.Cu", (38.1, 10.9), (38.1, 14))
            .pad("U1", 4, "/LO", 38.1, 14, 0.4, 0.4))


def sheet_ohm(board):
    return RHO_OHM_M / (stack_geometry(board)[0]["F.Cu"] * 1e-3)


TAPS = [sense.Tap("/HI", "U1.3", "U1.3", "R1.1"),
        sense.Tap("/LO", "U1.4", "U1.4", "R1.2")]


def test_the_error_is_the_copper_between_the_tap_and_the_shunt():
    board = strip().board(stackup=True)
    got = sense.reading_error(board, "R1", 0.005, TAPS, skip={"U1"}, cell_mm=0.1)
    high, low = got.sides
    # From the tap's centreline to the near edge of the shunt's pad: 10 mm of
    # a 2 mm wide strip.
    assert high.ohm == pytest.approx(sheet_ohm(board) * 10 / 2, rel=0.03)
    assert high.load == "Q1" and low.ohm < 0.03 * high.ohm
    assert got.percent == pytest.approx(100 * (high.ohm + low.ohm) / 0.005)
    assert got.trip_at(10) < 10


def test_reciprocity_is_what_makes_one_solve_enough():
    """The same number from the direct solve: load to shunt, tap drawing nothing."""
    from pcbreview import dcflow

    board = strip().board(stackup=True)
    direct = dcflow.solve_path(board, "/HI", ["Q1"],
                               [(["R1.1"], 1.0), (["U1.3"], 0.0)], cell_mm=0.1)
    solved = sense.side_error(board, TAPS[0], "R1", {"U1"}, cell_mm=0.1)
    assert solved.ohm == pytest.approx(
        direct.drop_v["sink1"] - direct.drop_v["sink2"], rel=1e-3)


def test_the_worst_load_place_wins_unless_a_path_says_where_it_is():
    # A second part between the tap and the shunt: nothing it draws crosses
    # the 10 mm that make the error.
    board = (strip().pad("Q2", 1, "/HI", 30, 10, 0.4, 1.8)
             .pad("R7", 1, "/HI", 8, 10, 0.4, 0.4, value="10k")
             .board(stackup=True))
    worst = sense.side_error(board, TAPS[0], "R1", {"U1"}, cell_mm=0.1)
    assert worst.load == "Q1" and set(worst.tried) == {"Q1", "Q2"}, \
        "a 10k pull-up carries no load current"
    declared = sense.side_error(board, TAPS[0], "R1", {"U1"}, [["Q2.1"]], 0.1)
    assert declared.declared and declared.ohm < 0.6 * worst.ohm


NETLIST = {"U1": {"3": ("IN+", "/HI"), "4": ("IN-", "/LO")},
           "R1": {"1": ("~", "/HI"), "2": ("~", "/LO")},
           "Q1": {"1": ("S", "/HI")}, "J1": {"1": ("1", "/LO")}}


def _kelvin(maker):
    circuit = schematic(NETLIST)
    circuit.components[1].value = maker.parts["R1"]["value"]
    context = placement.build_context(maker.board(stackup=True), circuit)
    return placement.check_kelvin_sense(context)


def test_the_check_ranks_by_error_and_not_by_distance():
    [far] = _kelvin(strip(tap_at=24.8, shunt="5mR"))
    assert "too high across R1" in far.title and far.severity == "major"
    [big] = _kelvin(strip(tap_at=24.8, shunt="500mR"))
    assert big.severity == "info" and "within limits" in big.title, \
        "the same 10 mm is nothing against a shunt a hundred times larger"
    assert big.measurement["error_pct"] < far.measurement["error_pct"] / 90


def test_without_a_value_it_falls_back_to_distance_and_says_why():
    near = strip(shunt="SHUNT").pad("C1", 1, "/HI", 33, 10, 0.4, 0.4)
    [ranked] = [f for f in _kelvin(near) if f.severity != "info"]
    assert "mm from its pad" in ranked.title
    assert any("'SHUNT'" in line for line in ranked.detail)
    # The distances can also look fine, as here with the load further off than
    # the tap. That is still not the error, and it says so.
    [quiet] = _kelvin(strip(shunt="SHUNT"))
    assert quiet.severity == "info"
    assert any("'SHUNT'" in line for line in quiet.detail)


def test_a_tap_on_a_whole_ground_plane_is_solved_on_a_grid_it_can_afford():
    board = (Maker(size=(0, 0, 100, 80)).pour("GND", "In1.Cu", box(1, 1, 99, 79))
             .pour("GND", "F.Cu", box(1, 1, 99, 79))
             .pad("R1", 2, "GND", 40, 40, 1, 3).pad("U1", 4, "GND", 48, 46, 0.4, 0.4)
             .pad("J1", 1, "GND", 90, 10, 3, 3).via("GND", 41, 42)
             .via("GND", 90, 12).board(stackup=True))
    side = sense.side_error(board, sense.Tap("GND", "U1.4", "U1.4", "R1.2"),
                            "R1", {"U1"})
    assert side.cell_mm > sense.CELL_MM and side.ohm > 0
