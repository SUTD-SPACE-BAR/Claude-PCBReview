"""Turn a board and a config file into the router's input, and its output back into
signals, pins and millimetres. The method is described in the package's docstring."""

import json, math, re, subprocess
from collections import defaultdict
from pathlib import Path

import numpy as np
import shapely
import yaml
from shapely import affinity
from shapely.geometry import LineString, Point, Polygon
from shapely.strtree import STRtree

from pcbreview.model import BoardError, find_kicad_python

HERE = Path(__file__).resolve().parent
# mm: track width; copper to track centre; copper to via centre; width kept for a pair
TRACK, CLEAR_TRACK, CLEAR_VIA, PAIR = 0.15, 0.29, 0.42, 0.5


class ConfigError(SystemExit):
    """A mistake in the config, named. Exits with the message when nobody catches it."""


def symbol_pins(path):
    """{pin number: (port name, {alternate functions})} from a KiCad symbol whose pins list their alternates."""
    text = Path(path).read_text(encoding="utf-8")
    pins = {}
    for block in re.split(r"\n\s*\(pin \w+ \w+", text)[1:]:
        name = re.search(r'\(name "([^"]*)"', block)
        num = re.search(r'\(number "([^"]*)"', block)
        if name and num and num.group(1).isdigit():
            pins[int(num.group(1))] = (
                name.group(1),
                set(re.findall(r'\(alternate "([^"]*)"', block)),
            )
    return pins


class Board:
    """Copper of one board on the routing grid. `row` is where the board starts in the shared grid."""

    def __init__(self, geometry, layers, pitch, grid, row=0):
        self.g, self.layers, self.p, self.row = geometry, layers, pitch, row
        self.x0, self.y0 = grid["origin"]
        self.nx, self.ny = grid["size"]

    def node(self, x, y):
        return int(round((x - self.x0) / self.p)), int(round((y - self.y0) / self.p))

    def xy(self, i, j):
        return self.x0 + i * self.p, self.y0 + j * self.p

    def lattice(self):
        i, j = np.meshgrid(np.arange(self.nx), np.arange(self.ny))
        return shapely.points(
            self.x0 + i.ravel() * self.p, self.y0 + j.ravel() * self.p
        )

    def copper(self, skip_pad, turn, drop_nets=()):
        """{layer: [(shape, net)]}; `skip_pad` leaves pads out, `turn` moves the shapes of parts that rotate with the chip."""
        cu = {l: [] for l in self.layers}
        for q in self.g["pads"]:
            if skip_pad(q) or len(q["poly"]) < 3:
                continue
            s = turn(q["ref"], Polygon(q["poly"]).buffer(0))
            for l in q["layers"]:
                if l in cu:
                    cu[l].append((s, q["net"]))
        for q in self.g["vias"]:
            if q["net"] in drop_nets:
                continue
            for l in self.layers:
                cu[l].append((Point(q["x"], q["y"]).buffer(q["d"] / 2), q["net"]))
        for q in self.g["tracks"]:
            if q["layer"] in cu and q["net"] not in drop_nets:
                cu[q["layer"]].append(
                    (LineString([q["a"], q["b"]]).buffer(q["w"] / 2), q["net"])
                )
        for q in self.g["zones"]:
            if q["layer"] in cu:
                cu[q["layer"]].append((Polygon(q["poly"]).buffer(0), q["net"]))
        for l in self.layers:
            cu[l] += [(LineString(e).buffer(0.4), "#edge") for e in self.g["edges"]]
        return cu

    def owners(self, cu, net_id):
        """Per layer and for vias: 0 free, k = only net k may enter, -1 blocked."""
        pts = self.lattice()
        own = {}
        via = np.zeros(len(pts), int)

        def mark(arr, idx, ids):
            for k, v in zip(idx, ids):
                arr[k] = v if arr[k] in (0, v) else -1

        for l in self.layers:
            arr = np.zeros(len(pts), int)
            if cu[l]:
                tree = STRtree([s for s, _ in cu[l]])
                ids = np.array([net_id.get(n, -1) for _, n in cu[l]])
                a, b = tree.query(pts, predicate="dwithin", distance=CLEAR_TRACK - 1e-9)
                mark(arr, a, ids[b])
                a, b = tree.query(pts, predicate="dwithin", distance=CLEAR_VIA - 1e-9)
                mark(via, a, ids[b])
            own[l] = arr
        return own, via

    def pieces(self, nets, skip_pad, drop=False):
        """The nets' existing copper, joined into separate pieces: [[(shape, layers)]]."""
        c = [
            (Polygon(q["poly"]).buffer(0.02), q["layers"])
            for q in self.g["pads"]
            if q["net"] in nets and not skip_pad(q) and len(q["poly"]) > 2
        ]
        if not drop:
            c += [
                (LineString([q["a"], q["b"]]).buffer(q["w"] / 2 + 0.02), [q["layer"]])
                for q in self.g["tracks"]
                if q["net"] in nets
            ]
            c += [
                (Point(q["x"], q["y"]).buffer(q["d"] / 2 + 0.02), self.layers)
                for q in self.g["vias"]
                if q["net"] in nets
            ]
        root = list(range(len(c)))

        def find(a):
            while root[a] != a:
                a = root[a]
            return a

        for a in range(len(c)):
            for b in range(a):
                if set(c[a][1]) & set(c[b][1]) and c[a][0].intersects(c[b][0]):
                    root[find(a)] = find(b)
        out = defaultdict(list)
        for a, x in enumerate(c):
            out[find(a)].append(x)
        return list(out.values())

    def nodes_of(self, piece, own, nid):
        """Grid nodes a trace may end on to reach a piece; widened when a fine-pitch pad has no free node beside it."""
        S = set()
        for shape, layers in piece:
            for l in layers:
                if l not in self.layers:
                    continue
                d = self._near(shape, 0.8)
                if d:
                    m = min(d)[0]
                    S |= {(l, i, j) for r, i, j in d if r < 0.12 or r == m}
        free = (
            lambda l, i, j: 0 <= i < self.nx
            and 0 <= j < self.ny
            and own[l][j * self.nx + i] in (0, nid)
        )
        if not any(
            free(l, i + a, j + b)
            for l, i, j in S
            for a, b in ((0, 1), (1, 0), (0, -1), (-1, 0))
        ):
            for shape, layers in piece:
                for l in layers:
                    if l in self.layers:
                        S |= {
                            (l, i, j)
                            for r, i, j in self._near(shape, 0.8)
                            if r < 0.78 and free(l, i, j)
                        }
        return S

    def _near(self, shape, m):
        a, b, c, d = shape.bounds
        (i0, j0), (i1, j1) = self.node(a - m, b - m), self.node(c + m, d + m)
        return [
            (shape.distance(Point(*self.xy(i, j))), i, j)
            for i in range(max(0, i0), min(self.nx, i1 + 1))
            for j in range(max(0, j0), min(self.ny, j1 + 1))
        ]

    def spot(self, t, own):
        """Target given by hand: {point: [x, y]} or {area: [x0, y0, x1, y1]}, with optional layers."""
        L = t.get("layers", self.layers)
        if "point" in t:
            i, j = self.node(*t["point"])
            return {(l, i, j) for l in L}
        (i0, j0), (i1, j1) = self.node(*t["area"][:2]), self.node(*t["area"][2:])
        return {
            (l, i, j)
            for l in L
            for i in range(max(0, i0), min(self.nx, i1 + 1))
            for j in range(max(0, j0), min(self.ny, j1 + 1))
            if own[l][j * self.nx + i] == 0
        }


class Problem:
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.dir = self.path.parent
        self.c = c = yaml.safe_load(self.path.read_text(encoding="utf-8"))
        self.layers = c.get("layers", ["F.Cu", "B.Cu"])
        self.pitch = c.get("pitch", 0.4)
        self.chip = c["chip"]
        self.pins = symbol_pins(self.file(self.chip["symbol"]))
        if not self.pins:
            raise ConfigError(f"no pins found in {self.chip['symbol']}")
        self.geo = self.geometry(c["region"], c.get("geometry", "geometry.json"))
        self.conn = c.get("connector")
        self.mate = (self.conn or {}).get("mate")
        self.geo2 = (
            self.geometry(
                self.mate["region"], self.mate.get("geometry", "geometry_mate.json")
            )
            if self.mate
            else None
        )
        self.signals = self.read_signals()
        self.nid = {s: k + 1 for k, s in enumerate(self.signals)}
        self.net_id = {
            n: self.nid[s] for s, v in self.signals.items() for n in v["nets"]
        }
        ign = [re.compile(x) for x in c.get("ignore_parts", [])]
        self.ignored = lambda ref: any(r.fullmatch(ref) for r in ign)
        self.fresh_copper = set(self.net_id) if c.get("ignore_own_routing") else set()

    def file(self, p):
        p = Path(p).expanduser()
        return p if p.is_absolute() else self.dir / p

    def geometry(self, region, name):
        """Board snapshot beside the config. Kept once written, so a study does not shift while you route; delete it to refresh."""
        f = self.file(name)
        if not f.exists():
            export(self.file(self.c["board"]), f, region, self.layers)
        return json.loads(f.read_text())

    # ---- signals
    def pin_numbers(self, names):
        by = {n: k for k, (n, _) in self.pins.items()}
        by.update({n.split("_")[0]: k for n, k in list(by.items())})
        r = [x if isinstance(x, int) else by.get(x) for x in names]
        if None in r:
            raise ConfigError(f"unknown pin in {names}")
        return r

    def with_function(self, pattern):
        return sorted(
            k
            for k, (_, alt) in self.pins.items()
            if any(re.fullmatch(pattern, a) for a in alt)
        )

    def read_signals(self):
        S = {}
        self.buses = {}
        W = self.c.get("weights", {})
        io = sorted(
            k
            for k, (n, _) in self.pins.items()
            if re.match(self.chip.get("gpio_names", r"P[A-Z]\d+"), n)
        )
        self.reserved = self.pin_numbers(self.chip.get("reserved", []))
        av = {
            k: set(self.pin_numbers(v)) for k, v in self.chip.get("avoid", {}).items()
        }
        kinds = {
            "gpio": (io, ()),
            "input": (io, ()),
            "output": (io, ("output",)),
            "select": (io, ("select",)),
            "adc": (self.with_function(r"ADC\d*_INP?\d+"), ()),
            "pwm": (self.with_function(r"TIM\d+_CH\d"), ("pwm",)),
        }

        def add(name, v, **k):
            n = v.get("net", v.get("nets", []))
            S[name] = dict(
                nets=[n] if isinstance(n, str) else list(n),
                weight=v.get("weight", W.get(v.get("group"), 1)),
                stage=v.get("stage", 1),
                conn=bool(v.get("connector")),
                pair=bool(v.get("pair")),
                reach=v.get("reach", "all"),
                target=v.get("target"),
                contact=v.get("contact"),
                **k,
            )

        for name, v in self.c.get("signals", {}).items():
            if "pins" in v:
                p = self.pin_numbers(v["pins"])
                add(
                    name,
                    v,
                    fixed=p[0],
                    second=p[1] if v.get("pair") else None,
                    func=v.get("function", "GPIO"),
                )
            elif "function" in v:
                p = self.with_function(v["function"])
                if not p:
                    raise ConfigError(f"{name}: no pin offers {v['function']}")
                add(
                    name,
                    v,
                    choice=[q for q in p if q not in self.reserved],
                    func=v["function"],
                )
            else:
                p, a = kinds[v["kind"]]
                bad = set().union(*[av.get(x, set()) for x in a]) if a else set()
                add(
                    name,
                    v,
                    choice=[q for q in p if q not in bad and q not in self.reserved],
                    func=v["kind"].upper(),
                )
        for bus, b in self.c.get("buses", {}).items():
            opt = {
                i: {
                    s: [
                        q
                        for q in self.with_function(re.escape(i + "_" + f))
                        if q not in self.reserved
                        and q not in self.pin_numbers(b.get("never", []))
                    ]
                    for s, f in b["signals"].items()
                }
                for i in b["peripherals"]
            }
            use = [i for i in b["peripherals"] if all(opt[i].values())]
            self.buses[bus] = dict(
                insts=use,
                opt=opt,
                roles=list(b["roles"]),
                avoid={
                    (r, i): p
                    for r, v in b["roles"].items()
                    for i, p in v.get("avoid", {}).items()
                    if i in use
                },
                funcs=b["signals"],
            )
            for r, v in b["roles"].items():
                for s in b["signals"]:
                    add(
                        f"{r}_{s}",
                        {
                            **v,
                            "nets": [v["nets"][s]] if v.get("nets") else [],
                            "target": (v.get("targets") or {}).get(s),
                        },
                        bus=(bus, r, s),
                        func=None,
                    )
        return S

    # ---- router input
    def build(self, rotation=0, stage="fast", start=None):
        """Write nothing, return (text, boards). stage: fast (stage 1 signals), slow (the rest, stage 1 frozen), connector (contacts, both boards)."""
        c = self.c
        chip = self.chip["ref"]
        up = Board(
            self.geo, self.layers, self.pitch, self.grid(self.geo, c.get("grid"))
        )
        part = self.geo["parts"].get(chip)
        if not part:
            raise ConfigError(f"{chip} is not in the region")
        C = (part["x"], part["y"])
        mine = {
            r
            for r, q in self.geo["parts"].items()
            if q["sheet"] == self.chip.get("sheet")
            or r in self.chip.get("turns_with_it", [])
        } | {chip}
        turn = lambda ref, s: (
            affinity.rotate(s, -rotation, origin=C) if ref in mine and rotation else s
        )
        cr = self.conn["ref"] if self.conn else None
        lo, hi = self.conn["contacts"] if self.conn else (0, 0)
        usable = lambda q: q["num"].isdigit() and lo <= int(q["num"]) <= hi
        skip = lambda q: q["ref"] == chip or (q["ref"] == cr and usable(q))
        cu = up.copper(skip, turn, self.fresh_copper)
        pads = {}
        inner = []
        for q in self.geo["pads"]:
            if q["ref"] != chip or not q["num"].isdigit():
                continue
            s = turn(chip, Polygon(q["poly"]))
            x, y = s.centroid.coords[0]
            ang = -math.radians(part["rot"] + rotation)
            v = (x - C[0], y - C[1])
            n = max(
                (
                    (math.cos(ang + k * math.pi / 2), math.sin(ang + k * math.pi / 2))
                    for k in range(4)
                ),
                key=lambda n: n[0] * v[0] + n[1] * v[1],
            )
            d = [n[0] * (a - x) + n[1] * (b - y) for a, b in s.exterior.coords]
            r = n[0] * v[0] + n[1] * v[1]
            pads[int(q["num"])] = (x, y, n, max(d), r, s)
        far = max(p[4] for p in pads.values())
        top = "B.Cu" if part["back"] else "F.Cu"
        for k in [k for k, p in pads.items() if p[4] < 0.5 * far]:
            cu[top].append((pads.pop(k)[5], "#chip"))  # exposed pad
        half = max(p[3] for p in pads.values())
        ax = min(p[4] for p in pads.values()) - half - 0.15, far + half + 0.15
        n0 = next(iter(pads.values()))[2]
        t0 = (-n0[1], n0[0])
        box = lambda h: Polygon(
            [
                (
                    C[0] + a * h * n0[0] + b * h * t0[0],
                    C[1] + a * h * n0[1] + b * h * t0[1],
                )
                for a, b in ((-1, -1), (1, -1), (1, 1), (-1, 1))
            ]
        )
        cu[top].append((box(ax[1]).difference(box(ax[0])), "#chip"))
        for k in c.get("keepouts", []):
            P = [pads[q] for q in self.pin_numbers(k["beside_pins"])]
            x, y = np.mean([p[0] for p in P]), np.mean([p[1] for p in P])
            n = P[0][2]
            t = (-n[1], n[0])
            w = k["width"] / 2
            cu[k.get("layer", top)].append(
                (
                    Polygon(
                        [
                            (x + n[0] * a + t[0] * b, y + n[1] * a + t[1] * b)
                            for a, b in (
                                (k["from"], -w),
                                (k["to"], -w),
                                (k["to"], w),
                                (k["from"], w),
                            )
                        ]
                    ),
                    "#keepout",
                )
            )
        own, via = up.owners(cu, self.net_id)
        boards = [up]
        two = stage == "connector" and self.mate
        NX, NY = up.nx, up.ny
        if two:
            low = Board(
                self.geo2,
                self.layers,
                self.pitch,
                self.grid(self.geo2, self.mate.get("grid")),
                up.ny + 1,
            )
            boards.append(low)
            NX, NY = max(up.nx, low.nx), up.ny + 1 + low.ny
        self.NX, self.NY = NX, NY
        at = lambda b, l, i, j: (self.layers.index(l) * NY + b.row + j) * NX + i
        grid = {l: -np.ones((NY, NX), int) for l in self.layers}
        vg = -np.ones((NY, NX), int)
        contacts = defaultdict(list)
        cl = self.conn.get("layer", "B.Cu") if self.conn else None

        def add_contacts(b, ref, layer, base, via_, geo):
            shapes = []
            for q in geo["pads"]:
                if q["ref"] == ref and usable(q):
                    i, j = b.node(q["x"], q["y"])
                    contacts[base + int(q["num"])] = [
                        at(b, layer, i + d, j) for d in (-1, 0, 1)
                    ]
                    shapes.append(Polygon(q["poly"]))
            if not shapes:
                raise ConfigError(
                    f"connector {ref} has no usable contacts in the region"
                )
            for k in STRtree(shapes).query(
                b.lattice(), predicate="dwithin", distance=CLEAR_VIA - 1e-9
            )[0]:
                via_[k] = -1

        if self.conn:
            add_contacts(up, cr, cl, 0, via, self.geo)
        for l in self.layers:
            grid[l][: up.ny, : up.nx] = own[l].reshape(up.ny, up.nx)
        vg[: up.ny, : up.nx] = via.reshape(up.ny, up.nx)
        out = [
            f'COST {self.pitch} {c.get("via_cost_mm", 5)} {c.get("uturn_cost_mm", 12)} {c.get("clash_cost", 90)}'
        ]
        lower = {}
        if two:
            tg = self.mate["targets"]
            mid = {
                s: 1000 + k
                for k, s in enumerate(s for s, v in self.signals.items() if v["conn"])
            }
            nets2 = {
                n: mid[s]
                for s in mid
                for n in (
                    [tg[s]["net"]]
                    if isinstance(tg[s].get("net"), str)
                    else tg[s].get("net", [])
                )
            }
            mr = self.mate["ref"]
            ign = [re.compile(x) for x in self.mate.get("ignore_parts", [])]
            skip2 = lambda q: (q["ref"] == mr and usable(q)) or any(
                r.fullmatch(q["ref"]) for r in ign
            )
            own2, via2 = low.owners(
                low.copper(
                    skip2, lambda r, s: s, set(nets2) if self.fresh_copper else ()
                ),
                nets2,
            )
            add_contacts(low, mr, self.mate.get("layer", "F.Cu"), 1000, via2, self.geo2)
            for l in self.layers:
                grid[l][low.row :, : low.nx] = own2[l].reshape(low.ny, low.nx)
            vg[low.row :, : low.nx] = via2.reshape(low.ny, low.nx)
            for s in mid:
                t = tg[s]
                S = (
                    low.spot(t, own2)
                    if "point" in t or "area" in t
                    else set().union(
                        *[
                            low.nodes_of(p, own2, mid[s])
                            for p in low.pieces(
                                set(
                                    [t["net"]]
                                    if isinstance(t["net"], str)
                                    else t["net"]
                                ),
                                lambda q: skip2(q) or q["ref"] == mr,
                                bool(self.fresh_copper),
                            )
                        ]
                    )
                )
                if not S:
                    raise ConfigError(f"{s}: nothing to reach on the mating board")
                lower[s] = (mid[s], [at(low, *q) for q in sorted(S)])
        out.insert(
            0,
            f"GRID {NX} {NY} {len(self.layers)}\n"
            + "\n".join(" ".join(map(str, a.ravel())) for a in [*grid.values(), vg]),
        )
        for num, (x, y, n, h, _, _) in sorted(pads.items()):
            e = []
            for s in (1, -1):
                ex, ey = x + s * n[0] * (h + 0.5), y + s * n[1] * (h + 0.5)
                i0, j0 = up.node(ex, ey)
                e += [
                    (at(up, top, i, j), round(math.dist((ex, ey), up.xy(i, j)), 3))
                    for i in range(i0 - 2, i0 + 3)
                    for j in range(j0 - 2, j0 + 3)
                    if 0 <= i < up.nx
                    and 0 <= j < up.ny
                    and math.dist((ex, ey), up.xy(i, j)) < 0.5
                ]
            name, alt = self.pins.get(num, ("", set()))
            t = sorted(
                {
                    (int(a), int(b))
                    for f in alt
                    for a, b in re.findall(r"^TIM(\d+)_CH(\d)$", f)
                }
            )
            ln = re.search(r"\d+", name)
            out.append(
                f"PIN {num} {ln.group() if ln else 0} {len(t)} "
                + " ".join(f"{a} {b}" for a, b in t)
                + f" {len(e)} "
                + " ".join(f"{a} {b}" for a, b in e)
            )
        lst = lambda v: f"{len(v)} " + " ".join(map(str, v))
        out += [f"CONTACT {k} {lst(v)}" for k, v in contacts.items()]
        out.append("RESERVE " + lst(self.reserved))
        live = [
            s for s, v in self.signals.items() if stage != "fast" or v["stage"] == 1
        ]
        skip_t = lambda q: q["ref"] in (chip, cr) or self.ignored(q["ref"])
        for s in live:
            v = self.signals[s]
            if v["target"]:
                T = [up.spot(v["target"], own)]
            else:
                T = [
                    up.nodes_of(p, own, self.nid[s])
                    for p in up.pieces(set(v["nets"]), skip_t, bool(self.fresh_copper))
                ]
                T = [t for t in T if t]
                if v["reach"] == "any" and T:
                    T = [set().union(*T)]
                if v["reach"] == "largest" and T:
                    T = [max(T, key=len)]
            if not T and not v["conn"]:
                raise ConfigError(
                    f"{s}: nothing to reach on the board (net {v['nets']}); give it a target"
                )
            if any(not t for t in T):
                raise ConfigError(f"{s}: its target area has no free spot")
            hold_c = v["contact"] if v["conn"] else None
            if hold_c and not two:
                T = T + [
                    {
                        (cl, *up.node(q["x"], q["y"]))
                        for q in self.geo["pads"]
                        if q["ref"] == cr
                        and q["num"]
                        in (str(hold_c), str(hold_c + 2) if v["pair"] else "")
                    }
                ]  # before the connector stage a held contact is simply a target
            con = 0 if not v["conn"] or (hold_c and not two) else 2 if two else 1
            out.append(
                f"NET {s} {self.nid[s]} {v['weight']} {int(v['pair'])} {con} {len(T)} "
                + " ".join(lst([at(up, *q) for q in sorted(t)]) for t in T)
            )
        for b, B in self.buses.items():
            roles = [
                r
                for r in B["roles"]
                if any(self.signals[s].get("bus", ("",) * 3)[1] == r for s in live)
            ]
            if not roles:
                continue
            out.append(
                f"BUS {b} {len(roles)} {' '.join(roles)} {len(B['insts'])} {' '.join(B['insts'])}"
            )
            out += [
                f"OPTION {b} {i} {s} {lst(p)}"
                for i in B["insts"]
                for s, p in B["opt"][i].items()
            ]
            out += [
                f"DISCOURAGE {b} {r} {i} {p}"
                for (r, i), p in B["avoid"].items()
                if r in roles
            ]
        for s in live:
            v = self.signals[s]
            hold = (
                start
                and s in start["pins"]
                and (stage == "connector" or (stage == "slow" and v["stage"] == 1))
            )
            if v.get("bus"):
                out.append(f"MEMBER {s} {' '.join(v['bus'])}")
            if v.get("second"):
                out.append(f"PAIRPINS {v['fixed']} {v['second']}")
            if hold or v.get("fixed"):
                out.append(
                    f"FIX {s} {start['pins'][s]['number'] if hold else v['fixed']}"
                )
            elif v.get("choice"):
                out.append(f"CHOICE {s} {lst(v['choice'])}")
            if start and s in start["pins"] and not hold:
                out.append(f"START {s} {start['pins'][s]['number']}")
            if hold and stage == "slow":
                out += [f"ROUTE {s} {lst(start['raw'][s])}", f"FREEZE {s}"]
        if start:
            out += [
                f"STARTROLE {self.role_bus(r)} {r} {i}"
                for r, i in start["roles"].items()
                if any(self.signals[s].get("bus", ("",) * 3)[1] == r for s in live)
            ]
        R = c.get("rules", {})
        for k in R.get("different_interrupt_lines", []):
            k = [s for s in k if s in live]
            if len(k) > 1:
                out.append(f"UNIQUE {len(k)} {' '.join(k)}")
        for k in R.get("own_timer", []):
            if all(s in live for s in k):
                out.append(f"TIMER {len(k)} {' '.join(k)}")
        if two:
            slots = [-1] * (
                max(
                    int(q["num"])
                    for q in self.geo["pads"]
                    if q["ref"] == cr and q["num"].isdigit()
                )
                + 1
            )
            slots[0] = -9
            for v in self.conn.get("power", {}).values():
                for k in v:
                    slots[k] = -2
            for k in self.conn.get("taken", []):
                slots[k] = -3
            for k in [
                *self.conn.get("fixed_ground", []),
                *range(1, lo),
                *range(hi + 1, len(slots)),
            ]:
                slots[k] = -9 if slots[k] == -1 else slots[k]
            slots = slots[: max(hi, max(self.conn.get("fixed_ground", [0]))) + 1]
            out.append("SLOTS " + lst(slots))
            out += [f"GUARD {s}" for s in self.conn.get("guard", [])]
            off = self.mate.get("pair_start", [0, 0])
            out.append(
                f"PAIRCONTACT {int(self.conn.get('pair_contacts') == 'even')} {int(round(off[0] / self.pitch)) + int(round(off[1] / self.pitch)) * NX}"
            )
            out += [
                f"HOLD {s} {v['contact']}"
                for s, v in self.signals.items()
                if v["conn"] and v["contact"]
            ]
            for s in lower:
                out.append(f"MATE {s} {lower[s][0]} {lst(lower[s][1])}")
            for s, k in (start or {}).get("contacts", {}).items():
                out.append(f"STARTCONTACT {s} {k}")
        if start and start.get("stage") == stage != "slow":
            out += [
                f"ROUTE {s} {lst(r)}" for s, r in start["raw"].items()
            ]  # the same grid: begin from its routes, so a search can only improve on it
        self.pad_at = {k: v[:2] for k, v in pads.items()}
        self.boards = boards
        return "\n".join(out) + "\nEND\n"

    def role_bus(self, r):
        return next(b for b, B in self.buses.items() if r in B["roles"])

    def grid(self, geo, g):
        if g:
            return g
        x0, y0, x1, y1 = geo["region"]
        p = self.pitch
        o = next(
            (
                (q["x"], q["y"])
                for q in geo["pads"]
                if self.conn
                and q["ref"] in (self.conn["ref"], (self.mate or {}).get("ref"))
                and q["num"].isdigit()
            ),
            (x0, y0),
        )
        a, b = (
            o[0] - math.floor((o[0] - x0) / p) * p,
            o[1] - math.floor((o[1] - y0) / p) * p,
        )
        return dict(origin=[a, b], size=[int((x1 - a) / p) + 1, int((y1 - b) / p) + 1])

    # ---- router output
    def decode(self, raw, rotation, stage):
        NX, PL = self.NX, self.NX * self.NY
        roles = raw["roles"]
        pins = {}
        nets = {}
        contacts = {}

        def line(path):
            """grid nodes -> [[layer, [[x, y], ...]], ...]; a new entry starts at every via or branch"""
            out = []
            last = None
            for a in path:
                if a < 0:
                    last = None
                    continue
                l, r = divmod(a, PL)
                j, i = divmod(r, NX)
                b = next(b for b in reversed(self.boards) if j >= b.row)
                q = [round(v, 3) for v in b.xy(i, j - b.row)]
                if last != l:
                    out.append([self.layers[l], [q]])
                    last = l
                else:
                    P = out[-1][1]
                    if (
                        len(P) > 1
                        and abs(
                            (P[-1][0] - P[-2][0]) * (q[1] - P[-1][1])
                            - (P[-1][1] - P[-2][1]) * (q[0] - P[-1][0])
                        )
                        < 1e-9
                        and (P[-1][0] - P[-2][0]) * (q[0] - P[-1][0])
                        + (P[-1][1] - P[-2][1]) * (q[1] - P[-1][1])
                        > 0
                    ):
                        P[-1] = q
                    else:
                        P.append(q)
            return out

        for s, v in raw["nets"].items():
            nets[s] = dict(
                weight=v["w"],
                length=round(v["len"], 1),
                vias=v["vias"],
                uturns=v["uturns"],
                route=line(v["path"]),
            )
            if v.get("open"):
                nets[s]["unrouted"] = v["open"]
                nets[s]["length"] = round(
                    max(0, v["len"] - 3000 / v["w"] * v["open"]), 1
                )  # the length included the penalty
            if s.endswith("~mate"):
                continue
            if nets[s]["route"]:
                nets[s]["pad_gap"] = round(
                    math.dist(nets[s]["route"][0][1][0], self.pad_at[v["pin"]]), 2
                )  # a route starts just outside the pad; real tracks start on it
            g = self.signals[s]
            f = (
                g["func"]
                or f"{roles[g['bus'][1]]}_{self.buses[g['bus'][0]]['funcs'][g['bus'][2]]}"
            )
            pins[s] = dict(number=v["pin"], port=self.pins[v["pin"]][0], function=f)
            if g.get("second"):
                pins[s].update(
                    second=g["second"], second_port=self.pins[g["second"]][0]
                )
            if v["contact"] > 0:
                contacts[s] = v["contact"]
            elif g.get("contact"):
                contacts[s] = g["contact"]
        return dict(
            rotation=rotation,
            stage=stage,
            score=round(
                raw["wire"]
                + raw["rules"]
                + self.c.get("clash_cost", 90) * raw["clashes"],
                1,
            ),
            clashes=raw["clashes"],
            rule_penalty=raw["rules"],
            vias=raw["vias"],
            uturns=raw["uturns"],
            length=round(raw["length"], 1),
            roles=roles,
            pins=pins,
            contacts=contacts,
            nets=nets,
            raw={s: v["path"] for s, v in raw["nets"].items()},
        )


def export(board, out, region, layers):
    try:
        py = find_kicad_python()
    except BoardError as exc:
        raise ConfigError(str(exc)) from exc
    r = subprocess.run(
        [
            py,
            str(HERE / "export_kicad.py"),
            str(board),
            str(out),
            *map(str, region),
            *layers,
        ],
        capture_output=True,
        text=True,
    )
    if r.returncode or not Path(out).exists():
        raise ConfigError("board export failed:\n" + r.stderr[-1500:])
    print(r.stdout.strip().split("\n")[-1])
