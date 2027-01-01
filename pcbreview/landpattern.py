"""A footprint's land pattern as numbers, to hold against the maker's drawing.

    python -m pcbreview.landpattern <board> J3
    python -m pcbreview.landpattern <board> J3 --drawing j3.yaml

A fine-pitch connector wanted solder mask over the inner half of its pads, so
that solder could not wick into the contacts. The footprint left it open, and
nothing compared the two: a land pattern is checked by nobody until a board
comes back.

The drawing is a picture in a PDF, so *reading* it is not this tool's job. What
can be done is to print the footprint **the way a drawing is dimensioned** — pad
sizes, pitch, the span across the rows, and what the mask and the paste leave of
each pad — so that the two can be held next to each other in a minute. Whoever
read the drawing can also write its numbers down, and then they are compared:

    pitch: 0.40
    pad: [0.23, 1.35]         # along the row, across it: the copper
    mask: [0.23, 0.70]        # the OPENING left over the pad
    paste: [0.20, 0.65]
    span: 4.90                # outer edge to outer edge, across the rows
    tolerance: 0.02

All sizes are in the footprint's own frame, whichever way the part is turned.
"""

from __future__ import annotations

import math
import statistics
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

import yaml
from shapely import affinity

from pcbreview.model import Board

_KEYS = ("pitch", "pad", "mask", "paste", "span", "tolerance")


class DrawingError(Exception):
    """Raised when a drawing file or a reference cannot be used."""


@dataclass
class Land:
    """One pad, in the footprint's own frame, in mm."""
    number: str
    x: float
    y: float
    copper: tuple[float, float]
    mask: tuple[float, float] | None
    paste: tuple[float, float] | None
    #: the share of the pad's copper the mask and the paste leave open
    mask_share: float
    paste_share: float


@dataclass
class Pattern:
    ref: str
    footprint: str
    lands: list[Land]
    #: the size most pads share, along the row and across it
    pad: tuple[float, float]
    mask: tuple[float, float] | None
    paste: tuple[float, float] | None
    pitch: float | None
    span: float
    length: float


def _lines(values, within: float = 0.05) -> list[list[int]]:
    """Indices grouped by coordinate. Rounding instead would split a row whose
    coordinate happens to sit on a rounding edge, as a part at 45 degrees does."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    groups: list[list[int]] = []
    for i in order:
        if groups and values[i] - values[groups[-1][-1]] <= within:
            groups[-1].append(i)
        else:
            groups.append([i])
    return groups


def _size(shape) -> tuple[float, float] | None:
    if shape.is_empty:
        return None
    x0, y0, x1, y1 = shape.bounds
    return round(x1 - x0, 3), round(y1 - y0, 3)


def measure(board: Board, ref: str) -> Pattern:
    """Read one placed footprint back into the numbers a drawing gives."""
    part = next((f for f in board.footprints if f.ref == ref), None)
    if part is None:
        raise DrawingError(f"{ref} is not on this board")
    pads = [p for p in part.pads if p.copper_layers and p.number]
    if not pads:
        raise DrawingError(f"{ref} has no numbered copper pad")
    side = "front" if part.layer == board.copper_layers[0] else "back"

    def own(shape):
        # KiCad turns counter-clockwise with y pointing down, so turning back is
        # the positive direction here.
        return affinity.rotate(shape, part.orientation_deg, origin=part.pos)

    raw = []
    for pad in pads:
        shapes = {"copper": own(pad.copper), "mask": own(pad.opening("mask", side)),
                  "paste": own(pad.opening("paste", side))}
        at = shapes["copper"].centroid
        raw.append((pad.number, at.x - part.pos[0], at.y - part.pos[1], shapes))
    # Which way the rows run: the axis on which more pads share a coordinate.
    rows = [max(map(len, _lines([r[k] for r in raw]))) for k in (2, 1)]
    turned = rows[1] > rows[0]             # rows run along y

    def along(size):
        return (size[1], size[0]) if size and turned else size

    lands = []
    for number, x, y, shapes in raw:
        copper = shapes["copper"]
        lands.append(Land(
            number, *((y, x) if turned else (x, y)), along(_size(copper)),
            along(_size(shapes["mask"])), along(_size(shapes["paste"])),
            shapes["mask"].intersection(copper).area / copper.area,
            shapes["paste"].intersection(copper).area / copper.area))

    def usual(pick):
        found = Counter(pick(l) for l in lands if pick(l) is not None)
        return found.most_common(1)[0][0] if found else None

    size = usual(lambda l: l.copper)
    same = [l for l in lands if math.dist(l.copper, size) < 0.01]
    gaps = []
    for row in _lines([l.y for l in same]):
        xs = sorted(same[i].x for i in row)
        gaps += [round(b - a, 2) for a, b in zip(xs, xs[1:])]
    return Pattern(
        ref, part.lib_id, lands, size,
        usual(lambda l: l.mask if l in same else None),
        usual(lambda l: l.paste if l in same else None),
        statistics.mode(gaps) if gaps else None,
        round(max(l.y + l.copper[1] / 2 for l in same)
              - min(l.y - l.copper[1] / 2 for l in same), 3),
        round(max(l.x + l.copper[0] / 2 for l in same)
              - min(l.x - l.copper[0] / 2 for l in same), 3))


def _by(size) -> str:
    return "none" if size is None else f"{size[0]:g} x {size[1]:g}"


def text(p: Pattern) -> str:
    out = [f"{p.ref}, {p.footprint}: {len(p.lands)} pads; mm, along the row by "
           f"across it",
           f"  the usual pad: copper {_by(p.pad)}, mask opening {_by(p.mask)}, "
           f"paste {_by(p.paste)}",
           f"  pitch {p.pitch if p.pitch is not None else 'none: one pad a row'}"
           f", span across the rows {p.span:g}, along them {p.length:g} (outer "
           f"edges)", ""]
    groups = defaultdict(list)
    for land in p.lands:
        groups[land.copper, land.mask, land.paste, round(land.mask_share, 2),
               round(land.paste_share, 2)].append(land.number)
    for (copper, mask, paste, open_, printed), numbers in sorted(
            groups.items(), key=lambda g: -len(g[1])):
        shown = ", ".join(numbers[:10]) + (f" and {len(numbers) - 10} more"
                                           if len(numbers) > 10 else "")
        out.append(f"  pads {shown}")
        out.append(f"      copper {_by(copper)}; mask {_by(mask)}, {open_:.0%} of "
                   f"the pad open; paste {_by(paste)}, {printed:.0%} of it")
    out += ["", "  hold these against the maker's recommended land pattern. Look "
                "for a mask that must",
            "  cover part of a pad, a paste smaller than the pad, and which edge "
            "a span is measured from"]
    return "\n".join(out)


def load(path) -> dict:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not set(data) & set(_KEYS[:-1]):
        raise DrawingError(f"{path} gives none of {', '.join(_KEYS[:-1])}")
    unknown = sorted(set(data) - set(_KEYS))
    if unknown:
        raise DrawingError(f"{path}: unknown key(s) {', '.join(unknown)}")
    for key in ("pad", "mask", "paste"):
        if key in data and (not isinstance(data[key], list) or len(data[key]) != 2):
            raise DrawingError(f"{path}: {key} is two sizes, [along, across]")
    return data


def compare(p: Pattern, drawing: dict) -> list[tuple[str, str, str, bool]]:
    """(what, on the board, on the drawing, whether they agree)."""
    allowed = float(drawing.get("tolerance", 0.02))
    rows = []
    for key in _KEYS[:-1]:
        if key not in drawing:
            continue
        mine, theirs = getattr(p, key), drawing[key]
        if isinstance(theirs, list):
            same = mine is not None and all(
                math.isclose(a, b, abs_tol=allowed + 1e-9)
                for a, b in zip(mine, theirs))
            rows.append((key, _by(mine), _by(theirs), same))
        else:
            same = mine is not None and math.isclose(mine, theirs,
                                                     abs_tol=allowed + 1e-9)
            rows.append((key, "none" if mine is None else f"{mine:g}",
                         f"{theirs:g}", same))
    return rows


USAGE = """\
usage: python -m pcbreview.landpattern <board.kicad_pcb> REF [--drawing FILE]

Prints a placed footprint's pad, mask opening, paste opening, pitch and span the
way a drawing dimensions them. With --drawing, a small YAML of the drawing's own
numbers, it compares them and exits 1 when one disagrees:

  pitch: 0.40
  pad: [0.23, 1.35]      # along the row, across it
  mask: [0.23, 0.70]     # the opening
  paste: [0.20, 0.65]
  span: 4.90             # outer edge to outer edge, across the rows
  tolerance: 0.02
"""


def main(argv: list[str]) -> int:
    from pcbreview import console_utf8, probe

    console_utf8()
    rest, drawing = argv[1:], None
    if "--drawing" in rest and rest.index("--drawing") + 1 < len(rest):
        at = rest.index("--drawing")
        drawing = rest[at + 1]
        del rest[at:at + 2]
    if len(rest) != 2 or "--help" in rest:
        sys.stderr.write(USAGE)
        return 0 if "--help" in rest else 2
    try:
        pattern = measure(probe.load(rest[0]), rest[1])
        print(text(pattern))
        if drawing is None:
            return 0
        rows = compare(pattern, load(drawing))
    except (DrawingError, OSError) as exc:
        sys.stderr.write(f"{exc}\n")
        return 2
    print()
    for what, mine, theirs, same in rows:
        print(f"  {'ok       ' if same else 'DIFFERENT'} {what:6s} board {mine}, "
              f"drawing {theirs}")
    return 0 if all(same for *_, same in rows) else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
