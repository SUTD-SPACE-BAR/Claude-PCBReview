"""What copper, parts and nets differ between two versions of one board.

    python -m pcbreview.boarddiff old.kicad_pcb new.kicad_pcb

`review.compare` diffs two runs by *finding*. This diffs the boards themselves,
which is the question after an edit: what moved, what is new, what is on
another net now.

How things are matched
----------------------
* **A track** by net, layer, both ends rounded to a micrometre, its midpoint if
  it is an arc, and width. The ends are sorted, so a track KiCad wrote the
  other way round is not a change.
* **A via** by position and drill. The same via on another net is *renamed*,
  which is worse than new and is listed apart.
* **A pad** by its part, number and position, for the same reason.
* **A pour** by net, layer and poured area. A pour is refilled whenever
  anything near it moves, so only a change over `POUR_CHANGE_MM2` is listed:
  KiCad's filler does not reproduce the same polygon twice.

A net that was only *renamed* would otherwise read as every track removed and
every track added. `net_renames` finds those first — a net whose pads are
exactly the pads another name had before — and the tracks are matched under
the new name.
"""

from __future__ import annotations

import sys
from collections import Counter
from dataclasses import dataclass, field

from pcbreview.model import Board

#: Poured area must move by this much, and by this share, to be listed. KiCad's
#: zone filler returns polygons up to 6e-4 apart for the same pour.
POUR_CHANGE_MM2 = 0.05
POUR_CHANGE_FRACTION = 0.002


def track_key(track, rename=None) -> tuple:
    """Identity of a track across two versions. Its direction does not matter."""
    def corner(point):
        return round(point[0], 3), round(point[1], 3)

    ends = sorted((corner(track.start), corner(track.end)))
    bend = corner(track.mid) if track.mid else None
    net = (rename or {}).get(track.net_name, track.net_name)
    return net, track.layer, ends[0], ends[1], bend, round(track.width_mm, 3)


def via_place(via) -> tuple:
    return round(via.pos[0], 3), round(via.pos[1], 3), round(via.drill_mm, 3)


def pad_place(pad) -> tuple:
    return (pad.ref, pad.number, round(pad.pos[0], 3), round(pad.pos[1], 3))


def _part(footprint) -> tuple:
    return (round(footprint.pos[0], 3), round(footprint.pos[1], 3),
            round(footprint.orientation_deg % 360, 2), footprint.layer,
            footprint.value, footprint.lib_id)


def net_renames(before: Board, after: Board) -> dict[str, str]:
    """{old name: new name} for nets with exactly the same pads and another name."""
    def by_pads(board):
        pads: dict[str, set] = {}
        for pad in board.pads:
            if pad.net_name:
                pads.setdefault(pad.net_name, set()).add(pad.designator)
        return pads

    old, new = by_pads(before), by_pads(after)
    owner = {frozenset(pads): name for name, pads in new.items()}
    out = {}
    for name, pads in old.items():
        now = owner.get(frozenset(pads))
        if now and now != name and name not in new and now not in old:
            out[name] = now
    return out


def _pour_areas(board: Board, rename=None) -> dict[tuple[str, str], float]:
    out: dict[tuple[str, str], float] = {}
    for zone in board.zones:
        if zone.is_rule_area:
            continue
        net = (rename or {}).get(zone.net_name, zone.net_name)
        for layer in zone.layers:
            area = zone.fill_on(layer).area
            if area:
                out[net, layer] = out.get((net, layer), 0.0) + area
    return out


@dataclass
class Changes:
    """Everything that differs, each kind under its own name."""
    tracks_added: Counter = field(default_factory=Counter)
    tracks_removed: Counter = field(default_factory=Counter)
    vias_added: dict = field(default_factory=dict)
    vias_removed: dict = field(default_factory=dict)
    #: place -> (old net, new net)
    vias_renamed: dict = field(default_factory=dict)
    #: "U1.3" -> (old net, new net)
    pads_renamed: dict = field(default_factory=dict)
    parts_added: list = field(default_factory=list)
    parts_removed: list = field(default_factory=list)
    #: ref -> ((x, y, angle, layer, value, footprint) before, the same after)
    parts_changed: dict = field(default_factory=dict)
    #: (net, layer) -> (mm2 before, mm2 after)
    pours_changed: dict = field(default_factory=dict)
    nets_renamed: dict = field(default_factory=dict)
    outline_changed: bool = False

    def __bool__(self) -> bool:
        return any(bool(v) for v in vars(self).values())

    def nets(self) -> list[str]:
        """Every net with copper or a pad that changed, in the new board's names."""
        names = {key[0] for key in (*self.tracks_added, *self.tracks_removed)}
        names |= set(self.vias_added.values()) | set(self.vias_removed.values())
        for pair in (*self.vias_renamed.values(), *self.pads_renamed.values()):
            names |= set(pair)
        return sorted(n for n in names if n)

    def bounds(self, margin_mm: float = 2.0) -> tuple | None:
        """A box around everything that changed, or `None` if nothing has a place."""
        points = [p for key in (*self.tracks_added, *self.tracks_removed)
                  for p in key[2:4]]
        points += [place[:2] for group in (self.vias_added, self.vias_removed,
                                           self.vias_renamed) for place in group]
        points += [side[:2] for pair in self.parts_changed.values()
                   for side in pair]
        if not points:
            return None
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        return (min(xs) - margin_mm, min(ys) - margin_mm,
                max(xs) + margin_mm, max(ys) + margin_mm)


@dataclass
class Place:
    """One spot on one layer where something changed."""
    layer: str
    region: tuple[float, float, float, float]
    count: int
    nets: list[str]


def places(changes: Changes, before: Board, after: Board, gap_mm: float = 5.0,
           margin_mm: float = 2.5) -> list[Place]:
    """Where the changes are, as crops worth drawing, the busiest first.

    An edit to a finished board touches three corners of it, and one picture
    of all three shows none of them. Changes within `gap_mm` of each other on
    one layer are one place. A via or a pad counts on its outermost layer
    only, so a single new via is one picture and not six.
    """
    outer = {after.copper_layers[0], after.copper_layers[-1]}
    boxes: dict[str, list] = {}

    def add(layer, points, net):
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        boxes.setdefault(layer, []).append(
            [min(xs), min(ys), max(xs), max(ys), 1, {net} - {""}])

    for counter in (changes.tracks_added, changes.tracks_removed):
        for net, layer, a, b, _bend, _width in counter:
            add(layer, (a, b), net)
    vias = {via_place(v): v for board in (before, after) for v in board.vias}
    for group in (changes.vias_added, changes.vias_removed,
                  changes.vias_renamed):
        for place, net in group.items():
            on = [l for l in vias[place].layers if l in outer]
            name = net[-1] if isinstance(net, tuple) else net
            add((on or vias[place].layers)[0], [place[:2]], name)
    pads = {p.designator: p for p in after.pads}
    for name, (_was, net) in changes.pads_renamed.items():
        if pads[name].copper_layers:
            add(pads[name].copper_layers[0], [pads[name].pos], net)
    for was, now in changes.parts_changed.values():
        add(now[3], [was[:2], now[:2]], "")

    out = []
    for layer, found in boxes.items():
        merged: list = []
        for item in found:
            # Grow through every box already within reach, until none is.
            joined = True
            while joined:
                joined = False
                for other in merged:
                    if (item[0] - gap_mm <= other[2] and other[0] - gap_mm <= item[2]
                            and item[1] - gap_mm <= other[3]
                            and other[1] - gap_mm <= item[3]):
                        merged.remove(other)
                        item = [min(item[0], other[0]), min(item[1], other[1]),
                                max(item[2], other[2]), max(item[3], other[3]),
                                item[4] + other[4], item[5] | other[5]]
                        joined = True
                        break
            merged.append(item)
        out += [Place(layer, (x0 - margin_mm, y0 - margin_mm, x1 + margin_mm,
                              y1 + margin_mm), count, sorted(nets))
                for x0, y0, x1, y1, count, nets in merged]
    return sorted(out, key=lambda p: (-p.count, p.layer, p.region))


def compare(before: Board, after: Board) -> Changes:
    """Everything that differs between two versions of one board."""
    rename = net_renames(before, after)
    old = Counter(track_key(t, rename) for t in before.tracks)
    new = Counter(track_key(t) for t in after.tracks)

    def named(net):
        return rename.get(net, net)

    old_vias = {via_place(v): named(v.net_name) for v in before.vias}
    new_vias = {via_place(v): v.net_name for v in after.vias}
    old_pads = {pad_place(p): named(p.net_name) for p in before.pads}
    new_pads = {pad_place(p): p.net_name for p in after.pads}
    # A part that moved has every pad at a new place, so its pads are matched
    # by designator too; otherwise a moved part could hide a changed net.
    old_named = {p.designator: named(p.net_name) for p in before.pads}
    new_named = {p.designator: p.net_name for p in after.pads}
    old_parts = {f.ref: _part(f) for f in before.footprints}
    new_parts = {f.ref: _part(f) for f in after.footprints}

    pads_renamed = {f"{key[0]}.{key[1]}": (old_pads[key], net)
                    for key, net in new_pads.items()
                    if key in old_pads and old_pads[key] != net}
    pads_renamed.update({name: (old_named[name], net)
                         for name, net in new_named.items()
                         if name in old_named and old_named[name] != net
                         and name not in pads_renamed})

    before_area, after_area = _pour_areas(before, rename), _pour_areas(after)
    pours = {}
    for key in sorted(set(before_area) | set(after_area)):
        was, now = before_area.get(key, 0.0), after_area.get(key, 0.0)
        if abs(now - was) > max(POUR_CHANGE_MM2,
                                POUR_CHANGE_FRACTION * max(was, now)):
            pours[key] = (was, now)

    return Changes(
        tracks_added=new - old, tracks_removed=old - new,
        vias_added={k: n for k, n in new_vias.items() if k not in old_vias},
        vias_removed={k: n for k, n in old_vias.items() if k not in new_vias},
        vias_renamed={k: (old_vias[k], n) for k, n in new_vias.items()
                      if k in old_vias and old_vias[k] != n},
        pads_renamed=dict(sorted(pads_renamed.items())),
        parts_added=sorted(set(new_parts) - set(old_parts)),
        parts_removed=sorted(set(old_parts) - set(new_parts)),
        parts_changed={ref: (old_parts[ref], part)
                       for ref, part in sorted(new_parts.items())
                       if ref in old_parts and old_parts[ref] != part},
        pours_changed=pours, nets_renamed=rename,
        outline_changed=before.outline.symmetric_difference(
            after.outline).area > 1e-3)


# ---------------------------------------------------------------------------
# Saying it
# ---------------------------------------------------------------------------

def _by_net(counter: Counter) -> list[str]:
    rows: dict[tuple, list] = {}
    for (net, layer, a, b, _bend, _width), count in counter.items():
        row = rows.setdefault((net, layer), [0, 0.0])
        row[0] += count
        row[1] += count * ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5
    lines: dict[str, list] = {}
    for (net, layer), (count, length) in sorted(rows.items()):
        lines.setdefault(net, []).append(f"{layer} {count}, {length:.1f} mm")
    return [f"    {net or '(no net)'}: {'; '.join(parts)}"
            for net, parts in lines.items()]


def _part_change(was: tuple, now: tuple) -> str:
    out = []
    if was[:2] != now[:2]:
        gap = ((was[0] - now[0]) ** 2 + (was[1] - now[1]) ** 2) ** 0.5
        out.append(f"moved {gap:.2f} mm, ({was[0]:g}, {was[1]:g}) -> "
                   f"({now[0]:g}, {now[1]:g})")
    for index, word in ((2, "turned"), (3, "side"), (4, "value"),
                        (5, "footprint")):
        if was[index] != now[index]:
            out.append(f"{word} {was[index]} -> {now[index]}")
    return "; ".join(out)


def text(changes: Changes) -> str:
    """The list, every kind printed even when it is empty."""
    out = []
    for title, counter in (("tracks added", changes.tracks_added),
                           ("tracks removed", changes.tracks_removed)):
        out.append(f"{title}: {sum(counter.values())}")
        out += _by_net(counter)
    for title, vias in (("vias added", changes.vias_added),
                        ("vias removed", changes.vias_removed)):
        out.append(f"{title}: {len(vias)}")
        places: dict[str, list] = {}
        for (x, y, _), net in sorted(vias.items()):
            places.setdefault(net, []).append(f"({x:g}, {y:g})")
        out += [f"    {net or '(no net)'} at {' '.join(at)}"
                for net, at in sorted(places.items())]
    out.append(f"vias now on another net: {len(changes.vias_renamed)}")
    out += [f"    at ({x:g}, {y:g}): {was or '(no net)'} -> {now or '(no net)'}"
            for (x, y, _), (was, now) in sorted(changes.vias_renamed.items())]
    out.append(f"pads now on another net: {len(changes.pads_renamed)}")
    out += [f"    {name}: {was or '(no net)'} -> {now or '(no net)'}"
            for name, (was, now) in changes.pads_renamed.items()]
    out.append(f"parts moved or changed: {len(changes.parts_changed)}")
    out += [f"    {ref}: {_part_change(was, now)}"
            for ref, (was, now) in changes.parts_changed.items()]
    out.append(f"parts added: {', '.join(changes.parts_added) or 'none'}")
    out.append(f"parts removed: {', '.join(changes.parts_removed) or 'none'}")
    out.append(f"pours with another area: {len(changes.pours_changed)}")
    out += [f"    {net or '(no net)'} on {layer}: {was:.1f} -> {now:.1f} mm2 "
            f"({now - was:+.1f})"
            for (net, layer), (was, now) in changes.pours_changed.items()]
    if changes.nets_renamed:
        out.append(f"nets only renamed, same pads: {len(changes.nets_renamed)}")
        out += [f"    {was} -> {now}"
                for was, now in sorted(changes.nets_renamed.items())]
    if changes.outline_changed:
        out.append("the board outline changed")
    return "\n".join(out)


USAGE = """\
usage: python -m pcbreview.boarddiff <old.kicad_pcb> <new.kicad_pcb>

Lists every track, via, pad, part and pour that differs. For the whole answer —
this, a before/after picture, ground lost, and only the NEW KiCad messages —
use `python -m pcbreview.against <new> <old>`.
"""


def main(argv: list[str]) -> int:
    from pcbreview import console_utf8, probe

    console_utf8()
    if len(argv) != 3 or "--help" in argv or "-h" in argv:
        sys.stderr.write(USAGE)
        return 0 if ("--help" in argv or "-h" in argv) else 2
    print(text(compare(probe.load(argv[1]), probe.load(argv[2]))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
