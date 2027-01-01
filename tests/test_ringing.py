"""A driven line, against the bounce diagram and against its own copper."""

import pytest
from shapely.geometry import box

from pcbreview import ringing
from tests.maker import Maker

Z0, DELAY = 52.0, 6.3e-12


def straight(count=60):
    return ringing.Tree(count + 1, [(k, k + 1, 1.0, Z0, DELAY)
                                    for k in range(count)], {})


def test_an_open_lines_first_peak_is_the_formula():
    t, v = ringing.simulate(straight(), 0, {60: 1e-15}, freq=8e6, ramp=60e-12,
                            r_out=25, cycles=0.3)
    assert v[60].max() == pytest.approx(2 * 3.3 * Z0 / (Z0 + 25), rel=0.01)


def test_a_matched_line_stays_flat():
    t, v = ringing.simulate(straight(), 0, {60: 1e-15}, freq=8e6, ramp=300e-12,
                            r_out=Z0, pin_c=1e-15, cycles=0.05)
    assert v[60].max() == pytest.approx(3.3, rel=0.015)
    assert v[60][t > 1.5e-9].min() == pytest.approx(3.3, rel=0.005)


def branched():
    return (Maker().pad("U1", 1, "/C", 5, 10).pad("U2", 1, "/C", 35, 10)
            .pad("U3", 1, "/C", 20, 18, layer="B.Cu")
            .track("/C", "F.Cu", (5, 10), (35, 10)).via("/C", 20, 10)
            .track("/C", "B.Cu", (20, 10), (20, 18))
            .pour("GND", "In1.Cu", box(0, 0, 40, 20))
            .pour("GND", "In2.Cu", box(0, 0, 40, 20)))


def test_a_branch_from_the_middle_and_through_a_via_is_followed():
    net = ringing.tree(branched().board(), ["/C"])
    assert set(net.pads) == {"U1.1", "U2.1", "U3.1"}
    assert net.length_mm == pytest.approx(38)
    assert set(net.pads.values()) <= ringing._reached(net, net.pads["U1.1"], ())


def test_each_piece_has_its_own_impedance_from_the_stackup():
    board = (branched().track("/C", "F.Cu", (35, 10), (38, 10), w=0.6)
             .board(stackup=True))
    found = ringing.line_constants(board, "/C", {"GND"})
    wide, narrow = found["F.Cu", 0.6], found["F.Cu", 0.2]
    assert wide[0] < narrow[0] and 40 < narrow[0] < 90
    assert 5e-12 < narrow[1] < 7e-12
    net = ringing.tree(board, ["/C"], found)
    assert len({round(p[3]) for p in net.pieces}) >= 2


def test_a_series_resistor_calms_a_fast_edge_and_the_fast_chip_is_worse():
    _, cases = ringing.run(branched().board(), ["/C"], "U1.1",
                           {"U2.1": 3, "U3.1": 3}, 20, [1.0], series=(0, 33),
                           r_out=15, z0=60)
    peak = {(c.share, c.series_ohm): c.seen["U2.1"].peak_v for c in cases}
    assert peak[1.0, 0] > peak[1.0, 33]
    assert peak[ringing.FAST_CHIP, 0] >= peak[1.0, 0]
    assert all(c.seen["U3.1"].reads_high for c in cases)


def test_a_resistor_joins_two_nets_and_without_it_the_load_is_not_reached():
    board = (Maker().pad("U1", 1, "/A", 5, 10).track("/A", "F.Cu", (5, 10), (15, 10))
             .pad("R1", 1, "/A", 15, 10).pad("R1", 2, "/B", 17, 10)
             .track("/B", "F.Cu", (17, 10), (30, 10)).pad("J1", 1, "/B", 30, 10)
             .board())
    arguments = (board, ["/A", "/B"], "U1.1", {"J1.1": 5}, 20, [2.0])
    _, cases = ringing.run(*arguments, links=[("R1.1", "R1.2", 33)], z0=60)
    assert cases[0].seen["J1.1"].reads_high
    with pytest.raises(ringing.RingingError, match="J1.1 is not joined"):
        ringing.run(*arguments, z0=60)
    with pytest.raises(ringing.RingingError, match="Routed pads: J1.1"):
        ringing.run(board, ["/A", "/B"], "U9.1", {"J1.1": 5}, 20, [2.0], z0=60)


def test_a_dip_below_the_threshold_is_a_double_clock():
    import numpy as np

    t = np.linspace(0, 150e-9, 1501)
    v = np.where((t > 5e-9) & (t < 50e-9), 3.3, 0.0)
    clean = ringing.judge(t, v, 10e6, 3.3)
    assert not clean.double_clock and clean.high_ns == pytest.approx(45, abs=0.3)
    assert clean.after_high_v == 3.3, "not the voltage where it crossed"
    v[(t > 10e-9) & (t < 12e-9)] = 0.5
    assert ringing.judge(t, v, 10e6, 3.3).double_clock
    assert not ringing.judge(t, v * 0.1, 10e6, 3.3).reads_high


def test_a_pad_reached_only_through_a_via_in_it():
    board = (Maker().pad("U1", 1, "/C", 5, 10).pad("U2", 1, "/C", 35, 10)
             .track("/C", "F.Cu", (5, 10), (10, 10)).via("/C", 10, 10)
             .track("/C", "In2.Cu", (10, 10), (35.2, 10)).via("/C", 35.2, 10)
             .pad("U3", 1, "/C", 20, 15).board())
    found = ringing.tree(board, ["/C"])
    assert set(found.pads) == {"U1.1", "U2.1"}
    assert found.loose == ["U3.1"], "a track that passes by is not a connection"
