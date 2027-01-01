"""Three faults a netlist can show and no rule checker looks for.

Each cost somebody a board, or half of what it was built to do.

**`raised_ground`** — a chip whose ground pin sits *above* a shunt, while the
parts on its other pins go to board ground. A bridge chip measured its current
that way, and the capacitor on its timing pin went to board ground. In a short
circuit the chip's ground lifts by the shunt's voltage and that pin goes past
its limits. The parts that set a chip's timing, reference or compensation belong
to *its* ground.

**`gate_follower`** — an N-channel transistor on the *high* side of its load,
its gate driven straight from a logic pin. It turns on, and then its source
follows the gate one threshold below it: the load gets one or two volts whatever
the supply is, and the transistor burns the rest. It passes a bench test with a
light load, which is why it gets built.

**`supply_off`** — signals into a part whose supply can be off while what drives
them is on. A protection chip's supply sat on a rail that gets switched off, and
its internal diode then held a processor's boot pin low. This needs to know
which rails switch off, which nothing in a schematic states, so it runs on
`switched: true` in the net-intent manifest and says so when there is none.
"""

from __future__ import annotations

import re

from pcbreview import intent as intent_module
from pcbreview.findings import Finding
from pcbreview.schematic import Schematic, reference_prefix
from pcbreview.sense import parse_ohms

_GROUND_PIN = re.compile(r"^(GND|VSS|PGND|AGND|SGND|DGND|GNDA|GNDP|COM|EP|EPAD)"
                         r"[_ ]?[A-D\d]?$", re.I)
#: A resistor this small from a chip's ground pin to ground is a shunt.
SHUNT_MAX_OHM = 1.0
#: Pins on which being held low, or fed through a diode, stops a board.
_CRITICAL_PIN = re.compile(r"(BOOT|RESET|N?RST|^EN$|ENABLE|SHDN|PWRON|PGOOD|WAKE"
                           r"|STRAP|MODE|CFG)", re.I)
_CONNECTORS = ("J", "P", "CN", "TP", "H", "MH", "SW", "BT", "X", "Y")
_PASSIVE = ("R", "C", "L", "FB", "D", "F", "JP", "NT", "RN", "RV")


_N_CHANNEL = re.compile(r"\bN[- ]?(CH\b|CHANNEL|MOS)", re.I)
#: A pin that drives a gate properly, above the supply where it has to.
_GATE_DRIVE = re.compile(r"(GATE|^[HLU]?G\d*$|^[HL]O\d*$|^D[HL]\d*$|DRV|DRIVE|"
                         r"^V?CP|^BOOT|^BST)", re.I)
#: A pin that is logic by its name alone: PA3, GPIO5, IO12, D7, 35/TX8.
_LOGIC_PIN = re.compile(r"^(P[A-K]\d|GPIO|IO_?\d|GP\d|P\d|D\d|A\d|\d+($|[/_]))",
                        re.I)
#: volts: a gate this far above its source is on, for a logic-level part.
FULLY_ON_V = 2.5


class _Circuit:
    """The lookups the checks need, built once."""

    def __init__(self, schematic: Schematic):
        self.net_of = {pin.key: net.name for net in schematic.nets
                       for pin in net.pins}
        self.parts: dict[str, list] = {}
        self.value: dict[str, str] = {}
        for component in schematic.components:
            self.value.setdefault(component.reference, component.value)
            for pin in component.pins:
                if pin.key in self.net_of:
                    self.parts.setdefault(component.reference, []).append(
                        (pin, self.net_of[pin.key]))
        roles = intent_module.classify_rails(schematic)
        self.grounds = {r.net for r in roles if r.role == "ground"}
        self.rails = {r.net for r in roles}
        #: net -> [(two-net part, its other net)]
        self.links: dict[str, list[tuple[str, str]]] = {}
        for reference, pins in self.parts.items():
            nets = sorted({net for _, net in pins})
            if len(nets) == 2 and reference_prefix(reference) in _PASSIVE:
                self.links.setdefault(nets[0], []).append((reference, nets[1]))
                self.links.setdefault(nets[1], []).append((reference, nets[0]))

    def chips(self):
        """Everything that is not a passive or a connector."""
        for reference, pins in sorted(self.parts.items()):
            if reference_prefix(reference) not in (*_PASSIVE, *_CONNECTORS):
                yield reference, pins

    def parts_on(self, net: str) -> set[str]:
        return {r for r, pins in self.parts.items() if any(n == net for _, n in pins)}


def check_raised_ground(schematic: Schematic, net_intent=None) -> list[Finding]:
    """Chips whose own ground is above a shunt, and what does not follow it."""
    circuit = _Circuit(schematic)
    findings = []
    for reference, pins in circuit.chips():
        own = {net for pin, net in pins if _GROUND_PIN.match(pin.name)}
        if len(own) != 1 or own & circuit.grounds:
            continue
        [raised] = own
        shunt = next(
            (part for part, other in circuit.links.get(raised, ())
             if other in circuit.grounds and reference_prefix(part) == "R"
             and (parse_ohms(circuit.value.get(part)) or 1e9) <= SHUNT_MAX_OHM),
            None)
        if shunt is None:
            continue
        board = next(o for p, o in circuit.links[raised] if p == shunt)
        strayed = []
        for pin, net in pins:
            if net == raised or net in circuit.rails:
                continue
            # A net that leaves for another chip is a signal and is measured
            # from board ground at its other end. One that only this chip and
            # its own passives touch is a setting, and belongs to the chip.
            local = all(r == reference or reference_prefix(r) in _PASSIVE
                        for r in circuit.parts_on(net))
            found = [p for p, other in circuit.links.get(net, ()) if other == board]
            if local and found:
                strayed.append((pin, net, sorted(found)))
        if not strayed:
            continue
        named = ", ".join(f"{', '.join(parts)} on {pin.name}"
                          for pin, _, parts in strayed)
        findings.append(Finding(
            check="raised_ground", severity="major", score=float(len(strayed)),
            title=(f"{reference}'s ground sits above {shunt}, but {named} "
                   f"go{'es' if len(strayed) == 1 and len(strayed[0][2]) == 1 else ''} "
                   f"to {board}"),
            nets=[raised, board, *sorted({net for _, net, _ in strayed})],
            detail=[f"{reference}'s ground pin is on `{raised}`, which reaches "
                    f"{board} only through {shunt} ({circuit.value.get(shunt)})",
                    *(f"{pin.key} ({pin.name}) on `{net}`: {', '.join(parts)} "
                      f"to {board}" for pin, net, parts in strayed),
                    f"when {shunt} carries a fault current, `{raised}` lifts and "
                    f"these pins are pulled below {reference}'s own ground by "
                    f"the same voltage"],
            measurement={"part": reference, "ground_net": raised,
                         "shunt": shunt,
                         "pins": [pin.key for pin, *_ in strayed]},
            basis=("the chip's ground pin by name, the resistor under it by "
                   "value, and every two-pin part between its other pins and "
                   "board ground, where nothing but this chip uses that net"),
            intent_needed=(f"the largest voltage across {shunt} in a fault, "
                           f"against how far below its own ground these pins "
                           f"may go")))
    return findings


def _terminal(pins, letter: str) -> str | None:
    """The one net on a transistor's gate, drain or source, by pin name."""
    words = {"G": ("G", "GATE"), "D": ("D", "DRAIN"), "S": ("S", "SOURCE")}[letter]
    nets = {net for pin, net in pins
            if re.sub(r"[_ ]?\d+$", "", pin.name.upper()) in words}
    return nets.pop() if len(nets) == 1 else None


def check_gate_follower(schematic: Schematic, net_intent=None) -> list[Finding]:
    """High-side N-channel transistors whose gate cannot rise above the supply."""
    from pcbreview import voltages

    circuit = _Circuit(schematic)
    volts = voltages.solve(schematic, net_intent)
    said = {c.reference: f"{c.value} {c.description or ''} {c.lib_id}"
            for c in schematic.components}
    findings = []
    for reference, pins in sorted(circuit.parts.items()):
        if (reference_prefix(reference) != "Q"
                or not _N_CHANNEL.search(said.get(reference, ""))):
            continue
        gate, drain, source = (_terminal(pins, k) for k in "GDS")
        if None in (gate, drain, source) or source in circuit.grounds:
            continue
        links = circuit.links.get(source, ())
        beyond = {source} | {
            other for part, other in links if reference_prefix(part) == "R"
            and (parse_ohms(circuit.value.get(part)) or 1e9) <= SHUNT_MAX_OHM}
        # A shunt under it is still the low side; a gate held at a supply is a
        # level shifter or a cascode, and following is its job.
        if beyond & circuit.grounds or gate in circuit.rails:
            continue
        reached = {gate} | {
            other for part, other in circuit.links.get(gate, ())
            if reference_prefix(part) == "R" and other != source
            and other not in circuit.grounds and other not in circuit.rails}
        drivers = [(net, r, pin) for r, theirs in circuit.parts.items()
                   for pin, net in theirs if net in reached and r != reference
                   and reference_prefix(r) not in (*_PASSIVE, *_CONNECTORS)]
        # Another transistor pulls a gate to who knows what, so it is not judged.
        if (not drivers or any(_GATE_DRIVE.search(pin.name) for _, _, pin in drivers)
                or any(reference_prefix(r) == "Q" for _, r, _ in drivers)):
            continue
        most = min((volts[n].worst for n in reached
                    if n in volts and volts[n].worst), default=None)
        logic = [(net, r, pin) for net, r, pin in drivers
                 if _LOGIC_PIN.match(pin.name)]
        if (most is None or most > 5.5) and not logic:
            continue
        supply = volts[drain].worst if drain in volts else None
        if (supply is not None and most is not None
                and supply <= most - FULLY_ON_V):
            continue                    # the gate does reach far enough above it
        _, driver, pin = (logic or drivers)[0]
        load = sorted({r for net in beyond for r in circuit.parts_on(net)
                       if reference_prefix(r) in ("J", "P", "CN")})
        high = f"{most:g} V" if most is not None else "its own supply"
        findings.append(Finding(
            check="gate_follower", severity="major" if load else "minor",
            score=3.0 if load else 1.5,
            title=(f"{reference} is N-channel on the high side with its gate on "
                   f"a logic pin, so its source stays a threshold below "
                   f"{high if most is not None else 'that pin'}"),
            nets=[source, gate, drain],
            detail=[f"{reference} ({circuit.value.get(reference, '')}): source on "
                    f"`{source}`, drain on `{drain}`, gate on `{gate}` from "
                    f"{pin.key} ({pin.name}), which reaches {high} at most",
                    "the source cannot rise above the gate less the gate-source "
                    "voltage the load's current needs, 1 to 2.5 V for a "
                    "logic-level part: from 3.3 V the load sees 1 to 2 V",
                    *([f"it feeds {', '.join(load)}"] if load else []),
                    "the transistor drops the rest at full current, which is "
                    "watts in a small package"],
            measurement={"part": reference, "driver": pin.key,
                         "gate_max_v": most, "drain_v": supply, "load": load},
            basis=("the transistor's channel from its own description, its "
                   "gate, drain and source by pin name, and what drives the gate "
                   "directly or through one resistor"),
            intent_needed=(f"the voltage and current {', '.join(load) or 'the load'}"
                           f" needs; a P-channel part, or a high-side driver "
                           f"with a charge pump, gives it the whole supply")))
    return findings


def _supply_nets(pins, circuit) -> set[str]:
    return {net for pin, net in pins
            if pin.type == "power_in" and net not in circuit.grounds}


def check_supply_off(schematic: Schematic, net_intent=None) -> list[Finding]:
    """Signals driven into parts whose supply the user says can be off."""
    circuit = _Circuit(schematic)

    def switched(net):
        word = net_intent.find(net) if net_intent else None
        return bool(word and word.switched)

    off_rails = sorted({n for pins in circuit.parts.values() for _, n in pins
                        if switched(n)})
    if not off_rails:
        return [Finding(
            check="supply_off", severity="info", score=0.0,
            title="no supply is declared as switched, so nothing was compared",
            detail=["a part whose supply is off can be fed, or hold a line low, "
                    "through its own input diodes"],
            measurement={"switched_supplies": []},
            basis="the net-intent manifest's `switched: true`",
            intent_needed=("which supplies can be off while others are on — "
                           "`--declare \"+5V_AUX=power,switched=yes\"`"))]
    feeds = {ref: _supply_nets(pins, circuit) for ref, pins in circuit.chips()}
    findings = []
    for reference, pins in circuit.chips():
        mine = feeds[reference]
        if not mine or not all(switched(n) for n in mine):
            continue
        rows = []
        for pin, net in pins:
            if net in mine or net in circuit.rails or net in circuit.grounds:
                continue
            reached = {net: ""}
            for part, other in circuit.links.get(net, ()):
                if reference_prefix(part) == "R" and other not in circuit.grounds:
                    reached[other] = f" through {part}"
            for place, through in reached.items():
                if place in circuit.rails:
                    if not switched(place) and through:
                        rows.append((pin, net, f"pulled up to {place}{through}",
                                     False))
                    continue
                for other in sorted(circuit.parts_on(place) - {reference}):
                    alive = {n for n in feeds.get(other, ()) if n not in mine}
                    if not alive:
                        continue
                    theirs = next(p for p, n in circuit.parts[other]
                                  if n == place)
                    rows.append((pin, net, f"{theirs.key} ({theirs.name}), which "
                                 f"runs from {', '.join(sorted(alive))}{through}",
                                 bool(_CRITICAL_PIN.search(theirs.name))))
        if not rows:
            continue
        critical = [r for r in rows if r[3]]
        findings.append(Finding(
            check="supply_off", severity="major" if critical else "minor",
            score=float(len(critical) or 1),
            title=(f"{reference} can be off while {len({r[1] for r in rows})} of "
                   f"its signal(s) are driven"
                   + (f" — one is {critical[0][2].split(',')[0]}" if critical
                      else "")),
            nets=sorted({r[1] for r in rows}),
            detail=[f"{reference} runs only from {', '.join(sorted(mine))}, "
                    f"declared as switched",
                    *(f"{pin.key} ({pin.name}) on `{net}`: {what}"
                      for pin, net, what, _ in rows)],
            measurement={"part": reference, "supplies": sorted(mine),
                         "signals": sorted({r[1] for r in rows})},
            basis=("each chip's supply pins by type, and what else is on its "
                   "signals, directly or through one resistor"),
            intent_needed=(f"whether {reference}'s inputs tolerate a voltage "
                           f"with no supply (its datasheet calls it Ioff, "
                           f"power-off protection or fail-safe inputs)")))
    return findings
