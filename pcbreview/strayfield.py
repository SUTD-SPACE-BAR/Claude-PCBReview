"""What magnetic field does the board's own current make at the compass?

    python -m pcbreview.strayfield <project> --at U4 \
        --flow "+5V,U1.3,J2.1,0.4" --flow "GND,J2.2,U1.2,0.4"

A magnetometer that reads the Earth's 25 to 65 uT sits on a board that carries
amps. A straight track 3 mm away makes 67 uT for each of them. That field turns
with the board, so it looks like a hard-iron offset and is calibrated out — until
the load changes, and with it the offset. Nothing else in a review sees it: the
track is legal, wide enough, and on another layer.

The current is not guessed. `dcflow` solves where it goes in the copper of every
layer and through every via, and each piece of it is added up by Biot and Savart.

Say both ways
-------------
Current goes round. A supply track without its return in the ground is half an
answer, and the halves partly cancel. **Give the ground its flow too**, from the
load's ground pins to the supply's. The report says when the flows do not balance.

What it leaves out
------------------
* Magnetised parts: a screw, a connector's steel shell, an inductor's core. A
  field that stays when the current stops is one of those.
* Currents nobody gave it, and those inside parts and cables. A pack lead 20 mm
  above the sensor makes 10 uT for each amp.
* Anything that alternates faster than the sensor averages.
"""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass

import numpy as np

from pcbreview import dcflow
from pcbreview.model import Board

#: mm: the sensing element above the board's surface, in a flat chip package.
HEIGHT_MM = 0.5
#: uT: the Earth's field is 25 to 65. A load that moves the reading by this much
#: turns the heading by a few degrees.
MATTERS_UT = 2.0


@dataclass
class Share:
    net: str
    amps: float
    #: uT along the board's x, its y (down the screen), and up out of the front
    field_ut: np.ndarray
    #: the layer that gives most of it, and that layer's uT
    layer: str
    layer_ut: float

    @property
    def size_ut(self) -> float:
        return float(np.linalg.norm(self.field_ut))


@dataclass
class Answer:
    at: tuple[float, float, float]
    shares: list[Share]

    @property
    def total_ut(self) -> np.ndarray:
        return sum((s.field_ut for s in self.shares), np.zeros(3))


def _biot_savart(points, moments, at) -> np.ndarray:
    """uT at `at` from current elements: places in mm, amps x mm each."""
    r = np.asarray(at) - points
    distance = np.linalg.norm(r, axis=1)
    keep = distance > 1e-9
    cross = np.cross(moments[keep], r[keep])
    return 100.0 * (cross / distance[keep, None] ** 3).sum(0)


def field_of(solution, depth: dict[str, float], at) -> dict[str, np.ndarray]:
    """{layer, or "vias": uT at `at`} for one solved flow.

    `depth` is each layer's depth below the front surface. The axes are the
    board's x and y and, up out of the front, z: y points down the screen, so the
    set is left-handed and the cross product is turned round once at the end.
    """
    out = {}
    h, (x0, y0) = solution.cell_mm, solution.origin
    for layer, (ix, iy) in solution.layer_flow_a.items():
        rows, cols = np.nonzero((ix != 0) | (iy != 0))
        if not len(rows):
            continue
        points = np.column_stack([x0 + (cols + 0.5) * h, y0 + (rows + 0.5) * h,
                                  np.full(len(rows), -depth[layer])])
        moments = np.column_stack([ix[rows, cols], iy[rows, cols],
                                   np.zeros(len(rows))]) * h
        out[layer] = -_biot_savart(points, moments, at)
    points, moments = [], []
    for x, y, upper, lower, amps in solution.barrel_flow:
        long = depth[lower] - depth[upper]
        count = max(1, math.ceil(long / 0.1))
        for k in range(count):
            points.append((x, y, -(depth[upper] + long * (k + 0.5) / count)))
            moments.append((0.0, 0.0, -amps * long / count))
    if points:
        out["vias"] = -_biot_savart(np.array(points), np.array(moments), at)
    return out


def place(board: Board, where: str, height: float = HEIGHT_MM
          ) -> tuple[float, float, float]:
    """`U4`, or `x,y` on the front, as a point in space."""
    part = next((f for f in board.footprints if f.ref == where), None)
    if part is None:
        from pcbreview.probe import parse_point
        x, y = parse_point(where)
        return x, y, height
    back = part.layer == board.copper_layers[-1]
    return (*part.pos, -(board.thickness_mm + height) if back else height)


def solve(board: Board, flows, at, cell_mm: float = dcflow.CELL_MM) -> Answer:
    """`flows` are (net, [from pads], [to pads], amps)."""
    _, depth = dcflow.stack_geometry(board)
    shares = []
    for net, source, sink, amps in flows:
        found = dcflow.solve_path(board, net, source, [(sink, amps)], cell_mm)
        parts = field_of(found, depth, at)
        most = max(parts, key=lambda k: np.linalg.norm(parts[k]), default="")
        shares.append(Share(net, amps, sum(parts.values(), np.zeros(3)), most,
                            float(np.linalg.norm(parts[most])) if most else 0.0))
    return Answer(tuple(at), shares)


def text(answer: Answer, flows) -> str:
    x, y, z = answer.at
    out = [f"field at ({x:.2f}, {y:.2f}), {abs(z):.2f} mm "
           f"{'above the front' if z > 0 else 'below the front surface'}, in uT "
           f"along the board's x, its y (down the screen) and up"]
    for share, (_, source, sink, _) in zip(answer.shares, flows):
        fx, fy, fz = share.field_ut
        out.append(
            f"  {share.net}, {share.amps:g} A from "
            f"{'+'.join(dict.fromkeys(source))} to "
            f"{'+'.join(dict.fromkeys(sink))}: {share.size_ut:.1f} uT ({fx:+.1f}, {fy:+.1f}, "
            f"{fz:+.1f}), {share.size_ut / share.amps:.0f} uT per amp, most of "
            f"it from {share.layer}")
    total = answer.total_ut
    size = float(np.linalg.norm(total))
    out.append(f"  together: {size:.1f} uT ({total[0]:+.1f}, {total[1]:+.1f}, "
               f"{total[2]:+.1f}); the Earth's is 25 to 65")
    if size > MATTERS_UT:
        out.append("  it moves with the load, so a calibration at one load is "
                   "wrong at another")
    grounded = [a for n, _, _, a in flows if _is_ground(n)]
    supply = [a for n, _, _, a in flows if not _is_ground(n)]
    if not grounded or not supply:
        out.append("  NOT THE WHOLE LOOP: "
                   + ("no ground flow" if not grounded else "no supply flow")
                   + " was given, and it cancels part of this or adds to it")
    return "\n".join(out)


def _is_ground(net: str) -> bool:
    from pcbreview.intent import looks_like_ground
    return looks_like_ground(net)


USAGE = """\
usage: python -m pcbreview.strayfield <project | board.kicad_pcb> --at PART|x,y
           --flow "NET,FROM,TO,AMPS" [--flow ...] [--height MM]

  --at        the magnetometer, by reference, or a point on the front
  --flow      a current: its net, the pads it leaves from and the pads it goes
              to (join several with +), and the amps. Repeatable. Give the ground
              its own, from the load back to the supply
  --height    mm from the board's surface to the sensing element (0.5)

Needs the fabrication stackup, for how deep each layer is.
"""


def parse_flow(said: str):
    parts = [p.strip() for p in said.rsplit(",", 3)]
    if len(parts) != 4 or not all(parts):
        raise ValueError(f"--flow is NET,FROM,TO,AMPS, not {said!r}")
    net, source, sink, amps = parts
    return net, source.split("+"), sink.split("+"), float(amps)


def main(argv: list[str]) -> int:
    from pcbreview import console_utf8, pipeline, probe
    from pcbreview.model import BoardError

    console_utf8()
    options, positional, flows, index = {}, [], [], 1
    while index < len(argv):
        name, equals, value = argv[index].partition("=")
        if name in ("--at", "--flow", "--height"):
            if not equals:
                index += 1
                value = argv[index] if index < len(argv) else ""
            flows.append(value) if name == "--flow" else options.update({name: value})
        else:
            positional.append(argv[index])
        index += 1
    if len(positional) != 1 or "--at" not in options or not flows:
        sys.stderr.write(USAGE)
        return 0 if "--help" in argv else 2
    try:
        project = pipeline.discover(positional[0])
        board = probe.load(project.board, project.stackup)
        wanted = [parse_flow(f) for f in flows]
        at = place(board, options["--at"], float(options.get("--height", HEIGHT_MM)))
        answer = solve(board, wanted, at)
    except (ValueError, BoardError, dcflow.FlowError,
            pipeline.PipelineError) as exc:
        sys.stderr.write(f"{exc}\n")
        return 2
    print(text(answer, wanted))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
