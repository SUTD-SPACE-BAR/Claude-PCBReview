"""Do the parts of two stacked boards touch?

    python -m pcbreview.stackclash lower.kicad_pcb upper.kicad_pcb --stack stack.yaml
    python -m pcbreview.stackclash panel.kicad_pcb panel.kicad_pcb --stack stack.yaml

KiCad checks one board at a time, and parts on facing sides of two stacked
boards have been 0.4 mm apart at worst case with nothing anywhere saying so.
This adds up the room between the boards for every pair of parts that overlap,
at **worst case**: the tallest each part may be, the solder under it, and the
connector's tolerance.

It compares the lower board's front with the upper board's back. Turn a board
over by naming the other side in the file.

Heights
-------
KiCad stores none. They come, first match first, from `parts:` in the stack
file by reference, from a `Height` field on the footprint, and from `heights:`
by the start of the footprint's name. **A part with no known height is listed
and never passed.**

Outlines
--------
The body, where the footprint draws one on its fabrication layer; otherwise the
box around its pads. A body often overhangs its pads, so the parts judged on
pads alone are counted in the report, and `grow` widens those.

    gap: 4.0               # board to board, mm
    gap_tolerance: 0.15    # from the connector's drawing
    solder: 0.05           # under each part
    shift: [0, 0]          # moves the lower board to lie under the upper one
    lower_box: [60, 0, 110, 40]    # optional: ONE board of a panel, or a list
                                   # of boxes for one that is not a rectangle
    upper_box: [0, 0, 50, 40]
    lower_side: front      # which side faces the other board; these are the
    upper_side: back       # defaults
    clearance: 0.2         # less room than this is a near miss
    heights: {R_0402: 0.40, C_0402: 0.55, SOT-23: 1.45}
    parts: {J3: 1.8}       # by reference; wins
    pins: {J4: 1.6}        # pins that stick out on the FAR side of a part
    ignore: [J1]           # the board-to-board connector itself
"""

from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from shapely.affinity import translate
from shapely.geometry import Point, box
from shapely.ops import unary_union
from shapely.strtree import STRtree

from pcbreview.model import Board

#: Parts this near each other sideways count as overlapping: placement
#: tolerance and a body a little bigger than it was drawn.
SIDEWAYS_MM = 0.3
#: How much a part known only by its pads is widened.
GROW_MM = 0.25


class StackError(Exception):
    """Raised when a stack file cannot be used as written."""


@dataclass
class Stack:
    gap: float
    gap_tolerance: float = 0.0
    solder: float = 0.05
    clearance: float = 0.2
    shift: tuple[float, float] = (0.0, 0.0)
    lower_box: tuple | None = None
    upper_box: tuple | None = None
    lower_side: str = "front"
    upper_side: str = "back"
    grow: float = GROW_MM
    heights: dict[str, float] = field(default_factory=dict)
    parts: dict[str, float] = field(default_factory=dict)
    pins: dict[str, float] = field(default_factory=dict)
    ignore: tuple[str, ...] = ()


@dataclass
class Body:
    ref: str
    shape: object
    height: float
    known_from: str
    #: "body", "pads" or "pins"
    outline: str


@dataclass
class Meeting:
    """Two parts, or a part and the bare board, facing each other."""
    room_mm: float
    lower: str
    upper: str
    x: float
    y: float


@dataclass
class Clash:
    meetings: list[Meeting]
    #: (which board, reference, footprint) with no height anywhere
    unknown: list[tuple[str, str, str]]
    #: parts judged by the box around their pads
    by_pads: list[str]
    clearance: float

    @property
    def touching(self) -> list[Meeting]:
        return [m for m in self.meetings if m.room_mm < 0]

    @property
    def near(self) -> list[Meeting]:
        return [m for m in self.meetings if 0 <= m.room_mm < self.clearance]


def load(path) -> Stack:
    """Read a stack file. `gap` is required; an unknown key is refused."""
    path = Path(path)
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or "gap" not in data:
        raise StackError(f"{path.name} needs `gap:`, the distance from board to "
                         f"board in mm")
    unknown = sorted(set(data) - set(Stack.__dataclass_fields__))
    if unknown:
        raise StackError(f"{path.name}: unknown key(s) {', '.join(unknown)}")
    for key in ("lower_side", "upper_side"):
        if data.get(key, "front") not in ("front", "back"):
            raise StackError(f"{path.name}: {key} is front or back")
    for key in ("heights", "parts", "pins"):
        table = data.get(key) or {}
        bad = [name for name, v in table.items()
               if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0]
        if bad:
            raise StackError(f"{path.name}: {key}: {', '.join(map(str, bad))} "
                             f"has no height in mm")
        data[key] = {str(k): float(v) for k, v in table.items()}
    if data.get("shift") is not None:
        data["shift"] = tuple(map(float, data["shift"]))
    for key in ("lower_box", "upper_box"):
        if data.get(key) is not None:
            data[key] = _boxes(data[key], f"{path.name}: {key}")
    data["ignore"] = tuple(map(str, data.get("ignore") or ()))
    return Stack(**data)


def _boxes(value, where: str) -> tuple:
    """One box or a list of them, as a tuple of boxes.

    The scrap between two boards of a panel is inside the panel's outline, so
    one rectangle around an L-shaped board takes some of it in, and a part that
    hangs over nothing is then reported as hitting the board.
    """
    rows = value if value and isinstance(value[0], (list, tuple)) else [value]
    try:
        out = tuple(tuple(map(float, row)) for row in rows)
    except (TypeError, ValueError):
        out = ()
    if not out or any(len(row) != 4 for row in out):
        raise StackError(f"{where} is [x0, y0, x1, y1], or a list of those")
    return out


def _area(boxes):
    if not isinstance(boxes[0], (list, tuple)):
        boxes = (boxes,)
    return unary_union([box(*row) for row in boxes])


def _height(part, stack: Stack) -> tuple[float | None, str]:
    if part.ref in stack.parts:
        return stack.parts[part.ref], "the stack file, by reference"
    if part.height_mm is not None:
        return part.height_mm, "the footprint's own Height field"
    name = part.lib_id.split(":")[-1]
    # The most specific prefix wins, whatever order the file lists them in.
    for prefix in sorted(stack.heights, key=len, reverse=True):
        if name.startswith(prefix):
            return stack.heights[prefix], f"the stack file, {prefix}"
    return None, ""


def bodies(board: Board, side: str, stack: Stack, shift=(0.0, 0.0), region=None
           ) -> tuple[list[Body], list[tuple[str, str]]]:
    """Every part on one side, and the ones whose height nobody has stated."""
    layer = board.copper_layers[0 if side == "front" else -1]
    frame = _area(region) if region else None
    found, unknown = [], []
    for part in board.footprints:
        if (not part.pads or part.ref in stack.ignore
                or (frame is not None and not frame.contains(Point(part.pos)))):
            continue
        if part.layer != layer:
            # Through-hole pins of a part on the far side come out on this one.
            if part.ref in stack.pins:
                pins = unary_union([p.copper for p in part.pads
                                    if p.is_plated_hole])
                if not pins.is_empty:
                    found.append(Body(part.ref, translate(pins, *shift),
                                      stack.pins[part.ref],
                                      "the stack file, its pins", "pins"))
            continue
        height, source = _height(part, stack)
        if height is None:
            unknown.append((part.ref, part.lib_id.split(":")[-1]))
            continue
        shape, kind = part.extent
        if kind == "pads":
            shape = shape.buffer(stack.grow, join_style="mitre")
        found.append(Body(part.ref, translate(shape, *shift), height, source,
                          kind))
    return found, unknown


def clashes(lower: Board, upper: Board, stack: Stack) -> Clash:
    """Every pair that faces each other, tightest first."""
    a, no_a = bodies(lower, stack.lower_side, stack, stack.shift, stack.lower_box)
    b, no_b = bodies(upper, stack.upper_side, stack, (0, 0), stack.upper_box)
    room = stack.gap - stack.gap_tolerance

    def surface(board, region, shift=(0.0, 0.0)):
        area = board.outline
        if region:
            area = area.intersection(_area(region))
        return translate(area, *shift)

    above = surface(upper, stack.upper_box)
    below = surface(lower, stack.lower_box, stack.shift)
    rows = []
    tree = STRtree([part.shape for part in b]) if b else None
    for part in a:
        # The taller of the two facing parts decides, so the bare board is
        # only worth a line where nothing stands on it.
        faced = False
        for k in (tree.query(part.shape, predicate="dwithin",
                             distance=SIDEWAYS_MM) if tree else ()):
            other = b[int(k)]
            faced = True
            at = part.shape.centroid
            rows.append(Meeting(
                round(room - part.height - other.height - 2 * stack.solder, 3),
                part.ref, other.ref, at.x, at.y))
        if not faced and above.intersects(part.shape):
            at = part.shape.centroid
            rows.append(Meeting(round(room - part.height - stack.solder, 3),
                                part.ref, "the bare upper board", at.x, at.y))
    under = unary_union([part.shape for part in a]) if a else None
    for part in b:
        if ((under is None or part.shape.distance(under) >= SIDEWAYS_MM)
                and below.intersects(part.shape)):
            at = part.shape.centroid
            rows.append(Meeting(round(room - part.height - stack.solder, 3),
                                "the bare lower board", part.ref, at.x, at.y))
    return Clash(sorted(rows, key=lambda m: (m.room_mm, m.lower, m.upper)),
                 [("lower", *u) for u in no_a] + [("upper", *u) for u in no_b],
                 sorted({p.ref for p in a + b if p.outline == "pads"}),
                 stack.clearance)


def text(result: Clash, show: int = 20) -> str:
    out = [f"{len(result.touching)} CLASH(ES), {len(result.near)} with less "
           f"than {result.clearance:g} mm, in {len(result.meetings)} facing "
           f"pair(s), at worst case"]
    for m in result.meetings[:show]:
        mark = ("CLASH" if m.room_mm < 0 else
                "NEAR " if m.room_mm < result.clearance else "     ")
        out.append(f"  {mark} {m.room_mm:+.2f} mm between {m.lower} and "
                   f"{m.upper}, at ({m.x:.1f}, {m.y:.1f})")
    if len(result.meetings) > show:
        out.append(f"  {len(result.meetings) - show} more, all with more room")
    if result.unknown:
        out.append(f"NOT CHECKED, no height known — {len(result.unknown)}:")
        out += [f"  {ref} on the {board} board ({name})"
                for board, ref, name in result.unknown]
    if result.by_pads:
        out.append(f"judged by their pads, because the footprint draws no body: "
                   f"{', '.join(result.by_pads)}")
    if not result.meetings:
        out.append("nothing faces anything: check `shift` and the boxes")
    return "\n".join(out)


def template(boards) -> str:
    """A stack file listing every footprint that needs a height."""
    names = sorted({part.lib_id.split(":")[-1] for board in boards
                    for part in board.footprints
                    if part.pads and part.height_mm is None})
    return "\n".join([
        "gap: 0.0             # board to board, mm, from the connector's drawing",
        "gap_tolerance: 0.15", "solder: 0.05", "clearance: 0.2",
        "shift: [0, 0]        # moves the lower board to lie under the upper",
        "# lower_box: [x0, y0, x1, y1]   # one board of a panel, or several",
        "#                               # boxes for one that is no rectangle",
        "# upper_box: [x0, y0, x1, y1]", "ignore: []",
        "parts: {}            # by reference, e.g. {J3: 1.8}",
        "pins: {}             # pins sticking out on the far side, e.g. {J4: 1.6}",
        "heights:             # MAXIMUM height, from each part's drawing"]
        + [f"  # {name}: " for name in names]) + "\n"


USAGE = """\
usage: python -m pcbreview.stackclash <lower.kicad_pcb> <upper.kicad_pcb>
                                     (--stack FILE | --template) [--show N]

  --template   print a stack file that lists every footprint needing a height
  --stack      the gap, the heights and how the boards lie over each other
  --show N     how many facing pairs to list, tightest first (20)

Both boards may be the same file, a panel: give each its box and a shift.
Exits 1 when anything touches.
"""


def main(argv: list[str]) -> int:
    from pcbreview import console_utf8, probe

    console_utf8()
    options, positional, index = {}, [], 1
    while index < len(argv):
        if argv[index] in ("--stack", "--show") and index + 1 < len(argv):
            options[argv[index]] = argv[index + 1]
            index += 2
            continue
        (options.__setitem__(argv[index], True) if argv[index].startswith("--")
         else positional.append(argv[index]))
        index += 1
    if (len(positional) != 2 or "--help" in options
            or not ("--stack" in options or "--template" in options)):
        sys.stderr.write(USAGE)
        return 0 if "--help" in options else 2
    lower = probe.load(positional[0])
    upper = (lower if positional[0] == positional[1]
             else probe.load(positional[1]))
    if "--template" in options:
        print(template([lower, upper]))
        return 0
    try:
        result = clashes(lower, upper, load(options["--stack"]))
    except (StackError, OSError) as exc:
        sys.stderr.write(f"{exc}\n")
        return 2
    print(text(result, int(options.get("--show", 20))))
    return 1 if result.touching else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
