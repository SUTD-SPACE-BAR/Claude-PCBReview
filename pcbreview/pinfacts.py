"""What a net is *doing*, read from the pins and parts on it.

Four questions that a net's name does not answer, and that several checks need
answered the same way:

* **which nets switch hard** — a converter's switch node, a half bridge's
  output. They are the loudest copper on a power board, and KiCad had named one
  after a capacitor pad, so a search for "SW" walked past it;
* **which net a gate drive returns to** — the source of the transistor it
  drives. For a high side that is the switch node, not ground;
* **which nets carry power**, for the checks that are about signals;
* **which nets a two-pin part joins.**

Pin names come from the pad, where KiCad puts them when a board is updated from
its schematic, and from the schematic for a pad that has none. So all of it
works on a bare board too, as far as the pads say anything.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from pcbreview import intent as intent_module
from pcbreview.model import Board

#: A converter's switching pin, by the names vendors give it.
#: `PH` takes no digit: `PH0` is a microcontroller's port H, and its crystal pins
#: were once reported as a converter.
SWITCH_PIN = re.compile(
    r"^(PH|(SW|LX|PHASE|SWITCH|VLX|SWN|SW_?NODE)[_ ]?[A-D\d]?)$", re.I)
#: A gate driver's floating return: the far end of a high-side drive.
_FLOATING_RETURN = re.compile(
    r"^(SW|LX|PH|PHASE|HS|VS|SH[A-D\d]?|HSS|VSH?|SRC)[_ ]?[A-D\d]?$", re.I)
#: The high-side drive that returns to it.
_HIGH_GATE = re.compile(
    r"^(HO|HG|GH|UG|UGATE|HGATE|HDRV|DRVH|DH|GATEH|TG|HSG)[_ ]?[A-D\d]?$", re.I)
_GATE = re.compile(r"^(G|GATE)[_ ]?(\d?)$", re.I)
_SOURCE = re.compile(r"^(S|SOURCE|E|EMITTER)[_ ]?(\d?)$", re.I)
_DRAIN = re.compile(r"^(D|DRAIN|C|COLLECTOR)[_ ]?(\d?)$", re.I)

_TWO_PIN = re.compile(r"^(R|C|L|D|FB|F|JP|NT)\d", re.I)


@dataclass(frozen=True)
class SwitchNode:
    net: str
    evidence: str


@dataclass(frozen=True)
class Link:
    """A two-pin part on a net, and the net at its other end."""
    ref: str
    other: str


def pin_names(board: Board, schematic=None) -> dict[str, str]:
    """{"U1.3": "SW"}: the pad's own pin name, else the schematic symbol's."""
    out = {}
    if schematic is not None:
        for component in schematic.components:
            for pin in component.pins:
                out[pin.key] = pin.name
    for pad in board.pads:
        name = getattr(pad, "pin_function", "")
        if name:
            # KiCad writes a repeated name as "SW_3", with the pad's number.
            suffix = f"_{pad.number}"
            out[pad.designator] = (name[:-len(suffix)]
                                   if name.endswith(suffix) else name)
    return {key: name.strip() for key, name in out.items()
            if name and name.strip() not in ("", "~")}


def links(board: Board) -> dict[str, list[Link]]:
    """{net: the two-pin parts on it, each with the net at its far end}."""
    out: dict[str, list[Link]] = {}
    for part in board.footprints:
        nets = {pad.net_name for pad in part.pads if pad.net_name}
        if len(nets) != 2 or not _TWO_PIN.match(part.ref):
            continue
        a, b = sorted(nets)
        out.setdefault(a, []).append(Link(part.ref, b))
        out.setdefault(b, []).append(Link(part.ref, a))
    return out


def _is_ground(net: str, grounds) -> bool:
    return net in grounds if grounds else intent_module.looks_like_ground(net)


#: How motor drivers name their pins: (what one of them needs, its outputs).
#: Always more than one pin, because `OUT` alone is also a regulator's.
_BRIDGES = (
    (("FI", "BI"), re.compile(r"^[FB]O$")),
    (("IN", "INH"), re.compile(r"^OUT$")),
    (("IN1", "IN2"), re.compile(r"^(OUT[12AB]|[AB]OUT)$")),
    (("AIN1", "BIN1"), re.compile(r"^[AB](OUT|O)[12]?$")),
    (("AIN", "BIN"), re.compile(r"^([AB]OUT|OUT[AB])$")),
    (("PH", "EN"), re.compile(r"^OUT[12AB]$")),
)
_MOTOR_SUPPLY = re.compile(r"^(V(M|MOT|MM|BB|S|CC|IN|BAT|DD)|PVDD|VMA|VMB)\d?$", re.I)


def _bridge_outputs(pins) -> list[tuple[str, str, str]]:
    """The outputs of a motor driver, by the pattern of all its pin names."""
    names = {name.upper().strip("~{}") for name, _, _ in pins}
    if not any(_MOTOR_SUPPLY.match(n) for n in names):
        return []
    for needs, output in _BRIDGES:
        if set(needs) <= names:
            found = [p for p in pins if output.match(p[0].upper())]
            if found:
                return found
    return []


def switch_nodes(board: Board, schematic=None, grounds=(), declared=None
                 ) -> dict[str, SwitchNode]:
    """Every net that swings by a whole supply, and how it was recognised.

    In order: the user's own word (`kind: switching`, or `kind: quiet` to say
    it is not), a converter's switch pin, a motor driver's outputs, the floating
    return of a high-side
    gate drive, an inductor and a catch diode with no capacitor, and the middle
    of a half bridge — the source of one transistor on the drain of another.
    That last shape is
    also a load switch feeding a transistor, so it does not count when the net
    has a capacitor straight to ground: a rail has one, a switching node
    cannot.
    """
    names = pin_names(board, schematic)
    out: dict[str, SwitchNode] = {}
    sources: dict[str, set] = {}
    drains: dict[str, set] = {}
    for pad in board.pads:
        name, net = names.get(pad.designator, ""), pad.net_name
        if not net or _is_ground(net, grounds):
            continue
        if (SWITCH_PIN.match(name) and net not in out
                and not pad.ref.upper().startswith("SW")):
            out[net] = SwitchNode(net, f"{pad.designator} is a switch pin "
                                       f"({name})")
        if pad.ref.upper().startswith("Q"):
            if _SOURCE.match(name):
                sources.setdefault(net, set()).add(pad.ref)
            elif _DRAIN.match(name):
                drains.setdefault(net, set()).add(pad.ref)
    for ref, pins in _by_part(names, board).items():
        if ref.upper().startswith(("U", "IC")):
            for name, designator, net in _bridge_outputs(pins):
                if net not in out and not _is_ground(net, grounds):
                    out[net] = SwitchNode(
                        net, f"{designator} is a motor driver's output ({name})")
    for drive, back in _drives(names, board).items():
        for net, why in back.items():
            if net not in out and not _is_ground(net, grounds):
                out[net] = SwitchNode(net, why)
    joined = links(board)
    # A buck whose switch pin is called `OUT` still has an inductor and a catch
    # diode on it, and no capacitor: that is the shape of the node itself.
    for net, found in sorted(joined.items()):
        coil = [l.ref for l in found if re.match(r"L\d", l.ref)]
        diode = [l.ref for l in found if l.ref.upper().startswith("D")
                 and _is_ground(l.other, grounds)]
        if (net not in out and coil and diode and not _is_ground(net, grounds)
                and not any(l.ref.upper().startswith("C")
                            and _is_ground(l.other, grounds) for l in found)):
            out[net] = SwitchNode(net, f"{coil[0]} and the catch diode "
                                       f"{diode[0]} meet on it, with no "
                                       f"capacitor to ground")
    for net in sorted(set(sources) & set(drains)):
        upper, lower = sorted(sources[net]), sorted(drains[net])
        smoothed = any(link.ref.upper().startswith("C")
                       and _is_ground(link.other, grounds)
                       for link in joined.get(net, ()))
        if net not in out and set(upper) != set(lower) and not smoothed:
            out[net] = SwitchNode(net, f"the source of {', '.join(upper)} meets "
                                       f"the drain of {', '.join(lower)}: the "
                                       f"middle of a half bridge")
    for name in sorted(n.name for n in board.nets.values() if n.name):
        word = declared.find(name) if declared else None
        if word is None or not word.kind:
            continue
        if word.kind.lower() == "switching":
            out[name] = SwitchNode(name, "you declared it as switching")
        elif word.kind.lower() == "quiet":
            out.pop(name, None)
    return out


def _by_part(names: dict[str, str], board: Board) -> dict[str, list]:
    """{ref: [(pin name, designator, net)]} for every named pin on a net."""
    out: dict[str, list] = {}
    for pad in board.pads:
        if pad.net_name and pad.designator in names:
            out.setdefault(pad.ref, []).append(
                (names[pad.designator], pad.designator, pad.net_name))
    return out


def _drives(names: dict[str, str], board: Board) -> dict[str, dict[str, str]]:
    """{high-side drive net: {its floating return: why}}, from driver pins."""
    out: dict[str, dict[str, str]] = {}
    for ref, pins in _by_part(names, board).items():
        if ref.upper().startswith("Q"):
            continue
        floating = [p for p in pins if _FLOATING_RETURN.match(p[0])]
        for name, drive, net in pins:
            if not _HIGH_GATE.match(name) or not floating:
                continue
            index = name[-1] if name[-1].isdigit() else ""
            back_name, back_pin, back = next(
                (f for f in floating if f[0].endswith(index)), floating[0])
            if back != net:
                out.setdefault(net, {})[back] = (
                    f"{drive} ({name}) is a high-side drive and {back_pin} "
                    f"({back_name}) its return")
    return out


def shunted_grounds(board: Board, grounds) -> set[str]:
    """Nets that reach ground through a shunt of 1 ohm or less.

    The low side of a bridge above its current shunt is that bridge's own
    ground. It is within millivolts of board ground, its chip and the parts that
    set it up return to it, and drawn beside them it looks like a power plane.
    """
    from pcbreview.sense import parse_ohms

    value = {part.ref: part.value for part in board.footprints}
    out = set()
    for net, found in links(board).items():
        if _is_ground(net, grounds):
            continue
        for link in found:
            if link.ref.upper().startswith("R") and _is_ground(link.other, grounds):
                ohms = parse_ohms(value.get(link.ref))
                if ohms is not None and 0 < ohms <= 1.0:
                    out.add(net)
    return out


def gate_returns(board: Board, schematic=None) -> dict[str, dict[str, str]]:
    """{gate net: {net its current returns to: why}}.

    A gate is a capacitor between gate and source, so the current that charges
    it comes back out of the **source**. Under a high side that is the switch
    node. The reference-plane checks took ground as everybody's return and
    called a gate track over its own switch-node pour a major fault.
    """
    names = pin_names(board, schematic)
    out = _drives(names, board)
    for ref, pins in _by_part(names, board).items():
        if not ref.upper().startswith("Q"):
            continue
        for name, gate, net in pins:
            match = _GATE.match(name)
            if not match:
                continue
            for other, source, back in pins:
                found = _SOURCE.match(other)
                if found and back != net and (
                        not match[2] or match[2] == found[2]):
                    out.setdefault(net, {})[back] = (
                        f"{gate} is the gate, {source} the source")
    # The drive reaches the gate through a series resistor more often than not,
    # and the copper on the driver's side of it returns to the same place.
    for net, found in list(links(board).items()):
        for link in found:
            if link.ref.upper().startswith("R") and link.other in out:
                back = {n: why for n, why in out[link.other].items() if n != net}
                for name, why in back.items():
                    out.setdefault(net, {}).setdefault(
                        name, f"{why}, through {link.ref}")
    return out


_SUPPLY_NAME = re.compile(
    r"^([+-]\d.*|[+-]?\d+(\.\d+)?V\d*([_ ].*)?|\+?V(CC|DD|BAT|BUS|IN|OUT|SYS|EE|AA)"
    r"(A|D|IO)?\d*|[APD]VDD\d*|\+?V\d+V?\d*)$", re.I)


def looks_like_supply(net: str) -> bool:
    """A supply by its name alone. The fallback for a board with no schematic."""
    return bool(_SUPPLY_NAME.match(net.rstrip("/").rsplit("/", 1)[-1]))


def power_nets(board: Board, rails=(), grounds=(), declared=None,
               names: bool = False) -> dict[str, str]:
    """{net: why} for nets that carry power rather than a signal.

    Rails, grounds, what the user declared, and **any net with a pour of its
    own**: a motor output or a battery path is poured because it carries
    current, whatever it is called. Track width is deliberately not evidence
    here. A 50 ohm antenna feed is as wide as a small rail, and the checks this
    scopes are the ones that antenna needs. For the same reason a poured net
    that a pin or a name calls a bus, a clock or an antenna stays a signal: a
    matching network is often drawn as small pours.

    `names` also accepts a supply's name, for a board with no schematic. A net
    the user declared a `protocol` is never in the answer.
    """
    from pcbreview.netclass import _protocol_from_name, _protocol_from_pins
    from pcbreview.schematic import PinRef

    pins: dict[str, list] = {}
    called = pin_names(board)
    for pad in board.pads:
        if pad.net_name and called.get(pad.designator):
            pins.setdefault(pad.net_name, []).append(
                PinRef(pad.ref, pad.number, called[pad.designator], "", 0))

    def is_signal(net):
        found = (_protocol_from_pins(pins.get(net, ()))
                 or _protocol_from_name(net))
        # `pwm` is in there for a servo's control line, and its words are also
        # what people call a motor's own output.
        return found is not None and found[0] != "pwm"

    out = {net: "a ground net" for net in grounds}
    out.update({net: "a supply rail" for net in rails if net not in out})
    for zone in board.zones:
        if (zone.net_name and not zone.is_rule_area and zone.net_name not in out
                and not is_signal(zone.net_name)):
            out[zone.net_name] = "it has a pour of its own"
    for net in (n.name for n in board.nets.values() if n.name):
        if names and net not in out:
            if intent_module.looks_like_ground(net):
                out[net] = "its name is a ground's"
            elif looks_like_supply(net):
                out[net] = "its name is a supply's"
        word = declared.find(net) if declared else None
        if word is not None and word.net_class == "power":
            out[net] = "you declared it power"
        elif word is not None and word.net_class == "protocol":
            out.pop(net, None)
    return out
