"""How parallel, and how evenly spaced, are these tracks?

Two routes of one length and as many vias can look like one bus or like a
handful of string. The difference is not only looks: tracks that keep one
spacing are easy to follow, to move and to check, and leave room in one piece.

Two shares of the track length are measured, both on the finished lines and both
for any routing, so a designer's own can be set beside a router's:

* **parallel** — a track of another net runs beside this one, the same way, on
  the same layer, within `BAND_MM`.
* **even** — it is parallel, and at the spacing the two keep for most of their
  way together, or midway between a neighbour on each side.

What it does not say
--------------------
Parallel tracks couple. `crosstalk` measures that, and the two pull against each
other: the answer is a wider spacing kept evenly, not a closer one. Tracks one
above the other on layers with no ground between them couple most of all, which
is why they are never counted as tidy here.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass

import numpy as np
from shapely import STRtree
from shapely.geometry import LineString

#: mm, centre to centre: further apart than this is not beside.
BAND_MM = 1.5
STEP_MM = 0.1
#: degrees and mm within which two tracks count as parallel and evenly spaced
ANGLE = 2.0
EVEN_MM = 0.06


@dataclass
class Tidiness:
    mm: float = 0.0
    parallel_mm: float = 0.0
    even_mm: float = 0.0
    bends: int = 0

    @property
    def parallel(self) -> float:
        return self.parallel_mm / self.mm if self.mm else 0.0

    @property
    def even(self) -> float:
        return self.even_mm / self.mm if self.mm else 0.0

    def __str__(self) -> str:
        return (f"{self.parallel:.0%} of the length parallel to a neighbour, "
                f"{self.even:.0%} evenly spaced")


def _samples(tracks):
    """Points along straight tracks: net, x, y, angle, length, by layer."""
    out = defaultdict(list)
    for net, layer, x0, y0, x1, y1 in tracks:
        length = math.hypot(x1 - x0, y1 - y0)
        if length < 1e-9:
            continue
        count = max(1, math.ceil(length / STEP_MM))
        t = (np.arange(count) + 0.5) / count
        angle = math.degrees(math.atan2(y1 - y0, x1 - x0)) % 180.0
        out[layer].append((net, x0 + t * (x1 - x0), y0 + t * (y1 - y0), angle,
                           length / count, (x0, y0, x1, y1)))
    return out


def measure(tracks, nets=None, band: float = BAND_MM) -> Tidiness:
    """`tracks` are (net, layer, x0, y0, x1, y1). Only `nets` are scored, and
    every track may be the neighbour that makes one parallel."""
    tracks = list(tracks)
    wanted = {t[0] for t in tracks} if nets is None else set(nets)
    out = Tidiness(bends=_bends(tracks, wanted))
    for rows in _samples(tracks).values():
        # per sample: the nearest parallel neighbour on each side
        found = []
        lines = [LineString([row[5][:2], row[5][2:]]) for row in rows]
        tree = STRtree(lines)
        for line, (net, x, y, angle, step, _) in zip(lines, rows):
            if net not in wanted:
                continue
            close = tree.query(line, predicate="dwithin", distance=band)
            out.mm += step * len(x)
            ux, uy = math.cos(math.radians(angle)), math.sin(math.radians(angle))
            near = {side: (np.full(len(x), np.inf), np.empty(len(x), object))
                    for side in (-1, 1)}
            for other, _, _, theirs, _, (a, b, c, d) in (rows[k] for k in close):
                turn = abs(angle - theirs) % 180.0
                if other == net or min(turn, 180.0 - turn) > ANGLE:
                    continue
                gap = (a - x) * -uy + (b - y) * ux       # signed, across
                along0 = (a - x) * ux + (b - y) * uy
                along1 = (c - x) * ux + (d - y) * uy
                beside = ((np.minimum(along0, along1) <= STEP_MM / 2)
                          & (np.maximum(along0, along1) >= -STEP_MM / 2)
                          & (np.abs(gap) <= band) & (np.abs(gap) > 1e-6))
                for side in (-1, 1):
                    best, who = near[side]
                    better = beside & (gap * side > 0) & (np.abs(gap) < best)
                    best[better] = np.abs(gap[better])
                    who[better] = other
            found.append((net, step, near))
        usual = defaultdict(lambda: defaultdict(float))
        for net, step, near in found:
            for best, who in near.values():
                for gap, other in zip(best, who):
                    if other is not None:
                        usual[frozenset((net, other))][round(gap / EVEN_MM)] += step
        most = {pair: max(gaps, key=gaps.get) * EVEN_MM
                for pair, gaps in usual.items()}
        for net, step, near in found:
            (left, who_left), (right, who_right) = near[-1], near[1]
            for i in range(len(left)):
                if who_left[i] is None and who_right[i] is None:
                    continue
                out.parallel_mm += step
                kept = any(who is not None and abs(gap - most[frozenset(
                    (net, who))]) <= EVEN_MM
                    for gap, who in ((left[i], who_left[i]),
                                     (right[i], who_right[i])))
                if kept or abs(left[i] - right[i]) <= EVEN_MM:
                    out.even_mm += step
    return out


def _bends(tracks, wanted) -> int:
    """Corners: ends of two tracks of one net that meet at an angle."""
    ends = defaultdict(list)
    for net, layer, x0, y0, x1, y1 in tracks:
        if net not in wanted or math.hypot(x1 - x0, y1 - y0) < 1e-9:
            continue
        angle = math.degrees(math.atan2(y1 - y0, x1 - x0)) % 180.0
        for x, y in ((x0, y0), (x1, y1)):
            ends[net, layer, round(x, 3), round(y, 3)].append(angle)
    return sum(1 for angles in ends.values() if len(angles) == 2
               and min(abs(angles[0] - angles[1]),
                       180 - abs(angles[0] - angles[1])) > ANGLE)


def of_board(board) -> list[tuple]:
    """Every straight track of a board as `measure` wants it. An arc is taken as
    its chord."""
    return [(t.net_name, t.layer, *t.start, *t.end) for t in board.tracks]
