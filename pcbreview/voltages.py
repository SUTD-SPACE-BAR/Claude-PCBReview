"""What every net sits at, normally and at worst — and what that does to the parts.

    python -m pcbreview.voltages <project | schematic>

Somebody made this table by hand, once per board: a voltage for each net, so
that capacitor ratings, capacitance lost under voltage and resistor power could
be checked. This follows it through the schematic instead.

Where a voltage comes from, best first
---------------------------------------
* **declared** — `voltage_v` and `voltage_max_v` in the net-intent manifest.
  The maximum matters more: 12 V nominal is 14.4 V with the charger on.
* **ground** is 0 V.
* **the name** — `+3V3`, `5V_AUX`, `-12V`. Taken as nominal *and* as the
  maximum, and said to be from the name. `VBAT` and `VBUS` say nothing.
* **a bound** — for everything else. Nets joined by resistors, inductors and
  beads settle together, and cannot be above the highest net that feeds any of
  them; a chip's pin cannot drive above the chip's own highest supply. So the
  largest of those is a ceiling. It is an upper bound and is called one: a
  finding that rests on it is never more than `minor`.
* **unknown** — a net a converter switches or a bootstrap lifts, which can go
  above every supply there is, and one touching a chip with no known supply.

Bounds are followed until nothing changes, so a chip that runs from a filtered
copy of a rail bounds its own signals by that rail.

What is checked
---------------
* `component_voltage`: a capacitor above its rating (`critical` on a known
  voltage); a class II ceramic of 1 uF or more near its rating, where it has
  lost much of its capacitance; a resistor above its package's power.

A rating is the ordered part's, looked up by its LCSC code in a local catalogue,
or else read from the part's own fields: `10uF 25V X5R`, `Voltage: 50V`. Where the
two disagree that is a finding: the schematic says one thing and buys another.
**A capacitor with neither is listed**, because that is not a pass.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path

from pcbreview import intent as intent_module
from pcbreview.findings import Finding, _severity
from pcbreview.pinfacts import SWITCH_PIN
from pcbreview.schematic import Schematic, reference_prefix
from pcbreview.sense import parse_ohms

#: Prefixes a direct current passes through.
_CONDUCTS = ("R", "L", "FB", "F", "JP", "NT", "RN")
#: Parts that drive nothing: a net with only these on it is where they put it.
_PASSIVE = ("R", "RN", "RV", "C", "L", "FB", "TP")
_GATE_PIN = re.compile(r"^G(ATE)?[_ ]?\d*$", re.I)
#: A bootstrap, charge-pump or boost pin: above every supply by design.
_LIFTED_PIN = re.compile(r"^(BST|BOOT|HB|VB|CB|VCP|CP|CPH|CPL|C[12][PN+-]|CBOOT"
                         r"|BOOST)[_ ]?[A-D\d]?$", re.I)

#: Applied over rated, for a class II ceramic. A 25 V X5R part at 12 V keeps
#: about half its capacitance and at 20 V about a fifth; it differs a lot by
#: size and maker, so these are a prompt to open the curve, not a derating.
BIAS_MINOR, BIAS_MAJOR = 0.5, 0.8
#: Below this the capacitor is a high-frequency path and its exact value is
#: not what it is there for.
BIAS_FROM_F = 1e-6
#: Dissipation over rated.
POWER_MINOR, POWER_MAJOR = 0.5, 1.0

#: Watts a chip resistor's package takes at 70 C, by the usual thick-film
#: series. A description that states its own power wins.
PACKAGE_W = {"0201": 0.05, "0402": 0.0625, "0603": 0.1, "0805": 0.125,
             "1206": 0.25, "1210": 0.5, "2010": 0.75, "2512": 1.0}

_RAIL_NAME = re.compile(r"^([+-]?)(\d+)(?:V(\d*)|\.(\d+)V)(?:[_ ].*)?$", re.I)
_VOLTS = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*(k?)V(?:DC)?(?![a-z0-9])", re.I)
_WATTS = re.compile(r"(?<![\w.])(?:(\d+)/(\d+)|(\d+(?:\.\d+)?))\s*(m?)W(?![a-z])",
                    re.I)
_FARADS = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*([pnuµμm])F?(\d*)(?![a-z])", re.I)
_CLASS_TWO = re.compile(r"\b(X[5678][RSTU]|Y5V|Z5U|X7T)\b", re.I)


@dataclass(frozen=True)
class NetVoltage:
    net: str
    #: volts, or `None` where only a ceiling is known
    nominal: float | None
    #: the most it can be, in magnitude and sign; `None` is not known
    worst: float | None
    how: str                     # declared | ground | name | bound | unknown
    evidence: str

    @property
    def exact(self) -> bool:
        return self.how in ("declared", "ground", "name")


def from_name(net: str) -> float | None:
    """`+3V3` -> 3.3, `-12V` -> -12.0, `/PWR/5V_AUX` -> 5.0, `VBAT` -> None."""
    found = _RAIL_NAME.match(net.rstrip("/").rsplit("/", 1)[-1])
    if not found:
        return None
    sign, whole, tenths, decimals = found.groups()
    # `1V8` and `1.8V` are the same rail; a bare `12` is not one.
    value = float(f"{whole}.{tenths or decimals or 0}")
    return -value if sign == "-" else value


def parse_volts(*texts) -> float | None:
    """The voltage rating a part's fields state, e.g. `10uF 25V X5R` -> 25."""
    for text in texts:
        found = _VOLTS.search(str(text or ""))
        if found:
            return float(found[1]) * (1e3 if found[2] else 1.0)
    return None


def parse_watts(*texts) -> float | None:
    for text in texts:
        found = _WATTS.search(str(text or ""))
        if found:
            value = (float(found[1]) / float(found[2]) if found[1]
                     else float(found[3]))
            return value * (1e-3 if found[4] else 1.0)
    return None


def parse_farads(*texts) -> float | None:
    for text in texts:
        found = _FARADS.search(str(text or ""))
        if found:
            scale = {"p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "μ": 1e-6,
                     "m": 1e-3}[found[2].lower()]
            # `4u7` is written with the unit where the point would be
            return float(f"{found[1]}.{found[3]}" if found[3] else found[1]) * scale
    return None


# ---------------------------------------------------------------------------
# Every net
# ---------------------------------------------------------------------------

def solve(schematic: Schematic, net_intent=None) -> dict[str, NetVoltage]:
    """Every net's voltage, with where it came from."""
    grounds = {r.net for r in intent_module.classify_rails(schematic)
               if r.role == "ground"}
    out: dict[str, NetVoltage] = {}
    for net in schematic.nets:
        word = net_intent.find(net.name) if net_intent else None
        if word is not None and word.voltage_v is not None:
            most = (word.voltage_max_v if word.voltage_max_v is not None
                    else word.voltage_v)
            out[net.name] = NetVoltage(
                net.name, word.voltage_v, most, "declared",
                "you declared it" + ("" if word.voltage_max_v is not None else
                                     ", with no maximum, so the nominal is "
                                     "taken as the most"))
        elif net.name in grounds or (not grounds and
                                     intent_module.looks_like_ground(net.name)):
            out[net.name] = NetVoltage(net.name, 0.0, 0.0, "ground", "ground")
        elif from_name(net.name) is not None:
            volts = from_name(net.name)
            out[net.name] = NetVoltage(
                net.name, volts, volts, "name",
                "its name says so; its maximum is not stated anywhere")

    pins_on = {net.name: net.pins for net in schematic.nets}
    feeds: dict[str, set[str]] = {}
    lifted: dict[str, str] = {}
    chips: dict[str, list] = {}
    by_key = {pin.key: net.name for net in schematic.nets for pin in net.pins}
    for component in schematic.components:
        pins = [(p, by_key[p.key]) for p in component.pins if p.key in by_key]
        nets = {name for _, name in pins}
        prefix = reference_prefix(component.reference)
        if len(nets) == 2 and prefix in _CONDUCTS:
            a, b = sorted(nets)
            feeds.setdefault(a, set()).add(b)
            feeds.setdefault(b, set()).add(a)
        elif len(nets) == 2 and prefix == "C":
            continue                          # no direct current through one
        elif prefix not in ("J", "P", "CN", "TP", "H", "MH", "SW", "BT"):
            chips.setdefault(component.reference, []).extend(pins)
            for pin, name in pins:
                if name in out:
                    continue
                if _LIFTED_PIN.match(pin.name) or SWITCH_PIN.match(pin.name):
                    lifted[name] = (f"{pin.key} ({pin.name}) can lift it above "
                                    f"every supply")
    on_chip: dict[str, list[str]] = {}
    for reference, pins in chips.items():
        for pin, name in pins:
            # Neither a supply pin nor a transistor's gate drives its net.
            if pin.type != "power_in" and not (
                    reference_prefix(reference) == "Q" and _GATE_PIN.match(pin.name)):
                on_chip.setdefault(name, []).append(reference)

    # Nets joined by resistors, inductors and beads settle **together**. Bounding
    # them one at a time takes whichever neighbour is known first, and a divider
    # whose bottom resistor goes to ground then reads "at most 0 V".
    groups, placed = [], set(out)
    for net in schematic.nets:
        if net.name in placed:
            continue
        group, todo = {net.name}, [net.name]
        while todo:
            for other in feeds.get(todo.pop(), ()):
                if other not in out and other not in group:
                    group.add(other)
                    todo.append(other)
        placed |= group
        groups.append(sorted(group))

    def supplies(reference: str, group) -> list[tuple[float, str]] | None:
        """What a chip runs from, or `None` while one of them is unsettled."""
        found, typed = [], []
        for pin, name in chips[reference]:
            if name in group:
                continue
            known = out.get(name)
            if known is None:
                if pin.type == "power_in" and name not in lifted:
                    return None
            elif known.worst and pin.type == "power_in":
                typed.append((known.worst, name))
            elif known.worst and known.exact:
                found.append((known.worst, name))
        # A symbol that types its supply pins says what the chip runs from. One
        # that does not is bounded by every known voltage it touches.
        return typed or found

    waiting = groups
    while waiting:
        later = []
        for group in waiting:
            limits, settled = [], True
            if not any(name in lifted for name in group):
                for name in group:
                    limits += [(out[o].worst, f"fed from {o}")
                               for o in feeds.get(name, ()) if o in out
                               and out[o].worst is not None]
                    settled &= not any(o in out and out[o].worst is None
                                       for o in feeds.get(name, ()))
                    for reference in set(on_chip.get(name, ())):
                        running = supplies(reference, group)
                        if not running:
                            settled = False
                            continue
                        volts, source = max(running, key=lambda s: abs(s[0]))
                        limits.append((volts, f"{reference} runs from {source}"))
                # A pull-down is not a source. When ground is all that is known
                # to reach a net that also has a chip pin or a connector on it,
                # whatever drives that pin decides, and "at most 0 V" would have
                # passed a capacitor nobody had judged.
                if limits and not any(volts for volts, _ in limits) and any(
                        reference_prefix(pin.reference) not in _PASSIVE
                        for name in group for pin in pins_on.get(name, ())):
                    settled = False
                if settled and limits:
                    volts, why = max(limits, key=lambda s: abs(s[0]))
                    out.update({name: NetVoltage(name, None, volts, "bound",
                                                 f"at most: {why}")
                                for name in group})
                    continue
            later.append(group)
        if len(later) == len(waiting):
            break
        waiting = later
    for net in schematic.nets:
        out.setdefault(net.name, NetVoltage(
            net.name, None, None, "unknown",
            lifted.get(net.name, "nothing with a known voltage feeds it")))
    return out


def across(a: NetVoltage, b: NetVoltage) -> tuple[float | None, bool]:
    """(the most volts between two nets, whether that is exact and not a bound)."""
    if a.worst is None or b.worst is None:
        return None, False
    if a.exact and b.exact:
        return abs(a.worst - b.worst), True
    # A bounded net is anywhere from 0 to its ceiling, on either side.
    low = min(0.0, a.worst, b.worst)
    return max(0.0, a.worst, b.worst) - low, False


# ---------------------------------------------------------------------------
# The parts
# ---------------------------------------------------------------------------

def _fields(component) -> list[str]:
    """The fields a rating could be in, the ones named for it first."""
    named = [v for k, v in component.properties.items()
             if re.search(r"volt|rating|power", k, re.I)]
    return [*named, component.value, component.description or "",
            *(v for k, v in component.properties.items()
              if k.lower() not in ("reference", "footprint", "datasheet"))]


def two_nets(schematic: Schematic, prefix: str):
    """Every two-net part with this prefix, once, with its nets."""
    by_key = {pin.key: net.name for net in schematic.nets for pin in net.pins}
    seen = set()
    for component in schematic.components:
        if (reference_prefix(component.reference) != prefix
                or component.reference in seen):
            continue
        nets = sorted({by_key[p.key] for p in component.pins if p.key in by_key})
        if len(nets) == 2:
            seen.add(component.reference)
            yield component, nets[0], nets[1]


def _catalogue_ratings(schematic: Schematic) -> dict[str, tuple[float, str]]:
    """{reference: (volts, what the catalogue calls it)} for parts with a code.

    Most people write an orderable part number and no rating: on three boards
    of a hundred capacitors and more, not one value said its voltage and every
    one had a code. A local jlc-trawler catalogue turns the code into the part.
    Without one this is empty, and those parts are listed as not checked.
    """
    from pcbreview import datasheets
    from pcbreview.schematic import LCSC_CODE

    found, seen = {}, {}
    for component in schematic.components:
        code = component.supplier_part
        if (reference_prefix(component.reference) != "C" or not code
                or not LCSC_CODE.match(code)):
            continue
        if code not in seen:
            seen[code] = datasheets.identify(code)
        part = seen[code]
        volts = parse_volts((part.attributes or {}).get("Voltage Rated"),
                            part.description) if part else None
        if volts is not None:
            found[component.reference] = (
                volts, f"{code}: {part.mpn}, {part.description}".strip())
    return found


def _package_watts(component) -> tuple[float | None, str]:
    stated = parse_watts(*_fields(component))
    if stated is not None:
        return stated, "stated on the part"
    for size, watts in PACKAGE_W.items():
        if size in component.footprint.split(":")[-1]:
            return watts, f"usual for {size}"
    return None, ""


def check(schematic: Schematic, net_intent=None) -> list[Finding]:
    """The schematic audit's check `component_voltage`."""
    volts = solve(schematic, net_intent)
    findings: list[Finding] = []
    unrated, blind, judged = [], [], 0
    catalogue = _catalogue_ratings(schematic)

    def finding(severity, score, title, component, nets, exact, detail, **data):
        if not exact and severity in ("critical", "major"):
            severity = "minor"
        findings.append(Finding(
            check="component_voltage", severity=severity, score=score,
            title=title, nets=list(nets),
            detail=detail + [f"{n}: {_say(volts[n])}" for n in nets]
            + ([] if exact else ["this rests on an upper bound and not on a "
                                 "voltage somebody stated, so it is held at "
                                 "minor"]),
            measurement={"part": component.reference, **data},
            basis=("each net's voltage followed through the schematic from the "
                   "supplies; the part's rating read from its own fields"),
            intent_needed=("what these nets reach at worst — declare "
                           "`voltage_v` and `voltage_max_v` on the supplies")))

    for component, a, b in two_nets(schematic, "C"):
        applied, exact = across(volts[a], volts[b])
        rated, known = catalogue.get(component.reference, (None, ""))
        stated = parse_volts(*_fields(component))
        if stated is not None and rated is not None and stated > rated + 1e-9:
            # The part that is bought decides, and the schematic is wrong.
            finding("minor", 1.0, f"{component.reference} says {stated:g} V, and "
                    f"the part it orders is rated {rated:g} V", component,
                    (a, b), True, [f"{component.value}; {known}"],
                    stated_v=stated, rated_v=rated)
        rated = rated if rated is not None else stated
        if rated is None:
            unrated.append(component.reference)
            continue
        if applied is None:
            blind.append(component.reference)
            continue
        judged += 1
        share = applied / rated
        numbers = dict(applied_v=round(applied, 3), rated_v=rated)
        most = "" if exact else "up to "
        if share > 1.0 + 1e-9:
            finding("critical", share, f"{component.reference} is rated "
                    f"{rated:g} V and sees {most}{applied:g} V", component,
                    (a, b), exact, [f"{component.value}"], **numbers)
            continue
        farads = parse_farads(component.value, component.description)
        text = " ".join([*_fields(component), known])
        if farads is None or farads < BIAS_FROM_F or not _CLASS_TWO.search(text):
            continue
        severity, score = _severity(share, BIAS_MINOR, BIAS_MAJOR)
        if severity != "info":
            finding(severity, score, f"{component.reference} sits at {most}"
                    f"{share:.0%} of its rating, where a class II ceramic has "
                    f"lost much of its capacitance", component, (a, b), exact,
                    [f"{component.value}, {rated:g} V, at {most}{applied:g} V",
                     "how much is left depends on the size and the maker: read "
                     "it off the part's own DC-bias curve"], **numbers)

    for component, a, b in two_nets(schematic, "R"):
        ohms = parse_ohms(component.value)
        applied, exact = across(volts[a], volts[b])
        # Both ends must be known, and not only bounded. A bound says how high
        # a net can be. Across a filter resistor it said the whole supply, with
        # nothing left behind it, and on a chip's current-limit pin, which sits
        # at half a volt, it said 0.7 W in a 0402.
        if not exact:
            continue
        # Under an ohm it is a shunt or a link, and the voltage across it is
        # set by the current through it and not by the nets at its ends.
        if ohms is None or ohms < 1.0 or applied is None:
            continue
        rated, source = _package_watts(component)
        if rated is None:
            continue
        judged += 1
        watts = applied ** 2 / ohms
        severity, score = _severity(watts / rated, POWER_MINOR, POWER_MAJOR)
        if severity != "info":
            finding(severity, score, f"{component.reference} dissipates "
                    f"{'' if exact else 'up to '}{watts * 1e3:.0f} mW in a part "
                    f"good for {rated * 1e3:.0f} mW", component, (a, b), exact,
                    [f"{component.value}, {source}"],
                    watts=round(watts, 4), rated_w=rated)

    if unrated or blind:
        findings.append(Finding(
            check="component_voltage", severity="info", score=0.0,
            title=(f"{len(unrated) + len(blind)} capacitor(s) were NOT checked "
                   f"against their voltage"),
            detail=([f"no voltage rating in any field, and no part code the "
                     f"local catalogue knows: "
                     f"{', '.join(unrated)}"] if unrated else [])
            + ([f"on a net whose voltage is not known: {', '.join(blind)}"]
               if blind else []),
            measurement={"unrated": unrated, "unknown_voltage": blind,
                         "judged": judged},
            basis="the parts this check could not judge, listed and not passed",
            intent_needed=("the ratings, in the parts' own fields, and the "
                           "voltage of the supplies that feed the rest")))
    return findings


def _say(v: NetVoltage) -> str:
    if v.worst is None:
        return f"not known — {v.evidence}"
    if v.nominal is None:
        return f"up to {v.worst:g} V — {v.evidence}"
    most = f", {v.worst:g} V at most" if v.worst != v.nominal else ""
    return f"{v.nominal:g} V{most} — {v.evidence}"


#: How many nets of one answer are named before the rest are counted.
NAMED = 12


def text(volts: dict[str, NetVoltage], every: bool = False) -> str:
    """Nets by answer, because a hundred nets are fed from one supply."""
    order = {"declared": 0, "name": 1, "ground": 2, "bound": 3, "unknown": 4}
    same: dict[tuple, list[str]] = {}
    for v in sorted(volts.values(), key=lambda v: (order[v.how], v.net)):
        if not v.net.startswith("unconnected-"):
            same.setdefault((order[v.how], _say(v)), []).append(v.net)
    out = []
    for (_, said), nets in sorted(same.items()):
        more = len(nets) - NAMED if not every and len(nets) > NAMED + 1 else 0
        out.append(f"  {said}: " + ", ".join(nets[:len(nets) - more])
                   + (f" and {more} more (--all)" if more else ""))
    return "\n".join(out)


USAGE = """\
usage: python -m pcbreview.voltages <project | top.kicad_sch> [--all]

Prints the nets of each voltage, nominal and worst, with where it came from
(--all names every one), and then every capacitor and resistor it is too much for. Declare a supply with

  python -m pcbreview.facts <project> --declare "+12V=power,voltage=12,vmax=14.4"
"""


def main(argv: list[str]) -> int:
    from pcbreview import console_utf8, netclass, pipeline
    from pcbreview.schematic import netlist

    console_utf8()
    every = "--all" in argv
    argv = [a for a in argv if a != "--all"]
    if len(argv) != 2 or "--help" in argv or "-h" in argv:
        sys.stderr.write(USAGE)
        return 0 if ("--help" in argv or "-h" in argv) else 2
    path, declared = Path(argv[1]), None
    if path.suffix != ".kicad_sch":
        try:
            project = pipeline.discover(path)
        except pipeline.PipelineError as exc:
            sys.stderr.write(f"{exc}\n")
            return 2
        if project.schematic is None:
            sys.stderr.write("no schematic was found, and a voltage is followed "
                             "through one\n")
            return 1
        path = project.schematic
        declared = (netclass.load_intent(project.netintent)
                    if project.netintent else None)
    schematic = netlist(path)
    print(f"{path.name}: {len(schematic.nets)} nets")
    print(text(solve(schematic, declared), every))
    print()
    for finding in sorted(check(schematic, declared), key=lambda f: f.rank):
        print(finding.report())
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
