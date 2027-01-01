"""How hot at 2, 5 and 10 A, and for how long can it take 10 A?

    python -m pcbreview.heatlevels <project | board> --template
    python -m pcbreview.heatlevels <project | board> [--levels FILE] [--images DIR]

`ampacity` judges one declared load. This answers the question a designer asks
about a power stage: a row per load level, the temperature it settles at, and
the time until it passes a limit when it does not settle below it.

Cooling that grows with the temperature
---------------------------------------
`boardheat` has one surface coefficient per environment, fitted at the small
rises IPC-2152 charts. At 100 C of rise, real cooling is about one and a half
times stronger — hot air rises faster and radiation grows with the fourth power
— and the fixed figure then reads far too hot. So the solve is repeated until
the coefficient and the temperature it produces agree.

**The shape comes from physics and the size from the calibration.** Laminar
natural convection, ``1.42 (dT / L)^0.25``, plus grey-body radiation give how
the coefficient *changes* with the rise. On their own they also give its size,
about 12 W/m2K at a 20 C rise, and that is half as much again as the 8.1
`boardheat` had to use to reproduce IPC-2152's measurements. Taking the textbook
size would make every board here read cooler than the rest of this tool says,
in the unsafe direction. So the curve is scaled to pass through `boardheat`'s
own coefficient at `ANCHOR_RISE_C`, the middle of the rises it was fitted on.

`forced_air` is not scaled: its coefficient is set by the fan.

The time to a limit
-------------------
Marched, not estimated: the same model, its own heat capacity, implicit steps
that grow as the warming slows. The hottest spot warms in seconds while the
board takes minutes, and a single time constant for the whole board — what the
first version of this used — misses the first of the two and is too generous.
Cooling during the march is the coefficient at *half* the limit's rise, which
is less than the real one near the end, so the time errs short.

Limits
------
Everything `ampacity` says about its temperatures applies: within about 30%,
packages are not solids, nothing leaves through wires, and it has never been
compared with a thermometer on a real board.
"""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path

import numpy as np
import yaml

from pcbreview import boardheat, dcflow
from pcbreview.model import Board

#: The rise at which the scaled curve equals `boardheat`'s fitted coefficient.
ANCHOR_RISE_C = 20.0
EMISSIVITY = 0.9
STEFAN_BOLTZMANN = 5.67e-8
CONVECTION = 1.42
#: Environments whose coefficient follows the temperature.
NATURAL = ("still_air", "enclosed")
#: The two worth printing for a load sweep, unless the file names one.
DEFAULT_ENVIRONMENTS = ("still_air", "enclosed")
CELL_MM = 0.5
#: Stop marching here: a board that has not passed the limit in an hour is
#: judged by its steady state.
LONGEST_S = 3600.0


class LevelsError(Exception):
    """Raised when a levels file cannot be used as written."""


@dataclass
class Level:
    name: str
    #: part reference -> watts
    parts: dict[str, float] = field(default_factory=dict)
    #: power-path name -> amps, solved through the copper with `dcflow`
    paths: dict[str, float] = field(default_factory=dict)
    #: copper loss given as a number instead, spread over the copper
    copper_w: float = 0.0


@dataclass
class Levels:
    levels: list[Level]
    ambient_c: float = 25.0
    limit_c: float = 85.0
    environment: str | None = None
    region: tuple[float, float, float, float] | None = None
    #: tall parts and heat sinks, as a multiple of the two bare faces
    extra_surface: float = 1.0
    #: joules per degree of a part's own mass: a number for the board, or per part
    heat_capacity: dict[str, float] = field(default_factory=dict)


@dataclass
class Settled:
    level: str
    environment: str
    watts: float
    peak_rise_c: float
    mean_rise_c: float
    x: float
    y: float
    layer: str
    #: surface coefficient it settled at, and the fixed one it started from
    h: float
    h_fixed: float
    rounds: int
    #: seconds until the hottest spot passes the limit; `None` if it never does
    seconds_to_limit: float | None = None
    result: object = field(default=None, repr=False)


_LEVEL_KEYS = {"parts", "paths", "copper_w"}
_KEYS = {"levels", "ambient_c", "limit_c", "environment", "region",
         "extra_surface", "heat_capacity_j_per_k"}


def _numbers(where: str, raw) -> dict[str, float]:
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise LevelsError(f"{where} must be a mapping of name to number")
    try:
        out = {str(k): float(v) for k, v in raw.items()}
    except (TypeError, ValueError):
        raise LevelsError(f"{where}: every value is a bare number") from None
    if any(v < 0 for v in out.values()):
        raise LevelsError(f"{where}: a negative number makes no sense here")
    return out


def load(path) -> Levels:
    """Read a levels file. An unknown key is refused, not ignored."""
    path = Path(path)
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not data.get("levels"):
        raise LevelsError(f"{path.name} has no `levels:`")
    unknown = sorted(set(data) - _KEYS)
    if unknown:
        raise LevelsError(f"{path.name}: unknown key(s) {', '.join(unknown)}; "
                          f"known: {', '.join(sorted(_KEYS))}")
    levels = []
    for name, entry in data["levels"].items():
        entry = entry or {}
        extra = sorted(set(entry) - _LEVEL_KEYS)
        if extra:
            raise LevelsError(
                f"level {name!r}: unknown key(s) {', '.join(extra)}; a level "
                f"has {', '.join(sorted(_LEVEL_KEYS))}")
        level = Level(str(name), _numbers(f"level {name!r}, parts",
                                          entry.get("parts")),
                      _numbers(f"level {name!r}, paths", entry.get("paths")),
                      float(entry.get("copper_w", 0.0)))
        if not (level.parts or level.paths or level.copper_w):
            raise LevelsError(f"level {name!r} has no heat in it")
        levels.append(level)
    environment = data.get("environment")
    if environment is not None and environment not in boardheat.ENVIRONMENTS:
        raise LevelsError(f"environment {environment!r}; one of "
                          f"{', '.join(boardheat.ENVIRONMENTS)}")
    capacity = data.get("heat_capacity_j_per_k")
    capacity = ({"": float(capacity)} if isinstance(capacity, (int, float))
                else _numbers("heat_capacity_j_per_k", capacity))
    region = data.get("region")
    if region is not None:
        if not isinstance(region, (list, tuple)) or len(region) != 4:
            raise LevelsError("region is [x0, y0, x1, y1] in board millimetres")
        x0, y0, x1, y1 = map(float, region)
        region = (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
    return Levels(levels, float(data.get("ambient_c", 25.0)),
                  float(data.get("limit_c", 85.0)), environment, region,
                  float(data.get("extra_surface", 1.0)), capacity)


# ---------------------------------------------------------------------------
# Cooling
# ---------------------------------------------------------------------------

def _textbook(rise_c: float, length_m: float, ambient_c: float) -> float:
    """Natural convection plus radiation from one face, W/m2K."""
    a = ambient_c + 273.15
    b = a + rise_c
    radiation = EMISSIVITY * STEFAN_BOLTZMANN * (a * a + b * b) * (a + b)
    return CONVECTION * (max(rise_c, 1.0) / length_m) ** 0.25 + radiation


def coefficient(environment: str, rise_c: float, length_m: float,
                ambient_c: float) -> float:
    """`boardheat`'s coefficient for this environment, at this average rise."""
    fixed = boardheat.ENVIRONMENTS[environment]
    if environment not in NATURAL:
        return fixed
    return (fixed * _textbook(rise_c, length_m, ambient_c)
            / _textbook(ANCHOR_RISE_C, length_m, ambient_c))


def crop(sheets: boardheat.Sheets, region) -> boardheat.Sheets:
    """One board of a panel: nothing conducts, stores or cools outside `region`."""
    ny, nx = sheets.inside.shape
    x = sheets.origin[0] + (np.arange(nx) + 0.5) * sheets.cell_mm
    y = sheets.origin[1] + (np.arange(ny) + 0.5) * sheets.cell_mm
    keep = ((x >= region[0]) & (x <= region[2])
            & (y[:, None] >= region[1]) & (y[:, None] <= region[3]))
    if not (keep & sheets.inside).any():
        raise LevelsError(f"region {region} holds no part of the board")

    def cut(group):
        return ({layer: grid * keep for layer, grid in group.items()}
                if group else group)

    return replace(sheets, inside=sheets.inside & keep, kt=cut(sheets.kt),
                   vertical=[v * keep for v in sheets.vertical],
                   capacity=cut(sheets.capacity), surface=cut(sheets.surface),
                   face_area_m2=cut(sheets.face_area_m2),
                   mount_w_k=cut(sheets.mount_w_k))


# ---------------------------------------------------------------------------
# Solving
# ---------------------------------------------------------------------------

def _length_m(sheets) -> float:
    """The side of a square with the board's area, for the convection formula."""
    return math.sqrt(float(sheets.inside.sum())) * sheets.cell_mm * 1e-3


def settle(sheets, heat, environment: str, *, ambient_c=25.0, extra_surface=1.0,
           rounds: int = 30) -> tuple[boardheat.HeatModel, np.ndarray, Settled]:
    """Repeat the steady solve until cooling and temperature agree.

    `heat(model)` returns the heat vector. The loss itself is held fixed.
    """
    length = _length_m(sheets)
    fixed = boardheat.ENVIRONMENTS[environment]
    h = fixed
    for used in range(1, rounds + 1):
        model = boardheat.HeatModel(boardheat.with_environment(
            sheets, h * extra_surface))
        q = heat(model)
        result = model.steady(q, environment)
        mean = float(result.raw.mean())
        wanted = coefficient(environment, mean, length, ambient_c)
        if abs(wanted - h) < 0.005 * h:
            break
        h += 0.7 * (wanted - h)
    peak, layer, x, y = result.max_rise()
    return model, q, Settled("", environment, float(q.sum()), peak, mean, x, y,
                             layer, h, fixed, used, result=result)


def seconds_to(sheets, heat, limit_rise_c: float, environment: str, *,
               ambient_c=25.0, extra_surface=1.0, capacity=None,
               longest_s: float = LONGEST_S) -> float | None:
    """When the hottest cell passes `limit_rise_c`, or `None` within `longest_s`.

    `capacity(model)` adds the parts' own joules per degree to the model's.
    Steps start at a fortieth of a second and grow by a fifth, so a spot that
    passes the limit at once and a board that takes minutes are both resolved,
    and each factorisation serves several steps.
    """
    h = coefficient(environment, limit_rise_c / 2, _length_m(sheets), ambient_c)
    model = boardheat.HeatModel(boardheat.with_environment(
        sheets, h * extra_surface))
    if capacity is not None:
        model.capacity = model.capacity + capacity(model)
    q = heat(model)
    rise = model.zeros()
    now, step = 0.0, 0.025
    while now < longest_s:
        lhs = model._factor((boardheat.sp.diags(model.capacity / step)
                             + model.matrix).tocsc())
        for _ in range(4):
            before = float(rise.max())
            rise = lhs(model.capacity / step * rise + q)
            now += step
            peak = float(rise.max())
            if peak >= limit_rise_c:
                share = (limit_rise_c - before) / max(peak - before, 1e-12)
                return now - step * (1.0 - share)
        step *= 2.0
    return None


def _copper_spread(model, sheets, watts: float) -> np.ndarray:
    """A loss with no current solve behind it, shared out over the copper."""
    weight = np.concatenate([sheets.kt[l][sheets.inside] for l in model.layers])
    return watts * weight / weight.sum()


def evaluate(board: Board, spec: Levels, paths=(), cell_mm: float = CELL_MM,
             environments=None, progress=None) -> list[Settled]:
    """Every level in every environment. `paths` is a power-path manifest's."""
    say = progress or (lambda message: None)
    known = {f.ref for f in board.footprints}
    by_name = {p.name: p for p in paths}
    for level in spec.levels:
        missing = sorted(set(level.parts) - known)
        if missing:
            raise LevelsError(f"level {level.name!r}: {', '.join(missing)} is "
                              f"not on this board")
        missing = sorted(set(level.paths) - set(by_name))
        if missing:
            raise LevelsError(
                f"level {level.name!r}: no power path called "
                f"{', '.join(missing)}; the manifest has "
                f"{', '.join(by_name) or 'none'}")
    missing = sorted(set(spec.heat_capacity) - known - {""})
    if missing:
        raise LevelsError(f"heat_capacity_j_per_k: {', '.join(missing)} is not "
                          f"on this board")

    # One solve per path. Loss goes with the square of the current, exactly,
    # while the copper's resistance is held at 20 C.
    solved = {}
    for name in sorted({n for level in spec.levels for n in level.paths}):
        say(f"solving {name}")
        path = by_name[name]
        try:
            solved[name] = dcflow.solve_path(
                board, path.net, path.source,
                [(s.pads, s.current_a) for s in path.sinks])
        except dcflow.FlowError as exc:
            raise LevelsError(f"power path {name}: {exc}") from exc

    say("building the board heat model")
    sheets = boardheat.sheets_for(board, 1.0, cell_mm=cell_mm)
    if spec.region:
        sheets = crop(sheets, spec.region)

    def heat_of(level):
        def heat(model):
            q = model.zeros()
            for ref, watts in level.parts.items():
                boardheat.deposit_part(model, q, board, ref, watts)
            for name, amps in level.paths.items():
                boardheat.deposit_flow(model, q, solved[name],
                                       (amps / by_name[name].current_a) ** 2)
            if level.copper_w:
                q += _copper_spread(model, sheets, level.copper_w)
            return q
        return heat

    def capacity(model):
        extra = model.zeros()
        for ref, joules in spec.heat_capacity.items():
            if ref:
                boardheat.deposit_part(model, extra, board, ref, joules)
            else:
                extra += joules / extra.size
        return extra

    limit = spec.limit_c - spec.ambient_c
    if limit <= 0:
        raise LevelsError(f"limit_c {spec.limit_c:g} is not above ambient_c "
                          f"{spec.ambient_c:g}")
    rows = []
    for environment in environments or (
            [spec.environment] if spec.environment else DEFAULT_ENVIRONMENTS):
        for level in spec.levels:
            say(f"{level.name}, {environment}")
            _, _, row = settle(sheets, heat_of(level), environment,
                               ambient_c=spec.ambient_c,
                               extra_surface=spec.extra_surface)
            row.level = level.name
            if row.peak_rise_c > limit:
                row.seconds_to_limit = seconds_to(
                    sheets, heat_of(level), limit, environment,
                    ambient_c=spec.ambient_c, extra_surface=spec.extra_surface,
                    capacity=capacity if spec.heat_capacity else None)
            rows.append(row)
    return rows


# ---------------------------------------------------------------------------
# The report and the command
# ---------------------------------------------------------------------------

def _time(seconds: float) -> str:
    return (f"{seconds:.1f} s" if seconds < 10 else f"{seconds:.0f} s"
            if seconds < 180 else f"{seconds / 60:.0f} min")


def text(rows: list[Settled], spec: Levels) -> str:
    out = [f"settled temperatures, air at {spec.ambient_c:g} C, limit "
           f"{spec.limit_c:g} C",
           f"  {'environment':12s} {'level':14s} {'heat':>7s} {'hottest':>9s} "
           f"{'average':>9s}  where"]
    for r in rows:
        late = ""
        if r.peak_rise_c > spec.limit_c - spec.ambient_c:
            late = (f"; PASSES {spec.limit_c:g} C after "
                    f"{_time(r.seconds_to_limit)}" if r.seconds_to_limit
                    else f"; passes {spec.limit_c:g} C, but not within "
                         f"{LONGEST_S / 60:.0f} min")
        out.append(
            f"  {r.environment:12s} {r.level:14s} {r.watts:5.2f} W "
            f"{spec.ambient_c + r.peak_rise_c:7.0f} C "
            f"{spec.ambient_c + r.mean_rise_c:7.0f} C  ({r.x:.1f}, {r.y:.1f}) "
            f"on {r.layer}{late}")
    out += ["",
            "  cooling settled at " + ", ".join(sorted({
                f"{r.h:.1f} W/m2K for {r.level} in {r.environment} (fixed: "
                f"{r.h_fixed:g})" for r in rows})),
            "  within about 30%, and never compared with a thermometer: heat "
            "enters at a part's pads,",
            "  nothing leaves through wires or a package's top, and copper "
            "resistance is taken at 20 C"]
    return "\n".join(out)


def template(board: Board, thermal=None, paths=()) -> str:
    """A levels file to fill in. Printed, never written."""
    dissipating = sorted(thermal.parts) if thermal else []
    parts = ", ".join(f"{ref}: 0.0" for ref in dissipating) or "U1: 0.0"
    carried = ", ".join(f"{p.name}: {p.current_a:g}" for p in paths)
    return "\n".join([
        "# How hot at each load. Watts are per part, at that load.",
        "ambient_c: 25", "limit_c: 85",
        "# environment: still_air     # else still_air and enclosed are both run",
        "# region: [x0, y0, x1, y1]   # ONE board of a panel, in mm",
        "# extra_surface: 1.15        # tall parts and heat sinks, as a multiple",
        "# heat_capacity_j_per_k: {L1: 5}   # an inductor is about 0.4 J/K per gram",
        "levels:", "  light:", f"    parts: {{{parts}}}",
        *([f"    paths: {{{carried}}}   # amps, by power-path name"]
          if carried else
          ["    copper_w: 0.0             # or `paths:`, with a power-path "
           "manifest"]),
        "  full:", f"    parts: {{{parts}}}", ""])


def default_path(board_path) -> Path:
    return Path(board_path).with_suffix(".levels.yaml")


USAGE = """\
usage: python -m pcbreview.heatlevels <project | board.kicad_pcb> [options]

  --template      print a levels file to fill in: watts per part at each load,
                  and optionally amps per declared power path
  --levels FILE   default: <board>.levels.yaml
  --images DIR    a temperature map per level, in the first environment
  --cell-mm MM    grid, default 0.5

Prints the settled temperature of every level in still air and in a closed case,
with cooling that grows as the board warms, and the time until the limit is
passed for a level that does not settle below it.
"""


def main(argv: list[str]) -> int:
    from pcbreview import console_utf8, heatmap, pipeline, powerpaths, probe
    from pcbreview import thermal as thermal_module

    console_utf8()
    options, positional, index = {}, [], 1
    while index < len(argv):
        if argv[index] in ("--levels", "--images", "--cell-mm"):
            if index + 1 >= len(argv):
                sys.stderr.write(f"{argv[index]} needs a value\n")
                return 2
            options[argv[index]] = argv[index + 1]
            index += 2
            continue
        (options.__setitem__(argv[index], True) if argv[index].startswith("--")
         else positional.append(argv[index]))
        index += 1
    if len(positional) != 1 or "--help" in options:
        sys.stderr.write(USAGE)
        return 0 if "--help" in options else 2
    try:
        project = pipeline.discover(positional[0])
        paths = (powerpaths.load(project.powerpaths).paths
                 if project.powerpaths else ())
        thermal = (thermal_module.load(project.thermal)
                   if project.thermal else None)
    except (pipeline.PipelineError, powerpaths.PowerPathError,
            thermal_module.ThermalError) as exc:
        sys.stderr.write(f"{exc}\n")
        return 2
    if project.stackup is None:
        sys.stderr.write("no fabrication stackup is bound; copper thickness "
                         "decides how far heat spreads and is not guessed\n")
        return 1
    board = probe.load(project.board, project.stackup)
    if "--template" in options:
        print(template(board, thermal, paths))
        return 0
    path = Path(options.get("--levels", default_path(project.board)))
    if not path.exists():
        sys.stderr.write(f"no levels file at {path}; `--template` prints one\n")
        return 1
    try:
        spec = load(path)
        rows = evaluate(board, spec, paths,
                        cell_mm=float(options.get("--cell-mm", CELL_MM)),
                        progress=lambda m: sys.stderr.write(f"  {m}\n"))
    except LevelsError as exc:
        sys.stderr.write(f"{exc}\n")
        return 1
    print(text(rows, spec))
    if "--images" in options:
        print("\nimages")
        for row in rows:
            if row.environment != rows[0].environment:
                continue
            grid = np.fmax.reduce(list(row.result.rise_c.values()))
            name = "".join(c if c.isalnum() else "-" for c in row.level)
            written = heatmap.write(
                Path(options["--images"]) / f"level-{name}",
                grid + spec.ambient_c, row.result.origin, row.result.cell_mm,
                title=f"{row.level}, {row.watts:.1f} W: hottest layer at each "
                      f"point, {row.environment}", unit="C",
                outline=board.outline,
                markers=[(row.x, row.y,
                          f"{spec.ambient_c + row.peak_rise_c:.0f} C")])
            print(f"  {written}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
