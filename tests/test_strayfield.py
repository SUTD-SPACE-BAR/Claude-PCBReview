"""The field a board's own current makes, against a straight wire's formula."""

import math

import numpy as np
import pytest

from pcbreview import strayfield
from tests.maker import TWO, Maker


def wire(sensor=(100, 53), layer="F.Cu"):
    """200 mm of 0.4 mm track, a pad at each end, and a chip beside it."""
    return (Maker(TWO, (0, 0, 200, 100)).pad("U1", 1, "+5V", 1, 50, 0.4, 0.4, layer)
            .pad("U2", 1, "+5V", 199, 50, 0.4, 0.4, layer)
            .track("+5V", layer, (1, 50), (199, 50), w=0.4)
            .pad("U4", 1, "/X", *sensor).board(stackup=True))


def test_a_straight_track_makes_what_a_wire_does():
    board = wire()
    at = strayfield.place(board, "U4", height=0.0)
    found = strayfield.solve(board, [("+5V", ["U1.1"], ["U2.1"], 2.0)], at)
    expected = 200 * 2.0 / 3.0 * math.cos(math.atan2(3.0, 99.0))   # uT, mm
    assert found.shares[0].size_ut == pytest.approx(expected, rel=0.02)
    # +x current, a point further down the screen: the field points at the board
    assert found.total_ut[2] == pytest.approx(-expected, rel=0.02)


def test_above_the_track_the_field_lies_across_it():
    found = strayfield.solve(wire(), [("+5V", ["U1.1"], ["U2.1"], 1.0)],
                             (100, 50, 2.0))
    x, y, z = found.total_ut
    assert y == pytest.approx(100, rel=0.03), "right hand, with y down the screen"
    assert abs(x) < 1 and abs(z) < 1


def test_the_current_turned_round_turns_the_field_round():
    board, at = wire(), (100, 53, 0.5)
    there = strayfield.solve(board, [("+5V", ["U1.1"], ["U2.1"], 1.0)], at)
    back = strayfield.solve(board, [("+5V", ["U2.1"], ["U1.1"], 1.0)], at)
    assert np.allclose(there.total_ut, -back.total_ut, atol=0.05)


def test_half_a_loop_is_said_to_be_half():
    flows = [("+5V", ["U1.1"], ["U2.1"], 1.0)]
    said = strayfield.text(strayfield.solve(wire(), flows, (100, 53, 0.5)), flows)
    assert "NOT THE WHOLE LOOP: no ground flow" in said


def test_a_part_on_the_back_is_under_the_board():
    board = Maker(TWO).pad("U4", 1, "/X", 9, 9, layer="B.Cu").board(stackup=True)
    assert strayfield.place(board, "U4")[2] == pytest.approx(-2.1)
    assert strayfield.place(board, "3,4") == (3, 4, strayfield.HEIGHT_MM)


def test_a_flow_is_read_with_commas_in_the_net():
    assert strayfield.parse_flow("/IO1, ADC,U1.2+U1.3,J1.1,0.4") == (
        "/IO1, ADC", ["U1.2", "U1.3"], ["J1.1"], 0.4)
    with pytest.raises(ValueError):
        strayfield.parse_flow("+5V,U1.2,0.4")
