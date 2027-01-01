"""Did an edit take ground away from tracks that were already there?

    python -m pcbreview.grounddiff old.kicad_pcb new.kicad_pcb [--connector J5]

New tracks were added to a board with three ground layers, and the question was
whether any fast track had lost its return path. Two reviews with about
fourteen return-path findings each do not answer that: they rank what *is*
wrong, not what *became* wrong.

Three measurements, each old against new:

1. **every unchanged track**, point by point: was there a ground pour on the
   layer above or below here, and is it still there;
2. **every unchanged signal via**: how far is the nearest ground barrel. That
   is where the return current changes layer, so a stitching via that moved
   away is a longer loop on a net nobody touched;
3. **a connector's signal contacts**, when named: how far is the nearest
   ground contact. That is set by the pinout, and a pin swap changes it.

It is a comparison and not a verdict. A track can lose 0.4 mm of ground to a
new antipad and be none the worse; the return-path check on the new board
judges that. What this adds is *which* tracks to look at.
"""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass, field

from pcbreview.boarddiff import net_renames, track_key, via_place
from pcbreview.intent import looks_like_ground
from pcbreview.model import Board
from pcbreview.probe import inside, neighbours, points_along, pours

#: Spacing of the points along each track. Finer than the narrowest slot a
#: fab will etch, so a gap cannot fall between two points.
STEP_MM = 0.05
#: Less than this much lost along a track is the pour's edge being refilled a
#: few micrometres away, not the pour going away.
MIN_LOST_MM = 0.10
#: A ground barrel has to move by more than this to count as further away.
MIN_MOVED_MM = 0.05


@dataclass
class LostGround:
    """One net on one layer, over one ground layer that is no longer there."""
    net: str
    layer: str
    ground_layer: str
    lost_mm: float
    x: float
    y: float
    #: what the new board pours there instead, where that is another net
    now: str | None = None


@dataclass
class MovedReturn:
    """A signal via, or a connector contact, whose nearest ground went away."""
    what: str
    net: str
    was_mm: float
    now_mm: float
    x: float
    y: float


@dataclass
class GroundDiff:
    lost: list[LostGround] = field(default_factory=list)
    vias: list[MovedReturn] = field(default_factory=list)
    contacts: list[MovedReturn] = field(default_factory=list)
    #: how much was actually compared, so "none" can be read
    tracks_compared: int = 0
    vias_compared: int = 0

    def __bool__(self) -> bool:
        return bool(self.lost or self.vias or self.contacts)


def lost_ground(before: Board, after: Board, is_ground=looks_like_ground,
                step_mm: float = STEP_MM) -> tuple[list[LostGround], int]:
    """Ground gone from under or over tracks present in both versions."""
    rename = net_renames(before, after)
    old = {track_key(t, rename) for t in before.tracks}
    was = {l: pours(before, l, is_ground) for l in after.copper_layers}
    now = {l: pours(after, l, is_ground) for l in after.copper_layers}
    other = {l: [(z.net_name, z.fill_on(l)) for z in after.zones
                 if not z.is_rule_area and l in z.layers
                 and not is_ground(z.net_name)] for l in after.copper_layers}
    rows: dict[tuple, LostGround] = {}
    compared = 0
    for track in after.tracks:
        if is_ground(track.net_name) or track_key(track) not in old:
            continue
        compared += 1
        x, y, each = points_along(track, step_mm)
        for layer in neighbours(after, track.layer):
            gone = inside(was[layer], x, y) & ~inside(now[layer], x, y)
            if not gone.any():
                continue
            k = int(gone.argmax())
            key = (track.net_name, track.layer, layer)
            row = rows.get(key)
            if row is None:
                instead = next((net for net, fill in other[layer]
                                if bool(inside(fill, [x[k]], [y[k]])[0])), None)
                row = rows[key] = LostGround(*key, 0.0, float(x[k]),
                                             float(y[k]), instead)
            row.lost_mm += each * int(gone.sum())
    found = [r for r in rows.values() if r.lost_mm >= MIN_LOST_MM]
    return sorted(found, key=lambda r: -r.lost_mm), compared


def ground_barrels(board: Board, is_ground=looks_like_ground) -> list[tuple]:
    """Every place a return current can change layer: vias and plated holes."""
    return ([v.pos for v in board.vias if is_ground(v.net_name)]
            + [p.pos for p in board.pads
               if p.is_plated_hole and is_ground(p.net_name)])


def _nearest(point, places) -> float:
    return min((math.dist(point, q) for q in places), default=math.inf)


def moved_returns(before: Board, after: Board, is_ground=looks_like_ground
                  ) -> tuple[list[MovedReturn], int]:
    """Signal vias present in both boards whose nearest ground barrel moved off."""
    was, now = ground_barrels(before, is_ground), ground_barrels(after, is_ground)
    kept = {via_place(v) for v in before.vias}
    rows, compared = [], 0
    for via in after.vias:
        if is_ground(via.net_name) or via_place(via) not in kept:
            continue
        compared += 1
        a, b = _nearest(via.pos, was), _nearest(via.pos, now)
        if b > a + MIN_MOVED_MM:
            rows.append(MovedReturn("via", via.net_name, a, b, *via.pos))
    return sorted(rows, key=lambda r: r.was_mm - r.now_mm), compared


def moved_contacts(before: Board, after: Board, ref: str,
                   is_ground=looks_like_ground) -> list[MovedReturn]:
    """One connector's signals whose nearest ground contact is further away now."""
    def contacts(board):
        pads = [p for p in board.pads if p.ref == ref]
        ground = [p.pos for p in pads if is_ground(p.net_name)]
        return {p.net_name: (_nearest(p.pos, ground), p) for p in pads
                if p.net_name and not is_ground(p.net_name)}

    was, now = contacts(before), contacts(after)
    if not now:
        raise ValueError(f"{ref} has no signal contact on the new board")
    return [MovedReturn(f"contact {pad.designator}", net, was[net][0], gap,
                        *pad.pos)
            for net, (gap, pad) in sorted(now.items())
            if net in was and gap > was[net][0] + MIN_MOVED_MM]


def compare(before: Board, after: Board, connectors=(),
            is_ground=looks_like_ground, step_mm: float = STEP_MM) -> GroundDiff:
    if before.copper_layers != after.copper_layers:
        raise ValueError(
            f"the two boards have different copper layers "
            f"({', '.join(before.copper_layers)} against "
            f"{', '.join(after.copper_layers)}), so there is no layer-by-layer "
            f"comparison to make")
    lost, tracks = lost_ground(before, after, is_ground, step_mm)
    vias, count = moved_returns(before, after, is_ground)
    contacts = [row for ref in connectors
                for row in moved_contacts(before, after, ref, is_ground)]
    return GroundDiff(lost, vias, contacts, tracks, count)


def _mm(value: float) -> str:
    return "none on the board" if math.isinf(value) else f"{value:.2f} mm"


def text(diff: GroundDiff) -> str:
    out = [f"unchanged tracks that lost ground: {len(diff.lost)} "
           f"(of {diff.tracks_compared} compared)"]
    for r in diff.lost:
        instead = f", {r.now} is poured there now" if r.now else ""
        out.append(f"    {r.net or '(no net)'} on {r.layer}: {r.lost_mm:.2f} mm "
                   f"without the ground of {r.ground_layer}, first near "
                   f"({r.x:.2f}, {r.y:.2f}){instead}")
    out.append(f"unchanged signal vias further from a ground via: "
               f"{len(diff.vias)} (of {diff.vias_compared} compared)")
    for r in (*diff.vias, *diff.contacts):
        out.append(f"    {r.what} {r.net or '(no net)'} at ({r.x:.2f}, "
                   f"{r.y:.2f}): {_mm(r.was_mm)} -> {_mm(r.now_mm)}")
    return "\n".join(out)


USAGE = """\
usage: python -m pcbreview.grounddiff <old.kicad_pcb> <new.kicad_pcb>
                                     [--connector REF]...

Which tracks and vias that you did NOT touch lost ground to the ones you did.
--connector also compares a connector's signal contacts with their nearest
ground contact. To ask what is poured at one point, use `pcbreview.probe`.
"""


def main(argv: list[str]) -> int:
    from pcbreview import console_utf8, probe

    console_utf8()
    connectors, positional, index = [], [], 1
    while index < len(argv):
        if argv[index] == "--connector" and index + 1 < len(argv):
            connectors.append(argv[index + 1])
            index += 2
            continue
        positional.append(argv[index])
        index += 1
    if len(positional) != 2 or "--help" in argv or "-h" in argv:
        sys.stderr.write(USAGE)
        return 0 if ("--help" in argv or "-h" in argv) else 2
    try:
        diff = compare(probe.load(positional[0]), probe.load(positional[1]),
                       connectors)
    except ValueError as exc:
        sys.stderr.write(f"{exc}\n")
        return 2
    print(text(diff))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
