"""How wrong does a current-sense chip read because of where it taps the shunt?

    python -m pcbreview.sense <project | board> [--shunt R1 ...]

`placement.check_kelvin_sense` measured how *far* a tap is from its shunt. It
called one layout **major** because a sense line meets the net 8 mm from the
shunt, and the real error there is 0.15 %: hardly any current flows in that
copper. An older layout of the same shunt was closer and read 1.3 % wrong. The
distance is not the question. The voltage is.

The solve
---------
The chip reads the shunt plus whatever load current drops between each tap and
the shunt's own pad. That drop is `I x R`, and the shunt's own signal is
`I x R_shunt`, so **the error in per cent does not depend on the current**, and
only the shunt's value is needed.

`R` for one side is a transfer resistance: the voltage between the tap and the
shunt's pad when 1 A flows from the *load* to the shunt. By reciprocity it is
the voltage between the load and the shunt's pad when 1 A flows from the *tap*
to the shunt. Solved that way round, one `dcflow` solve gives the answer for
every place the load might connect, at the cost of one.

Where the load connects
-----------------------
A power-path manifest says it, and is used when it names the net. Without one,
every part on the net that could carry the load is tried — not capacitors, not
test points, not a resistor above an ohm — and **the worst is reported**, by
name. So an undeclared board gets an upper bound, never a lucky guess.
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass, field

from pcbreview import dcflow
from pcbreview.model import Board

#: Reporting thresholds, in per cent of the reading. Judgement calls: 1% is
#: what an ordinary shunt and amplifier are good to, so an error under it is
#: lost in the parts; at 5% a protection trip acts at the wrong current.
ERROR_MINOR_PCT = 1.0
ERROR_MAJOR_PCT = 5.0

#: Finer than `dcflow`'s default, because the copper that matters is the
#: millimetre around one pad.
CELL_MM = 0.05
#: Under a low-side shunt one of the two nets is the whole ground plane. At this
#: many cells a 100 x 80 mm board with three ground layers takes 1.4 s and reads
#: 8% over what five times as many give in 12 s. A coarse grid only overstates
#: resistance, so the error it adds is on the safe side; the pitch is reported.
MAX_CELLS = 300_000

#: A resistor above this cannot be how a load current reaches a shunt.
LOAD_MAX_OHM = 1.0
_NEVER_A_LOAD = re.compile(r"^(C|TP|H|MH|FID|JP|FB)\d", re.I)

_MILLI = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*m\s*(?:R|Ω|Ω|ohms?)?(?![a-z\d])", re.I)
_MICRO = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*(?:u|µ|μ)\s*(?:R|Ω|Ω|ohms?)(?![a-z])", re.I)
_LETTER = re.compile(r"(?<![\w.])(\d*)([RmL])(\d+)(?![\w])")
_PLAIN = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s*([kM]?)\s*(?:R|Ω|Ω|ohms?)?(?![\w.%])")


class SenseError(Exception):
    """Raised when a reading error cannot be computed, and says why."""


def parse_ohms(text: str | None) -> float | None:
    """A resistor's value as people write it, in ohms, or `None`.

    `5mR`, `20 mΩ`, `0.005`, `R005`, `4m7`, `0R02 1%`, `10k`. The first thing
    that reads as a resistance wins; a tolerance, a power and a package do not.
    """
    if not text:
        return None
    text = str(text).strip()
    match = _MICRO.search(text)
    if match:
        return float(match[1]) * 1e-6
    match = _LETTER.search(text)
    if match:
        whole, letter, part = match.groups()
        value = float(f"{whole or 0}.{part}")
        return value * (1.0 if letter == "R" else 1e-3)
    match = _MILLI.search(text)
    # `10M` is ten megohms and `10m` ten milliohms: only case tells them apart.
    if match and "M" not in match[0]:
        return float(match[1]) * 1e-3
    match = _PLAIN.search(text)
    if match:
        return float(match[1]) * {"": 1.0, "k": 1e3, "M": 1e6}[match[2]]
    return None


@dataclass
class Tap:
    """One side of a sense pair: where it joins, and what it should join."""
    net: str
    sense_pin: str
    #: the pad where the sense path meets the shunt's net
    tap_pad: str
    shunt_pad: str


@dataclass
class SideError:
    tap: Tap
    #: transfer resistance, tap against shunt pad, for the worst load place
    ohm: float
    load: str
    #: every load place that was tried -> its transfer resistance
    tried: dict[str, float] = field(default_factory=dict)
    declared: bool = False
    cell_mm: float = CELL_MM


@dataclass
class ReadingError:
    shunt: str
    shunt_ohm: float
    sides: list[SideError]

    @property
    def percent(self) -> float:
        """How much too high the chip reads. Never negative: copper adds."""
        return 100.0 * sum(s.ohm for s in self.sides) / self.shunt_ohm

    def trip_at(self, amps: float) -> float:
        """The current a trip set to `amps` really acts at."""
        return amps / (1.0 + self.percent / 100.0)


def load_places(board: Board, tap: Tap, shunt: str, skip=()) -> list[str]:
    """Every part on the shunt's net that the load current could go through."""
    area: dict[str, float] = {}
    values = {f.ref: f.value for f in board.footprints}
    for pad in board.pads_on_net(tap.net):
        ref = pad.ref
        if ref == shunt or ref in skip or _NEVER_A_LOAD.match(ref):
            continue
        if ref.upper().startswith("R"):
            ohms = parse_ohms(values.get(ref))
            if ohms is None or ohms > LOAD_MAX_OHM:
                continue
        area[ref] = area.get(ref, 0.0) + pad.copper.area
    return sorted(area, key=lambda r: (-area[r], r))


def side_error(board: Board, tap: Tap, shunt: str, skip=(), declared=None,
               cell_mm: float = CELL_MM) -> SideError:
    """The transfer resistance on one side, for the worst place of the load.

    `declared` is a list of pad lists from a power-path manifest: where the
    current really enters or leaves this net.
    """
    places = ([(", ".join(pads), list(pads)) for pads in declared] if declared
              else [(ref, [ref]) for ref in load_places(board, tap, shunt, skip)])
    if not places:
        raise SenseError(f"nothing on {tap.net} could carry the load current, "
                         f"so there is no current to compute a drop from")
    if tap.tap_pad == tap.shunt_pad:
        return SideError(tap, 0.0, places[0][0], {n: 0.0 for n, _ in places},
                         bool(declared))
    apart: list[str] = []
    while True:
        sinks = [([tap.shunt_pad], 1.0)] + [(pads, 0.0) for _, pads in places]
        try:
            solved = dcflow.solve_path(board, tap.net, [tap.tap_pad], sinks,
                                       cell_mm=cell_mm, max_cells=MAX_CELLS)
            break
        except dcflow.NotJoined as exc:
            gone = {int(n.removeprefix("sink")) for n in exc.terminals}
            if 1 in gone:
                raise SenseError(f"{tap.tap_pad} is not joined to "
                                 f"{tap.shunt_pad} by copper") from exc
            apart += [places[k - 2][0] for k in sorted(gone)]
            places = [p for k, p in enumerate(places, start=2) if k not in gone]
            if not places:
                raise SenseError(f"nothing that could carry the load is joined "
                                 f"to {tap.shunt_pad} by copper (tried "
                                 f"{', '.join(apart)})") from exc
        except (dcflow.FlowError, KeyError) as exc:
            raise SenseError(str(exc)) from exc
    # V(load) - V(shunt pad) for 1 A from the tap to the shunt, which is
    # V(tap) - V(shunt pad) for 1 A from the load to the shunt.
    whole = solved.drop_v["sink1"]
    tried = {name: max(0.0, whole - solved.drop_v[f"sink{k}"])
             for k, (name, _) in enumerate(places, start=2)}
    worst = max(tried, key=lambda n: tried[n])
    return SideError(tap, tried[worst], worst, tried, bool(declared),
                     solved.cell_mm)


def reading_error(board: Board, shunt: str, shunt_ohm: float, taps: list[Tap],
                  skip=(), paths=(), cell_mm: float = CELL_MM) -> ReadingError:
    """Both sides of one shunt. `paths` is a power-path manifest's paths."""
    if board.stackup is None:
        raise SenseError("no stackup is bound, so copper has no thickness")
    if shunt_ohm <= 0:
        raise SenseError(f"{shunt} is {shunt_ohm:g} ohm")
    sides = []
    for tap in taps:
        ends = [pads for path in paths if path.net == tap.net
                for pads in (path.source, *(s.pads for s in path.sinks))
                if not any(p.split(".")[0] == shunt for p in pads)]
        sides.append(side_error(board, tap, shunt, skip, ends or None, cell_mm))
    return ReadingError(shunt, shunt_ohm, sides)


USAGE = """\
usage: python -m pcbreview.sense <project | board.kicad_pcb> [--amps A]

Finds every current-sense amplifier in the project, its shunt and its taps, and
prints how much too high each one reads because of the copper between them. The
review reports the same number as check `kelvin_sense`.

  --amps A    also say at what current a trip set to A really acts
"""


def main(argv: list[str]) -> int:
    from pcbreview import console_utf8, pipeline, placement, powerpaths, probe
    from pcbreview.schematic import netlist

    console_utf8()
    if len(argv) < 2 or "--help" in argv or "-h" in argv:
        sys.stderr.write(USAGE)
        return 0 if ("--help" in argv or "-h" in argv) else 2
    amps = None
    rest = argv[1:]
    if "--amps" in rest:
        at = rest.index("--amps")
        try:
            amps = float(rest[at + 1])
        except (IndexError, ValueError):
            sys.stderr.write("--amps needs a number\n")
            return 2
        del rest[at:at + 2]
    try:
        project = pipeline.discover(rest[0])
    except pipeline.PipelineError as exc:
        sys.stderr.write(f"{exc}\n")
        return 2
    if project.schematic is None or project.stackup is None:
        sys.stderr.write("this needs the schematic, to find the shunt, and the "
                         "fabrication stackup, for the copper's thickness\n")
        return 1
    board = probe.load(project.board, project.stackup)
    paths = (powerpaths.load(project.powerpaths).paths
             if project.powerpaths else ())
    context = placement.build_context(board, netlist(project.schematic))
    context.power_paths = paths
    found = placement.check_kelvin_sense(context)
    if not found:
        print("no current-sense input was found on this board")
    for finding in found:
        print(finding.report())
        percent = finding.measurement.get("error_pct")
        if amps and percent is not None:
            print(f"             a trip set to {amps:g} A acts at "
                  f"{amps / (1 + percent / 100):.3g} A")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
