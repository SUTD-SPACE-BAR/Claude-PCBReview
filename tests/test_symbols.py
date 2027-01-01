"""Two ways a symbol in a schematic is not what its name says.

Both were found by holding the netlist this tool reads against KiCad's own, pin
by pin, on boards that are built: a supply flag had joined two supplies, and a
part whose symbol had been edited in place had no pins at all.
"""

from pcbreview.schematic import netlist

PIN = ('(pin {kind} line (at 0 0 0) (length 0) (name "{name}") '
       '(number "{number}"))')


def symbol(name, *pins):
    short = name.split(":")[-1]
    return (f'(symbol "{name}" (symbol "{short}_1_1" '
            + " ".join(PIN.format(kind=k, name=n, number=i) for i, n, k in pins)
            + "))")


def place(ref, lib, x, y, value, lib_name=""):
    named = f'(lib_name "{lib_name}") ' if lib_name else ""
    return (f'(symbol {named}(lib_id "{lib}") (at {x} {y} 0) (unit 1) (dnp no) '
            f'(uuid "{ref}") (property "Reference" "{ref}") '
            f'(property "Value" "{value}"))')


def write(tmp_path, symbols, placed):
    path = tmp_path / "t.kicad_sch"
    path.write_text('(kicad_sch (version 20250114) (generator "eeschema") '
                    '(uuid "root") (paper "A4") (lib_symbols '
                    + " ".join(symbols) + ") " + " ".join(placed) + ")")
    return netlist(path)


TP = symbol("x:TP", ("1", "1", "passive"))
SUPPLY = symbol("power:+5V", ("1", "+5V", "power_in"))
FLAG = symbol("power:PWR_FLAG", ("1", "pwr", "power_out"))


def test_a_supply_flag_does_not_join_two_supplies(tmp_path):
    placed = []
    for k, value in enumerate(("+5V", "+3V3")):
        x = 50 + 50 * k
        placed += [place(f"#PWR{k}", "power:+5V", x, 50, value),
                   place(f"#FLG{k}", "power:PWR_FLAG", x, 50, "PWR_FLAG"),
                   place(f"TP{k}", "x:TP", x, 50, "TP")]
    nets = write(tmp_path, [TP, SUPPLY, FLAG], placed).nets_by_name
    assert {n: sorted(net.pin_keys) for n, net in nets.items()} == {
        "+5V": ["TP0.1"], "+3V3": ["TP1.1"]}


def test_a_symbol_edited_in_place_keeps_its_pins(tmp_path):
    edited = symbol("DAC_1", ("7", "VOUT", "output"))
    found = write(tmp_path, [TP, edited],
                  [place("U1", "x:DAC", 50, 50, "DAC", lib_name="DAC_1"),
                   place("TP1", "x:TP", 50, 50, "TP")])
    [net] = found.nets
    assert sorted(net.pin_keys) == ["TP1.1", "U1.7"]
    assert not found.diagnostics


def test_a_part_whose_symbol_is_not_there_is_said(tmp_path):
    found = write(tmp_path, [TP], [place("U1", "x:GONE", 50, 50, "?")])
    assert any("U1" in d and "no symbol saved" in d for d in found.diagnostics)
