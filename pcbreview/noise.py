"""Which signals run over, under or beside a pour that switches hard?

    python -m pcbreview.noise <project | board> [--noisy REGEX ...] [--quiet REGEX ...]

`crosstalk` compares tracks with tracks. The loudest copper on a power board is
a **pour**: a converter's switch node or a motor output moves by the whole
supply voltage in nanoseconds, against 3.3 V for a logic line, and it is
square millimetres instead of a fifth of a millimetre wide. A track-to-track
check never sees it.

What is measured
----------------
Every signal track, walked in small steps. A step counts as *over* when the
noisy pour is on the layer directly above or below it, with nothing between,
and as *beside* when it is on the same layer within `BESIDE_MM` of the track's
edge. The length over is turned into the capacitance it makes, from the
stackup's own dielectric: a volt per nanosecond on the pour pushes a milliampere
through each picofarad.

How the pours are found
-----------------------
By `pinfacts.switch_nodes`: the converter's own switch pin, the middle of a
half bridge, and the user's word. **Never by the net's name.** KiCad had named
one switch node after a capacitor's pad, and a search for "SW" walked past the
loudest net on the board. The report says which pours were taken and why, and a
board where none was found says that, because an empty list proves nothing.

What is left out, and said
--------------------------
A bootstrap net, a gate drive and a snubber belong to the switch node: they are
joined to it by a two-pin part or return to it, and move with it. They are
listed as such and not judged.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field

import numpy as np
import shapely

from pcbreview import physics, pinfacts, probe
from pcbreview.findings import Finding, _severity
from pcbreview.intent import looks_like_ground
from pcbreview.model import Board

STEP_MM = 0.1
#: How near a pour on the same layer counts, copper edge to copper edge.
BESIDE_MM = 0.30
#: Length over or beside a noisy pour that is worth a line, and worth acting
#: on. Judgement calls, and the same pair `return_path` uses: a crossing is
#: under the first, a track that was routed across a switch node over the
#: second.
RUN_MINOR_MM = 2.0
RUN_MAJOR_MM = 10.0


@dataclass
class Exposure:
    """One signal net and the noisy copper it runs past."""
    net: str
    noisy: str
    over_mm: float = 0.0
    beside_mm: float = 0.0
    #: capacitance of the stretch that is over, in pF; `None` with no stackup
    picofarad: float | None = None
    x: float = 0.0
    y: float = 0.0
    layer: str = ""
    points: list = field(default_factory=list, repr=False)

    @property
    def worst_mm(self) -> float:
        return max(self.over_mm, self.beside_mm)


@dataclass
class Survey:
    exposures: list[Exposure]
    #: noisy net -> how it was recognised, with its poured layers
    pours: dict[str, str]
    #: nets that belong to a noisy one -> why they are not judged
    belong: dict[str, str]
    nets_walked: int = 0


def _belonging(board: Board, schematic, noisy) -> dict[str, str]:
    """Nets that move with a noisy net, so nearness to it is by design."""
    out = {}
    for net, found in pinfacts.links(board).items():
        for link in found:
            if link.other in noisy and net not in noisy:
                out[net] = f"{link.ref} joins it to {link.other}"
    for net, back in pinfacts.gate_returns(board, schematic).items():
        for name, why in back.items():
            if name in noisy:
                out[net] = f"it returns to {name}: {why}"
    return out


def _pf_per_mm(board: Board, track_layer: str, pour_layer: str,
               width_mm: float) -> float | None:
    """Capacitance of a track over a plane one dielectric away."""
    stack = board.stackup
    if stack is None:
        return None
    label = {board_name: name for name, board_name in
             ((l.name, stack.resolve_layer(l.name)) for l in stack.copper_layers)}
    try:
        height, er = stack.dielectric_between(label[track_layer],
                                              label[pour_layer])
        line = physics.microstrip_impedance(width_mm, height, 0.035, er)
    except (KeyError, ValueError, physics.PhysicsError):
        return None
    # C = delay / Z0; ps over ohm is pF.
    return line.propagation_delay_ps_per_mm / line.z0_ohm


def survey(board: Board, noisy: dict[str, str], ignore=(), belong=None,
           is_ground=looks_like_ground, step_mm: float = STEP_MM,
           beside_mm: float = BESIDE_MM) -> Survey:
    """Every net outside `noisy`, `ignore` and ground, against those pours."""
    belong = belong or {}
    shapes: dict[tuple[str, str], object] = {}
    poured: dict[str, str] = {}
    for net, why in noisy.items():
        on = []
        for layer in board.copper_layers:
            shape = probe.pours(board, layer, lambda n, net=net: n == net)
            if not shape.is_empty:
                shapes[net, layer] = shape
                on.append(layer)
        poured[net] = why + (f"; poured on {', '.join(on)}" if on else
                             "; it has no pour, so its tracks are for "
                             "`crosstalk`")
    rows: dict[tuple[str, str], Exposure] = {}
    walked = set()
    for track in board.tracks:
        net = track.net_name
        if (not net or net in noisy or net in belong or net in ignore
                or is_ground(net)):
            continue
        walked.add(net)
        x, y, each = probe.points_along(track, step_mm)
        for (loud, layer), shape in shapes.items():
            if layer == track.layer:
                hit = shapely.distance(shape, shapely.points(x, y)) < (
                    track.width_mm / 2 + beside_mm)
            elif layer in probe.neighbours(board, track.layer):
                hit = probe.inside(shape, x, y)
            else:
                continue
            if not hit.any():
                continue
            row = rows.get((net, loud))
            if row is None:
                k = int(np.argmax(hit))
                row = rows[net, loud] = Exposure(net, loud, x=float(x[k]),
                                                 y=float(y[k]),
                                                 layer=track.layer)
            length = each * int(hit.sum())
            row.points += list(zip(x[hit], y[hit]))
            if layer == track.layer:
                row.beside_mm += length
                continue
            row.over_mm += length
            each_pf = _pf_per_mm(board, track.layer, layer, track.width_mm)
            if each_pf is not None:
                row.picofarad = (row.picofarad or 0.0) + each_pf * length
    return Survey(sorted(rows.values(), key=lambda e: -e.worst_mm), poured,
                  dict(belong), len(walked))


def check(board: Board, schematic, switching: dict, power=(), grounds=(),
          coverage: dict | None = None) -> list[Finding]:
    """The audit's check `noisy_pour`. `switching` is `pinfacts.switch_nodes`."""
    noisy = {net: node.evidence for net, node in switching.items()}
    belong = _belonging(board, schematic, noisy) if noisy else {}
    found = survey(board, noisy, ignore=set(power), belong=belong,
                   is_ground=lambda n: n in grounds or looks_like_ground(n))
    if coverage is not None:
        coverage.update(noisy=len(noisy), walked=found.nets_walked)
    findings = []
    for row in found.exposures:
        severity, score = _severity(row.worst_mm, RUN_MINOR_MM, RUN_MAJOR_MM)
        if severity == "info":
            continue
        detail = [f"{row.noisy}: {found.pours[row.noisy]}"]
        if row.over_mm:
            detail.append(
                f"{row.over_mm:.1f} mm directly over or under the pour with no "
                f"layer between"
                + (f": about {row.picofarad:.2f} pF, so each volt per "
                   f"nanosecond on the pour pushes {row.picofarad:.2f} mA into "
                   f"this net" if row.picofarad else ""))
        if row.beside_mm:
            detail.append(f"{row.beside_mm:.1f} mm beside it on the same layer, "
                          f"within {BESIDE_MM} mm of its edge")
        findings.append(Finding(
            check="noisy_pour", severity=severity, score=score,
            title=(f"{row.net} — runs {row.worst_mm:.1f} mm "
                   f"{'over or under' if row.over_mm >= row.beside_mm else 'beside'}"
                   f" the pour of {row.noisy}, which switches"),
            nets=[row.net, row.noisy], layers=[row.layer],
            location=(row.x, row.y),
            geometry=shapely.MultiPoint(row.points).buffer(STEP_MM),
            geometry_label="the stretch at the pour",
            detail=detail,
            measurement={"over_mm": round(row.over_mm, 2),
                         "beside_mm": round(row.beside_mm, 2),
                         "picofarad": (None if row.picofarad is None
                                       else round(row.picofarad, 3)),
                         "noisy_net": row.noisy},
            basis=(f"each signal track walked in {STEP_MM} mm steps against the "
                   f"poured copper on the layers directly above and below, and "
                   f"on its own layer; capacitance from the stackup's "
                   f"dielectric between the two"),
            intent_needed=(f"how far and how fast {row.noisy} swings, and "
                           f"whether {row.net} is high-impedance — a sense or "
                           f"feedback line, a reset, an analogue input — or is "
                           f"driven hard at that moment")))
    if noisy:
        findings.append(Finding(
            check="noisy_pour", severity="info", score=0.0,
            title=(f"{len(noisy)} switching net(s) recognised, "
                   f"{found.nets_walked} signal net(s) held against them"),
            nets=sorted(noisy),
            detail=[f"{net}: {why}" for net, why in found.pours.items()]
            + [f"not judged: {net} — {why}"
               for net, why in sorted(found.belong.items())],
            measurement={"switching": sorted(noisy),
                         "not_judged": sorted(found.belong)},
            basis="the switch pins and half bridges on this board, by pin name",
            intent_needed=("whether a net is missing here — declare it with "
                           "`kind=switching`, or `kind=quiet` for one that "
                           "should not be")))
    return findings


USAGE = """\
usage: python -m pcbreview.noise <project | board.kicad_pcb> [options]

  --noisy REGEX   also treat nets matching this as switching. Repeatable
  --quiet REGEX   do not report nets matching this. Repeatable
  --beside MM     how near on the same layer counts, edge to edge (0.3)

Without --noisy the switching nets are found from pin names: a converter's
switch pin, and the middle of a half bridge. The first lines say which were
found. If a pour you know is loud is not there, name it.
"""


def main(argv: list[str]) -> int:
    from pcbreview import console_utf8, pipeline
    from pcbreview.schematic import netlist

    console_utf8()
    values: dict[str, list[str]] = {"--noisy": [], "--quiet": [], "--beside": []}
    positional, index = [], 1
    while index < len(argv):
        if argv[index] in values and index + 1 < len(argv):
            values[argv[index]].append(argv[index + 1])
            index += 2
            continue
        positional.append(argv[index])
        index += 1
    if len(positional) != 1 or "--help" in argv or "-h" in argv:
        sys.stderr.write(USAGE)
        return 0 if ("--help" in argv or "-h" in argv) else 2
    try:
        project = pipeline.discover(positional[0])
    except pipeline.PipelineError as exc:
        sys.stderr.write(f"{exc}\n")
        return 2
    board = probe.load(project.board, project.stackup)
    schematic = netlist(project.schematic) if project.schematic else None
    noisy = {n: s.evidence for n, s in
             pinfacts.switch_nodes(board, schematic).items()}
    named, quiet = probe.matcher(values["--noisy"]), probe.matcher(values["--quiet"])
    names = [n.name for n in board.nets.values() if n.name]
    noisy.update({n: "you named it" for n in names
                  if values["--noisy"] and named(n)})
    if not noisy:
        print("no switching net was found, so nothing was compared. That is "
              "not a pass: name one with --noisy")
        return 1
    skip = set(pinfacts.power_nets(board, names=True)) | {
        n for n in names if values["--quiet"] and quiet(n)}
    found = survey(board, noisy, ignore=skip - set(noisy),
                   belong=_belonging(board, schematic, noisy),
                   beside_mm=float((values["--beside"] or [BESIDE_MM])[-1]))
    print(f"switching nets: {len(found.pours)}")
    for net, why in found.pours.items():
        print(f"  {net}: {why}")
    print(f"signals near them: {len(found.exposures)} (of {found.nets_walked})")
    for row in found.exposures:
        farad = f", {row.picofarad:.2f} pF" if row.picofarad else ""
        print(f"  {row.net}: {row.over_mm:.1f} mm over or under {row.noisy}"
              f"{farad}, {row.beside_mm:.1f} mm beside, first at "
              f"({row.x:.2f}, {row.y:.2f}) on {row.layer}")
    for net, why in sorted(found.belong.items()):
        print(f"  not judged: {net} — {why}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
