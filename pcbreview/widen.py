"""Wider tracks where there is room, and slimmer ones where there is not.

The router works with one track width, because that is what a grid can do well.
Two things people do by hand around it are done here, on true shapes:

* `widen`: a net that carries amps is found a way at signal width, and then every
  millimetre of it is made as wide as its wish and its neighbours allow. The
  narrowest place is what counts for heat, so it is reported and not averaged
  away (`widths`).
* `necks`: a pin so close to the next that no whole track fits beside it gets a
  slim one, out to where a whole one fits. Never slimmer than the board already
  has somewhere: that is the one proof at hand that its fab can make it.
"""

from __future__ import annotations

import heapq
import math
from collections import defaultdict

import numpy as np
import shapely
from shapely import STRtree
from shapely.geometry import LineString, Point
from shapely.ops import unary_union

from pcbreview import returns

#: mm: the pieces a track is cut into before each is widened by itself.
PIECE_MM = 1.0
#: Widths are rounded down to this.
STEP_MM = 0.05
#: mm more than the clearance that a widened track keeps. Nobody misses it, and
#: KiCad hands pads over as polygons that lie up to this far inside the real ones.
HAIR_MM = 0.006
#: How far from its pad a slim neck may go to find room for a whole track.
NECK_MM = 2.5


def _spare(view, clear: float):
    """(tree, rows) per layer of what stays: (net, shape, room it must be given)."""
    bare = [(c.buffer(h), view.rules["hole_clearance"] + HAIR_MM)
            for net, c, h in view.holes
            if not net]
    for k in range(len(view.layers)):
        rows = [(net, shape, clear + HAIR_MM) for net, _, shape in view.copper[k]]
        rows += [("", shape, room) for shape, room in bare]
        rows += [("", z.outline, 0.0) for z in view.areas
                 if view.layers[k] in z.layers
                 and "tracks" in (z.forbids if z.forbids is not None else ("tracks",))]
        yield rows, STRtree([shape for _, shape, _ in rows])


def widen(view, routes, wish: dict[str, float], clear: float | None = None) -> None:
    """Every route in `wish` as wide as that, where its neighbours allow it.

    In short pieces, one after another: each sees its neighbours as wide as they
    have become, because two that grew at once grew into the same gap. In a
    ground layer a track stays out of the way of a fast trace's return.
    `clear` keeps more than the clearance, to leave a track room to pass.
    """
    clear = view.rules["clearance"] if clear is None else clear
    slim = view.rules["track"]
    rows = []                                     # [route, layer, line, width]
    for route in routes:
        tracks, route.tracks = route.tracks, []
        for layer, x0, y0, x1, y1, *wide in tracks:
            count = 1
            if route.net in wish:
                count = max(1, math.ceil(math.dist((x0, y0), (x1, y1)) / PIECE_MM))
            xs, ys = np.linspace(x0, x1, count + 1), np.linspace(y0, y1, count + 1)
            rows += [[route, layer, LineString([(xs[i], ys[i]), (xs[i + 1], ys[i + 1])]),
                      wide[0] if wide else slim] for i in range(count)]
    vias = [(r.net, Point(v[:2])) for r in routes for v in r.vias]
    sees = returns.references(view.board, view.grounds)
    fast = [(row[1], row[2], row[3]) for row in rows if row[0].net in view.fast]
    fast += [(t.layer, t.centreline, t.width_mm) for t in view.board.tracks
             if t.net_name in view.fast and t.net_name not in view.nets]
    for k, (fixed, tree) in enumerate(_spare(view, clear)):
        layer = view.layers[k]
        mine = [row for row in rows if row[1] == layer]
        ours = STRtree([row[2] for row in mine])
        holes = STRtree([p for _, p in vias])
        above = [(line, width / 2 + returns.RETURN_HEIGHTS * returns.height_mm(
                    view.board, on, layer))
                 for on, line, width in fast if layer in sees.get(on, ())]
        over = STRtree([line for line, _ in above])
        room = view.board.outline.buffer(-view.rules["edge"] - 0.005)
        for row in sorted(mine, key=lambda r: -wish.get(r[0].net, 0)):
            net, line = row[0].net, row[2]
            want = wish.get(net, 0.0)
            if want <= row[3]:
                continue
            half = want / 2
            # as far as the largest gap anything asks for, a hole's included
            far = half + max(clear, view.rules["hole_clearance"]) + HAIR_MM
            for j in tree.query(line, predicate="dwithin", distance=far):
                other, shape, gap = fixed[int(j)]
                if other != net or not other:
                    half = min(half, line.distance(shape) - gap)
            for j in holes.query(line, predicate="dwithin", distance=half
                                 + clear + view.rules["via"]):
                other, spot = vias[int(j)]
                if other != net:
                    half = min(half, line.distance(spot) - view.rules["via"] / 2 - clear)
            most = max([*wish.values(), slim]) / 2
            for j in ours.query(line, predicate="dwithin", distance=half + most + clear):
                other = mine[int(j)]
                if other[0].net != net:
                    half = min(half, line.distance(other[2]) - other[3] / 2 - clear)
            for j in over.query(line, predicate="dwithin", distance=half + 3.0):
                near, keep = above[int(j)]
                half = min(half, line.distance(near) - keep)
            width = want if half > want / 2 - 1e-9 else (
                math.floor((2 * half - 0.002) / STEP_MM + 1e-6) * STEP_MM)
            while width > row[3] and not room.contains(line.buffer(width / 2)):
                width -= STEP_MM
            row[3] = round(max(width, row[3]), 3)
    for route, layer, line, width in rows:
        (x0, y0), (x1, y1) = line.coords
        last = route.tracks[-1] if route.tracks else None
        # pieces that came out alike are one track again
        if (last and last[0] == layer and last[5] == width
                and math.dist(last[3:5], (x0, y0)) < 1e-6
                and abs((last[3] - last[1]) * (y1 - y0) - (last[4] - last[2]) * (x1 - x0))
                < 1e-6):
            route.tracks[-1] = (layer, last[1], last[2], x1, y1, width)
        else:
            route.tracks.append((layer, x0, y0, x1, y1, width))


def widths(route, slim: float) -> tuple[float, float, float]:
    """(average width, narrowest, mm of it that are narrower than half the
    average): what a wish for width came to."""
    by = defaultdict(float)
    for _, x0, y0, x1, y1, *wide in route.tracks:
        by[wide[0] if wide else slim] += math.dist((x0, y0), (x1, y1))
    length = sum(by.values())
    if not length:
        return 0.0, 0.0, 0.0
    mean = sum(w * mm for w, mm in by.items()) / length
    return mean, min(by), sum(mm for w, mm in by.items() if w < mean / 2)


def necks(view, stuck, slimmest: float) -> tuple[list[tuple], list[str]]:
    """For pads no track can start from: slim tracks out to the nearest grid
    point a whole one can, as `Board.with_routing` takes them, and the pads that
    have no such way. One after another, so that two necks keep apart.

    The first version went straight out of the pad. On a real chip two of seven
    had somebody else's track right in front of them.
    """
    pads = {p.designator: p for p in view.board.pads}
    out, left = [], []
    for name in stuck:
        pad = pads[name]
        layer = next(l for l in view.layers if l in pad.copper_layers)
        path = _way_out(view, pad, layer, slimmest, [
            LineString([n[2:4], n[4:6]]).buffer(n[6] / 2)
            for n in out if n[1] == layer and n[0] != pad.net_name])
        if path is None:
            left.append(name)
        else:
            points, width = path
            out += [(pad.net_name, layer, *a, *b, width)
                    for a, b in zip(points, points[1:])]
    return out, left


def _way_out(view, pad, layer: str, slimmest: float, made):
    """(corners, width) of the shortest slim way from a pad to open space."""
    k, pitch = view.layers.index(layer), view.rules["pitch"]
    clear, step = view.rules["clearance"], pitch / 2
    x0, y0, x1, y1 = pad.copper.bounds
    width = round(min(view.rules["track"], max(slimmest, 0.05), x1 - x0, y1 - y0), 3)
    # twice as fine as the router's grid, and every second point is one of its own
    i0, j0 = (round((v - o) / pitch) for v, o in zip(pad.pos, (view.x0, view.y0)))
    far = math.ceil(NECK_MM / pitch)
    i, j = np.meshgrid(np.arange(-2 * far, 2 * far + 1), np.arange(-2 * far, 2 * far + 1),
                       indexing="ij")
    points = shapely.points(view.x0 + pitch * i0 + step * i, view.y0 + pitch * j0 + step * j)
    near = pad.copper.buffer(NECK_MM + 1.0)
    others = unary_union([s for net, _, s in view.copper[k]
                          if net != pad.net_name and s.intersects(near)] + made)
    room = (shapely.distance(others, points) if not others.is_empty
            else np.full(points.shape, np.inf))
    inside = view.board.outline.buffer(-view.rules["edge"] - width / 2)
    shapely.prepare(inside)
    open_to = (room >= clear + width / 2 - 0.001) & shapely.contains(inside, points)
    own = view.nets.index(pad.net_name) + 1
    u, v = i0 + i // 2, j0 + j // 2
    goal = ((i % 2 == 0) & (j % 2 == 0) & (u >= 0) & (v >= 0) & (u < view.nx)
            & (v < view.ny))
    goal[goal] = np.isin(view.track[k][u[goal], v[goal]], (0, own))
    begin = np.argwhere(shapely.contains(pad.copper.buffer(-0.02), points) & open_to)
    cost = {tuple(c): 0.0 for c in begin}
    came, queue = {}, [(0.0, tuple(map(int, c))) for c in begin]
    heapq.heapify(queue)
    while queue:
        so_far, at = heapq.heappop(queue)
        if so_far > cost[at]:
            continue
        if goal[at]:
            break
        for di in (-1, 0, 1):
            for dj in (-1, 0, 1):
                to = at[0] + di, at[1] + dj
                if (to == at or not (0 <= to[0] < goal.shape[0]
                                     and 0 <= to[1] < goal.shape[1])
                        or not open_to[to]):
                    continue
                more = so_far + math.hypot(di, dj)
                if more < cost.get(to, math.inf) - 1e-9:
                    cost[to], came[to] = more, at
                    heapq.heappush(queue, (more, to))
    else:
        return None
    path = [at]
    while path[-1] in came:
        path.append(came[path[-1]])
    path.reverse()
    corners = [p for n, p in enumerate(path) if n in (0, len(path) - 1) or (
        p[0] - path[n - 1][0], p[1] - path[n - 1][1]) != (
        path[n + 1][0] - p[0], path[n + 1][1] - p[1])]
    return [tuple(map(float, pad.pos))] + [
        (round(points[c].x, 4), round(points[c].y, 4)) for c in corners
        if math.dist((points[c].x, points[c].y), pad.pos) > 1e-4], width
