"""Will this line ring, and does it need its series resistor?

    python -m pcbreview.ringing <project | board> --net /CLK --driver U1.29 \\
        --load U2.15=7 --load U3.15=7 --freq 8 --edge 5.2 [--series 0 --series 33]

*"There is no room for the series resistor; do I need it?"* and *"does a slower
pin setting cost me sample rate?"* An impedance answers neither. This takes the
net **as routed** — every branch, via and T-junction — cuts it into short pieces
of inductance and capacitance, drives it with the pin's real edge, and reports
what each input sees:

* the peak and the undershoot, against the chip's absolute limits;
* whether the input reads high, falls back and reads high again: a **double
  clock**, which no amount of averaging hides;
* how long it reads high and low, which is what a sampling chip needs.

Each piece of track has its own impedance and speed, from the same field solve
`impedance` uses, so a layer change or a neck is in the answer. `--z0` replaces
all of them by one number, for a board with no stackup.

**Every edge is run twice**, at the datasheet's figure and at 40% of it. A
datasheet gives the slowest edge a pin may have; a fast chip on a cold day rings
more, and that is the one that fails in the field.

Not modelled: losses, coupling to other nets, and a driver whose resistance
changes while it switches. Losses would only make it ring less.

Checked against the bounce diagram: an open line's first peak is
``2 V Z0 / (Z0 + R)`` within 1%, and a matched line stays flat within 1.5%.
"""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass, field

import numpy as np

from pcbreview.intent import looks_like_ground
from pcbreview.model import Board

#: How near an end must be to a via's centre, or to the middle of another
#: track, to be joined to it.
VIA_REACH_MM = 0.25
JOIN_MM = 0.12
#: Longest piece. At 6 ps/mm and a 0.3 ns edge, 1 mm is a fiftieth of the edge.
CELL_MM = 1.0
FAST_CHIP = 0.4
#: Shortest ramp simulated. Under this the pieces stop being short.
MIN_RAMP_S = 0.3e-9
DEFAULT_DELAY_S_MM = 6.3e-12
PIN_C = 5e-12
#: Overshoot past the rails a CMOS input's absolute maximum usually allows.
RAIL_MARGIN_V = 0.3


class RingingError(Exception):
    """Raised when a line cannot be simulated, and says which part is missing."""


@dataclass
class Tree:
    """The routed copper as nodes and short pieces."""
    nodes: int
    #: (node, node, mm, ohm, s per mm)
    pieces: list[tuple[int, int, float, float, float]]
    #: pad designator -> node
    pads: dict[str, int]
    #: pads with nothing routed to them
    loose: list[str] = field(default_factory=list)

    @property
    def length_mm(self) -> float:
        return sum(p[2] for p in self.pieces)


@dataclass
class Seen:
    """What one input sees over a cycle."""
    peak_v: float
    lowest_v: float
    #: the lowest it falls back to once it has risen and turned, before the
    #: driver lets go. A clean edge that never turns gives where it settled.
    after_high_v: float
    high_ns: float
    low_ns: float
    double_clock: bool
    reads_high: bool


def line_constants(board: Board, net: str, grounds) -> dict:
    """{(layer, width): (ohm, s/mm)} for one net, by length-weighted average."""
    from pcbreview import routed

    if board.stackup is None:
        raise RingingError("no stackup is bound, so no impedance can be "
                           "solved; give --z0")
    solved = routed.analyse_net(board, net, grounds)
    sums: dict[tuple, list] = {}
    for s in solved.segments:
        row = sums.setdefault((s.layer, round(s.width_mm, 2)), [0.0, 0.0, 0.0])
        row[0] += s.length_mm
        row[1] += s.length_mm * s.z_ohm
        row[2] += s.length_mm * math.sqrt(s.epsilon_eff) / 299_792_458_000.0
    return {key: (z / mm, delay / mm) for key, (mm, z, delay) in sums.items()}


def tree(board: Board, nets: list[str], constants=None, z0: float = 52.0,
         delay: float = DEFAULT_DELAY_S_MM, cell_mm: float = CELL_MM) -> Tree:
    """Cut the routed nets into pieces, joined at ends, vias, pads and tees.

    `constants` is `line_constants`' answer, merged over the nets; a piece it
    does not cover gets `z0` and `delay`.
    """
    constants = constants or {}
    tracks = [t for n in nets for t in board.tracks_on_net(n)]
    vias = [v for n in nets for v in board.vias_on_net(n)]
    pads = [p for n in nets for p in board.pads_on_net(n)]
    ends = [(t.layer, *p) for t in tracks for p in (t.start, t.end)]
    ends += [(layer, *v.pos) for v in vias for layer in v.layers]
    ends += [(layer, *p.pos) for p in pads for layer in p.copper_layers]

    ids: dict[tuple, int] = {}

    def node(layer, x, y):
        return ids.setdefault((layer, round(x, 2), round(y, 2)), len(ids))

    raw = []
    for track in tracks:
        # An arc is its chords here; the length is taken from the track itself.
        points = list(track.centreline.coords)
        chords = sum(math.dist(a, b) for a, b in zip(points, points[1:]))
        if chords < 1e-3:
            continue
        stretch = track.length_mm / chords
        ohm, per_mm = constants.get((track.layer, round(track.width_mm, 2)),
                                    (z0, delay))
        for (x0, y0), (x1, y1) in zip(points, points[1:]):
            length = math.dist((x0, y0), (x1, y1))
            if length < 1e-6:
                continue
            # Another branch may leave from the middle of this one.
            cuts = {0.0, length}
            for layer, x, y in ends:
                if layer != track.layer:
                    continue
                along = ((x - x0) * (x1 - x0) + (y - y0) * (y1 - y0)) / length
                off = abs((x - x0) * (y1 - y0) - (y - y0) * (x1 - x0)) / length
                if off < JOIN_MM and 0.05 < along < length - 0.05:
                    cuts.add(along)
            for a, b in zip(sorted(cuts), sorted(cuts)[1:]):
                count = max(1, round((b - a) / cell_mm))
                at = [node(track.layer, x0 + (x1 - x0) * s / length,
                           y0 + (y1 - y0) * s / length)
                      for s in np.linspace(a, b, count + 1)]
                raw += [(p, q, (b - a) / count * stretch, ohm, per_mm)
                        for p, q in zip(at, at[1:])]

    parent = list(range(len(ids)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def join(group):
        for i in group[1:]:
            parent[find(i)] = find(group[0])

    for via in vias:
        join([i for (_, x, y), i in ids.items()
              if math.dist((x, y), via.pos) < VIA_REACH_MM])
    where, loose = {}, []
    for pad in pads:
        reach = max(pad.size_mm) / 2 + 0.05
        group = [i for (layer, x, y), i in ids.items()
                 if layer in pad.copper_layers
                 and math.dist((x, y), pad.pos) < reach]
        # A via in the pad brings a track from another layer, and then no track
        # on the pad's own layer reaches it at all.
        for via in vias:
            if (set(via.layers) & set(pad.copper_layers)
                    and math.dist(via.pos, pad.pos) < reach + max(
                        via.width_by_layer.values()) / 2
                    and via.pad_on(pad.copper_layers[0]).intersects(pad.copper)):
                group += [i for (_, x, y), i in ids.items()
                          if math.dist((x, y), via.pos) < VIA_REACH_MM]
        if group:
            join(group)
            where[pad.designator] = group[0]
        else:
            loose.append(pad.designator)
    roots = {r: k for k, r in enumerate(sorted({find(i) for i in ids.values()}))}
    return Tree(len(roots),
                [(roots[find(a)], roots[find(b)], *rest)
                 for a, b, *rest in raw if find(a) != find(b)],
                {name: roots[find(i)] for name, i in where.items()}, loose)


def _reached(net: Tree, start: int, links) -> set[int]:
    beside: dict[int, set] = {}
    for a, b, *_ in [*net.pieces, *links]:
        beside.setdefault(a, set()).add(b)
        beside.setdefault(b, set()).add(a)
    seen, todo = {start}, [start]
    while todo:
        for other in beside.get(todo.pop(), ()):
            if other not in seen:
                seen.add(other)
                todo.append(other)
    return seen


def simulate(net: Tree, driver: int, loads: dict[int, float], *, freq: float,
             ramp: float, r_out: float, vdd: float = 3.3, links=(),
             pin_c: float = PIN_C, cycles: float = 1.5,
             dt_max: float = 1.2e-12) -> tuple[np.ndarray, dict[int, np.ndarray]]:
    """Leapfrog over the pieces. Returns times and each load's voltage.

    `loads` is {node: farad}; `links` is [(node, node, ohm)], a resistor
    between two of the nets. Times in seconds.
    """
    a, b, mm, z, delay = (np.array(c) for c in zip(*net.pieces))
    a, b = a.astype(int), b.astype(int)
    c = np.zeros(net.nodes)
    each = delay / z * mm
    np.add.at(c, a, each / 2)
    np.add.at(c, b, each / 2)
    c[driver] += pin_c
    for node, farad in loads.items():
        c[node] += farad
    for p, q, _ in links:
        c[p] += 0.4e-12              # the pads of the resistor
        c[q] += 0.4e-12
    c[c == 0] = 1e-12
    l = z * delay * mm
    dt = min(max(0.35 * math.sqrt(l.min() * c.min()), 0.15e-12), dt_max)
    # A sliver of track would force the step down for the whole line, so its
    # inductance is held at what this step can carry. It is a sliver.
    l = np.maximum(l, (2.2 * dt) ** 2 / c.min())
    # Hundreds of thousands of steps, so everything that can be fixed is.
    kick, lift = dt / l, dt / c
    gain = dt / (c[driver] * r_out)
    steps = int(cycles / freq / dt)
    every = 20
    v, i = np.zeros(net.nodes), np.zeros(len(mm))
    watched = np.array(sorted(loads))
    kept = np.zeros((steps // every + 1, len(watched)))
    resist = [(p, q, dt / ohm / c[p], dt / ohm / c[q]) for p, q, ohm in links]
    for s in range(steps):
        phase = s * dt * freq % 1
        source = vdd * (min(1.0, phase / freq / ramp) if phase < 0.5
                        else max(0.0, 1 - (phase - 0.5) / freq / ramp))
        i += kick * (v[a] - v[b])
        into = (np.bincount(b, i, net.nodes) - np.bincount(a, i, net.nodes))
        at_pin = (v[driver] + lift[driver] * into[driver] + gain * source) / (1 + gain)
        v += lift * into
        v[driver] = at_pin
        for p, q, gp, gq in resist:
            across = v[p] - v[q]
            v[p] -= gp * across
            v[q] += gq * across
        if s % every == 0:
            kept[s // every] = v[watched]
    times = np.arange(len(kept)) * every * dt
    return times, {int(n): kept[:, k] for k, n in enumerate(watched)}


def judge(t: np.ndarray, v: np.ndarray, freq: float, vdd: float,
          high: float = 0.7, low: float = 0.3) -> Seen:
    """What an input with these thresholds makes of the waveform."""
    first = t < 1 / freq
    up = v > high * vdd
    dt = t[1] - t[0]
    fall = int(np.searchsorted(t, 0.5 / freq))
    rise = int(np.argmax(up))
    reads = bool(up.any()) and rise < fall
    after = 0.0
    if reads:
        # From the first turn, not from the crossing: the sample where it
        # crossed is by definition at the threshold and says nothing.
        held = v[rise:fall]
        turns = np.flatnonzero(np.diff(held) < 0)
        after = float(held[turns[0]:].min()) if len(turns) else float(held[-1])
    return Seen(
        float(v.max()), float(v[t < 1.45 / freq].min()), after,
        float((up & first).sum() * dt * 1e9),
        float(((v < low * vdd) & first & (t > 0.5 / freq)).sum() * dt * 1e9),
        double_clock=reads and after < low * vdd, reads_high=reads)


@dataclass
class Case:
    """One run: an edge, a chip, a series resistor, and what each load saw."""
    edge_ns: float
    share: float
    series_ohm: float
    seen: dict[str, Seen]


def run(board: Board, nets, driver: str, loads: dict[str, float], freq_mhz: float,
        edges_ns, *, series=(0.0,), r_out: float = 25.0, vdd: float = 3.3,
        z0: float | None = None, links=(), high: float = 0.7, low: float = 0.3,
        ) -> tuple[Tree, list[Case]]:
    """Every edge, at the datasheet's figure and a fast chip's, times every
    series resistor. `loads` is {pad: pF}; `links` is [(pad, pad, ohm)]."""
    names = {n.name for n in board.nets.values()}
    unknown = [n for n in nets if n not in names]
    if unknown:
        raise RingingError(f"no net called {', '.join(unknown)} on this board")
    constants = {}
    if z0 is None:
        grounds = {n for n in names if looks_like_ground(n)}
        for net in nets:
            constants.update(line_constants(board, net, grounds))
    routed_tree = tree(board, list(nets), constants, z0 or 52.0)
    wanted = [driver, *loads, *(p for a, b, _ in links for p in (a, b))]
    missing = [p for p in wanted if p not in routed_tree.pads]
    if missing:
        raise RingingError(
            f"not on the routed copper: {', '.join(missing)}. Routed pads: "
            f"{', '.join(sorted(routed_tree.pads)) or 'none'}")
    joined = [(routed_tree.pads[a], routed_tree.pads[b], ohm)
              for a, b, ohm in links]
    reached = _reached(routed_tree, routed_tree.pads[driver], joined)
    apart = [p for p in loads if routed_tree.pads[p] not in reached]
    if apart:
        raise RingingError(f"{', '.join(apart)} is not joined to {driver} by "
                           f"tracks and vias; a pour is not followed")
    freq = freq_mhz * 1e6
    at = {routed_tree.pads[p]: pf * 1e-12 for p, pf in loads.items()}
    cases = []
    for edge in edges_ns:
        for share in (1.0, FAST_CHIP):
            for ohm in series:
                t, volts = simulate(
                    routed_tree, routed_tree.pads[driver], at, freq=freq,
                    # 10-90% is eight tenths of a straight ramp
                    ramp=max(MIN_RAMP_S, edge * share * 1e-9 / 0.8),
                    r_out=r_out + ohm, vdd=vdd, links=joined)
                cases.append(Case(edge, share, ohm, {
                    p: judge(t, volts[routed_tree.pads[p]], freq, vdd, high, low)
                    for p in loads}))
    return routed_tree, cases


def text(routed_tree: Tree, cases: list[Case], freq_mhz: float, vdd: float,
         high: float = 0.7, low: float = 0.3) -> str:
    ohms = [p[3] for p in routed_tree.pieces]
    out = [f"{routed_tree.length_mm:.0f} mm of track in {routed_tree.nodes} "
           f"nodes, {min(ohms):.0f}-{max(ohms):.0f} ohm, one cycle "
           f"{1e3 / freq_mhz:.1f} ns",
           f"reads high above {high * vdd:.2f} V, low below {low * vdd:.2f} V"]
    for case in cases:
        chip = "datasheet edge" if case.share == 1 else "fast chip"
        out.append(f"edge {case.edge_ns * case.share:.2g} ns ({chip}), "
                   f"{case.series_ohm:g} ohm in series")
        for pad, seen in case.seen.items():
            notes = []
            if not seen.reads_high:
                notes.append("NEVER READS HIGH")
            if seen.double_clock:
                notes.append("DOUBLE CLOCK")
            if seen.peak_v > vdd + RAIL_MARGIN_V or seen.lowest_v < -RAIL_MARGIN_V:
                notes.append(f"past the rails by more than {RAIL_MARGIN_V} V — "
                             f"check the input's absolute maximum")
            out.append(
                f"    {pad}: peak {seen.peak_v:.2f} V, lowest "
                f"{seen.lowest_v:.2f} V, falls back to {seen.after_high_v:.2f} V "
                f"after reading high, high for {seen.high_ns:.1f} ns, low for "
                f"{seen.low_ns:.1f} ns" + (f" — {'; '.join(notes)}" if notes
                                            else ""))
    if routed_tree.loose:
        out.append(f"pads with no track on them, left out: "
                   f"{', '.join(routed_tree.loose)}")
    out.append("not modelled: losses, coupling, a driver whose resistance "
               "changes as it switches")
    return "\n".join(out)


USAGE = """\
usage: python -m pcbreview.ringing <project | board.kicad_pcb> --net NET
           --driver PAD --load PAD=pF --freq MHz --edge ns [options]

  --net NET             repeatable: the nets on both sides of a series resistor
  --driver PAD          the pad that drives it, e.g. U1.29
  --load PAD=pF         an input and its capacitance, from its datasheet
  --freq MHz
  --edge ns             the pin's 10-90% edge at its speed setting. Repeatable,
                        to compare settings. Each is run as given and at 40%
  --link PAD,PAD=OHM    a resistor already on the board, between two of the nets
  --series OHM          a resistor at the driver. Repeatable, to compare: 0, 33
  --r-out OHM           the driver's own output resistance (25)
  --vdd V               (3.3)      --high, --low   thresholds as shares of it
  --z0 OHM              one impedance for the whole line, instead of solving it
"""


def main(argv: list[str]) -> int:
    import argparse

    from pcbreview import console_utf8, probe

    console_utf8()
    parser = argparse.ArgumentParser(usage=USAGE, add_help=False)
    add = parser.add_argument
    add("board", nargs="?")
    add("--net", action="append", default=[])
    add("--driver")
    add("--load", action="append", default=[])
    add("--link", action="append", default=[])
    add("--freq", type=float)
    add("--edge", type=float, action="append", default=[])
    add("--series", type=float, action="append", default=[])
    add("--r-out", type=float, default=25.0)
    add("--vdd", type=float, default=3.3)
    add("--high", type=float, default=0.7)
    add("--low", type=float, default=0.3)
    add("--z0", type=float)
    add("--help", "-h", action="store_true")
    o = parser.parse_args(argv[1:])
    if o.help or not (o.board and o.net and o.driver and o.load and o.freq
                      and o.edge):
        sys.stderr.write(USAGE)
        return 0 if o.help else 2
    try:
        loads = {pad: float(pf) for pad, pf in
                 (item.rsplit("=", 1) for item in o.load)}
        links = []
        for item in o.link:
            pads, ohm = item.rsplit("=", 1)
            a, b = pads.split(",")
            links.append((a, b, float(ohm)))
    except ValueError:
        sys.stderr.write("--load is PAD=pF and --link is PAD,PAD=OHM\n")
        return 2
    try:
        found, cases = run(
            probe.load(o.board), o.net, o.driver, loads, o.freq, o.edge,
            series=o.series or [0.0], r_out=o.r_out, vdd=o.vdd, z0=o.z0,
            links=links, high=o.high, low=o.low)
    except RingingError as exc:
        sys.stderr.write(f"{exc}\n")
        return 1
    print(text(found, cases, o.freq, o.vdd, o.high, o.low))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
