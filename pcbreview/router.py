"""Can this net be routed on the finished board — and if not, what is in the way?

    python -m pcbreview.router <board> /CLK /DATA --region 10,10,50,40 --layers F.Cu,B.Cu
    python -m pcbreview.router <board> --why 32.5,18 --region 10,10,50,40

A new net has to cross a dense, finished board, and there is no gap to see by
eye. **Nothing already on the board is moved**, and nothing is written: the
route that is found is printed, drawn and checked, and drawing it in KiCad is
the designer's.

The part worth having is the explanation. If there is no path, this says how
far each end can get, where the two areas come closest, and which copper leaves
too little room for a via there **and by how many hundredths**. "Move this track
0.4 mm" is an answer somebody can use.

Which legal route
-----------------
Usually there are many. Length and vias decide first, and then:

* **The ground.** The layers given over to ground are found (`returns`), and a
  track may use one only where no fast trace runs over it. It pays double there
  even so, because the slot stays. A fast trace never goes into one, and pays
  double where the ground beside it already has a gap.
* **Tidiness**, `--parallel`: a step beside another track that goes the same way on
  the same layer is that share cheaper. At the default a net goes a good way
  round to lie beside its neighbours. Corners are not counted.
* **Habit**, with `--keep`: a step where the net runs today is cheaper.

`--tries` routes the same nets from several random orders and keeps the best.

How it sees the board
---------------------
A 0.1 mm grid per layer, holding for every net where a track's centre and a
via's centre may be. Everything is measured from true shapes; only the
candidate positions are on a grid. Diagonal steps are checked halfway as well,
because two diagonals can cross between grid points without sharing one.

* Ground pours give way to a new track, because they are refilled around it.
  Every other pour is an obstacle, unless `--through-pours`: then a track in one
  costs half as much again, and the pour has to be refilled and looked at.
* A rule area blocks what it forbids, and all of it when the extraction does not
  say what that is.
* Track, clearance and via come from the net's own net class; every option
  overrides one of them.
* A net's own pads and tracks are where it may start and end. A piece of copper
  with no grid point inside it is **refused by name**: an early version dropped
  one silently and reported the net as finished.

The grid is an approximation and KiCad's DRC is the judge. Reach and blockers
need no compiler; finding the route does (`native`).
"""

from __future__ import annotations

import json
import math
import os
import re
import subprocess
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from threading import BoundedSemaphore

import numpy as np
import shapely
from scipy import ndimage
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from shapely import STRtree
from shapely.geometry import LineString, Point, box
from shapely.ops import unary_union

from pcbreview import returns, tidy
from pcbreview.intent import looks_like_ground
from pcbreview.model import Board

#: What is used where neither the net class nor the caller says. In mm.
RULES = {"track": 0.2, "clearance": 0.2, "via": 0.45, "drill": 0.3,
         "hole_clearance": 0.25, "hole_to_hole": 0.25, "edge": 0.5,
         "pitch": 0.1}
#: In tenths of a millimetre of track: what a via costs, and a 45 degree corner.
#: A via at 5 mm is what people who route by hand put on it: at a third of that
#: a bus is scattered over the layers to save a millimetre. A corner is only a
#: tie-breaker. Nobody minds one, and without any cost a track zigzags.
VIA_COST = 50.0
BEND_COST = 0.5
#: The share a step gets cheaper beside a parallel track. What makes routing
#: look tidy, more than any other thing tried. Up to here it costs hardly any
#: length: on four groups of nets of real boards, routed by hand before, 0.5 gave
#: 45 to 79% parallel and 0.7 gave 58 to 87%, for 3% more track.
PARALLEL = 0.7
#: A step in a ground layer, and one of a fast trace over a gap in its ground,
#: costs this much more. The same two numbers are in `route.cpp`.
GROUND_COST = GAP_COST = 1.0
#: mm: so that an exactly legal gap is legal. It was four times this, and with the
#: corners cut off circles and the way past a round pad between two grid points it
#: came to 4 um: a board of 146 nets was solved and failed its check over one.
SLACK = 0.0005
#: mm that round copper reaches further than it looks here: a diagonal passes it
#: between two grid points, and KiCad hands a round pad over as a polygon inside it.
BETWEEN, PAD_ARC = 0.0015, 0.005
#: Cells on a side of the tiles a big shape is looked at in.
TILE = 64
#: Largest grid, in cells over all layers. A region this big takes a minute.
MAX_CELLS = 6_000_000
TIMEOUT_S = 600.0
#: How long the nets may negotiate before the answer is "no". Tidying up a
#: solution may take as long again.
SECONDS = 60.0


#: Routers that may run at once, however many are asked for.
_SEATS = BoundedSemaphore(max(1, (os.cpu_count() or 4) - 2))
#: How many of its own faults an answer lists.
MAX_FAULTS = 12


class RouterError(Exception):
    """Raised when a question cannot be put to the grid, and says why."""


class NoStart(RouterError):
    """A piece of copper has no grid point a track may start from."""


def rules_for(board: Board, nets, **overrides) -> dict[str, float]:
    """The strictest of the nets' own net classes, then the caller's."""
    out = dict(RULES)
    names = {n.name: n.netclass for n in board.nets.values()}
    classes = [board.netclasses.get(names.get(net) or "Default") for net in nets]
    for key, theirs in (("track", "track_width_mm"), ("clearance", "clearance_mm"),
                        ("via", "via_diameter_mm"), ("drill", "via_drill_mm")):
        values = [c[theirs] for c in classes if c and c.get(theirs)]
        if values:
            out[key] = max(values)
    out.update({k: v for k, v in overrides.items() if v is not None})
    return out


def uses_via_in_pad(board: Board) -> bool:
    """Does this board put vias in its pads already?

    Filled and capped, that is routine on six layers and free at some fabs; left
    open, solder runs down the hole. The board shows which it was ordered as:
    of five real ones, three had 35 to 45% of their signal vias in a pad and two
    had none.
    """
    def build():
        inside = count = 0
        for via in board.vias:
            if looks_like_ground(via.net_name):
                continue            # those are heat vias on any board
            count += 1
            here = Point(via.pos)
            inside += any(p.copper.contains(here)
                          for p in board.pads_on_net(via.net_name)
                          if not max(p.drill_mm))
        return count > 0 and inside / count >= 0.10
    return board.memo("uses via in pad", build)


def as_drawn(board: Board, nets) -> dict[str, float]:
    """The track and via these nets have now, for finding them another way.

    A net class is often left as KiCad made it, and the vias on the board are
    smaller. Asked with the class's via, a net that is routed there had no path.
    """
    width, hole = Counter(), Counter()
    known = {n.name for n in board.nets.values()}
    for net in (n for n in nets if n in known):
        for track in board.tracks_on_net(net):
            width[round(track.width_mm, 4)] += track.length_mm
        for via in board.vias_on_net(net):
            hole[round(max(via.width_by_layer.values()), 4),
                 round(via.drill_mm, 4)] += 1
    out = {}
    if width:
        out["track"] = width.most_common(1)[0][0]
    if hole:
        out["via"], out["drill"] = hole.most_common(1)[0][0]
    return out


@dataclass
class Blocker:
    """Copper near a point, and the room it leaves for a via there."""
    #: mm to spare; negative means it is in the way by that much
    room_mm: float
    net: str
    what: str
    layer: str


@dataclass
class Reach:
    """Where one piece of an unrouted net can get to."""
    pads: list[str]
    mm2: float
    region: tuple[float, float, float, float]


@dataclass
class Explanation:
    net: str
    reaches: list[Reach]
    #: (mm apart, x, y) where the first two pieces' areas come closest
    miss: tuple[float, float, float] | None
    at_miss: list[Blocker] = field(default_factory=list)
    #: (mm to spare, x, y): the most room for a via in the smallest area
    best_via: tuple[float, float, float] | None = None
    at_best_via: list[Blocker] = field(default_factory=list)


@dataclass
class Route:
    net: str
    routed: bool
    #: (layer, x0, y0, x1, y1), and its width where that is not the rules' own;
    #: a via is (x, y), and its size likewise
    tracks: list[tuple] = field(default_factory=list)
    vias: list[tuple[float, float]] = field(default_factory=list)
    #: (layer, x, y) where it still overlaps another net, when they never settled
    clashes: list[tuple] = field(default_factory=list)

    @property
    def length_mm(self) -> float:
        return sum(math.dist(t[1:3], t[3:5]) for t in self.tracks)


@dataclass
class Score:
    """What one solution is worth. Lower is better; every part is in mm."""
    mm: float
    vias: int
    tidiness: tidy.Tidiness
    ground: returns.ReturnReport
    parallel: float
    via_mm: float

    @property
    def total(self) -> float:
        # Side by side is what looks tidy. At one even spacing is a detail.
        credit = 0.05 * self.tidiness.even_mm + 0.95 * self.tidiness.parallel_mm
        return (self.mm + self.vias * self.via_mm - self.parallel * credit
                + GROUND_COST * self.ground.in_ground_mm
                + GAP_COST * self.ground.over_gap_mm)

    def __str__(self) -> str:
        said = (f"score {self.total:.1f}: {self.mm:.1f} mm, {self.vias} via(s), "
                f"{self.tidiness}")
        if self.ground.grounds:
            said += (f"; {self.ground.in_ground_mm:.1f} mm in a ground layer, "
                     f"{self.ground.over_gap_mm:.1f} of {self.ground.fast_mm:.1f} "
                     f"mm fast with no ground beside it, "
                     f"{len(self.ground.cuts)} cut(s) under a fast trace")
        return said


@dataclass
class Answer:
    routes: list[Route]
    #: no two of the found routes are too near each other
    clean: bool
    #: what an independent check of the true shapes found wrong; [] is good
    faults: list[str] = field(default_factory=list)
    score: Score | None = None

    @property
    def solved(self) -> bool:
        return self.clean and not self.faults and all(r.routed for r in self.routes)


class Field:
    """The board as the router sees it.

    Three grids of cell values: 0 free, -1 blocked, k > 0 usable by net k only.
    `track` is where a track's centre may be, `mid` the points halfway between
    four of those (a diagonal passes one), `via` where a via's centre may be.
    """

    def __init__(self, board: Board, nets, region, layers, rules=None,
                 through_pours: bool = False, ignore_areas=(), grounds=None,
                 fast=None, spacing: float | None = None,
                 via_in_pad: bool | None = None, was: Board | None = None,
                 planes: dict[str, str] | None = None,
                 allowed: dict[str, list[str]] | None = None):
        self.board, self.nets, self.region = board, list(nets), tuple(region)
        self.grounds = (returns.ground_layers(board) if grounds is None
                        else list(grounds))
        self.fast = returns.fast_nets(board) if fast is None else fast
        #: {net: a layer that is all its own copper}: it is joined by a via to
        #: anywhere on that layer, which has to be one of `layers`
        self.planes = planes or {}
        #: {net: the layers it is for}; a net that is not named may use all. On
        #: another it pays so much that it only leaves a pad there
        self.allowed = allowed or {}
        self.via_in_pad = (uses_via_in_pad(board) if via_in_pad is None
                           else via_in_pad)
        self.layers, self.rules = list(layers), rules or rules_for(board, nets)
        names = {n.name for n in board.nets.values()}
        unknown = [n for n in self.nets if n not in names]
        if unknown:
            raise RouterError(f"no net called {', '.join(unknown)} on this board")
        unknown = [l for l in self.layers if l not in board.copper_layers]
        if unknown:
            raise RouterError(f"no copper layer called {', '.join(unknown)}; "
                              f"there are {', '.join(board.copper_layers)}")
        pitch = self.rules["pitch"]
        frame = box(*region)
        mine = [p for n in self.nets for p in board.pads_on_net(n)
                if frame.contains(Point(p.pos))]
        # The grid is laid so that the finest pad of these nets sits exactly on
        # it: a pad narrower than the pitch could otherwise fall between points.
        # In x it is the pad narrowest in x that decides and in y the other: a
        # chip with pins on four sides has one row of each.
        anchor = region[:2]
        if mine:
            wide = [(p.copper.bounds, p.pos) for p in mine]
            anchor = (min(wide, key=lambda w: w[0][2] - w[0][0])[1][0],
                      min(wide, key=lambda w: w[0][3] - w[0][1])[1][1])
        self.x0, self.y0 = (region[k] + (anchor[k] - region[k]) % pitch
                            for k in (0, 1))
        self.nx = int((region[2] - self.x0) / pitch) + 1
        self.ny = int((region[3] - self.y0) / pitch) + 1
        #: mm, centre to centre, that tracks side by side should keep. Wider than
        #: they must be: parallel at the smallest gap is what couples most.
        self.spacing = spacing or (self.rules["track"] + self.rules["clearance"]
                                   + 0.15)
        if self.nx * self.ny * len(self.layers) > MAX_CELLS:
            raise RouterError(
                f"the region is {self.nx * self.ny * len(self.layers):,} cells "
                f"at {pitch} mm; make it smaller, or --pitch larger")
        near = frame.buffer(2.0)
        self.copper = [[item for item in self._shapes(layer, through_pours)
                        if item[2].intersects(near)] for layer in self.layers]
        #: {layer: the same}, for the layers the routes do not use. A via goes
        #: through them all the same. Pours there make room for it; the rest does not.
        self.hidden = {layer: [item for item in self._shapes(layer, True)
                               if item[2].intersects(near)]
                       for layer in board.copper_layers if layer not in self.layers}
        #: (net, centre, hole radius). A hole with no plating has no net.
        self.holes = [(v.net_name, Point(v.pos), v.drill_mm / 2)
                      for v in board.vias]
        self.holes += [(p.net_name if p.is_plated_hole else "", Point(p.pos),
                        max(p.drill_mm) / 2)
                       for p in board.pads if max(p.drill_mm) > 0]
        self.holes = [h for h in self.holes if h[1].intersects(near)]
        self.areas = [z for z in board.zones
                      if z.is_rule_area and z.name not in ignore_areas]
        shape = (len(self.layers), self.nx, self.ny)
        self.track, self.mid, self.near, self.gap = (
            np.zeros(shape, np.int16) for _ in range(4))
        self.via = np.zeros(shape[1:], np.int16)
        self._fill()
        self._ground()
        #: where each net runs on the board `was`, for `keep`
        self.own = np.zeros(shape, np.int16)
        self.own_via = np.zeros(shape[1:], np.int16)
        for k, net in enumerate(self.nets, 1) if was is not None else ():
            for i, layer in enumerate(self.layers):
                lines = [t.centreline for t in was.tracks_on_net(net)
                         if t.layer == layer]
                self._mark(self.own[i], lines, 0.8 * pitch, k)
            self._mark(self.own_via, [Point(v.pos) for v in was.vias_on_net(net)],
                       1.5 * pitch, k)
        if through_pours:
            # Allowed, and a slot in a supply all the same: half as dear again.
            for k, layer in enumerate(self.layers):
                self._mark(self.near[k], [
                    z.fill_on(layer) for z in board.zones
                    if not z.is_rule_area and layer in z.layers
                    and not looks_like_ground(z.net_name)], 0.0, 1)

    # -- building -------------------------------------------------------------

    def _shapes(self, layer, through_pours):
        """(net, what it is, shape) for all copper on a layer that stays put."""
        board = self.board
        yield from ((t.net_name, "track", t.copper) for t in board.tracks
                    if t.layer == layer)
        yield from ((v.net_name, "via", v.pad_on(layer)) for v in board.vias
                    if layer in v.layers)
        yield from ((p.net_name, p.designator, p.copper) for p in board.pads
                    if layer in p.copper_layers)
        if not through_pours:
            yield from ((z.net_name, "pour", z.fill_on(layer))
                        for z in board.zones
                        if not z.is_rule_area and layer in z.layers
                        and not looks_like_ground(z.net_name))

    def _reaching(self, rows):
        """The shapes of (net, what, shape) rows, round ones as far as they reach."""
        flat = self.board.memo("pads with straight sides", lambda: {
            p.designator for p in self.board.pads if p.shape not in ("circle", "oval")})
        return [s.buffer(BETWEEN) if what == "via" else
                s if what in ("track", "pour") or what in flat else
                s.buffer(BETWEEN + PAD_ARC) for _, what, s in rows]

    def grid(self, shift: float = 0.0):
        pitch = self.rules["pitch"]
        return np.meshgrid(self.x0 + pitch * (np.arange(self.nx) + shift),
                           self.y0 + pitch * (np.arange(self.ny) + shift),
                           indexing="ij")

    def _mark(self, target, shapes, reach, value, shift: float = 0.0) -> None:
        """Every cell within `reach` of `shapes` gets `value`; two nets on one
        cell block it for both."""
        shapes = [s for s in shapes if not s.is_empty]
        if not shapes:
            return
        # Shape by shape, each against only the grid points it can touch. As one
        # union, hundreds of nets each asked about a million points that were
        # nowhere near them, and a whole board took a quarter of a minute.
        for zone in shapely.buffer(shapes, reach, quad_segs=24):
            for (i0, i1, j0, j1), hit in self._hits(zone, shift):
                part = target[i0:i1, j0:j1]
                old = part[hit]
                part[hit] = (np.where((old == 0) | (old == value), value, -1)
                             if value > 0 else -1)

    def _hits(self, zone, shift: float = 0.0):
        """(window, mask) of the grid points inside a shape; a big one in tiles."""
        pitch, (a, b, c, d) = self.rules["pitch"], zone.bounds
        i0, i1 = (min(max(int((v - self.x0) / pitch - shift) + k, 0), self.nx)
                  for v, k in ((a, -1), (c, 2)))
        j0, j1 = (min(max(int((v - self.y0) / pitch - shift) + k, 0), self.ny)
                  for v, k in ((b, -1), (d, 2)))
        if i0 >= i1 or j0 >= j1:
            return
        shapely.prepare(zone)
        # A long slanting track fills a sliver of its own box.
        tile = TILE if (i1 - i0) * (j1 - j0) > 4 * TILE * TILE else 10 ** 9
        for i in range(i0, i1, tile):
            for j in range(j0, j1, tile):
                e, f = min(i + tile, i1), min(j + tile, j1)
                xs = self.x0 + pitch * (np.arange(i, e) + shift)
                ys = self.y0 + pitch * (np.arange(j, f) + shift)
                if tile < 10 ** 9 and not zone.intersects(
                        box(xs[0], ys[0], xs[-1], ys[-1])):
                    continue
                hit = shapely.contains_xy(zone, *np.meshgrid(xs, ys, indexing="ij"))
                if hit.any():
                    yield (i, e, j, f), hit

    def _fill(self) -> None:
        r = self.rules
        half, ring = r["track"] / 2, r["via"] / 2
        owner = {net: k + 1 for k, net in enumerate(self.nets)}
        # Everybody else's copper first, then each routed net's own.
        for value in (-1, *owner.values()):
            self._mark(self.via, self._reaching(
                row for rows in self.hidden.values() for row in rows
                if owner.get(row[0], -1) == value),
                r["clearance"] + ring - SLACK, value)
            holes = [c.buffer(h + BETWEEN, quad_segs=48) for net, c, h in self.holes
                     if owner.get(net, -1) == value]
            self._mark(self.via, holes, r["hole_clearance"] + ring - SLACK, value)
            for k in range(len(self.layers)):
                mine = [row for row in self.copper[k]
                        if owner.get(row[0], -1) == value]
                shapes = self._reaching(mine)
                for target, shift in ((self.track[k], 0.0), (self.mid[k], 0.5)):
                    self._mark(target, shapes, r["clearance"] + half - SLACK,
                               value, shift)
                    self._mark(target, holes, r["hole_clearance"] + half - SLACK,
                               value, shift)
                self._mark(self.via, shapes, r["clearance"] + ring - SLACK, value)
                self._mark(self.near[k], shapes, r["clearance"] + half + 0.15, 1)
                # No via in a pad, its own included: solder runs down it. Unless
                # this board has them filled, which its own vias show.
                if value > 0 and self.via_in_pad:
                    continue
                self._mark(self.via, [s for _, what, s in mine
                                      if what not in ("track", "via", "pour")],
                           ring + 0.05, -1)
        self._mark(self.via, [c.buffer(h) for _, c, h in self.holes],
                   r["drill"] / 2 + r["hole_to_hole"] - SLACK, -1)
        for reach, targets, shift in (
                (half, list(self.track), 0.0), (half, list(self.mid), 0.5),
                (ring, [self.via], 0.0)):
            room = self.board.outline.buffer(-r["edge"] - reach - 0.005)
            shapely.prepare(room)
            outside = ~shapely.contains_xy(room, *self.grid(shift))
            for target in targets:
                target[outside] = -1
        for zone in self.areas:
            # Not extracted reads as forbidding everything, never as nothing.
            forbids = zone.forbids if zone.forbids is not None else (
                "tracks", "vias")
            on = [k for k, l in enumerate(self.layers) if l in zone.layers]
            if "tracks" in forbids:
                for k in on:
                    self._mark(self.track[k], [zone.outline], half, -1)
                    self._mark(self.mid[k], [zone.outline], half, -1, 0.5)
            if "vias" in forbids and set(zone.layers) & set(self.board.copper_layers):
                self._mark(self.via, [zone.outline], ring, -1)

    def corridor(self, layer: str, ground: str) -> float:
        return returns.corridor_mm(self.board, layer, ground,
                                   self.rules["track"], self.rules["clearance"])

    def _ground(self) -> None:
        """The ground rule, for the copper that is already there."""
        under = returns.references(self.board, self.grounds)
        frame = box(*self.region).buffer(2.0)
        for k, layer in enumerate(self.layers):
            if layer in self.grounds:
                for signal, refs in under.items():
                    if layer not in refs:
                        continue
                    lines = [t.centreline for t in self.board.tracks
                             if t.layer == signal and t.net_name in self.fast
                             and t.net_name not in self.nets
                             and t.centreline.intersects(frame)]
                    reach = self.corridor(signal, layer)
                    self._mark(self.track[k], lines, reach, -1)
                    self._mark(self.mid[k], lines, reach, -1, 0.5)
            else:
                copper = unary_union([returns.ground_copper(self.board, g)
                                      for g in under[layer]])
                shapely.prepare(copper)
                self.gap[k] = ~shapely.contains_xy(copper, *self.grid())

    def pieces(self, net: str) -> list[tuple[list[str], list[tuple]]]:
        """The net's copper as joined pieces: (pads in it, cells to start from)."""
        k = self.nets.index(net) + 1
        items = [(i, what, s) for i in range(len(self.layers))
                 for n, what, s in self.copper[i] if n == net]
        # joined on a layer the routes do not use is joined
        items += [(-1 - i, what, s) for i, rows in enumerate(self.hidden.values())
                  for n, what, s in rows if n == net]
        barrels = [c for n, c, _ in self.holes if n == net]
        parent = list(range(len(items)))

        def find(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        # What touches on one layer, and what one hole goes through, is one piece.
        tree = STRtree([shape for *_, shape in items]) if items else None
        for i, (layer, _, shape) in enumerate(items):
            for j in tree.query(shape, predicate="intersects"):
                if items[j][0] == layer:
                    parent[find(i)] = find(int(j))
        for barrel in barrels if tree is not None else ():
            through = tree.query(barrel, predicate="intersects")
            for j in through[1:]:
                parent[find(int(j))] = find(int(through[0]))
        pitch = self.rules["pitch"]
        frame = box(self.x0, self.y0, self.x0 + pitch * self.nx,
                    self.y0 + pitch * self.ny)
        groups: dict[int, tuple[set, set]] = {}
        for i, (layer, what, shape) in enumerate(items):
            pads, cells = groups.setdefault(find(i), (set(), set()))
            if what not in ("track", "via", "pour"):
                pads.add(what)
            if layer < 0:
                continue
            # Where the whole end of a track lies in it; if nowhere, where the
            # middle of the end does, which is what KiCad calls connected. The
            # line of a track seldom runs through a grid point.
            found = []
            for less in (self.rules["track"] / 2 - 0.01, 0.02):
                core = shape.buffer(-less)
                if not found and not core.is_empty:
                    found = [(i + a, j + b) for (i, _, j, _), hit in self._hits(core)
                             for a, b in np.argwhere(hit)]
            seen = shape.intersection(frame)
            if not found and not seen.is_empty:
                centre = seen.representative_point()
                found = [[round((centre.x - self.x0) / pitch),
                          round((centre.y - self.y0) / pitch)]]
            cells |= {(layer, int(a), int(b)) for a, b in found
                      if 0 <= a < self.nx and 0 <= b < self.ny
                      and self.track[layer, a, b] in (0, k)}
        # Copper wholly outside the region cannot be reached and is not asked.
        inside = {find(i) for i, (_, _, s) in enumerate(items)
                  if s.intersects(frame)}
        return [(sorted(pads), sorted(cells))
                for root, (pads, cells) in groups.items() if root in inside]

    # -- explaining -----------------------------------------------------------

    def reach(self, net: str) -> list[np.ndarray]:
        """For each piece of a net, every cell it can get to."""
        k = self.nets.index(net) + 1
        free, hole = np.isin(self.track, (0, k)), np.isin(self.via, (0, k))
        label, count = np.zeros(self.track.shape, int), 0
        for i in range(len(self.layers)):
            found, more = ndimage.label(free[i], np.ones((3, 3)))
            label[i] = np.where(found, found + count, 0)
            count += more
        a, b = [np.empty(0, int)], [np.empty(0, int)]
        for i in range(len(self.layers)):
            for j in range(i):
                both = hole & free[i] & free[j]
                a.append(label[i][both])
                b.append(label[j][both])
        a, b = np.concatenate(a), np.concatenate(b)
        joined = connected_components(
            coo_matrix((np.ones(len(a)), (a, b)), shape=(count + 1, count + 1)),
            directed=False)[1]
        return [np.isin(joined[label], sorted({joined[label[c]] for c in cells}))
                & (label > 0) for _, cells in self.pieces(net)]

    def blockers(self, x: float, y: float, own: str = "", count: int = 5
                 ) -> list[Blocker]:
        """The copper that leaves the least room for a via at (x, y)."""
        here = Point(x, y)
        need = self.rules["via"] / 2 + self.rules["clearance"]
        # Two tracks of one net that meet there are one obstacle to a reader.
        rows = {(net, what, layer): shape.distance(here) - need
                for layer, items in (*zip(self.layers, self.copper),
                                     *self.hidden.items())
                for net, what, shape in sorted(
                    items, key=lambda c: -c[2].distance(here))
                if net != own and shape.distance(here) < need + 1.0}
        return sorted((Blocker(round(room, 3), net or "(no net)", what, layer)
                       for (net, what, layer), room in rows.items()),
                      key=lambda r: r.room_mm)[:count]

    def _nearest_miss(self, reach) -> tuple[float, float, float] | None:
        pitch = self.rules["pitch"]
        for other in reach[1:]:
            if (reach[0] & other).any():
                continue
            one, two = reach[0].any(0), other.any(0)
            if not one.any() or not two.any():
                return None
            gap, nearest = ndimage.distance_transform_edt(~one,
                                                          return_indices=True)
            gap = np.where(two, gap, np.inf)
            i, j = np.unravel_index(int(gap.argmin()), gap.shape)
            back = nearest[:, i, j]
            return (float(gap[i, j]) * pitch,
                    self.x0 + pitch * (i + back[0]) / 2,
                    self.y0 + pitch * (j + back[1]) / 2)
        return None

    def _best_via(self, area, net: str) -> tuple[float, float, float] | None:
        """Inside one reachable area, the place with the most room for a via."""
        cells = np.argwhere(area.any(0))
        if not len(cells):
            return None
        pitch = self.rules["pitch"]
        x, y = self.x0 + pitch * cells[:, 0], self.y0 + pitch * cells[:, 1]
        points = shapely.points(x, y)
        around = shapely.MultiPoint(points).envelope.buffer(2)
        room = np.full(len(cells), np.inf)
        for layer in (*self.copper, *self.hidden.values()):
            others = unary_union([s for n, _, s in layer
                                  if n != net and s.intersects(around)])
            if not others.is_empty:
                shapely.prepare(others)
                room = np.minimum(room, shapely.distance(others, points))
        k = int(room.argmax())
        spare = room[k] - self.rules["via"] / 2 - self.rules["clearance"]
        return float(spare), float(x[k]), float(y[k])

    def explain(self, net: str) -> Explanation:
        """Why a net has no path: how far each end gets, and what stops it."""
        pitch = self.rules["pitch"]
        areas = self.reach(net)
        rows = []
        for (pads, _), area in zip(self.pieces(net), areas):
            at = np.argwhere(area.any(0))
            low, high = (at.min(0), at.max(0)) if len(at) else ((0, 0), (0, 0))
            rows.append(Reach(pads, float(area.sum()) * pitch ** 2, (
                self.x0 + pitch * low[0], self.y0 + pitch * low[1],
                self.x0 + pitch * high[0], self.y0 + pitch * high[1])))
        out = Explanation(net, rows, self._nearest_miss(areas))
        if out.miss:
            out.at_miss = self.blockers(*out.miss[1:], own=net)
        if areas:
            out.best_via = self._best_via(min(areas, key=lambda a: a.sum()), net)
        if out.best_via:
            out.at_best_via = self.blockers(*out.best_via[1:], own=net)
        return out


# ---------------------------------------------------------------------------
# Finding the route
# ---------------------------------------------------------------------------

def best(view: Field, tries: int = 1, seed: int = 1, via_cost: float = VIA_COST,
         parallel: float = PARALLEL, seconds: float = SECONDS,
         keep: float = 0.0, weigh=None, tidy_seconds: float | None = None
         ) -> tuple[Answer, list[Answer]]:
    """The best of several random orders, and all of them, best first.

    Every second one looks for a legal answer first and for a tidy one after
    (`route.cpp`), so with two tries or more a crowded board gets both.
    """
    from pcbreview import native

    native.build("route")                 # once, and not in every thread
    # Each is one process of its own, so threads are enough here.
    with ThreadPoolExecutor(max(1, min(tries, (os.cpu_count() or 4) - 2))) as pool:
        found = list(pool.map(
            lambda k: solve(view, seed + k, via_cost, parallel, seconds, keep,
                            weigh, tidy_seconds),
            range(tries)))
    found.sort(key=lambda a: (not a.solved, len(a.faults),
                              sum(not r.routed for r in a.routes),
                              a.score.total))
    return found[0], found


def compare(view: Field, weights, tries: int = 1, seed: int = 1,
            via_cost: float = VIA_COST, seconds: float = SECONDS,
            keep: float = 0.0) -> list[tuple[float, Answer, list[Answer]]]:
    """The same nets routed at several tidiness weights: (weight, best, all)."""
    with ThreadPoolExecutor(len(weights)) as pool:
        found = pool.map(lambda w: best(view, tries, seed, via_cost, w, seconds,
                                        keep),
                         weights)
        return [(w, *f) for w, f in zip(weights, found)]


def _layer_pairs(view: Field) -> tuple[list, list, list]:
    """For the router: which layers are ground, which of them each layer sees,
    and which pairs have a ground layer in between."""
    stack, count = list(view.board.copper_layers), len(view.layers)
    under = returns.references(view.board, view.grounds)
    sees = [[int(b in under.get(a, ())) for b in view.layers] for a in view.layers]
    between = [[0] * count for _ in view.layers]
    for i, a in enumerate(view.layers):
        for j, b in enumerate(view.layers):
            low, high = sorted((stack.index(a), stack.index(b)))
            between[i][j] = int(any(l in view.grounds
                                    for l in stack[low + 1:high]))
    return [int(l in view.grounds) for l in view.layers], sees, between


def _staying(view: Field) -> np.ndarray:
    """Tracks that stay and run in one of the eight directions, in cells:
    layer, x, y, direction, steps."""
    pitch, rows = view.rules["pitch"], []
    frame = box(*view.region)
    for t in view.board.tracks:
        if (t.layer not in view.layers or t.net_name in view.nets
                or not t.centreline.intersects(frame)):
            continue
        dx, dy = t.end[0] - t.start[0], t.end[1] - t.start[1]
        turn = math.degrees(math.atan2(dy, dx)) / 45.0
        steps = round(max(abs(dx), abs(dy)) / pitch)
        if abs(turn - round(turn)) * 45.0 > 1.0 or not steps:
            continue
        rows.append((view.layers.index(t.layer),
                     round((t.start[0] - view.x0) / pitch),
                     round((t.start[1] - view.y0) / pitch),
                     round(turn) % 8, steps))
    return np.array(rows, np.int32).reshape(-1, 5)


def solve(view: Field, seed: int = 1, via_cost: float = VIA_COST,
          parallel: float = PARALLEL, seconds: float = SECONDS,
          keep: float = 0.0, weigh=None, tidy_seconds: float | None = None,
          all_or_none: bool = False, begin: list[Route] | None = None) -> Answer:
    """Route every net of `view` together, and check the answer independently.

    `weigh` is {net: (via, ground, company)}: how many times as much a via, lost
    ground and lying beside another track count for that net as they do for all.
    `seconds` are for finding a legal answer and `tidy_seconds`, as many when left
    out, for making it a better one. Both are processor time. `all_or_none` stops
    as soon as one net has no path at all, instead of routing the others. `begin`
    is an earlier answer on this same grid to go on from.

    Raises `NoStart` for copper no track can start from, and
    `native.CompilerError` when there is nothing to compile the router with.
    """
    from pcbreview import native

    rules, pitch = view.rules, view.rules["pitch"]
    pieces = {net: view.pieces(net) for net in view.nets}
    stuck = [f"{net} at {', '.join(pads) or 'loose copper'}"
             for net, groups in pieces.items() for pads, cells in groups
             if not cells]
    if stuck:
        raise NoStart("no free grid point inside this copper, so no track can "
                      "start there: " + "; ".join(stuck) + ". Try --pitch 0.05, "
                      "a thinner --track, or a larger --region")
    program = native.build("route")
    apart = ((rules["track"] + rules["clearance"]) / pitch,
             (rules["track"] / 2 + rules["via"] / 2 + rules["clearance"]) / pitch,
             (rules["via"] + rules["clearance"]) / pitch,
             max((view.corridor(s, g) for s, refs in returns.references(
                 view.board, view.grounds).items() for g in refs), default=0.0)
             / pitch,
             view.spacing / pitch, tidy.BAND_MM / pitch,
             (rules["drill"] + rules["hole_to_hole"]) / pitch)
    is_ground, sees, between = _layer_pairs(view)
    given = [np.array([view.nx, view.ny, len(view.layers), len(view.nets)], np.int32),
             np.array(apart, np.float32)]
    given += [np.array(table, np.int32) for table in (
        is_ground, sees, between, [0, *(int(n in view.fast) for n in view.nets)],
        [-1, *(view.layers.index(view.planes[n]) if n in view.planes else -1
               for n in view.nets)],
        [[1] * len(view.layers),
         *([int(l in view.allowed.get(n, view.layers)) for l in view.layers]
           for n in view.nets)])]
    given.append(np.array([(1, 1, 1), *((weigh or {}).get(n, (1, 1, 1))
                                        for n in view.nets)], np.float32))
    given += [view.track, view.mid, view.via, view.near, view.gap, view.own,
              view.own_via]
    for net in view.nets:
        groups = [cells for _, cells in pieces[net]]
        given.append(np.array([len(groups)], np.int32))
        for cells in groups:
            given += [np.array([len(cells)], np.int32), np.array(cells, np.int32)]
    staying = _staying(view)
    given += [np.array([len(staying)], np.int32), staying]
    there = {r.net: _cells(view, r) for r in begin or ()}
    for net in view.nets:
        given.append(np.array([len(there.get(net, ()))], np.int32))
        for path in there.get(net, ()):
            given += [np.array([len(path)], np.int32), np.array(path, np.int32)]
    with _SEATS:
        try:
            done = subprocess.run(
                [str(program), str(seed), str(via_cost * 0.1 / pitch),
                 str(BEND_COST * 0.1 / pitch), str(parallel), str(keep),
                 str(seconds), str(seconds if tidy_seconds is None
                                   else tidy_seconds), str(int(all_or_none))],
                input=b"".join(g.tobytes() for g in given), capture_output=True,
                timeout=max(TIMEOUT_S, 4 * seconds))
            wrote, said = done.stdout, done.stderr.decode(errors="replace").strip()
        except subprocess.TimeoutExpired as late:
            # It answers as soon as it can and again when that is tidied up, so
            # one that was stopped while tidying has still answered.
            wrote, said = late.stdout or b"", "it took far longer than it was given"
    whole = wrote[:wrote.rfind(b"\n") + 1].splitlines()
    if not whole:
        raise RouterError(f"the router stopped: {said}")
    data = json.loads(whole[-1])
    routes = [_route(view, net, row) for net, row in zip(view.nets, data["nets"])]
    out = Answer(routes, bool(data["clean"]))
    out.score = score(view, routes, via_cost, parallel)
    # Only what these routes cut. A slot that was there is in the score, as
    # length over a gap: the new trace went over it because it had to.
    out.faults = check(view, routes) + [
        f"{other} cuts the ground under {net} on {layer} for {mm:g} mm at "
        f"({x:g}, {y:g})"
        for net, layer, other, mm, x, y in out.score.ground.cuts
        if other in view.nets]
    return out


def score(view: Field, routes: list[Route], via_cost: float = VIA_COST,
          parallel: float = PARALLEL, board: Board | None = None) -> Score:
    """What the found routes are worth, measured on the finished tracks. `board`
    for the routes of today: over the ground as it is, with the slots it has."""
    mine = [(r.net, *t) for r in routes for t in r.tracks]
    others = [t for t in tidy.of_board(view.board) if t[0] not in view.nets]
    extra = [(net, layer, LineString([(x0, y0), (x1, y1)]),
              wide[0] if wide else view.rules["track"])
             for net, layer, x0, y0, x1, y1, *wide in mine]
    return Score(sum(r.length_mm for r in routes), sum(len(r.vias) for r in routes),
                 tidy.measure(others + [t[:6] for t in mine], view.nets),
                 returns.measure(board or view.board, view.nets, extra, view.nets,
                                 view.grounds, view.fast, view.region),
                 parallel, via_cost * 0.1)


def _route(view: Field, net: str, row: dict) -> Route:
    """The router's cells as straight tracks and vias."""
    pitch = view.rules["pitch"]
    tracks, vias = [], []

    def at(cell):
        return (round(view.x0 + cell[1] * pitch, 4),
                round(view.y0 + cell[2] * pitch, 4))

    for path in row["paths"]:
        i = 0
        while i < len(path) - 1:
            a, b = path[i], path[i + 1]
            if a[0] != b[0]:
                if at(a) not in vias:
                    vias.append(at(a))
                i += 1
                continue
            step, j = (b[1] - a[1], b[2] - a[2]), i + 1
            while (j + 1 < len(path) and path[j + 1][0] == a[0]
                   and (path[j + 1][1] - path[j][1],
                        path[j + 1][2] - path[j][2]) == step):
                j += 1
            tracks.append((view.layers[a[0]], *at(a), *at(path[j])))
            i = j
    return Route(net, bool(row["routed"]), tracks, vias,
                 [(view.layers[c[0]], *at(c)) for c in row.get("clashes", ())])


def _cells(view: Field, route: Route) -> list[list[tuple[int, int, int]]]:
    """The way back: a route of this grid as the router's cells. Empty when it is
    not of this grid."""
    pitch, out = view.rules["pitch"], []

    def cell(x, y):
        i, j = (x - view.x0) / pitch, (y - view.y0) / pitch
        if max(abs(i - round(i)), abs(j - round(j))) > 0.02:
            raise ValueError
        return round(i), round(j)

    # Widened tracks come in pieces that end between grid points.
    whole: list[list] = []
    for layer, x0, y0, x1, y1, *_ in route.tracks:
        last = whole[-1] if whole else None
        if (last and last[0] == layer and math.dist(last[3:], (x0, y0)) < 1e-3
                and abs((x0 - last[1]) * (y1 - y0) - (y0 - last[2]) * (x1 - x0))
                < 1e-3 * math.dist((x0, y0), (x1, y1))
                and (x0 - last[1]) * (x1 - x0) + (y0 - last[2]) * (y1 - y0) > 0):
            last[3:] = x1, y1
        else:
            whole.append([layer, x0, y0, x1, y1])
    try:
        for layer, x0, y0, x1, y1 in whole:
            (i, j), (u, v), k = cell(x0, y0), cell(x1, y1), view.layers.index(layer)
            count = max(abs(u - i), abs(v - j))
            if count and {abs(u - i), abs(v - j)} <= {0, count}:
                di, dj = (u - i) // count, (v - j) // count
                out.append([(k, i + n * di, j + n * dj) for n in range(count + 1)])
            elif count:
                return []
        out += [[(0, *cell(*v[:2])), (1, *cell(*v[:2]))] for v in route.vias]
    except ValueError:
        return []
    return out


def on_board(board: Board, view: Field) -> list[Route]:
    """The routes these nets have now, inside the region, for comparing."""
    x0, y0, x1, y1 = view.region

    def inside(*points):
        return all(x0 <= x <= x1 and y0 <= y <= y1 for x, y in points)

    return [Route(net, True,
                  [(t.layer, *t.start, *t.end, t.width_mm)
                   for t in board.tracks_on_net(net)
                   if inside(t.start, t.end)],
                  [tuple(v.pos) for v in board.vias_on_net(net) if inside(v.pos)])
            for net in view.nets]


def shapes(view: Field, route: Route) -> list[tuple[str, object, str]]:
    """(layer, true shape, what) for a found route."""
    half, ring = view.rules["track"] / 2, view.rules["via"] / 2
    out = [(layer, LineString([(x0, y0), (x1, y1)]).buffer(
                wide[0] / 2 if wide else half), "track")
           for layer, x0, y0, x1, y1, *wide in route.tracks]
    out += [(layer, Point(place[:2]).buffer(ring), "via")
            for place in route.vias for layer in view.layers]
    return out


def check(view: Field, routes: list[Route], slack: float = 0.004) -> list[str]:
    """The found routes against true shapes. Shares no code with the grid.

    An early version reported "no crossings" with nine of them, because the
    thing that found the route was also the thing that judged it.
    """
    need = view.rules["clearance"] - slack
    drawn = [(route.net, *item) for route in routes for item in shapes(view, route)]
    faults = []
    for k, layer in enumerate(view.layers):
        mine = [(net, s) for net, on, s, _ in drawn if on == layer]
        there = [(other or "(no net)", f"{other or '(no net)'} {what}", copper)
                 for other, what, copper in view.copper[k]]
        both = there + [(net, f"the new {net}", shape) for net, shape in mine]
        tree = STRtree([shape for *_, shape in both])
        for i, (net, shape) in enumerate(mine):
            for j in tree.query(shape, predicate="dwithin", distance=need):
                other, said, copper = both[int(j)]
                # each pair of new ones once
                if other != net and int(j) < len(there) + i:
                    faults.append(f"{net} is {copper.distance(shape):.3f} mm from "
                                  f"{said} on {layer}")
    # And what is drawn against the holes of others, which have a rule of their own.
    bores = [(net, c.buffer(h, quad_segs=48)) for net, c, h in view.holes]
    tree, need_hole = STRtree([b for _, b in bores]), view.rules["hole_clearance"] - slack
    for net, layer, shape, what in drawn:
        for j in tree.query(shape, predicate="dwithin", distance=need_hole):
            if bores[int(j)][0] != net:
                faults.append(f"{net} is {bores[int(j)][1].distance(shape):.3f} mm from "
                              f"a hole of {bores[int(j)][0] or 'no net'} on {layer}")
    # A via goes through the layers the routes do not use as well.
    ring = view.rules["via"] / 2
    for layer, rows in view.hidden.items():
        tree = STRtree([shape for *_, shape in rows])
        for route in routes:
            for via in route.vias:
                spot = Point(via[:2])
                for j in tree.query(spot, predicate="dwithin", distance=ring + need):
                    other, what, copper = rows[int(j)]
                    if other != route.net:
                        faults.append(f"{route.net} is {copper.distance(spot) - ring:.3f} "
                                      f"mm from {other or '(no net)'} {what} on {layer}")
    apart = view.rules["drill"] + view.rules["hole_to_hole"] - slack
    for route in routes:
        for i, one in enumerate(route.vias):
            faults += [f"two vias of {route.net} are drilled {math.dist(one, two):.3f} "
                       f"mm apart at ({one[0]:g}, {one[1]:g})"
                       for two in route.vias[:i] if math.dist(one, two) < apart]
    return sorted(set(faults))


# ---------------------------------------------------------------------------
# Saying it
# ---------------------------------------------------------------------------

def _blockers(rows: list[Blocker], indent: str = "      ") -> list[str]:
    return [f"{indent}{'BLOCKS by' if b.room_mm < 0 else 'leaves   '} "
            f"{abs(b.room_mm):.3f} mm: {b.net} {b.what} on {b.layer}"
            for b in rows]


def explanation_text(found: Explanation) -> str:
    if len(found.reaches) < 2:
        return ("    nothing to route: its copper in this region is already one "
                "piece" if found.reaches else
                "    it has no copper on these layers in this region")
    out = []
    for reach in found.reaches:
        x0, y0, x1, y1 = reach.region
        out.append(f"    from {', '.join(reach.pads) or 'loose copper'}: reaches "
                   f"{reach.mm2:.1f} mm2, x {x0:.1f} to {x1:.1f}, y {y0:.1f} to "
                   f"{y1:.1f}")
    if found.miss:
        gap, x, y = found.miss
        out.append(f"    the areas come within {gap:.2f} mm of each other near "
                   f"({x:.2f}, {y:.2f}); a via there:")
        out += _blockers(found.at_miss)
    if found.best_via:
        spare, x, y = found.best_via
        out.append(f"    most room for a via in the smallest area, at "
                   f"({x:.2f}, {y:.2f})"
                   + (" — still too little" if spare < 0 else "") + ":")
        out += _blockers(found.at_best_via)
    return "\n".join(out)


def _at_edge(view: Field, x: float, y: float, within: float = 1.5) -> bool:
    x0, y0, x1, y1 = view.region
    return min(x - x0, x1 - x, y - y0, y1 - y) < within


def text(view: Field, answer: Answer) -> str:
    r = view.rules
    out = [f"track {r['track']:g}, clearance {r['clearance']:g}, via "
           f"{r['via']:g}/{r['drill']:g} mm on {', '.join(view.layers)}"
           + (", vias in pads allowed because this board has them"
              if view.via_in_pad else "")]
    for route in answer.routes:
        if not route.routed:
            out.append(f"{route.net}: NO PATH")
            out.append(explanation_text(view.explain(route.net)))
            continue
        out.append(f"{route.net}: {route.length_mm:.1f} mm, {len(route.vias)} "
                   f"via(s)")
        out += [f"    {layer}: ({x0:g}, {y0:g}) to ({x1:g}, {y1:g})"
                for layer, x0, y0, x1, y1, *_ in route.tracks]
        out += [f"    via at ({x:g}, {y:g})" for x, y, *_ in route.vias]
    if answer.score is not None:
        out.append(str(answer.score))
    if not answer.clean:
        out.append("the new routes still clash with each other. Try a larger "
                   "--region, another layer, --tries, or a lower --via-cost. "
                   "They want the same place here:")
        spots = Counter((layer, round(x), round(y)) for route in answer.routes
                        for layer, x, y in route.clashes)
        out += [f"    near ({x}, {y}) on {layer}" + (
                    ", at the edge of the region" if _at_edge(view, x, y) else "")
                for (layer, x, y), _ in spots.most_common(5)]
    out += [f"CHECK FAILED: {fault}" for fault in answer.faults[:MAX_FAULTS]]
    if len(answer.faults) > MAX_FAULTS:
        out.append(f"and {len(answer.faults) - MAX_FAULTS} more like these")
    if answer.solved:
        out.append("checked against true shapes: every gap is at least the "
                   "clearance. Nothing was written — draw it in KiCad, and let "
                   "its DRC judge")
    return "\n".join(out)


def draw(view: Field, answer: Answer, pcb_path, out_dir, region):
    """The found routes over KiCad's own plot of the board."""
    from pcbreview import render

    drawn = [shape for route in answer.routes for _, shape, _ in shapes(view, route)]
    if not drawn:
        return None
    said = "; ".join(f"{r.net} {r.length_mm:.1f} mm, {len(r.vias)} via(s)"
                     for r in answer.routes if r.routed)
    return render.render(
        view.board, pcb_path, view.nets[:len(render.HIGHLIGHTS)],
        f"a route that fits, not on the board: {said}", out_dir,
        render.stem_for(view.nets, prefix="route", layers=view.layers,
                        region=region),
        layers=view.layers, evidence=unary_union(drawn),
        evidence_label="proposed", region=region)


USAGE = """\
usage: python -m pcbreview.router <board.kicad_pcb> NET [NET ...]
                                 --region x0,y0,x1,y1 [options]
       python -m pcbreview.router <board.kicad_pcb> --why x,y --region ...

  --region x0,y0,x1,y1  the area to route in, mm. Keep it small
  --layers L,L          layers it may use (F.Cu,B.Cu). Leave ground planes out
  --why x,y             what blocks a via here? Needs no net and no compiler
  --explain             only the reach and the blockers, without routing
  --picture DIR         draw the found route over the board
  --json FILE           the tracks and vias that were found
  --through-pours       let a track cut pours other than ground
  --ignore-area NAME    a rule area to ignore. Repeatable
  --reroute             take the nets' own tracks and vias off first, inside the
                        region, and find them a new way. The board is not changed
  --ground L,L          the ground layers. Found by themselves when left out
  --fast NET --slow NET say which nets are fast, or are not. Repeatable, with *
  --parallel W          prefer tracks side by side: a step beside another is this
                        share cheaper (0.7). Several, as 0,0.7, are routed next to
                        each other
  --keep W              with --reroute: a step where the net runs today is this
                        share cheaper (0)
  --spacing MM          that spacing, centre to centre (track + clearance + 0.15)
  --tries N             routes from N random orders and keeps the best (1)
  --seconds S           gives up after this long when the nets keep clashing (60)
  --via-cost N          one via costs as much as N tenths of a mm of track (50)
  --seed N
  --track --clearance --via --drill --hole-clearance --hole-to-hole --edge
  --via-in-pad yes|no   may a via sit in the net's own pad? It must be filled
                        then. Left out: yes when this board already does it
  --pitch               mm. Track, clearance and via default to the net class,
                        and with --reroute to the track and via the nets have

Nothing on the board is moved and nothing is written to a design. Exits 0 when
every net has a route that passes the check, 1 when not.
"""


def main(argv: list[str]) -> int:
    import argparse

    from pcbreview import console_utf8, native, probe

    console_utf8()
    parser = argparse.ArgumentParser(usage=USAGE, add_help=False)
    add = parser.add_argument
    add("board", nargs="?")
    add("nets", nargs="*")
    add("--region")
    add("--layers", default="F.Cu,B.Cu")
    add("--why")
    add("--explain", action="store_true")
    add("--picture")
    add("--json")
    add("--through-pours", action="store_true")
    add("--ignore-area", action="append", default=[])
    add("--reroute", action="store_true")
    add("--ground")
    add("--fast", action="append", default=[])
    add("--slow", action="append", default=[])
    add("--parallel", default=str(PARALLEL))
    add("--keep", type=float, default=0.0)
    add("--spacing", type=float)
    add("--via-in-pad", choices=("yes", "no"))
    add("--tries", type=int, default=1)
    add("--seconds", type=float, default=SECONDS)
    add("--via-cost", type=float, default=VIA_COST)
    add("--seed", type=int, default=1)
    add("--help", "-h", action="store_true")
    for name in RULES:
        add("--" + name.replace("_", "-"), type=float)
    # A board may lie at negative coordinates, and `-8,-8,8,8` is not an option.
    said = []
    for word in argv[1:]:
        if (said and said[-1] in ("--region", "--why")
                and re.match(r"-[\d.]", word)):
            said[-1] += "=" + word
        else:
            said.append(word)
    o = parser.parse_args(said)
    if o.help or not o.board or not o.region or not (o.nets or o.why):
        sys.stderr.write(USAGE)
        return 0 if o.help else 2
    try:
        region = probe.parse_box(o.region)
        board = probe.load(o.board)
        given = {k: getattr(o, k) for k in RULES}
        if o.reroute:
            given = {**as_drawn(board, o.nets),
                     **{k: v for k, v in given.items() if v is not None}}
        rules = rules_for(board, o.nets, **given)
        weights = [float(w) for w in o.parallel.split(",")]
        if not all(0 <= w < 0.9 for w in weights):
            raise RouterError("--parallel is a share, from 0 to 0.9")
        # Judged before anything is taken off: a layer is ground by how little
        # of the routing is on it.
        grounds = (o.ground.split(",") if o.ground
                   else returns.ground_layers(board))
        whole = board
        if o.reroute:
            board = board.without_routing(o.nets, region)
        view = Field(board, o.nets, region, o.layers.split(","), rules,
                     o.through_pours, o.ignore_area, grounds,
                     returns.fast_nets(board, o.fast, o.slow), o.spacing,
                     uses_via_in_pad(whole) if o.via_in_pad is None
                     else o.via_in_pad == "yes",
                     whole if o.reroute and o.keep else None)
        if o.why:
            x, y = probe.parse_point(o.why)
            print(f"a {rules['via']:g} mm via at ({x:g}, {y:g}), clearance "
                  f"{rules['clearance']:g}:")
            print("\n".join(_blockers(view.blockers(x, y), "  "))
                  or "  no copper within a millimetre of it")
            if not o.nets:
                return 0
        if o.explain:
            for net in view.nets:
                print(f"{net}:\n{explanation_text(view.explain(net))}")
            return 0
        found = compare(view, weights, o.tries, o.seed, o.via_cost, o.seconds,
                        o.keep)
    except (ValueError, RouterError, native.CompilerError) as exc:
        sys.stderr.write(f"{exc}\n")
        return 2
    for weight, answer, every in found:
        if len(found) > 1:
            print(f"--- --parallel {weight:g}")
        print(text(view, answer))
        if len(every) > 1:
            print("every try: " + ", ".join(
                f"{a.score.total:.1f}" + ("" if a.solved else " (not solved)")
                for a in every))
    now = on_board(whole, view) if o.reroute else None
    if now:
        print(f"as it is on the board: "
              f"{score(view, now, o.via_cost, weights[-1], whole)}")
    if o.picture and (now or len(found) > 1):
        from pcbreview import render, routeview
        panels = ([("on the board now", now, score(view, now, board=whole))]
                  if now else [])
        panels += [(f"proposed, tidiness {w:g}" + ("" if a.solved else
                                                   " (NOT SOLVED)"),
                    a.routes, a.score) for w, a, _ in found]
        print(routeview.draw(view, panels, o.picture, render.stem_for(
            view.nets, prefix="routes", layers=view.layers, region=region)))
    elif o.picture:
        print(draw(view, found[0][1], o.board, o.picture, region)
              or "nothing to draw")
    if o.json:
        rows = {w: [{"net": r.net, "routed": r.routed, "tracks": r.tracks,
                     "vias": r.vias, "mm": round(r.length_mm, 2)}
                    for r in a.routes] for w, a, _ in found}
        Path(o.json).write_text(json.dumps(
            rows if len(rows) > 1 else rows[weights[0]], indent=1),
            encoding="utf-8")
    return 0 if all(a.solved for _, a, _ in found) else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
