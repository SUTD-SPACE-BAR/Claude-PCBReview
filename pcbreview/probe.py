"""What is on the board at one point, and the small geometry the other tools share.

    python -m pcbreview.probe <project | board.kicad_pcb> 12.5,30 [x,y ...]

*"Is this layer really ground HERE?"* is a question a layer's name does not
answer. On one six-layer board a layer that was ground by intention carried
battery copper at the spot in question, and every review of the edit above it
had taken the name's word for it. So this asks the copper: at one point, on
every layer, which pour, track, pad and via is there, and which rule area
covers it.

The rest of the module is what the comparison tools need from a board and
`model.Board` does not provide: the poured copper of *some* nets on a layer,
which of many points lie in it, and evenly weighted points along a track.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

import numpy as np
import shapely
from shapely.geometry import GeometryCollection, Point
from shapely.ops import unary_union

from pcbreview.model import Board


# ---------------------------------------------------------------------------
# Shared geometry
# ---------------------------------------------------------------------------

def load(path, stackup=None) -> Board:
    """A board with its fab stackup bound when one is beside it.

    For the tools that measure geometry and can say something useful without a
    stackup. The audit has its own loader and refuses without one.
    """
    from pcbreview.inputs import resolve_stackup
    from pcbreview.stackup import load_and_validate

    path = Path(path)
    if path.is_dir():
        from pcbreview import pipeline
        path = pipeline.discover(path).board
    board = (Board.from_json(path) if path.suffix == ".json"
             else Board.from_kicad(path))
    found = stackup or resolve_stackup(str(path))[0]
    if found:
        board.bind_stackup(load_and_validate(found, board.copper_layers)[0])
    return board


def pours(board: Board, layer: str, wanted) -> object:
    """Poured copper on `layer` of every net whose name passes `wanted(name)`."""
    fills = [zone.fill_on(layer) for zone in board.zones
             if not zone.is_rule_area and layer in zone.layers
             and wanted(zone.net_name)]
    fills = [f for f in fills if not f.is_empty]
    return unary_union(fills) if fills else GeometryCollection()


def inside(geometry, x, y) -> np.ndarray:
    """Which of the points (x, y) lie in `geometry`: arrays in, booleans out."""
    x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    if geometry is None or geometry.is_empty:
        return np.zeros(x.shape, dtype=bool)
    shapely.prepare(geometry)
    return shapely.contains_xy(geometry, x, y)


def points_along(track, step_mm: float) -> tuple[np.ndarray, np.ndarray, float]:
    """Points on a track's centreline, each standing for the same length.

    Returns ``x, y, mm_per_point``. Unlike `Track.sample_points` the points sit
    in the *middle* of their stretch, so counting the ones that satisfy
    something and multiplying gives a length with no end correction.
    """
    line = track.centreline
    count = max(1, int(round(line.length / step_mm)))
    points = shapely.line_interpolate_point(
        line, (np.arange(count) + 0.5) / count, normalized=True)
    return shapely.get_x(points), shapely.get_y(points), line.length / count


def neighbours(board: Board, layer: str) -> list[str]:
    """The copper layers directly above and below."""
    names = board.copper_layers
    k = names.index(layer)
    return [names[i] for i in (k - 1, k + 1) if 0 <= i < len(names)]


def matcher(patterns):
    """A test on net names: any of these regular expressions, anywhere in it."""
    compiled = [re.compile(p) for p in patterns]
    return lambda name: any(c.search(name or "") for c in compiled)


# ---------------------------------------------------------------------------
# One point
# ---------------------------------------------------------------------------

def pour_names(board: Board, x: float, y: float) -> dict[str, str | None]:
    """{layer: net poured there, or None}, top to bottom."""
    out: dict[str, str | None] = {}
    for layer in board.copper_layers:
        out[layer] = next(
            (zone.net_name for zone in board.zones
             if not zone.is_rule_area and layer in zone.layers
             and bool(inside(zone.fill_on(layer), [x], [y])[0])), None)
    return out


def at(board: Board, x: float, y: float) -> dict[str, dict]:
    """Everything at a point, per layer: `pour`, `tracks`, `pads`, `vias`, `areas`."""
    here = Point(x, y)
    poured = pour_names(board, x, y)
    out = {}
    for layer in board.copper_layers:
        out[layer] = {
            "pour": poured[layer],
            "tracks": sorted({t.net_name or "(no net)" for t in board.tracks
                              if t.layer == layer and t.copper.covers(here)}),
            "pads": sorted({f"{p.designator} {p.net_name or '(no net)'}"
                            for p in board.pads
                            if layer in p.copper_layers and p.copper.covers(here)}),
            "vias": sorted({v.net_name or "(no net)" for v in board.vias
                            if layer in v.layers and v.pad_on(layer).covers(here)}),
            "areas": [describe_area(zone) for zone in board.zones
                      if zone.is_rule_area and layer in zone.layers
                      and zone.outline.covers(here)],
        }
    return out


def describe_area(zone) -> str:
    """A rule area in one phrase: its name, and what it forbids."""
    name = zone.name or "an unnamed rule area"
    if zone.forbids is None:
        return f"{name} (what it forbids was not extracted)"
    if not zone.forbids:
        return f"{name} (forbids nothing)"
    return f"{name} (no {', '.join(zone.forbids)})"


def text(board: Board, x: float, y: float) -> str:
    found = at(board, x, y)
    on_board = board.outline.is_empty or board.outline.covers(Point(x, y))
    lines = [f"at ({x:g}, {y:g})" + ("" if on_board else " — OFF THE BOARD")]
    for layer, row in found.items():
        parts = [f"pour {row['pour']}" if row["pour"] else "no pour"]
        for kind, word in (("tracks", "track"), ("pads", "pad"), ("vias", "via")):
            parts += [f"{word} {name}" for name in row[kind]]
        parts += [f"rule area {name}" for name in row["areas"]]
        lines.append(f"  {layer:8s} {'; '.join(parts)}")
    return "\n".join(lines)


def parse_point(text_: str) -> tuple[float, float]:
    """`12.5,30` -> (12.5, 30.0), or a `ValueError` that says what was wrong."""
    try:
        x, y = (float(v) for v in text_.split(","))
    except ValueError:
        raise ValueError(f"{text_!r} is not a point; give x,y in board "
                         f"millimetres, e.g. 12.5,30") from None
    return x, y


def parse_box(text_: str) -> tuple[float, float, float, float]:
    """`x0,y0,x1,y1` in board millimetres, in either corner order."""
    try:
        a, b, c, d = (float(v) for v in text_.split(","))
    except ValueError:
        raise ValueError(f"{text_!r} is not a box; give x0,y0,x1,y1 in board "
                         f"millimetres") from None
    if a == c or b == d:
        raise ValueError(f"{text_!r} is an empty box")
    return min(a, c), min(b, d), max(a, c), max(b, d)


USAGE = """\
usage: python -m pcbreview.probe <project | board.kicad_pcb> x,y [x,y ...]

Prints, for each point and on every copper layer, the pour, tracks, pads, vias
and rule areas that are there. Coordinates are board millimetres, as KiCad's
status bar shows them.
"""


def main(argv: list[str]) -> int:
    from pcbreview import console_utf8

    console_utf8()
    if len(argv) < 3 or "--help" in argv or "-h" in argv:
        sys.stderr.write(USAGE)
        return 0 if ("--help" in argv or "-h" in argv) else 2
    try:
        points = [parse_point(a) for a in argv[2:]]
    except ValueError as exc:
        sys.stderr.write(f"{exc}\n")
        return 2
    board = load(argv[1])
    print("\n\n".join(text(board, x, y) for x, y in points))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
