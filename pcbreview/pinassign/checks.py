"""Checks that do not trust the router: true geometry of a result, and a routed board measured against it."""

import heapq, math, re
from collections import Counter, defaultdict

from shapely.geometry import LineString, Point, Polygon
from shapely.strtree import STRtree

from pcbreview.pinassign.problem import CLEAR_TRACK, PAIR, TRACK


def result_shapes(R):
    out = []
    for s, v in R["nets"].items():
        pair = R["pins"].get(s.split("~")[0], {}).get("second")
        w = PAIR if pair else TRACK
        board = int(s.endswith("~mate"))
        last = None
        for layer, P in v["route"]:
            out.append(
                (
                    (
                        LineString(P).buffer(w / 2)
                        if len(P) > 1
                        else Point(P[0]).buffer(w / 2)
                    ),
                    layer,
                    s,
                    board,
                )
            )
            if last and last[0] != layer and last[1] == P[0]:
                out += [(Point(P[0]).buffer(0.25), l, s, board) for l in R["layers"]]
            last = (layer, P[-1])
    return out


def close_pairs(A, B, limit):
    out = {}
    for key in {(x[1], x[3]) for x in A}:
        b = [x for x in B if (x[1], x[3]) == key]
        if not b:
            continue
        tree = STRtree([x[0] for x in b])
        for g, l, n, bd in (x for x in A if (x[1], x[3]) == key):
            for h in tree.query(g, predicate="dwithin", distance=limit - 1e-6):
                if b[h][2] != n:
                    k = (*sorted((n, str(b[h][2]))), l)
                    out[k] = min(out.get(k, 9), round(g.distance(b[h][0]), 3))
    return out


def verify(P, R, limit=0.1):
    """List of problems found in a result: touching nets, copper hit, double-used pins, broken rules."""
    S = result_shapes(R)
    bad = [
        f"{a} and {b} touch on {l} ({d} mm)"
        for (a, b, l), d in close_pairs(S, S, limit).items()
    ]
    notes = []
    chip = P.chip["ref"]
    cu = []
    names = {**{n: s for n, s in P.net_id.items()}}
    who = {k: s for s, k in P.nid.items()}
    for bd, geo in enumerate([P.geo, P.geo2] if P.geo2 else [P.geo]):
        ref = P.conn["ref"] if P.conn and not bd else (P.mate or {}).get("ref")
        cu += [
            (
                Polygon(q["poly"]).buffer(0),
                l,
                who.get(names.get(q["net"]), q["net"] or "?"),
                bd,
            )
            for q in geo["pads"]
            if q["ref"] not in (chip, ref) and len(q["poly"]) > 2
            for l in q["layers"]
        ]
        cu += [
            (
                LineString([q["a"], q["b"]]).buffer(q["w"] / 2),
                q["layer"],
                who.get(names.get(q["net"]), q["net"]),
                bd,
            )
            for q in geo["tracks"]
            if q["net"] not in P.fresh_copper
        ]
        cu += [
            (
                Point(q["x"], q["y"]).buffer(q["d"] / 2),
                l,
                who.get(names.get(q["net"]), q["net"]),
                bd,
            )
            for q in geo["vias"]
            if q["net"] not in P.fresh_copper
            for l in P.layers
        ]
    if P.mate:  # a mating-board net counts as its signal
        m = {
            n: s + "~mate"
            for s, t in P.mate["targets"].items()
            for n in ([t["net"]] if isinstance(t.get("net"), str) else t.get("net", []))
        }
        cu = [(g, l, m.get(n, n), b) if b else (g, l, n, b) for g, l, n, b in cu]
    if R["rotation"] == 0:  # turned parts would need their pads moved first
        ign = lambda ref: P.ignored(ref)
        for (a, b, l), d in close_pairs(S, cu, limit).items():
            notes.append(f"{a} passes {b} at {d} mm on {l}")
    bad += [
        f"{s} could NOT be routed ({v['unrouted']} target(s) not reached): its pin or its target is boxed in"
        for s, v in R["nets"].items()
        if v.get("unrouted")
    ]
    use = Counter(
        q for v in R["pins"].values() for q in (v["number"], v.get("second")) if q
    )
    bad += [f"pin {q} is used {k} times" for q, k in use.items() if k > 1] + [
        f'{s} sits on reserved pin {v["number"]}'
        for s, v in R["pins"].items()
        if v["number"] in P.reserved
    ]
    for s, v in R["pins"].items():
        alt = P.pins[v["number"]][1]
        if v["function"] not in (
            "GPIO",
            "INPUT",
            "OUTPUT",
            "SELECT",
            "ADC",
            "PWM",
        ) and not any(re.fullmatch(v["function"], a) for a in alt):
            bad.append(f"{s}: pin {v['number']} has no {v['function']}")
    if R.get("contacts") and P.mate:
        k = Counter(
            q
            for s, x in R["contacts"].items()
            for q in ((x, x + 2) if P.signals[s]["pair"] else (x,))
        )
        bad += [f"contact {q} carries {n} signals" for q, n in k.items() if n > 1]
    return bad, notes


# ---------------------------------------------------------------- a routed board against the model answer
def uturns(P, skip=1.5):
    """Same rule as the router: heading over 2.4 mm windows, total swing above 135 degrees. The first `skip` mm is left out, because
    a fan-out that goes inwards to a via and comes back on another layer is not a U-turn; neither is anything under 5.6 mm long.
    """
    if len(P) < 2:
        return 0
    L = LineString(P)
    n = int((L.length - skip) / 0.4)
    q = [L.interpolate(skip + i * 0.4) for i in range(n + 1)]
    if len(q) <= 14:
        return 0
    h = [
        math.atan2(q[a + 6].y - q[a].y, q[a + 6].x - q[a].x)
        for a in range(0, len(q) - 6, 3)
    ]
    acc = hi = lo = 0
    for a, b in zip(h, h[1:]):
        acc += (b - a + math.pi) % (2 * math.pi) - math.pi
        hi, lo = max(hi, acc), min(lo, acc)
    return int(hi - lo > 2.36)


def through_resistor(pads):
    """{net: nets on the far side of a two-pad R or L}, so a series resistor counts as part of the signal."""
    by = defaultdict(list)
    out = defaultdict(set)
    for q in pads:
        if re.match(r"(R|FB|L)\d", q["ref"]):
            by[q["ref"]].append(q["net"])
    for v in by.values():
        if len(v) == 2 and all(v):
            out[v[0]].add(v[1])
            out[v[1]].add(v[0])
    return out


key = lambda t: (
    t["net"],
    t["layer"],
    *sorted((tuple(round(v, 2) for v in t["a"]), tuple(round(v, 2) for v in t["b"]))),
)


def measure_nets(
    geo,
    nets,
    starts,
    reach="all",
    area=None,
    unplaced=lambda ref: False,
    old=frozenset(),
):
    """(length, vias, uturns, what is still missing) of routed copper, followed outwards from the pads of the parts in `starts`.
    Every other pad must be connected, unless reach is 'any'. area = [x0, y0, x1, y1]: reaching this box is enough.
    old = tracks from before the model was made: their copper still connects, but U-turns are only counted up to it.
    """
    T = [t for t in geo["tracks"] if t["net"] in nets]
    V = [v for v in geo["vias"] if v["net"] in nets]
    length = sum(t["len"] for t in T)
    items = []
    worn = set()
    for q in geo["pads"]:
        if q["net"] in nets and len(q["poly"]) > 2:
            items.append(
                (
                    Polygon(q["poly"]).buffer(0.01),
                    set(q["layers"]),
                    q["ref"],
                    (q["x"], q["y"]),
                )
            )
    for t in T:
        items.append(
            (LineString([t["a"], t["b"]]).buffer(t["w"] / 2), {t["layer"]}, None, None)
        )
        worn.update([len(items) - 1] if key(t) in old else [])
    for v in V:
        items.append(
            (Point(v["x"], v["y"]).buffer(v["d"] / 2), {"*"}, None, (v["x"], v["y"]))
        )
    s = [a for a, i in enumerate(items) if i[2] in starts]
    if not s:
        return length, len(V), 0, "not on the pin"
    G = defaultdict(dict)
    tree = STRtree([i[0] for i in items])
    part = defaultdict(list)
    for a, (g, l, ref, mid) in enumerate(items):
        for b in map(int, tree.query(g, predicate="intersects")):
            if a < b and (l & items[b][1] or "*" in l | items[b][1]):
                p = items[b][3] or mid or g.intersection(items[b][0]).centroid.coords[0]
                G[a][b] = G[b][a] = p  # where the two meet
        if ref and re.match(r"(R|FB|L)\d", ref):
            part[ref].append(a)
    for v in part.values():
        if len(v) == 2:
            G[v[0]][v[1]] = items[v[1]][3]
            G[v[1]][v[0]] = items[v[0]][3]
    best = {a: 0 for a in s}
    via = {a: [(a, items[a][3])] for a in s}
    h = [(0, a) for a in s]
    while h:
        d, a = heapq.heappop(h)
        if d > best[a]:
            continue
        for b, p in G[a].items():
            e = d + math.dist(items[a][3] or via[a][-1][1], p) + 1e-6
            if e < best.get(b, 1e9):
                best[b] = e
                via[b] = via[a] + [(b, p)]
                heapq.heappush(h, (e, b))
    ends = [
        a
        for a, i in enumerate(items)
        if i[2]
        and i[2] not in starts
        and not (unplaced(i[2]) and a not in best and not G[a])
    ]
    got = [a for a in ends if a in best]
    lost = sorted({items[a][2] for a in ends if a not in best})
    if area:
        inbox = [
            a
            for a in best
            if a not in s
            and items[a][0].intersects(
                Polygon(
                    [
                        (area[0], area[1]),
                        (area[2], area[1]),
                        (area[2], area[3]),
                        (area[0], area[3]),
                    ]
                ).buffer(0.4)
            )
        ]
        got = got or inbox
        lost = [] if got else ["its edge of the region"]
    missing = (
        ""
        if got and (reach == "any" or not lost)
        else (
            "not started"
            if len(best) == len(s)
            else "still to reach " + ", ".join(lost[:4])
        )
    )
    seen = set()
    U = 0  # leg by leg, nearest first, like the router: a branch starts where it leaves the copper before it
    for e in sorted(got, key=lambda a: best[a]):
        w = via[e]
        k = max((i for i, (a, _) in enumerate(w) if a in seen), default=-1) + 1
        stop = next((i for i in range(k, len(w)) if w[i][0] in worn), len(w))
        U += uturns([p for _, p in w[k : stop + 1]], 0 if k else 1.5)
        seen |= {a for a, _ in w}
    return length, len(V), U, missing


def compare(P, R, now, now2=None):
    """One row per signal: copper added since the model was made (negative = old copper was removed), against what the model adds."""
    chip = P.chip["ref"]
    rows = []
    cost = (P.c.get("via_cost_mm", 5), P.c.get("uturn_cost_mm", 12))
    base = R.get("baseline", {})
    old = {key(t) for g in (P.geo, P.geo2) if g for t in g["tracks"]} - (
        {key(t) for t in P.geo["tracks"] if t["net"] in P.fresh_copper}
    )

    def one(geo, nets, starts, key, w, m, pin, reach="all", area=None):
        L, V, U, missing = measure_nets(geo, nets, starts, reach, area, P.ignored, old)
        b = base.get(key, [0, 0])
        rows.append(
            dict(
                signal=key,
                weight=w,
                pin=pin,
                model_pin=R["pins"].get(key, {}).get("port"),
                done=not missing,
                missing=missing,
                mine=(round(L - b[0], 1), V - b[1], U),
                model=(
                    round(m["length"] + m.get("pad_gap", 0), 1),
                    m["vias"],
                    m["uturns"],
                ),
            )
        )
        for k in ("mine", "model"):
            x = rows[-1][k]
            rows[-1][k + "_score"] = round(
                w * (x[0] + cost[0] * x[1] + cost[1] * x[2]), 1
            )

    hop = through_resistor(now["pads"])
    io = re.compile(P.chip.get("gpio_names", r"P[A-Z]\d+"))
    chip_nets = defaultdict(set)
    for q in now["pads"]:
        if q["ref"] == chip and q["num"].isdigit():
            chip_nets[q["net"]].add(P.pins.get(int(q["num"]), ("",))[0])
    gpio_net = {
        n for n, v in chip_nets.items() if n and all(io.match(x) for x in v)
    }  # a pull-up leads to a supply, which is not part of the signal
    for s, v in P.signals.items():
        if s not in R["nets"] or not v["nets"]:
            continue
        nets = set(v["nets"]) | {
            x for n in v["nets"] for x in hop.get(n, ()) if x in gpio_net
        }
        pin = next(
            (
                P.pins[int(q["num"])][0]
                for q in now["pads"]
                if q["ref"] == chip
                and q["net"] in nets
                and q["num"].isdigit()
                and int(q["num"]) in P.pins
            ),
            None,
        )
        start = {chip}
        if v["pair"]:  # a pair counts once, as in the router: its longer line
            halves = [measure_nets(now, {n}, start) for n in v["nets"]]
            one(
                now,
                {v["nets"][max(range(len(halves)), key=lambda i: halves[i][0])]},
                start,
                s,
                v["weight"],
                R["nets"][s],
                pin,
            )
        else:
            one(
                now,
                nets,
                start,
                s,
                v["weight"],
                R["nets"][s],
                pin,
                v["reach"],
                (v["target"] or {}).get("area"),
            )
        if now2 and s + "~mate" in R["nets"]:
            t = P.mate["targets"][s]
            if t.get("net"):
                n2 = {t["net"]} if isinstance(t["net"], str) else set(t["net"])
                one(
                    now2,
                    n2 if not v["pair"] else {sorted(n2)[0]},
                    {P.mate["ref"]},
                    s + "~mate",
                    v["weight"],
                    R["nets"][s + "~mate"],
                    None,
                )
    return rows


def baseline(P):
    """Copper each signal already had when the model was made; it is not part of anybody's score."""
    out = {}

    def add(key, geo, nets):
        out[key] = [
            round(sum(t["len"] for t in geo["tracks"] if t["net"] in nets), 2),
            sum(v["net"] in nets for v in geo["vias"]),
        ]

    for s, v in P.signals.items():
        if v["nets"]:
            add(s, P.geo, set(v["nets"][:1] if v["pair"] else v["nets"]))
        if P.mate and v["conn"] and P.mate["targets"][s].get("net"):
            n = P.mate["targets"][s]["net"]
            add(
                s + "~mate",
                P.geo2,
                {n} if isinstance(n, str) else set(n[:1] if v["pair"] else n),
            )
    return {k: v for k, v in out.items() if v != [0, 0]}
