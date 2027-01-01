"""What nets are doing, and the checks that were wrong for not knowing it.

Each of these is a finding somebody had to explain away on a real board: a
gate track called a fault for running over its own return, a 3.3 V rail with an
"impedance", an amplifier's inputs reported as a badly routed pair.
"""

import pytest
from shapely.geometry import box

from pcbreview import audit, coupling, intent, noise, pinfacts
from pcbreview.netclass import NetIntentError, load_intent
from pcbreview.reference import ReferenceResolver
from pcbreview.schematic import Component, Net, PinRef, Schematic
from tests.maker import Maker

WHOLE = box(0, 0, 40, 20)


def schematic(parts: dict) -> Schematic:
    """{ref: {pin number: (pin name, net name)}} as a netlist."""
    from pathlib import Path

    components, nets = [], {}
    for ref, pins in parts.items():
        made = [PinRef(ref, number, name, "passive", 0)
                for number, (name, _) in pins.items()]
        components.append(Component(ref, "", "", "x:y", 1, False, 0, None, made))
        for pin in made:
            nets.setdefault(pins[pin.number][1], []).append(pin)
    return Schematic(root=Path("t.kicad_sch"), sheets=[], components=components,
                     nets=[Net(name, pins, "local") for name, pins in nets.items()],
                     diagnostics=[])


# -- what a net is doing ------------------------------------------------------

def half_bridge(smoothed=False):
    maker = (Maker()
             .pad("Q1", 1, "/HG", 5, 5, function="G")
             .pad("Q1", 2, "Net-(C9-Pad1)", 7, 5, function="S")
             .pad("Q1", 3, "+12V", 6, 3, function="D")
             .pad("Q2", 1, "/LG", 5, 12, function="G")
             .pad("Q2", 2, "GND", 7, 12, function="S")
             .pad("Q2", 3, "Net-(C9-Pad1)", 6, 10, function="D")
             .pad("R5", 1, "/HO", 2, 5).pad("R5", 2, "/HG", 3, 5))
    if smoothed:
        maker.pad("C8", 1, "Net-(C9-Pad1)", 9, 5).pad("C8", 2, "GND", 10, 5)
    return maker


def test_a_half_bridge_is_found_whatever_kicad_called_its_middle():
    found = pinfacts.switch_nodes(half_bridge().board())
    assert set(found) == {"Net-(C9-Pad1)"}
    assert "source of Q1 meets the drain of Q2" in found["Net-(C9-Pad1)"].evidence
    assert not pinfacts.switch_nodes(half_bridge(smoothed=True).board()), \
        "a net with a capacitor straight to ground is a rail, not a switch node"


def test_a_repeated_pin_name_loses_the_number_kicad_added():
    board = Maker().pad("U1", 3, "/X", 5, 5, function="SW_3").board()
    assert pinfacts.pin_names(board) == {"U1.3": "SW"}
    assert set(pinfacts.switch_nodes(board)) == {"/X"}


def test_a_gate_returns_to_its_source_even_through_the_gate_resistor():
    back = pinfacts.gate_returns(half_bridge().board())
    assert set(back["/HG"]) == {"Net-(C9-Pad1)"}
    assert set(back["/LG"]) == {"GND"}
    assert "through R5" in back["/HO"]["Net-(C9-Pad1)"]


def test_the_users_word_beats_the_pins(tmp_path):
    path = tmp_path / "b.netintent.yaml"
    path.write_text('nets:\n'
                    '  - {match: "Net-(C9-Pad1)", net_class: other, kind: quiet}\n'
                    '  - {match: "/HG", net_class: power, kind: switching}\n')
    found = pinfacts.switch_nodes(half_bridge().board(),
                                  declared=load_intent(path))
    assert set(found) == {"/HG"}


@pytest.mark.parametrize("name, supply", [
    ("+3V3", True), ("+12V", True), ("/PWR/VCC", True), ("5V_AUX", True),
    ("VBAT", True), ("/VBUS_DET", False), ("/VIN_SENSE", False),
    ("/SPI_CLK", False), ("/A3", False)])
def test_a_supply_by_name_is_not_every_name_with_a_v_in_it(name, supply):
    assert pinfacts.looks_like_supply(name) is supply


def test_a_wide_track_is_not_proof_of_power_but_a_pour_is():
    board = (Maker().track("/ANT", "F.Cu", (2, 2), (30, 2), w=0.35)
             .pour("/MOTOR_A", "F.Cu", box(5, 5, 15, 15))
             .pour("/RF_FEED", "F.Cu", box(20, 5, 21, 6))
             .pad("U7", 1, "/X7", 30, 9, function="ANT")
             .pour("/X7", "F.Cu", box(29, 8, 31, 10)).board())
    assert set(pinfacts.power_nets(board)) == {"/MOTOR_A"}, \
        "a matching network drawn as small pours is still an antenna"


# -- noisy pours --------------------------------------------------------------

def test_length_over_and_beside_a_switching_pour():
    board = (Maker().track("/FB", "F.Cu", (5, 10), (35, 10))
             .track("/FAR", "F.Cu", (5, 2), (35, 2))
             .pour("/SW", "In1.Cu", box(10, 8, 17, 12))
             .pour("/SW", "F.Cu", box(20, 10.3, 24, 14)).board(stackup=True))
    [row] = noise.survey(board, {"/SW": "a switch pin"}).exposures
    assert (row.net, row.noisy) == ("/FB", "/SW")
    assert row.over_mm == pytest.approx(7.0, abs=0.15)
    # 4 mm of pour edge at 0.3 mm, plus the arc of radius 0.4 past each corner
    assert row.beside_mm == pytest.approx(4 + 2 * (0.4**2 - 0.3**2) ** 0.5,
                                          abs=0.15)
    # 0.2 mm over a 0.21 mm prepreg is close to 70 ohm and 6 ps/mm: ~0.09 pF/mm
    assert row.picofarad / row.over_mm == pytest.approx(0.09, abs=0.03)


def test_a_plane_between_shields_and_a_bootstrap_net_is_not_judged():
    board = (Maker().pad("U1", 1, "/SW", 3, 10, function="SW")
             .pad("U1", 2, "/BST", 3, 12, function="BST")
             .pad("C1", 1, "/SW", 6, 10).pad("C1", 2, "/BST", 6, 12)
             .track("/BST", "F.Cu", (3, 12), (30, 12))
             .track("/D", "B.Cu", (3, 12), (30, 12))
             .pour("/SW", "In1.Cu", WHOLE).pour("GND", "In2.Cu", WHOLE).board())
    switching = pinfacts.switch_nodes(board)
    found = noise.check(board, None, switching)
    assert [f.severity for f in found] == ["info"], \
        "/D has a ground plane between it and the pour; /BST belongs to it"
    assert "not judged: /BST — C1 joins it to /SW" in found[0].detail


def test_severity_follows_the_length():
    board = (Maker().pad("U1", 1, "/SW", 3, 15, function="LX")
             .track("/FB", "F.Cu", (5, 10), (20, 10))
             .track("/X", "F.Cu", (5, 12), (6, 12))
             .pour("/SW", "In1.Cu", WHOLE).board())
    found = noise.check(board, None, pinfacts.switch_nodes(board))
    assert [(f.nets[0], f.severity) for f in found if f.score] == [
        ("/FB", "major")]


# -- the reference checks -----------------------------------------------------

def gate_track():
    """A high-side gate that starts over ground and dives over its own SW pour."""
    return (Maker()
            .pad("Q1", 1, "/HG", 30, 10, function="G")
            .pad("Q1", 2, "/SW", 32, 10, function="S")
            .track("/HG", "F.Cu", (5, 10), (15, 10)).via("/HG", 15, 10)
            .track("/HG", "B.Cu", (15, 10), (30, 10))
            .pour("GND", "In1.Cu", WHOLE).pour("/SW", "In2.Cu", WHOLE)
            .board(stackup=True))


def test_a_gate_over_its_own_switch_node_is_said_to_be_right():
    board = gate_track()
    resolver = ReferenceResolver(board, ground_nets={"GND"})
    blind = audit.check_layer_transitions(resolver, ["/HG"], 1000)
    assert any(f.severity == "major" for f in blind), "what it used to say"
    returns = pinfacts.gate_returns(board)
    [seen] = audit.check_layer_transitions(resolver, ["/HG"], 1000, returns)
    assert seen.severity == "info" and "its own return" in seen.title
    assert "Q1.1 is the gate, Q1.2 the source" in seen.detail[0]
    assert not [f for f in audit.check_return_path(resolver, ["/HG"],
                                                   returns=returns)
                if f.check == "reference_split"]


def test_a_motor_output_is_set_apart_and_not_dropped():
    board = (Maker().track("/M", "F.Cu", (5, 10), (15, 10)).via("/M", 15, 10)
             .track("/M", "B.Cu", (15, 10), (30, 10))
             .pour("GND", "In1.Cu", WHOLE).pour("+5V", "In2.Cu", WHOLE)
             .board(stackup=True))
    resolver = ReferenceResolver(board, ground_nets={"GND"})
    ranked = audit.check_return_path(resolver, ["/M"])
    assert [f.severity for f in ranked if f.check == "reference_split"] == ["major"]
    [apart] = audit.check_return_path(resolver, ["/M"],
                                      power={"/M": "it has a pour of its own"})
    assert apart.severity == "info" and "/M: 15.0 mm over +5V" in apart.detail[0]


def test_a_rail_at_a_targets_width_has_no_impedance_to_judge():
    import dataclasses

    board = (Maker().pour("GND", "In1.Cu", WHOLE)
             .track("+3V3", "F.Cu", (5, 5), (30, 5), w=0.35)
             .track("/ANT", "F.Cu", (5, 12), (30, 12), w=0.35)
             .board(stackup=True))
    board.stackup.impedance_targets.append(dataclasses.replace(
        board.stackup.impedance_targets[0], impedance_ohm=50.0,
        kind="single_ended", trace_width_mm=0.35, trace_spacing_mm=None))
    skipped, examined = [], []
    audit.check_impedance(board, {"GND"}, [], examined=examined,
                          power=pinfacts.power_nets(board, names=True),
                          skipped=skipped)
    assert (examined, skipped) == (["/ANT"], ["+3V3"])


# -- differential pairs -------------------------------------------------------

@pytest.mark.parametrize("positive, negative, line", [
    ("D+", "D-", True), ("USB_D+", "USB_D-", True), ("DP", "DM", True),
    ("CANH", "CANL", True), ("TXP", "TXN", True), ("RX1+", "RX1-", True),
    ("MDI0_P", "MDI0_N", True), ("CLK+", "CLK-", True), ("DQS_P", "DQS_N", True),
    ("IN+", "IN-", False), ("INP", "INN", False), ("OUT+", "OUT-", False),
    ("GH", "GL", False), ("HIH", "HIL", False), ("CP", "CN", False),
    ("VREF+", "VREF-", False), ("SENSE+", "SENSE-", False), ("+", "-", False),
    ("BATP", "BATN", False)])
def test_which_pins_are_two_halves_of_one_line(positive, negative, line):
    assert intent.is_line_pair(positive, negative) is line


def _pairs(net_a, net_b, pin_a, pin_b):
    rejected = []
    found = intent.propose_differential_pairs(schematic({
        "U1": {"1": (pin_a, net_a), "2": (pin_b, net_b)},
        "J1": {"1": ("1", net_a), "2": ("2", net_b)}}), rejected=rejected)
    return [(p.positive, p.negative) for p in found], rejected


def test_matching_endings_alone_are_not_a_pair_but_are_listed():
    found, rejected = _pairs("Net-(U1-IN+)", "Net-(U1-IN-)", "IN+", "IN-")
    assert not found and len(rejected) == 1, \
        "KiCad built those net names out of the pins, so they agree by birth"


def test_nets_the_designer_named_as_a_pair_are_one_on_matching_pins():
    found, _ = _pairs("/ADC_P", "/ADC_N", "INP", "INN")
    assert found == [("/ADC_P", "/ADC_N")]
    found, _ = _pairs("Net-(U1-CANH)", "Net-(U1-CANL)", "CANH", "CANL")
    assert found, "an unnamed CAN bus is still a pair, from its pins"


def test_a_name_only_pair_must_meet_at_one_part():
    def board(second_part):
        return (Maker().track("/D+", "F.Cu", (5, 5), (30, 5))
                .track("/D-", "F.Cu", (5, 5.4), (30, 5.4))
                .pad("U1", 1, "/D+", 5, 5, 0.3, 0.3)
                .pad(second_part, 2, "/D-", 5, 6, 0.3, 0.3).board())

    assert coupling.find_differential_pairs(board("U1"))
    assert not coupling.find_differential_pairs(board("U2"))
    assert coupling.find_differential_pairs(board("U2"),
                                            declared=[("/D+", "/D-")])


# -- crosstalk ----------------------------------------------------------------

def test_the_limit_is_held_against_what_the_chip_sees():
    assert audit._crosstalk_severity(0.028, None)[0] == "minor"
    assert audit._crosstalk_severity(0.028, 0.09)[0] == "info", "5.6% under 9%"
    assert audit._crosstalk_severity(0.046, 0.09)[0] == "minor", "9.2% over it"
    assert audit._both(0.028) == "2.8%, about 5.6% at a chip input"


def test_the_board_as_a_whole_is_stated_even_when_nothing_crossed_a_threshold():
    from pcbreview.crosstalk import SolveCache

    board = (Maker().pour("GND", "In1.Cu", WHOLE)
             .track("/A", "F.Cu", (5, 5), (30, 5))
             .track("/B", "F.Cu", (5, 5.6), (30, 5.6))
             .track("/C", "F.Cu", (5, 15), (30, 15)).board(stackup=True))
    found = audit.check_crosstalk(board, {"GND"}, set(), 1000, SolveCache(),
                                  limit=0.09)
    head = found[0]
    assert head.title.startswith("worst of 3 net(s): ")
    assert "your limit is 9% there" in head.title
    assert head.measurement["within_limit"] is (
        head.measurement["at_chip_input"] < 0.09)


# -- the manifest that carries all of it --------------------------------------

def test_limits_pairs_and_voltages_load_and_nonsense_is_refused(tmp_path):
    path = tmp_path / "b.netintent.yaml"
    path.write_text('limits: {crosstalk_pct: 9}\npairs: [["/X", "/Y"]]\n'
                    'nets: [{match: "+12V", net_class: power, voltage_v: 12, '
                    'voltage_max_v: 14.4, switched: true}]\n')
    loaded = load_intent(path)
    assert loaded.limits == {"crosstalk_pct": 9.0}
    assert loaded.pairs == [("/X", "/Y")]
    [rail] = loaded.declarations
    assert (rail.voltage_v, rail.voltage_max_v, rail.switched) == (12, 14.4, True)
    for text, why in (("limits: {crosstalk: 9}", "unknown limit"),
                      ("pairs: [[a]]", "two net"),
                      ("nets: [{match: a, net_class: power, voltage_max_v: 5}]",
                       "no `voltage_v`"),
                      ("nets: [{match: a, net_class: power, voltage_v: 12, "
                       "voltage_max_v: 5}]", "less than"),
                      ("nets: [{match: a, net_class: power, voltage_v: 12V}]",
                       "bare volts")):
        path.write_text(text)
        with pytest.raises(NetIntentError, match=why):
            load_intent(path)


def test_declaring_a_net_keeps_the_limit_the_pairs_and_yesterdays_voltage(tmp_path):
    from types import SimpleNamespace

    from pcbreview import facts

    board = tmp_path / "b.kicad_pcb"
    path = tmp_path / "b.netintent.yaml"
    path.write_text('limits: {crosstalk_pct: 9}\npairs: [["/X", "/Y"]]\nnets:\n'
                    '  - {match: "+12V", net_class: power, voltage_v: 12}\n')
    project = SimpleNamespace(board=board)
    facts.write_intent(project, [
        facts.parse_declaration("+12V=power,current=3"),
        facts.parse_declaration("+5V=power,voltage=5,vmax=5.2,switched=yes")])
    loaded = load_intent(path)
    assert loaded.limits and loaded.pairs == [("/X", "/Y")]
    assert (loaded.find("+12V").voltage_v, loaded.find("+12V").current_a) == (12, 3)
    assert loaded.find("+5V").switched
    facts.write_intent(project, [], {"crosstalk_pct": 5.0})
    assert load_intent(path).limits == {"crosstalk_pct": 5.0}
    assert len(load_intent(path).declarations) == 2


def test_a_microcontrollers_port_h_is_not_a_switch_pin():
    board = (Maker().pad("U1", 1, "/XTAL", 5, 5, function="PH0")
             .pad("U1", 2, "/OSC", 5, 7, function="PH1")
             .pad("U2", 1, "/NODE", 9, 5, function="PH_1").board())
    assert set(pinfacts.switch_nodes(board)) == {"/NODE"}


def test_a_converter_whose_switch_pin_has_another_name():
    def supply(capacitor):
        maker = (Maker().pad("U2", 2, "/A", 5, 5, function="OUT")
                 .pad("L1", 1, "/A", 8, 5).pad("L1", 2, "+3V3", 11, 5)
                 .pad("D1", 1, "/A", 5, 9).pad("D1", 2, "GND", 5, 12))
        if capacitor:
            maker.pad("C1", 1, "/A", 9, 9).pad("C1", 2, "GND", 9, 12)
        return pinfacts.switch_nodes(maker.board())

    assert "L1 and the catch diode D1" in supply(False)["/A"].evidence
    assert not supply(True), "smoothed, so it is an output"


def test_a_ground_above_a_shunt_is_no_power_plane():
    """The front track runs over the bridge's own ground for half its way."""
    def findings(value):
        board = (Maker().pour("/PGND", "In1.Cu", box(0, 0, 20, 20))
                 .pour("GND", "In1.Cu", box(20.3, 0, 40, 20))
                 .pad("R9", 1, "/PGND", 3, 17, value=value)
                 .pad("R9", 2, "GND", 5, 17)
                 .track("/EN", "F.Cu", (5, 10), (20, 10), (35, 10))
                 .board(stackup=True))
        shunted = pinfacts.shunted_grounds(board, {"GND"})
        found = audit.check_return_path(
            ReferenceResolver(board, ground_nets={"GND"}), ["/EN"],
            shunted=shunted)
        return [f for f in found if f.check == "reference_split"]

    [apart] = findings("5mR")
    assert apart.severity == "info" and "above a current shunt" in apart.title
    [split] = findings("10k")
    assert split.severity == "major" and "/PGND" in split.title


def test_the_two_ends_of_a_motor_are_not_a_line():
    assert not _pairs("/HAPTIC1+", "/HAPTIC1-", "OUT+", "OUT-")[0]


@pytest.mark.parametrize("pins, switching", [
    (("VS", "IN", "INH", "OUT"), {"/OUT"}),
    (("VCC", "FI", "BI", "FO", "BO"), {"/FO", "/BO"}),
    (("VM", "IN1", "IN2", "OUT1", "OUT2"), {"/OUT1", "/OUT2"}),
    (("VIN", "EN", "OUT"), set()),                    # a regulator
    (("VCC", "IN1+", "IN1-", "OUT1"), set())])        # an amplifier
def test_a_motor_driver_by_the_pattern_of_its_pins(pins, switching):
    maker = Maker()
    for k, name in enumerate(pins):
        maker.pad("U7", k + 1, f"/{name}", 3 + 2 * k, 5, function=name)
    assert set(pinfacts.switch_nodes(maker.board())) == switching
