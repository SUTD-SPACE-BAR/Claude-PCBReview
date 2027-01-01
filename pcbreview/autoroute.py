"""Route a board to a list of goals, without anybody steering.

    python -m pcbreview.autoroute board.kicad_pcb --start goals.yaml
    python -m pcbreview.autoroute goals.yaml
    python -m pcbreview.autoroute goals.yaml --show 7

The router (`router`) answers one question: these nets, this order, these
weights. Getting a board out of it took somebody who read each answer, saw that
a clock had three vias, made vias dearer for that net and asked again, some
forty times. That loop is mechanical, and it is this file.

You say what you want once: goals for everything, and what the important nets
have to keep to. It then tries orders and weights by itself, turns every
requirement a try missed into the weights of the next, and stops when it has
as many different solutions as asked, or has used up its tries or its minutes.
It says which, in about twenty lines.

What counts as a solution
-------------------------
Every net routed, every gap checked against true shapes, every requirement met,
and, where KiCad is installed, no error in KiCad's own DRC that the board did
not have before. That last one is run on a copy inside the record. **The board
itself is never written to.**

Two solutions are different when a good part of the track of one runs somewhere
else (`DIFFERENT`). Otherwise the better one is kept and the other is not
mentioned.

The record
----------
Beside the goals file, `<goals>.record/`. Every try is kept: its weights, what it
measured, what it missed and by how much, and its tracks. So

* a near miss can be looked at, drawn or saved like a solution;
* **a changed requirement is judged on the tries that are there first**. Relax
  one, and a near miss may be an answer at once, with nothing routed;
* running again goes on where it stopped.

Tries belong to a question: this board file, these nets, this region, these
rules. Change one of those and a new folder is begun.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import (ProcessPoolExecutor, ThreadPoolExecutor,
                                as_completed)
from dataclasses import dataclass, field
from multiprocessing import get_context
from pathlib import Path

import yaml
from shapely.geometry import LineString, Point, box
from shapely.ops import unary_union

from pcbreview import (drc, native, probe, returns, router, solvepool, tidy,
                       widen)
from pcbreview.intent import looks_like_ground
from pcbreview.model import find_kicad_python

#: What a goals file may say, and what is used when it does not.
DEFAULTS = {
    "board": None, "region": "whole", "nets": ["*"], "leave": [], "layers": None,
    "ground": None, "fast": [], "slow": [],
    "parallel": router.PARALLEL, "via_mm": router.VIA_COST / 10, "keep": 0.0,
    "track": None, "clearance": None, "via": None, "drill": None, "pitch": None,
    "via_in_pad": None, "through_pours": False,
    "solutions": 3, "tries": 24, "minutes": 10, "kicad": True,
    "require": {}, "important": {},
}
#: What can be required, of everything or of one net: (is it a maximum, unit).
MEASURES = {"vias": (True, ""), "mm": (True, " mm"), "in_ground_mm": (True, " mm"),
            "parallel": (False, "%"), "ground": (False, "%"),
            "average_width": (False, " mm")}
#: Of one net only: where it may run (but for the way out of a pad on another
#: layer), and how wide it would like to be.
OF_A_NET = (*MEASURES, "layers", "width")
#: Tries at once. Not the number of processors: the weights of each round come
#: from the rounds before it, and an answer should not depend on the computer.
ROUND = 8
BIG_ROUND, BIG = 6, 1_000_000
#: The share of its track that has to run elsewhere for a solution to be another.
DIFFERENT = 0.15
#: How often the weights of one net may be doubled, and the ends of the others.
MOST, LEAST = 16.0, 0.25
#: mm: a gap KiCad measures this much short is rounding, and the track is made
#: that much slimmer. Pads arrive here as polygons.
TRIM_MM = 0.012
#: mm of track for each of its pads that a net may have on a layer it was not
#: given: out of the pad and to a via.
STUB_MM = 2.0
#: mm of a net that may lack ground whatever share was asked: at its own pins and
#: vias the ground has holes, and of a net of 3 mm that is most of it.
PIN_MM = 2.5
#: DRC messages that are not about copper.
_NOT_COPPER = ("silk", "lib_", "text_", "courtyard", "footprint", "extra_",
               "missing_", "duplicate_", "net_conflict", "item_on_disabled")


class GoalsError(Exception):
    """The goals file asks for something that is not there, and this says what."""


def _hits(name: str, patterns) -> bool:
    return any(name == p or fnmatch.fnmatchcase(name, p) for p in patterns)


def _number(key: str, value):
    """`60%`, `0.6` and `60` are one share; anything else is a plain number."""
    percent = MEASURES.get(key, (0, ""))[1] == "%"
    try:
        given = float(str(value).rstrip("% "))
    except ValueError:
        raise GoalsError(f"{key}: {value!r} is not a number") from None
    return given / 100 if percent and (given > 1 or "%" in str(value)) else given


def load_goals(path: str | Path) -> dict:
    path = Path(path)
    given = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    unknown = sorted(set(given) - set(DEFAULTS))
    if unknown:
        raise GoalsError(f"{path.name}: {', '.join(unknown)} means nothing here. "
                         f"There are: {', '.join(DEFAULTS)}")
    goals = {**DEFAULTS, **{k: v for k, v in given.items() if v is not None}}
    if not goals["board"]:
        raise GoalsError(f"{path.name} names no board")
    goals["board"] = str((path.parent / goals["board"]).resolve())
    for key in ("nets", "leave", "fast", "slow", "layers", "ground"):
        if isinstance(goals[key], str):
            goals[key] = [v.strip() for v in goals[key].split(",")]
    for who, asked, known in [("require", goals["require"], MEASURES)] + [
            (net, wish, OF_A_NET) for net, wish in goals["important"].items()]:
        asked = asked or {}
        unknown = sorted(set(asked) - set(known))
        if unknown:
            raise GoalsError(f"{who}: {', '.join(unknown)} cannot be required. "
                             f"There are: {', '.join(known)}")
    goals["require"] = {k: _number(k, v) for k, v in goals["require"].items()}
    # "A | B": the same wish for several. Net names have commas in them.
    goals["important"] = {
        net.strip(): {k: ([v] if isinstance(v, str) else list(v)) if k == "layers"
              else _number(k, v) for k, v in (wish or {}).items()}
        for nets, wish in goals["important"].items() for net in nets.split(" | ")}
    return goals


# ---------------------------------------------------------------------------
# The question, as the router wants it
# ---------------------------------------------------------------------------

class Job:
    """One board and one set of nets, ready to be tried many times."""

    def __init__(self, goals: dict):
        self.goals = goals
        self.whole = board = probe.load(goals["board"])
        b = board.outline.bounds
        self.region = (tuple(round(v, 3) for v in b) if goals["region"] == "whole"
                       else probe.parse_box(",".join(map(str, goals["region"]))
                                            if not isinstance(goals["region"], str)
                                            else goals["region"]))
        frame = box(*self.region)
        self.grounds = goals["ground"] or returns.ground_layers(board)
        nets = []
        for net in board.nets.values():
            here = [p for p in board.pads_on_net(net.name)
                    if frame.contains(Point(p.pos))] if net.name else []
            if (len(here) > 1 and _hits(net.name, goals["nets"])
                    and not _hits(net.name, goals["leave"])
                    and (not looks_like_ground(net.name)
                         or net.name in goals["nets"])):
                nets.append(net.name)
        for pattern in (*goals["nets"], *goals["important"]):
            if not any(_hits(n.name, [pattern]) for n in board.nets.values()):
                raise GoalsError(f"no net on this board matches {pattern!r}")
        if not nets:
            raise GoalsError("no net here has two pads in the region to join")
        #: {net: what is asked of it}, each wish from the last pattern that hits
        self.asks: dict[str, dict] = {}
        for pattern, wish in goals["important"].items():
            for net in nets:
                if _hits(net, [pattern]):
                    self.asks.setdefault(net, {}).update(wish)
        # A net that must have ground beside it is one that is fast.
        self.fast = returns.fast_nets(
            board, [*goals["fast"], *(n for n, a in self.asks.items() if "ground" in a)],
            goals["slow"])
        self.layers = goals["layers"] or self._layers(nets)
        given = {k: goals[k] for k in ("track", "clearance", "via", "drill", "pitch")}
        self.rules = router.rules_for(board, nets, **{
            **router.as_drawn(board, nets),
            **{k: v for k, v in given.items() if v is not None}})
        # A board too large for the finest grid gets the finest it has room for.
        points = (self.region[2] - self.region[0]) * (self.region[3] - self.region[1])
        finest = math.sqrt(points * len(self.layers) / (0.98 * router.MAX_CELLS))
        self.notes: list[str] = []
        if finest > self.rules["pitch"] and goals["pitch"] is None:
            self.rules["pitch"] = math.ceil(finest * 200) / 200
            self.notes.append(f"a large board: a grid of {self.rules['pitch']:g} mm "
                              f"instead of {router.RULES['pitch']:g}. Parts of it, by "
                              f"region, come out tighter")
        in_pad = goals["via_in_pad"]
        self.in_pad = router.uses_via_in_pad(board) if in_pad is None else in_pad
        self.bare = board.without_routing(nets, self.region)
        self.nets, self.necks = nets, []
        self._starts()
        self.wish = {n: a["width"] for n, a in self.asks.items()
                     if a.get("width", 0) > self.rules["track"]}
        cells = self.view.nx * self.view.ny * len(self.layers)
        self.round = BIG_ROUND if BIG < cells < 4 * BIG else 4 if cells > BIG else ROUND
        self.seconds = min(120.0, 30.0 + 0.6 * len(self.nets))
        #: most of what makes it parallel is found here, so it is not cut short
        self.tidy = 45.0

    def _layers(self, nets) -> list[str]:
        """The layers these nets use now, and the outer two."""
        now = {t.layer for n in nets for t in self.whole.tracks_on_net(n)}
        stack = self.whole.copper_layers
        return [l for l in stack if l in now or l in (stack[0], stack[-1])]

    def field(self, board, nets) -> router.Field:
        return router.Field(
            board, nets, self.region, self.layers, self.rules,
            self.goals["through_pours"], (), self.grounds, self.fast, None,
            self.in_pad, self.whole if self.goals["keep"] else None,
            allowed={n: a["layers"] for n, a in self.asks.items() if "layers" in a})

    def _starts(self) -> None:
        """Every net must have somewhere to start. Pins too close together get a
        slim neck; a net that still has none is left out, by name."""
        self.view = self.field(self.bare, self.nets)
        stuck = {net: [p for pads, cells in self.view.pieces(net) if not cells
                       for p in pads or ["loose copper"]] for net in self.nets}
        stuck = {n: p for n, p in stuck.items() if p}
        if not stuck:
            return
        slimmest = min((t.width_mm for t in self.whole.tracks),
                       default=self.rules["track"])
        pads = [p for ps in stuck.values() for p in ps if p != "loose copper"]
        self.necks, left = widen.necks(self.view, pads, slimmest)
        self.bare = self.bare.with_routing(self.necks)
        gone = {n for n in stuck if set(stuck[n]) & {*left, "loose copper"}}
        self.nets = [n for n in self.nets if n not in gone]
        self.view = self.field(self.bare, self.nets)
        still = {n for n in stuck if n not in gone
                 and any(not cells for _, cells in self.view.pieces(n))}
        if still:
            self.nets = [n for n in self.nets if n not in still]
            self.view = self.field(self.bare, self.nets)
        gone |= still
        if self.necks:
            thin = min(n[6] for n in self.necks)
            self.notes.append(f"{len(pads) - len(left)} pins are too close together "
                              f"for a whole track and got a neck, {thin:g} mm at the "
                              f"slimmest, as this board has already")
        if gone:
            self.notes.append("LEFT OUT, no track can start at a pad of theirs: "
                              + ", ".join(sorted(gone)) + ". Try a slimmer track, "
                              "or pitch: 0.05")
        if not self.nets:
            raise GoalsError("no track can start at any of these nets")

    def key(self) -> str:
        """Tries belong to one question, and to one version of the router."""
        digest = hashlib.sha256(Path(self.goals["board"]).read_bytes())
        for name in ("router.py", "widen.py", "native/route.cpp"):
            digest.update(Path(__file__).with_name(name.split("/")[0]).joinpath(
                *name.split("/")[1:]).read_bytes())
        digest.update(json.dumps(
            [self.nets, self.region, self.layers, self.rules, self.grounds,
             sorted(self.fast), self.in_pad, self.goals["through_pours"],
             self.goals["keep"], self.necks], sort_keys=True).encode())
        return digest.hexdigest()[:10]


# ---------------------------------------------------------------------------
# One try
# ---------------------------------------------------------------------------

@dataclass
class Try:
    number: int
    #: seed, parallel, via_mm, seconds, first, weigh: {net: [via, ground, company]}
    #: and from: the try it went on from, or 0
    knobs: dict
    #: "solved", "unfinished", or "broken" when the router itself failed
    status: str = "broken"
    why: str = ""
    score: float = math.inf
    total: dict = field(default_factory=dict)
    nets: dict = field(default_factory=dict)
    #: [[nets], layer, x, y] where nets still want one place
    clashes: list = field(default_factory=list)
    no_path: list = field(default_factory=list)
    faults: list = field(default_factory=list)
    #: what KiCad's DRC found that is not on the board today; None: not asked
    kicad: list | None = None
    #: pads the DRC finds joined to their pour by fewer spokes than asked
    spokes: int = 0
    routes: list = field(default_factory=list)
    #: [who, what, wanted, got, by how much as a share]; worked out, never stored
    misses: list = field(default_factory=list)

    @property
    def legal(self) -> bool:
        return self.status == "solved" and not self.kicad

    @property
    def good(self) -> bool:
        return self.legal and not self.misses

    @property
    def distance(self) -> tuple:
        """How near to a solution; the smallest is the nearest."""
        open_nets = len({n for c in self.clashes for n in c[0]} | set(self.no_path))
        return (self.status == "broken", open_nets, len(self.faults)
                + len(self.kicad or ()), sum(m[4] for m in self.misses), self.score)

    def found(self) -> list[router.Route]:
        return [router.Route(net, True, [tuple(t) for t in tracks],
                             [tuple(v) for v in vias])
                for net, tracks, vias in self.routes]


def attempt(job: Job, number: int, knobs: dict, begin=None) -> Try:
    """One try. `begin` is an earlier one's routes, to go on from."""
    out = Try(number, knobs)
    weigh = {n: tuple(w) for n, w in knobs["weigh"].items()}

    def solve(view, seconds, tidy_seconds, begin=None):
        return router.solve(view, knobs["seed"], knobs["via_mm"] * 10,
                            knobs["parallel"], seconds, job.goals["keep"], weigh,
                            tidy_seconds, True, begin)

    try:
        part = knobs["first"] if 0 < len(job.wish) < len(job.nets) else 0.0
        while True:
            first, view = _wide_first(job, solve, part) if part else ([], job.view)
            answer = solve(view, knobs["seconds"], job.tidy, begin)
            if not part or all(r.routed for r in answer.routes):
                break
            # It walled somebody in. That shows within seconds; slimmer, then.
            part = part / 2 if part > 0.3 else 0.0
        knobs["first"] = part
        routes = first + answer.routes
    except (router.RouterError, OSError, ValueError) as exc:
        out.why = str(exc)[:300]
        return out
    out.no_path = [r.net for r in routes if not r.routed]
    out.clashes = _spots(routes)
    if answer.solved and job.wish:
        widen.widen(job.view, routes, job.wish)
    faults = list(answer.faults)
    if answer.solved and (first or job.wish):
        # Together, and as wide as they came out. The router saw them apart.
        faults = router.check(job.view, routes)
    score = router.score(job.view, routes, job.goals["via_mm"] * 10,
                         job.goals["parallel"])
    if not faults:
        faults = [f"{other} cuts the ground under {net} on {layer}"
                  for net, layer, other, *_ in score.ground.cuts if other in job.nets]
    out.faults = faults[:router.MAX_FAULTS]
    out.status = "solved" if answer.solved and not faults else "unfinished"
    out.score = round(score.total, 2)
    out.total = _measured(score)
    out.nets = {net: _of_a_net(job, routes, net) for net in job.asks
                if net in job.nets}
    out.routes = [[r.net, [[t[0], *(round(v, 4) for v in t[1:])] for t in r.tracks],
                   [list(v) for v in r.vias]] for r in routes]
    return out


def _wide_first(job: Job, solve, part: float):
    """What has to be wide is laid first and widened at once, to `part` of its
    wish, and a track's width further from everything than it must be, so that
    one can still pass. Returns those routes, and the field for all others."""
    heavy = solve(job.field(job.bare, list(job.wish)), 20.0, 5.0)
    first = [r for r in heavy.routes if r.routed and not r.clashes]
    if not first:
        return [], job.view
    wide, rules = job.field(job.bare, [r.net for r in first]), job.rules
    widen.widen(wide, first, {n: w * part for n, w in job.wish.items()},
                2 * rules["clearance"] + rules["track"] + 0.02)
    board, done = job.bare.with_routing(*_copper(job, first)), {r.net for r in first}
    return first, job.field(board, [n for n in job.nets if n not in done])


def _measured(score) -> dict:
    ground = score.ground
    return {"mm": round(score.mm, 1), "vias": score.vias,
            "parallel": round(score.tidiness.parallel, 3),
            "in_ground_mm": round(ground.in_ground_mm, 1),
            "ground": round(1 - ground.over_gap_mm / ground.fast_mm, 3)
            if ground.fast_mm else 1.0}


def _of_a_net(job: Job, routes, net: str, board=None) -> dict:
    """What can be required of one net, measured on its own tracks."""
    mine = next(r for r in routes if r.net == net)
    lines = [LineString([t[1:3], t[3:5]]) for t in mine.tracks]
    near = unary_union(lines).buffer(tidy.BAND_MM + 0.5) if lines else box(0, 0, 0, 0)
    beside = [(r.net, *t[:5]) for r in routes for t in r.tracks
              if LineString([t[1:3], t[3:5]]).intersects(near)]
    beside += [t for t in tidy.of_board(job.bare)
               if t[0] not in job.nets and LineString([t[2:4], t[4:6]]).intersects(near)]
    slim = job.rules["track"]
    ground = returns.measure(
        board or job.view.board, [net],
        [(net, t[0], line, t[5] if len(t) > 5 else slim)
         for t, line in zip(mine.tracks, lines)], job.nets, job.grounds, job.fast,
        job.region)
    mean, narrowest, _ = widen.widths(mine, slim)
    on = defaultdict(float)
    for t, line in zip(mine.tracks, lines):
        on[t[0]] += round(line.length, 2)
    return {"mm": round(mine.length_mm, 1), "vias": len(mine.vias),
            "parallel": round(tidy.measure(beside, [net]).parallel, 3),
            "in_ground_mm": round(ground.in_ground_mm, 1),
            "ground": round(1 - ground.over_gap_mm / ground.fast_mm, 3)
            if ground.fast_mm else 1.0,
            "no_ground_mm": round(ground.over_gap_mm, 2),
            "average_width": round(mean, 3), "narrowest": round(narrowest, 3),
            "on": dict(on), "pads_on": dict(Counter(
                l for p in job.whole.pads_on_net(net)
                for l in p.copper_layers if not max(p.drill_mm)))}


def _spots(routes, within: float = 1.0) -> list:
    """Where nets still want the same place: one line for each, not each cell."""
    points = [(r.net, *c) for r in routes for c in r.clashes]
    out: list = []
    for net, layer, x, y in points:
        for spot in out:
            if spot[1] == layer and math.dist(spot[2:4], (x, y)) < within + len(spot[0]):
                if net not in spot[0]:
                    spot[0].append(net)
                break
        else:
            out.append([[net], layer, round(x, 1), round(y, 1)])
    return [[sorted(spot[0]), *spot[1:]] for spot in out]


def judge(job: Job, tried: Try) -> None:
    """What of the requirements this try misses, and by how much."""
    def missed(who, asked, got):
        for what, wanted in asked.items():
            if what == "width" or what not in got and what != "layers":
                continue
            if what == "layers":
                # a pad on another layer is left by a stub, and that is no miss
                off = {l: mm for l, mm in got["on"].items()
                       if l not in wanted and mm > STUB_MM * got["pads_on"].get(l, 0)}
                if off:
                    tried.misses.append([who, what, wanted, sorted(off), min(
                        1.0, sum(off.values()) / max(got["mm"], 1.0))])
                continue
            if what == "ground" and got.get("no_ground_mm", PIN_MM + 1) <= PIN_MM:
                continue
            most, have = MEASURES[what][0], got[what]
            if most and have > wanted + 1e-9:
                # one via too many of none allowed is a small miss, not an endless one
                tried.misses.append([who, what, wanted, have,
                                     (have - wanted) / max(wanted, 3.0)])
            elif not most and have < wanted - 1e-9:
                tried.misses.append([who, what, wanted, have, (wanted - have) / wanted])

    tried.misses = []
    if tried.status != "solved":
        return
    missed("everything", job.goals["require"], tried.total)
    for net, asked in job.asks.items():
        if net in tried.nets:
            missed(net, asked, tried.nets[net])


# ---------------------------------------------------------------------------
# The next one
# ---------------------------------------------------------------------------

def corrected(knobs: dict, misses: list, nets) -> dict:
    """The weights of a try, moved against what it missed."""
    out = {**knobs, "weigh": {n: list(w) for n, w in knobs["weigh"].items()}}

    def turn(net, which, times):
        row = out["weigh"].setdefault(net, [1.0, 1.0, 1.0])
        row[which] = round(min(MOST, max(LEAST, row[which] * times)), 3)

    for who, what, *_ in misses:
        if who == "everything":
            if what == "vias":
                out["via_mm"] = round(min(25.0, out["via_mm"] * 1.5), 2)
            elif what == "mm":
                out["parallel"] = round(max(0.1, out["parallel"] - 0.15), 2)
            elif what == "parallel":
                out["parallel"] = round(min(0.85, out["parallel"] + 0.08), 2)
            else:
                for net in nets:
                    turn(net, 1, 2.0)
        elif what == "vias":
            turn(who, 0, 2.0)
        elif what == "mm":                         # straight home, whoever is beside
            turn(who, 2, 0.5)
            turn(who, 0, 0.7)
        elif what == "parallel":
            # company is a share of a step, so its weight has little room above 1
            out["weigh"].setdefault(who, [1.0, 1.0, 1.0])
            out["weigh"][who][2] = round(min(0.88 / out["parallel"], 1.25
                                             * out["weigh"][who][2]), 3)
        elif what in ("ground", "in_ground_mm"):
            turn(who, 1, 2.0)
        elif what == "average_width":
            out["first"] = 1.0
    return out


def plan(job: Job, tries: list[Try]) -> list[dict]:
    """The weights of the next round, from everything tried before.

    The first round spreads out. After it, three of four go on from what came
    nearest and the fourth keeps looking elsewhere.
    """
    goals, done = job.goals, len(tries)
    near = sorted((t for t in tries if not t.good and t.status != "broken"),
                  key=lambda t: t.distance)
    solved = any(t.status == "solved" for t in tries)
    out = []
    for k in range(job.round):
        seed = done + k + 1
        if near and k % 4 != 3:
            parent = near[(k // 2) % min(len(near), 3)]
            knobs = corrected(parent.knobs, parent.misses, job.nets)
            if k % 2 and parent.status == "solved":
                # two from one parent: the second turns the same screws further
                knobs = corrected(knobs, parent.misses, job.nets)
            knobs["seed"] = seed
            # On from where it was: most of its nets were fine. The third of the
            # three starts afresh with its weights, and with more time. So does
            # everybody when going on from that one has been tried enough.
            used = sum(t.knobs.get("from") == parent.number for t in tries)
            knobs["from"] = parent.number if k % 4 != 2 and used < 2 * job.round else 0
            if knobs["from"]:
                knobs["first"] = 0.0         # everything lies there already
            elif parent.status != "solved":
                knobs["seconds"] = min(4 * job.seconds, 1.5 * knobs["seconds"])
        else:
            # Around the wish, so that solutions are not one answer over and
            # over. Wide copper laid first is wide, and walls in pins; looks
            # and dear vias cost room, and while nothing fits they go down.
            w = goals["parallel"]
            turn = k if not tries else done // job.round + k // 4
            knobs = {"seed": seed, "seconds": job.seconds, "weigh": {}, "from": 0,
                     "via_mm": goals["via_mm"],
                     "parallel": round(min(0.85, max(0.0, w + (w > 0) * (
                         0, 0, -0.15, 0.1)[turn % 4])), 2),
                     "first": (1.0, 0.5, 0.0)[turn % 3] if job.wish else 0.0}
            if tries and not solved:
                knobs["parallel"] = (0.0, 0.3)[turn % 2]
                knobs["via_mm"] = min(2.5, goals["via_mm"])
        out.append(knobs)
    return out


def differ(one: Try, two: Try, near: float = 0.3) -> float:
    """The share of the track of `one` that runs elsewhere than in `two`."""
    there = defaultdict(list)
    for net, tracks, _ in two.routes:
        for t in tracks:
            there[net, t[0]].append(LineString([t[1:3], t[3:5]]))
    length = off = 0.0
    for net, tracks, _ in one.routes:
        for t in tracks:
            line = LineString([t[1:3], t[3:5]])
            length += line.length
            close = there.get((net, t[0]))
            off += line.length if not close else line.difference(
                unary_union(close).buffer(near)).length
    return off / length if length else 0.0


def solutions(tries: list[Try]) -> list[Try]:
    """The good ones, best first, each really different from those before it."""
    out: list[Try] = []
    for tried in sorted((t for t in tries if t.good), key=lambda t: t.score):
        if all(differ(tried, kept) >= DIFFERENT for kept in out):
            out.append(tried)
    return out


# ---------------------------------------------------------------------------
# KiCad's word on it
# ---------------------------------------------------------------------------

def _copper(job: Job, routes, necks: bool = False) -> tuple[list, list]:
    slim, via, drill = (job.rules[k] for k in ("track", "via", "drill"))
    tracks = [(r.net, *t[:5], t[5] if len(t) > 5 else slim)
              for r in routes for t in r.tracks]
    return (tracks + (list(job.necks) if necks else []),
            [(r.net, *v[:2], v[2] if len(v) > 2 else via, drill)
             for r in routes for v in r.vias])


def _messages(report) -> Counter:
    """DRC errors about copper, in a form two boards can be compared by.

    An open connection by its net only: which of the items on either side KiCad
    names changes from run to run, and an old one came back as a new one.
    """
    rows = [v for v in report.violations if v.severity == "error"
            and not v.type.startswith(_NOT_COPPER)]
    out = Counter((v.type, tuple(sorted((i.description, i.pos) for i in v.items)))
                  for v in rows)
    for v in report.unconnected:
        nets = {n for i in v.items for n in re.findall(r"\[([^\]]+)\]", i.description)}
        out["unconnected", ((" and ".join(sorted(nets)) or "a net", None),)] += 1
    return out


class Kicad:
    """Copies of the board with a try on them, and what the DRC says is new."""

    def __init__(self, job: Job, folder: Path):
        self.job, self.folder = job, folder
        self.python, self.before = None, None
        if not job.goals["kicad"] or not job.goals["board"].endswith(".kicad_pcb"):
            return
        try:
            drc.find_kicad_cli()
            self.python = find_kicad_python()
        except Exception as exc:                   # no KiCad is no answer, not a crash
            job.notes.append(f"NOT judged by KiCad: {str(exc).splitlines()[0]}")
        # once, and while the first round is being routed
        self.pool = ThreadPoolExecutor(1)
        if self.python:
            self.before = self.pool.submit(
                lambda: _messages(drc.run_drc(job.goals["board"])))

    def write(self, tried: Try) -> Path:
        """A copy of the whole project with this try on its board."""
        from pcbreview.kicaddiff import _copy_project

        source = Path(self.job.goals["board"])
        home = self.folder / f"try-{tried.number:03d}"
        shutil.rmtree(home, ignore_errors=True)
        home.mkdir(parents=True)
        _copy_project(source.parent, home)
        tracks, vias = _copper(self.job, tried.found(), necks=True)
        written = home / "plan.json"
        written.write_text(json.dumps({
            "copy_of": str(source), "region": self.job.region, "nets": self.job.nets,
            "tracks": tracks, "vias": vias}))
        done = subprocess.run(
            [self.python, str(Path(__file__).with_name("kicadwrite.py")),
             str(home / source.name), str(written)],
            capture_output=True, text=True, timeout=600)
        written.unlink()
        if done.returncode:
            raise router.RouterError(f"KiCad could not write the copy: "
                                     f"{done.stderr.strip()[-300:]}")
        return home / source.name

    def judge(self, tried: Try) -> None:
        """Lay it on a copy and run the DRC; what is new is held against it."""
        if not self.python or tried.kicad is not None:
            return
        for _ in range(6):
            board = self.write(tried)
            report = drc.run_drc(board, refill_zones=False)
            new = _messages(report) - self.before.result()
            if not self._trim(tried, report, new):
                break
        said = {(v.type, tuple(sorted((i.description, i.pos) for i in v.items))):
                v.description for v in report.violations}
        tried.kicad, tried.spokes = [], 0
        for (kind, items), n in sorted(new.items()):
            if kind == "starved_thermal":
                tried.spokes += n          # a pad with one spoke is joined, and worth a look
                continue
            numbers = re.search(r"\(([^()]*actual[^()]*)\)", said.get((kind, items), ""))
            tried.kicad.append(f"{kind}: " + " and ".join(
                f"{what} ({at[0]:g}, {at[1]:g})" if at else what for what, at in items)
                + (f", {numbers[1].strip()}" if numbers else ""))

    def _trim(self, tried: Try, report, new) -> bool:
        """Gaps a few micrometres short: that much off the track, or else off the
        via. True if there were any."""
        cut = False
        done = set()
        for v in report.violations:
            # the same gap is reported once for every layer
            where = tuple(sorted(str(i.pos) for i in v.items))
            if where in done:
                continue
            done.add(where)
            if (v.type, tuple(sorted((i.description, i.pos) for i in v.items))) not in new:
                continue
            gap = re.search(r"clearance ([\d.]+) mm; actual ([\d.]+) mm", v.description)
            short = float(gap[1]) - float(gap[2]) if gap else 0.0
            if not 0 < short < TRIM_MM:
                continue
            for item in v.items:
                # Two pieces of one track share an end, and only the length says
                # which is meant.
                long = re.search(r"length ([\d.]+) mm", item.description)
                track = item.pos and long and next(
                    (t for net, tracks, _ in tried.routes for t in tracks
                     if f"[{net}]" in item.description
                     and min(math.dist(t[1:3], item.pos),
                             math.dist(t[3:5], item.pos)) < 0.002
                     and abs(math.dist(t[1:3], t[3:5]) - float(long[1])) < 0.002), None)
                if track:
                    width = track[5] if len(track) > 5 else self.job.rules["track"]
                    track[5:] = [round(width - 2 * short - 0.001, 4)]
                    break
            else:
                via = next((w for item in v.items if item.pos
                            and item.description.startswith("Via")
                            for net, _, vias in tried.routes for w in vias
                            if f"[{net}]" in item.description
                            and math.dist(w[:2], item.pos) < 0.002), None)
                if via is None:
                    continue
                size = via[2] if len(via) > 2 else self.job.rules["via"]
                via[2:] = [round(size - 2 * short - 0.001, 4)]
            cut = True
        return cut


# ---------------------------------------------------------------------------
# The loop, and its record
# ---------------------------------------------------------------------------

class Record:
    def __init__(self, job: Job, goals_path: Path):
        self.folder = goals_path.with_name(goals_path.stem + ".record") / job.key()
        self.folder.mkdir(parents=True, exist_ok=True)
        self.tries = []
        for path in sorted(self.folder.glob("try-*.json")):
            tried = Try(**json.loads(path.read_text(encoding="utf-8")))
            judge(job, tried)
            self.tries.append(tried)

    def keep(self, tried: Try) -> None:
        if tried not in self.tries:
            self.tries.append(tried)
        row = {k: v for k, v in vars(tried).items() if k != "misses"}
        path = self.folder / f"try-{tried.number:03d}.json"
        part = path.with_suffix(".part")
        part.write_text(json.dumps(row), encoding="utf-8")
        os.replace(part, path)                     # whole or not at all


_HERE: Job | None = None


def _settle_in(goals: dict) -> None:
    global _HERE
    solvepool.leave_with_parent()
    _HERE = Job(goals)


def _attempt_here(number: int, knobs: dict, begin) -> Try:
    return attempt(_HERE, number, knobs, begin)


def _helpers(job: Job):
    """(pool, what it runs). A large board keeps Python itself busy for ten
    seconds a try, and threads would do that one after another: there every
    helper is a process that reads the board for itself, once."""
    count = max(1, min(job.round, (os.cpu_count() or 4) - 2))
    if job.round == ROUND:
        return ThreadPoolExecutor(count), lambda n, k, b: attempt(job, n, k, b)
    return ProcessPoolExecutor(count, get_context("spawn"), _settle_in,
                               (job.goals,)), _attempt_here


def run(job: Job, record: Record, more: int = 0, say=lambda s: None) -> list[Try]:
    """Try until there are enough solutions, or the tries or minutes are used up."""
    goals, began = job.goals, time.time()
    kicad = Kicad(job, record.folder)
    native.build("route")
    limit = max(goals["tries"], len(record.tries) + more)
    longest = 0.0

    def settle() -> list[Try]:
        """Put to KiCad whatever would be reported, until nothing changes."""
        while True:
            asked = [t for t in solutions(record.tries)[:goals["solutions"]]
                     if t.kicad is None and kicad.python]
            if not asked:
                return solutions(record.tries)[:goals["solutions"]]
            with ThreadPoolExecutor(3) as pool:
                list(pool.map(kicad.judge, asked))
            for tried in asked:
                record.keep(tried)

    found, pool = settle(), None
    if found and not more:
        return found                 # an answer on file; --more looks for another
    while (len(found) < goals["solutions"] or more) and len(record.tries) < limit:
        spent = time.time() - began
        if (spent + longest > goals["minutes"] * 60 and longest) or hopeless(record.tries):
            break
        start, number = time.time(), len(record.tries)
        knobs = plan(job, record.tries)[:limit - number]
        if pool is None:
            pool, one = _helpers(job)
        # Each on file as soon as it is there: one stopped halfway has lost nothing.
        by = {t.number: t for t in record.tries}
        for ready in as_completed([pool.submit(
                one, number + k + 1, each,
                by[each["from"]].found() if each["from"] else None)
                for k, each in enumerate(knobs)]):
            judge(job, ready.result())
            record.keep(ready.result())
        record.tries.sort(key=lambda t: t.number)
        found, longest = settle(), max(longest, time.time() - start)
        say(f"{len(record.tries)} tries, {len(found)} solution(s), "
            f"{time.time() - began:.0f} s")
    if pool is not None:
        pool.shutdown()
    return found


# ---------------------------------------------------------------------------
# Saying it
# ---------------------------------------------------------------------------

def _value(what: str, value) -> str:
    if isinstance(value, (list, tuple)):
        return " ".join(map(str, value))
    unit = MEASURES[what][1]
    return f"{value:.0%}" if unit == "%" else f"{value:g}{unit}"


def _miss(miss: list) -> str:
    who, what, wanted, got, _ = miss
    words = {"in_ground_mm": "in a ground layer", "ground": "with ground beside it",
             "mm": "long", "average_width": "wide on average"}
    who = "together" if who == "everything" else who
    limit = ("only " if what == "layers" else "at most " if MEASURES[what][0]
             else "at least ")
    return f"{who}: {_value(what, got)} {words.get(what, what)}, wanted {limit}" \
           f"{_value(what, wanted)}"


def _row(t: Try) -> str:
    q = t.total
    return (f"#{t.number:<3d} {q['mm']:7.1f} mm {q['vias']:4d} vias  "
            f"{q['parallel']:4.0%} parallel  {q['in_ground_mm']:5.1f} mm in ground  "
            f"{q['ground']:4.0%} of fast over ground  score {t.score:.0f}")


def _short_of(t: Try) -> str:
    """One line on why a try is not a solution."""
    if t.status == "broken":
        return f"the router failed: {t.why}"
    if t.no_path:
        return f"no path for {', '.join(t.no_path[:3])}" + (
            f" and {len(t.no_path) - 3} more" if len(t.no_path) > 3 else "")
    if t.clashes:
        nets, layer, x, y = t.clashes[0]
        count = len({n for c in t.clashes for n in c[0]})
        return (f"{count} nets not finished; {' and '.join(nets[:3])} both want "
                f"({x:g}, {y:g}) on {layer}")
    if t.faults:
        return t.faults[0] + (f" and {len(t.faults) - 1} more" if t.faults[1:] else "")
    if t.kicad:
        return f"KiCad: {t.kicad[0]}" + (
            f" and {len(t.kicad) - 1} more" if t.kicad[1:] else "")
    said = [_miss(m) for m in sorted(t.misses, key=lambda m: -m[4])]
    return "; ".join(said[:3]) + (f"; and {len(said) - 3} more" if said[3:] else "")


def near_misses(tries: list[Try]) -> list[Try]:
    return sorted((t for t in tries if not t.good), key=lambda t: t.distance)


def _in_the_way(job: Job, tries: list[Try]) -> list[str]:
    """What stopped it most often, when there is no solution."""
    out, count = [], len(tries)
    wants = defaultdict(list)
    for t in tries:
        for who, what, wanted, got, by in t.misses:
            wants[who, what].append((by, t.number, wanted, got))
    for (who, what), rows in sorted(wants.items(), key=lambda r: -len(r[1]))[:4]:
        by, number, wanted, got = min(rows, key=lambda r: r[0])
        solved = sum(t.status == "solved" for t in tries)
        out.append(f"missed by {len(rows)} of the {solved} that routed every net: "
                   f"{_miss([who, what, wanted, got, by])} (the best, #{number}"
                   f"{_today(job, who, what)})")
    spots = Counter((tuple(c[0]), c[1], round(c[2] / 2) * 2, round(c[3] / 2) * 2)
                    for t in tries for c in t.clashes)
    for (nets, layer, x, y), n in spots.most_common(3 if not out else 1):
        if n > 1:
            out.append(f"in {n} of {count}: {' and '.join(nets[:4])} want the same "
                       f"place near ({x:g}, {y:g}) on {layer}")
    lost = Counter(n for t in tries for n in t.no_path).most_common()
    if lost:
        net, n = lost[0]
        others = [name for name, _ in lost[1:]]
        why = job.view.explain(net)
        out.append(f"in {n} of {count}: {net} has no way past what stays where it is"
                   + (f", nor at times {', '.join(others[:4])}" if others else "") + ":")
        out += router.explanation_text(why).split("\n")[:9]
        if any(b.what == "pour" for b in (*why.at_miss, *why.at_best_via)):
            out.append("    one of those is a pour. `through_pours: true` lets a track "
                       "cut it; look at what is left of it then")
    return out


def hopeless(tries: list[Try]) -> bool:
    """Was a net without any way in every try that had only the board itself in
    front of it? Then no order and no weight will find one."""
    bare = [set(t.no_path) for t in tries if t.status != "broken" and not t.knobs["first"]]
    return len(bare) > 1 and bool(set.intersection(*bare))


def _today(job: Job, who: str, what: str) -> str:
    """What the board has now, beside a requirement it may not meet itself."""
    routes = router.on_board(job.whole, job.view)
    if who == "everything":
        got = _measured(router.score(job.view, routes, board=job.whole))
    elif not any(r.net == who and r.tracks for r in routes):
        return ""
    else:
        got = _of_a_net(job, routes, who, job.whole)
    value = sorted(got["on"]) if what == "layers" else got[what]
    return f"; today {_value(what, value)}"


def text(job: Job, record: Record, found: list[Try], seconds: float | None) -> str:
    tries, wanted = record.tries, job.goals["solutions"]
    out = [f"{len(job.nets)} nets on {', '.join(job.layers)}, track "
           f"{job.rules['track']:g}, clearance {job.rules['clearance']:g}, via "
           f"{job.rules['via']:g}/{job.rules['drill']:g} mm"]
    now = router.score(job.view, router.on_board(job.whole, job.view),
                       job.goals["via_mm"] * 10, job.goals["parallel"], job.whole)
    out += job.notes
    routed = sum(t.status == "solved" for t in tries)
    shown = found[:wanted]
    out.append((f"{len(shown)} of {wanted} solutions" if found else "NO SOLUTION")
               + f": {len(tries)} tries, {routed} routed every net"
               + (f", {seconds:.0f} s" if seconds is not None else ""))
    if now.mm:
        out.append("now  " + _row(Try(0, {}, score=now.total, total=_measured(now)))[5:])
    for k, t in enumerate(shown):
        other = "" if not k else f"  ({min(differ(t, s) for s in shown[:k]):.0%} elsewhere)"
        out.append(_row(t) + other)
        if t.nets:
            # what was asked of single nets is met; the widths are still news
            thin = [f"{n} {q['average_width']:g}" for n, q in t.nets.items()
                    if n in job.wish and q["average_width"] < 0.7 * job.wish[n]]
            if thin:
                out.append("      narrower than wished (average mm): "
                           + ", ".join(thin[:6])
                           + (f" and {len(thin) - 6} more" if thin[6:] else ""))
    if shown and len(shown) < wanted and seconds is not None:
        out.append("that is all that is on file; --more N looks for others"
                   if seconds < 30 else
                   "no other that is different enough and meets everything")
    if shown and shown[0].kicad is not None:
        out.append("KiCad's DRC finds no new error on copper in any of them" + (
            "; pads with fewer thermal spokes than asked, to look at: " + ", ".join(
                f"{t.spokes} in #{t.number}" for t in shown if t.spokes)
            if any(t.spokes for t in shown) else ""))
    missed = near_misses(tries)
    if not found:
        out.append("what stopped it:")
        out += ["  " + line for line in _in_the_way(job, tries)]
    if missed and len(found) < wanted:
        out.append("nearest misses:")
        alike: dict[str, list[str]] = {}
        for t in missed:
            alike.setdefault(_short_of(t), []).append(f"#{t.number}")
        out += [f"  {' '.join(who[:4])}{' ...' if who[4:] else ''} {said}"
                for said, who in list(alike.items())[:3]]
    out.append(f"record: {record.folder}")
    out.append("next: --show N, --picture N,N, --save N FOLDER, --more N; or change a "
               "requirement and run again, which judges these tries first")
    return "\n".join(out)


def show(job: Job, tried: Try, net: str | None = None) -> str:
    """One try: its important nets, what it misses, or the tracks of one net."""
    if net:
        row = next((r for r in tried.routes if r[0] == net), None)
        if row is None:
            raise GoalsError(f"{net} is not one of the routed nets")
        return "\n".join([f"{net} in #{tried.number}:"] + [
            f"  {t[0]} ({t[1]:g}, {t[2]:g}) to ({t[3]:g}, {t[4]:g})"
            + (f" {t[5]:g} wide" if len(t) > 5 else "") for t in row[1]] + [
            f"  via ({v[0]:g}, {v[1]:g})" for v in row[2]])
    out = [_row(tried) if tried.total else f"#{tried.number}",
           "a solution" if tried.good else "not a solution: " + _short_of(tried)]
    out += [f"  {line}" for line in tried.faults[1:6]]
    out += [f"  KiCad: {line}" for line in (tried.kicad or [])[1:6]]
    k = tried.knobs
    if k.get("from"):
        out.append(f"went on from #{k['from']}")
    out.append(f"seed {k['seed']}, parallel {k['parallel']:g}, via {k['via_mm']:g} mm"
               + (f", own weights for {len(k['weigh'])} net(s)" if k["weigh"] else ""))
    for name, q in tried.nets.items():
        out.append(f"  {name}: {q['mm']:g} mm, {q['vias']} vias, "
                   f"{q['parallel']:.0%} parallel, {q['ground']:.0%} over ground, "
                   + (f"{q['average_width']:g} mm wide ({q['narrowest']:g} at the "
                      f"narrowest), " if name in job.wish else "")
                   + "on " + " ".join(q["on"]))
    return "\n".join(out)


def start(board_path: str, path: Path, region: str | None) -> str:
    """A goals file with what is known already filled in, and what was read."""
    goals = {**DEFAULTS, "board": board_path, "region": region or "whole"}
    job = Job(goals)
    now = _measured(router.score(job.view, router.on_board(job.whole, job.view),
                                 board=job.whole))
    fast = [n for n in job.nets if n in job.fast]
    # An antenna feed has an impedance and a shape, and neither is a grid's business.
    feed = [n for n in fast if job.fast[n].startswith("rf")]
    fast = [n for n in fast if n not in feed]
    usual = Counter()
    wide = {}
    for net in job.nets:
        by = Counter()
        for t in job.whole.tracks_on_net(net):
            by[round(t.width_mm, 2)] += t.length_mm
        usual.update(by)
        if by:
            wide[net] = max(by, key=by.get)
    slim = job.rules["track"]
    wide = {n: w for n, w in wide.items() if w >= 1.5 * slim}
    rel = os.path.relpath(Path(board_path).resolve(), path.resolve().parent)
    box_ = "whole" if not region else "[" + ", ".join(f"{v:g}" for v in job.region) + "]"
    lines = [
        f"board: {json.dumps(rel)}", f"region: {box_}            # or [x0, y0, x1, y1]",
        'nets: ["*"]               # with * and ?. Ground is left as it is',
        f"leave: {json.dumps(feed)}  # nets not to touch: an antenna feed, a crystal",
        f"layers: [{', '.join(job.layers)}]",
        f"ground: [{', '.join(job.grounds)}]" if job.grounds else
        "# ground: [In1.Cu]        # no layer looks given over to ground",
        f"parallel: {router.PARALLEL:g}             # 0 to 0.85: how much side by side is worth",
        f"via_mm: {router.VIA_COST / 10:g}                 # the track one via is worth",
        "solutions: 3              # stop at this many different ones,",
        "tries: 24                 # or after this many tries,",
        "minutes: 10               # or after this long",
        "require:                  # of every solution. Today's board has:",
        f"  vias: {now['vias']}",
        f"  in_ground_mm: {now['in_ground_mm']:g}",
        f"  # parallel: {now['parallel']:.0%}", f"  # mm: {now['mm']:g}",
        "important:                # by net: vias, mm, parallel, ground, in_ground_mm,",
        "                          # layers: [..], width (a wish), average_width"]
    if fast:
        # no more than today's board manages, or every try would be a near miss
        share = min(90, math.floor(now["ground"] * 20) * 5)
        lines.append(f"  {json.dumps(' | '.join(fast))}: {{ground: {share}%}}")
    for width in sorted(set(wide.values()), reverse=True):
        same = " | ".join(n for n in wide if wide[n] == width)
        lines.append(f"  {json.dumps(same)}: {{width: {width:g}}}")
    if not fast and not wide:
        lines[-2] = "important: {}             # by net: vias, mm, parallel, ground, in_ground_mm,"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return "\n".join([f"{path}: {len(job.nets)} nets, {len(fast)} of them fast, "
                      f"{len(wide)} wide; {now['vias']} vias and {now['mm']:g} mm today, "
                      f"{now['parallel']:.0%} parallel", *job.notes,
                      "Read it, set what matters, then run it"])


USAGE = """\
usage: python -m pcbreview.autoroute <project | board.kicad_pcb> --start GOALS.yaml
                                     [--region x0,y0,x1,y1]
       python -m pcbreview.autoroute GOALS.yaml [--more N] [--progress]
       python -m pcbreview.autoroute GOALS.yaml --show N [--net NET]
       python -m pcbreview.autoroute GOALS.yaml --picture N[,N] [DIR]
       python -m pcbreview.autoroute GOALS.yaml --save N FOLDER

  --start      writes a goals file with today's numbers in it, to edit
  (no option)  tries until there are enough solutions, and says what came of it.
               Again, with other requirements: judges the tries there are first
  --more N     N more tries, even when there are enough solutions
  --progress   a line after every round, on stderr
  --show N     one try: its important nets and what it misses. --net: its tracks
  --picture    the board now and these tries, side by side
  --save N     a copy of the KiCad project with that try on it, in a new folder

The board is never written to. Exits 0 when there is a solution, 1 when there is
none, 2 when the question cannot be put.
"""


def main(argv: list[str]) -> int:
    import argparse

    from pcbreview import console_utf8

    console_utf8()
    parser = argparse.ArgumentParser(usage=USAGE, add_help=False)
    add = parser.add_argument
    add("given", nargs="?")
    add("--start")
    add("--region")
    add("--more", type=int, default=0)
    add("--progress", action="store_true")
    add("--show", type=int)
    add("--net")
    add("--picture", nargs="+")
    add("--save", nargs=2)
    add("--help", "-h", action="store_true")
    words = [f"--region={w}" if k and argv[k] == "--region" else w
             for k, w in enumerate(argv[1:]) if w != "--region"]
    o = parser.parse_args(words)
    if o.help or not o.given:
        sys.stderr.write(USAGE)
        return 0 if o.help else 2
    try:
        if o.start:
            board = Path(o.given)
            if board.is_dir():
                from pcbreview import pipeline
                board = Path(pipeline.discover(board).board)
            if Path(o.start).exists():
                raise GoalsError(f"{o.start} is there already, and is not written over")
            print(start(str(board), Path(o.start), o.region))
            return 0
        path = Path(o.given)
        if path.suffix not in (".yaml", ".yml"):
            raise GoalsError("give a goals file; --start writes one")
        job = Job(load_goals(path))
        record = Record(job, path)

        def one(number) -> Try:
            tried = next((t for t in record.tries if t.number == int(number)), None)
            if tried is None:
                raise GoalsError(f"there is no try {number}; there are "
                                 f"{len(record.tries)}")
            return tried

        if o.show:
            print(show(job, one(o.show), o.net))
            return 0
        if o.picture:
            from pcbreview import routeview
            numbers = [n for n in o.picture[0].split(",")]
            panels = [("on the board now", router.on_board(job.whole, job.view),
                       job.whole)]
            panels += [(f"#{n}" + ("" if one(n).good else " (not a solution)"),
                        one(n).found(), None) for n in numbers]
            print(routeview.draw(
                job.view, [(title, routes, router.score(job.view, routes, board=board))
                           for title, routes, board in panels],
                o.picture[1] if len(o.picture) > 1 else record.folder,
                "tries-" + "-".join(numbers)))
            return 0
        if o.save:
            target, tried = Path(o.save[1]), one(o.save[0])
            if target.exists():
                raise GoalsError(f"{target} is there already, and is not written over")
            kicad = Kicad(job, record.folder)
            if not kicad.python:
                raise GoalsError("it takes KiCad to write a board")
            tried.kicad = None
            kicad.judge(tried)
            record.keep(tried)
            shutil.copytree(record.folder / f"try-{tried.number:03d}", target)
            print(f"#{tried.number} is in {target / Path(job.goals['board']).name}. "
                  + ("KiCad's DRC finds nothing new on copper" if not tried.kicad else
                     f"KiCad's DRC finds {len(tried.kicad)} new: {tried.kicad[0]}"))
            return 0
        began = time.time()
        found = run(job, record, o.more, (lambda s: print(s, file=sys.stderr, flush=True))
                    if o.progress else lambda s: None)
        print(text(job, record, found, time.time() - began))
        return 0 if found else 1
    except (GoalsError, ValueError, OSError, router.RouterError, drc.DrcError,
            native.CompilerError) as exc:
        sys.stderr.write(f"{exc}\n")
        return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
