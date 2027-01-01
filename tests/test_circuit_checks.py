"""Voltages through a schematic, two faults that cost a board, and part prices."""

import pytest

from pcbreview import circuits, partmerge, voltages
from pcbreview.netclass import load_intent
from pcbreview.schematic import Component, Net, PinRef, Schematic


def circuit(parts: dict, power=("GND", "+12V", "+3V3", "+5V")) -> Schematic:
    """{ref: (value, {pin: (name, type, net)})}; footprint may follow the value
    after a `|`."""
    from pathlib import Path

    components, nets = [], {}
    for ref, (value, pins) in parts.items():
        value, _, footprint = value.partition("|")
        made = [PinRef(ref, number, name, kind, 0)
                for number, (name, kind, _) in pins.items()]
        components.append(Component(ref, value, footprint, "x:y", 1, False, 0,
                                    None, made))
        for pin in made:
            nets.setdefault(pins[pin.number][2], []).append(pin)
    return Schematic(
        root=Path("t.kicad_sch"), sheets=[], components=components,
        nets=[Net(n, p, "power" if n in power else "local")
              for n, p in nets.items()], diagnostics=[])


def two(a, b):
    return {"1": ("~", "passive", a), "2": ("~", "passive", b)}


def intent(tmp_path, text):
    path = tmp_path / "b.netintent.yaml"
    path.write_text(text)
    return load_intent(path)


#: enough decoupling for GND to be found as ground, by topology
RAILS = {"C90": ("1uF 50V", two("+12V", "GND")),
         "C91": ("1uF 10V", two("+3V3", "GND"))}


# -- values as people write them ----------------------------------------------

@pytest.mark.parametrize("net, volts", [
    ("+3V3", 3.3), ("+12V", 12.0), ("-12V", -12.0), ("/PWR/5V_AUX", 5.0),
    ("1V8", 1.8), ("+1.8V", 1.8), ("VBAT", None), ("/D3", None), ("12", None)])
def test_a_voltage_from_a_rails_name(net, volts):
    assert voltages.from_name(net) == volts


@pytest.mark.parametrize("text, farads, volts", [
    ("10uF 25V X5R", 10e-6, 25), ("0.1uF/50V", 1e-7, 50), ("4u7", 4.7e-6, None),
    ("100n", 1e-7, None), ("22pF", 22e-12, None), ("1uF 1kV", 1e-6, 1000),
    ("10k", None, None)])
def test_a_capacitors_fields(text, farads, volts):
    got = voltages.parse_farads(text)
    assert got is None if farads is None else got == pytest.approx(farads)
    assert voltages.parse_volts(text) == volts


# -- every net ----------------------------------------------------------------

def supply_tree():
    return circuit({
        **RAILS,
        "FB1": ("bead", two("+12V", "/A")), "R1": ("10k", two("/A", "/DIV")),
        "R2": ("2k2", two("/DIV", "GND")),
        "U1": ("MCU", {"1": ("VDD", "power_in", "+3V3"),
                       "2": ("VSS", "power_in", "GND"),
                       "3": ("PA0", "bidirectional", "/IO")}),
        "U2": ("BUCK", {"1": ("VIN", "power_in", "+12V"),
                        "2": ("SW", "output", "/SW"),
                        "3": ("BST", "passive", "/BST")}),
        "U3": ("MYSTERY", {"1": ("X", "passive", "/ODD")})})


def test_voltages_are_followed_and_what_cannot_be_is_said():
    found = voltages.solve(supply_tree())
    assert (found["+12V"].how, found["+12V"].worst) == ("name", 12)
    assert found["GND"].how == "ground"
    assert (found["/DIV"].how, found["/DIV"].worst) == ("bound", 12), \
        "through the bead, then the resistor"
    assert found["/IO"].worst == 3.3 and "U1 runs from +3V3" in found["/IO"].evidence
    assert found["/SW"].how == "unknown" and "BST" in found["/BST"].evidence
    assert found["/ODD"].how == "unknown"


def test_a_declared_maximum_is_what_reaches_everything_downstream(tmp_path):
    declared = intent(tmp_path, 'nets: [{match: "+12V", net_class: power, '
                                'voltage_v: 12, voltage_max_v: 14.4}]')
    found = voltages.solve(supply_tree(), declared)
    assert (found["+12V"].nominal, found["+12V"].worst) == (12, 14.4)
    assert found["/DIV"].worst == 14.4


# -- the parts ----------------------------------------------------------------

def _voltage_findings(parts, declared=None):
    found = voltages.check(circuit({**RAILS, **parts}), declared)
    return {f.measurement.get("part"): f for f in found}


def test_a_capacitor_over_its_rating_is_critical_only_on_a_known_voltage():
    found = _voltage_findings({
        "C1": ("10uF 10V X5R", two("+12V", "GND")),
        "R1": ("10k", two("+12V", "/X")),
        "C2": ("100nF 10V", two("/X", "GND"))})
    assert found["C1"].severity == "critical"
    assert "rated 10 V and sees 12 V" in found["C1"].title
    assert found["C2"].severity == "minor" and "up to 12 V" in found["C2"].title


def test_bias_is_about_big_class_two_parts_only():
    found = _voltage_findings({
        "C1": ("22uF 16V X5R", two("+12V", "GND")),
        "C2": ("22uF 50V X5R", two("+12V", "GND")),
        "C3": ("100nF 16V X7R", two("+12V", "GND")),
        "C4": ("10uF 16V", two("+12V", "GND"))})
    assert found["C1"].severity == "minor" and "75%" in found["C1"].title
    assert not {"C2", "C3", "C4"} & set(found)


def test_what_could_not_be_judged_is_listed():
    found = _voltage_findings({"C1": ("10uF", two("+12V", "GND")),
                               "U9": ("X", {"1": ("X", "passive", "/ODD")}),
                               "C2": ("1uF 10V", two("/ODD", "GND"))})
    quiet = found[None]
    assert quiet.measurement["unrated"] == ["C1"]
    assert quiet.measurement["unknown_voltage"] == ["C2"]


def test_resistor_power_uses_the_package_and_skips_shunts():
    found = _voltage_findings({
        "R1": ("1k|Resistor_SMD:R_0402_1005Metric", two("+12V", "GND")),
        "R2": ("10k|Resistor_SMD:R_0402_1005Metric", two("+12V", "GND")),
        "R3": ("5mR|Resistor_SMD:R_2512_6332Metric", two("+12V", "+3V3"))})
    assert found["R1"].severity == "major" and "144 mW" in found["R1"].title
    assert set(found) == {"R1"}


# -- a chip above a shunt -----------------------------------------------------

def bridge(timing_to):
    return circuit({
        **RAILS, "R9": ("10mR", two("/ISEN", "GND")),
        "C5": ("1nF", two("/CT", timing_to)),
        "R6": ("1k", two("/FLT", "GND")),
        "U5": ("BRIDGE", {"1": ("VM", "power_in", "+12V"),
                          "2": ("PGND", "power_in", "/ISEN"),
                          "3": ("CT", "passive", "/CT"),
                          "4": ("FAULT", "output", "/FLT")}),
        "U1": ("MCU", {"1": ("VDD", "power_in", "+3V3"),
                       "2": ("PB1", "input", "/FLT")})})


def test_a_timing_part_must_follow_the_chips_own_ground():
    [found] = circuits.check_raised_ground(bridge("GND"))
    assert found.severity == "major"
    assert found.measurement["pins"] == ["U5.3"], \
        "FAULT goes to another chip, so it is measured from board ground"
    assert "C5 on CT goes to GND" in found.title and "R9" in found.title
    assert circuits.check_raised_ground(bridge("/ISEN")) == []


def test_an_ordinary_chip_on_board_ground_is_not_a_finding():
    assert circuits.check_raised_ground(supply_tree()) == []


# -- a part that can be off ---------------------------------------------------

def guarded(pin="BOOT0"):
    return circuit({
        **RAILS, "C92": ("1uF 10V", two("+5V", "GND")),
        "U1": ("MCU", {"1": ("VDD", "power_in", "+3V3"),
                       "2": (pin, "input", "/LINE"),
                       "3": ("VSS", "power_in", "GND")}),
        "U2": ("CLAMP", {"1": ("VCC", "power_in", "+5V"),
                         "2": ("IO1", "bidirectional", "/LINE"),
                         "3": ("GND", "power_in", "GND")})})


def test_a_signal_into_a_part_whose_supply_is_off(tmp_path):
    word = intent(tmp_path, 'nets: [{match: "+5V", net_class: power, '
                            'switched: true}]')
    [found] = circuits.check_supply_off(guarded(), word)
    assert found.severity == "major" and "U1.2 (BOOT0)" in found.title
    [plain] = circuits.check_supply_off(guarded("PA3"), word)
    assert plain.severity == "minor"


def test_with_nothing_declared_it_says_it_compared_nothing():
    [found] = circuits.check_supply_off(guarded())
    assert found.severity == "info" and "nothing was compared" in found.title


def test_the_schematic_audit_runs_them_all():
    from pcbreview.schematic_audit import audit_schematic

    report = audit_schematic(bridge("GND"))
    ran = {c.name: c.ran for c in report.checks}
    assert ran["raised_ground"] and ran["component_voltage"] and ran["supply_off"]
    assert report.by_check("raised_ground")


# -- merging parts ------------------------------------------------------------

def need(count, volts, **kwargs):
    return partmerge.Need("100nF", "0402", count, volts, 20, **kwargs)


def offer(code, volts, prices, **kwargs):
    return partmerge.Offer(code, "100nF", "0402", volts, 10,
                           partmerge._breaks(prices), **kwargs)


LOW, HIGH = offer("LOW", 16, "1:0.004"), offer("HIGH", 50, "1:0.006")


def test_one_better_part_beats_the_fee_until_there_are_enough_of_them():
    [few], _ = partmerge.merge([need(40, 3.3), need(2, 40)], [LOW, HIGH], 5, 1.53)
    assert set(few.plan) == {HIGH}
    assert few.cost == pytest.approx(210 * 0.006 + 1.53)
    assert few.apart == pytest.approx(200 * 0.004 + 10 * 0.006 + 2 * 1.53)
    dear = offer("HIGH", 50, "1:0.03")
    [many], _ = partmerge.merge([need(400, 3.3), need(2, 40)], [LOW, dear], 5, 1.53)
    assert set(many.plan) == {LOW, dear}


def test_buying_up_to_the_next_price_break_is_allowed():
    assert partmerge.price(offer("X", 16, "1:0.02 100:0.01"), 60) == 1.0


def test_a_place_nothing_is_good_enough_for_is_named():
    done, unserved = partmerge.merge([need(1, 100, refs=("C7",))], [LOW, HIGH], 5)
    assert not done and unserved[0].refs == ("C7",)
    assert "NO OFFER is good enough for C7" in partmerge.text(done, unserved, 5)


def test_a_worse_dielectric_is_not_good_enough():
    timing = need(1, 5, dielectric="C0G")
    assert not partmerge.good_enough(offer("X", 50, "1:1", dielectric="X7R"), timing)
    assert partmerge.good_enough(offer("N", 50, "1:1", dielectric="C0G"),
                                 need(1, 5, dielectric="X5R"))


def test_needs_come_from_the_schematic_with_the_voltage_each_place_sees():
    needs, unread = partmerge.needs_of(circuit({
        "C1": ("0.1uF 16V X7R 10%|C_0402_1005Metric", two("+12V", "GND")),
        "C2": ("100nF 50V X7R 10%|C_0402_1005Metric", two("+3V3", "GND")),
        "C3": ("100nF 50V X7R 10%|C_0402_1005Metric", two("/SW", "/BST")),
        "U2": ("BUCK", {"1": ("SW", "output", "/SW"), "2": ("BST", "x", "/BST")}),
        "R1": ("10k 1%|R_0603_1608Metric", two("+3V3", "GND")),
        "C4": ("odd|C_0402", two("+3V3", "GND"))}))
    by_ref = {n.refs: n for n in needs}
    assert {n.value for n in needs} == {"100nF", "10kOhm"}, "0.1uF is 100nF"
    assert by_ref["C1",].volts == pytest.approx(18)
    assert by_ref["C2",].volts == pytest.approx(4.95)
    assert by_ref["C3",].volts == 50 and "drawn with" in by_ref["C3",].note
    assert unread == ["C4"]


def test_a_catalogue_is_read_only_for_what_is_needed(tmp_path):
    import json
    import sqlite3

    path = tmp_path / "parts.sqlite3"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE categories (id INTEGER, category, subcategory)")
    db.execute("INSERT INTO categories VALUES (1, 'Capacitors', "
               "'Multilayer Ceramic Capacitors MLCC - SMD/SMT')")
    db.execute("CREATE TABLE components (lcsc, category_id, package, basic, "
               "preferred, stock, price, extra, last_update)")
    for lcsc, farads, stock in ((11, "100nF", 9000), (12, "100nF", 3),
                                (13, "1uF", 9000)):
        db.execute("INSERT INTO components VALUES (?,1,'0402',1,0,?,?,?,86400)",
                   (lcsc, stock, json.dumps([{"qFrom": 1, "price": 0.01}]),
                    json.dumps({"attributes": {
                        "Capacitance": farads, "Tolerance": "±10%",
                        "Voltage Rated": "16V",
                        "Temperature Coefficient": "X7R"}})))
    db.commit()
    db.close()
    [found], when = partmerge.offers_from_catalogue([need(1, 5)], path)
    assert (found.code, found.volts, found.fee) == ("C11", 16, 0.0)
    assert when == "1970-01-02"


def test_a_chip_on_a_filtered_rail_bounds_its_own_signals():
    found = voltages.solve(circuit({
        **RAILS, "FB2": ("bead", two("+3V3", "/VDDA")),
        "U1": ("ADC", {"1": ("VDD", "power_in", "/VDDA"),
                       "2": ("OUT", "output", "/OUT")}),
        "R1": ("1k", two("/OUT", "/FAR")),
        "U2": ("X", {"1": ("VDD", "power_in", "/NOBODY"),
                     "2": ("Y", "output", "/Y")})}))
    assert found["/VDDA"].worst == 3.3
    assert found["/FAR"].worst == 3.3, "the resistor and the pin together"
    assert found["/Y"].how == "unknown"


def test_a_pull_down_does_not_hold_a_chips_pin_at_zero():
    known = voltages.solve(circuit({
        **RAILS, "R1": ("5k1", two("/CC1", "GND")), "R2": ("10k", two("/T", "GND")),
        "J1": ("USB", {"1": ("CC", "passive", "/CC1")})}))
    assert known["/CC1"].worst is None, "the cable decides, and not the resistor"
    assert known["/T"].worst == 0, "nothing else is on it"


def test_resistor_power_needs_both_ends_known():
    """An efuse's limit pin is at half a volt, whatever the chip runs from."""
    found = _voltage_findings({
        "U3": ("EFUSE", {"1": ("IN", "power_in", "+12V"),
                         "2": ("ILIM", "passive", "/ILIM"),
                         "3": ("GND", "power_in", "GND")}),
        "R18": ("100R|Resistor_SMD:R_0402_1005Metric", two("/ILIM", "GND"))})
    assert "R18" not in found


def test_a_rating_comes_from_the_part_that_is_ordered(monkeypatch):
    from types import SimpleNamespace

    from pcbreview import datasheets

    monkeypatch.setattr(datasheets, "identify", lambda code: SimpleNamespace(
        attributes={"Voltage Rated": "10V"}, mpn="CL05", description="X5R 0402"))
    schematic = circuit({"C1": ("1uF", two("+12V", "GND")),
                         "C2": ("1uF 25V", two("+5V", "GND"))})
    for part in schematic.components:
        part.properties["LCSC"] = "C52923"
    titles = [f"{f.severity}: {f.title}" for f in voltages.check(schematic)]
    assert "critical: C1 is rated 10 V and sees 12 V" in titles, \
        "and no field in the schematic said so"
    assert any("C2 says 25 V" in t for t in titles)


# -- an N-channel transistor on the high side ---------------------------------

def fired(gate_pin="35/TX8", source="/OUT", gate="/G", shunt=None,
          kind="N-Channel MOSFET"):
    parts = {
        **RAILS, "J5": ("PLUG", two("/PLUG", "GND")),
        "R9": (shunt or "20mR", two("/OUT", "/PLUG")),
        "R58": ("220R", two("/PIN", "/G")), "R60": ("12k", two("/G", "GND")),
        "U1": ("MCU", {"1": ("3V3", "power_in", "+3V3"),
                       "2": (gate_pin, "bidirectional", "/PIN")}),
        "Q5": ("AO3400", {"1": ("G", "input", gate),
                          "2": ("S", "passive", source),
                          "3": ("D", "passive", "+12V")})}
    made = circuit(parts)
    next(c for c in made.components if c.reference == "Q5").value = kind
    return circuits.check_gate_follower(made)


def test_a_logic_pin_cannot_lift_a_high_side_source():
    [found] = fired()
    assert found.severity == "major" and found.measurement["load"] == ["J5"]
    assert found.measurement["driver"] == "U1.2"
    assert "3.3 V" in found.title


@pytest.mark.parametrize("why, how", [
    ("a gate driver's pin", dict(gate_pin="HGATE")),
    ("on the low side", dict(source="GND")),
    ("a level shifter, its gate at a supply", dict(gate="+3V3")),
    ("a P-channel part is right there", dict(kind="P-Channel MOSFET"))])
def test_what_is_not_a_follower(why, how):
    assert not fired(**how), why
