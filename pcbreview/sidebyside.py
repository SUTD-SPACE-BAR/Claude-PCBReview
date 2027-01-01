"""Two versions of a board next to each other, with what changed outlined.

    python -m pcbreview.render new.kicad_pcb out/ NET... --against old.kicad_pcb

Somebody approves an edit by looking at it. One board with a net highlighted
shows where the net is, not what moved. So this draws both, in the same crop
and the same colours, and outlines in red everything on the new board that the
old one did not have — and everything on the old board that is gone.

The drawing is made here, from the extracted geometry, and not from KiCad's
plot: two plots cannot be told apart by eye, and the point is the colours. Each
named net gets one colour in both panels, for its tracks, pads, vias **and
pours**; ground gets a quiet green when nobody named it, because "is that
ground?" is the first question about any pour.

Pours are drawn on one layer at a time, the first one asked for that has any.
Two tinted pours on top of each other are a third colour that means nothing.
"""

from __future__ import annotations

import html
from dataclasses import dataclass
from pathlib import Path

from shapely.geometry import Point, box

from pcbreview.boarddiff import (Changes, compare, pad_place, track_key,
                                 via_place)
from pcbreview.intent import looks_like_ground
from pcbreview.model import Board
from pcbreview.render import RenderError, path_data, rasterise, stem_for

BACKGROUND = "#0E1626"
BOARD = "#16233B"
OTHER = "#4A5A74"
GROUND = "#6E9E78"
CHANGED = "#FF4D4D"
TEXT = "#FFFFFF"
#: Distinct from each other, from ground's green and from the red outline.
COLOURS = ("#FF9F1C", "#4EA3FF", "#C79BFF", "#FFE066", "#5CE1E6", "#F78FB3")
POUR_OPACITY = 0.38
WIDTH_PX = 1800


@dataclass
class SideBySide:
    path: Path
    region: tuple[float, float, float, float]
    layers: list[str]
    changes: Changes
    pour_layer: str | None

    def __str__(self) -> str:
        x0, y0, x1, y1 = self.region
        pour = f", pours of {self.pour_layer}" if self.pour_layer else ""
        return (f"{self.path} ({x1 - x0:.1f} x {y1 - y0:.1f} mm, "
                f"{', '.join(self.layers)}{pour})")


@dataclass
class _Other:
    """What the other version of the board has, to mark what this one adds."""
    tracks: set
    vias: dict
    pads: dict


def _known(board: Board, rename=None) -> _Other:
    def named(net):
        return (rename or {}).get(net, net)

    return _Other({track_key(t, rename) for t in board.tracks},
                  {via_place(v): named(v.net_name) for v in board.vias},
                  {pad_place(p): named(p.net_name) for p in board.pads})


def _colour(net: str, colours: dict[str, str]) -> str:
    return colours.get(net) or (GROUND if looks_like_ground(net) else OTHER)


def _panel(board: Board, region, layers, pour_layer, colours, other: _Other,
           rename) -> str:
    """One version as SVG, in board millimetres."""
    frame = box(*region)
    span = max(region[2] - region[0], region[3] - region[1])
    outline = f'stroke="{CHANGED}" stroke-width="{max(span / 260, 0.04):.4f}"'
    names = rename or {}
    fills, plain, marked, holes, labels = [], [], [], [], []

    def shape(geometry, net, changed):
        clipped = geometry.intersection(frame.buffer(1.0))
        (marked if changed else plain).append(
            f'<path d="{path_data(clipped)}" fill="{_colour(net, colours)}" '
            f'fill-rule="evenodd" {outline if changed else ""}/>')

    base = board.outline.intersection(frame)
    if not base.is_empty:
        fills.append(f'<path d="{path_data(base)}" fill="{BOARD}" '
                     f'fill-rule="evenodd"/>')
    for zone in board.zones:
        if zone.is_rule_area or pour_layer not in zone.layers:
            continue
        fill = zone.fill_on(pour_layer).intersection(frame)
        if not fill.is_empty:
            net = names.get(zone.net_name, zone.net_name)
            fills.append(f'<path d="{path_data(fill)}" '
                         f'fill="{_colour(net, colours)}" '
                         f'fill-opacity="{POUR_OPACITY}" fill-rule="evenodd"/>')
    for track in board.tracks:
        if track.layer in layers and track.copper.intersects(frame):
            key = track_key(track, rename)
            shape(track.copper, key[0], key not in other.tracks)
    for pad in board.pads:
        if (any(l in layers for l in pad.copper_layers)
                and pad.copper.intersects(frame)):
            net = names.get(pad.net_name, pad.net_name)
            shape(pad.copper, net, other.pads.get(pad_place(pad), None) != net)
    for via in board.vias:
        on = [l for l in via.layers if l in layers]
        if on and frame.intersects(via.pad_on(on[0])):
            net = names.get(via.net_name, via.net_name)
            shape(via.pad_on(on[0]), net, other.vias.get(via_place(via)) != net)
            holes.append(f'<circle cx="{via.pos[0]:.3f}" cy="{via.pos[1]:.3f}" '
                         f'r="{via.drill_mm / 2:.3f}" fill="{BACKGROUND}"/>')
    size = span / 45
    for part in board.footprints:
        if (frame.contains(Point(part.pos))
                and any(l in layers for p in part.pads for l in p.copper_layers)):
            labels.append(
                f'<text x="{part.pos[0]:.2f}" y="{part.pos[1] + size / 3:.2f}" '
                f'font-size="{size:.2f}" fill="{TEXT}" text-anchor="middle" '
                f'stroke="{BACKGROUND}" stroke-width="{size / 6:.2f}" '
                f'paint-order="stroke">{html.escape(part.ref)}</text>')
    return "\n".join(fills + plain + marked + holes + labels)


def _pour_layer(boards, layers, region) -> str | None:
    """The first asked-for layer poured inside the crop; else a layer beside it."""
    frame = box(*region)
    order = list(layers)
    names = boards[0].copper_layers
    if order:
        k = names.index(order[0])
        order += [names[i] for i in (k + 1, k - 1) if 0 <= i < len(names)]
    for layer in order:
        if any(not z.is_rule_area and layer in z.layers
               and z.fill_on(layer).intersects(frame)
               for board in boards for z in board.zones):
            return layer
    return None


def draw(before: Board, after: Board, out_dir, *, nets=(), layers=None,
         region=None, caption=None, pours: bool = True, name: str | None = None,
         pour_layer: str | None = None, changes: Changes | None = None,
         browser: str | None = None) -> SideBySide:
    """Both versions in one picture. SVG always, PNG when a browser is found.

    With no `region` the crop is everything that changed; with no `layers`,
    the layers that changed. A board where nothing changed is refused rather
    than drawn as two identical pictures.
    """
    changes = changes if changes is not None else compare(before, after)
    if layers:
        missing = [l for l in layers if l not in after.copper_layers]
        if missing:
            raise RenderError(f"no copper layer called {', '.join(missing)}; "
                              f"this board has {', '.join(after.copper_layers)}")
    else:
        touched = {key[1] for key in (*changes.tracks_added,
                                      *changes.tracks_removed)}
        layers = ([l for l in after.copper_layers if l in touched]
                  or [after.copper_layers[0]])
    if region is None:
        region = changes.bounds()
        if region is None:
            raise RenderError("nothing with a position changed between these "
                              "two boards; give --bbox or --around to draw one "
                              "place anyway")
    if pours and pour_layer is None:
        pour_layer = _pour_layer((before, after), layers, region)
    if not pours:
        pour_layer = None

    named = list(dict.fromkeys(nets)) or changes.nets()
    named = [n for n in named if not looks_like_ground(n)][:len(COLOURS)]
    colours = dict(zip(named, COLOURS))

    x0, y0, x1, y1 = region
    w, h = x1 - x0, y1 - y0
    unit = max(w, h * 1.4) / 38
    gap, foot = unit, 2.0 * unit
    head = (3.2 if caption else 1.8) * unit
    total_w, total_h = 2 * w + gap, h + head + foot
    legend = [*((n, c) for n, c in colours.items()), ("ground", GROUND),
              ("other copper", OTHER), ("new, changed or gone", CHANGED)]
    rename = changes.nets_renamed
    height_px = round(WIDTH_PX * total_h / total_w)
    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" '
             f'font-family="Helvetica,Arial,sans-serif" width="{WIDTH_PX}" '
             f'height="{height_px}" viewBox="0 0 {total_w:.3f} {total_h:.3f}">'
             f'<rect width="100%" height="100%" fill="{BACKGROUND}"/>']
    if caption:
        parts.append(f'<text x="{unit * 0.4:.2f}" y="{1.3 * unit:.2f}" '
                     f'font-size="{1.05 * unit:.2f}" fill="{TEXT}">'
                     f'{html.escape(caption)}</text>')
    shown = ", ".join(layers) + (f"; pours of {pour_layer}" if pour_layer else "")
    for k, (title, board, other, names) in enumerate((
            ("Before", before, _known(after), rename),
            ("After", after, _known(before, rename), None))):
        left = k * (w + gap)
        parts.append(
            f'<text x="{left + unit * 0.4:.2f}" y="{head - 0.45 * unit:.2f}" '
            f'font-size="{0.9 * unit:.2f}" fill="{TEXT}">{title}   '
            f'<tspan fill="#9FB0C8" font-size="{0.7 * unit:.2f}">'
            f'{html.escape(shown)}</tspan></text>'
            f'<svg x="{left:.3f}" y="{head:.3f}" width="{w:.3f}" '
            f'height="{h:.3f}" viewBox="{x0} {y0} {w} {h}">'
            + _panel(board, region, layers, pour_layer, colours, other, names)
            + "</svg>")
    step = total_w / len(legend)
    for k, (label, colour) in enumerate(legend):
        y = head + h + 1.25 * unit
        label = label if len(label) <= 26 else "…" + label[-25:]
        parts.append(
            f'<rect x="{k * step + unit * 0.4:.2f}" y="{y - 0.6 * unit:.2f}" '
            f'width="{0.8 * unit:.2f}" height="{0.7 * unit:.2f}" '
            f'fill="{colour}"/><text x="{k * step + 1.45 * unit:.2f}" '
            f'y="{y:.2f}" font-size="{0.68 * unit:.2f}" fill="{TEXT}">'
            f'{html.escape(label)}</text>')
    parts.append("</svg>")

    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = name or stem_for(list(nets), prefix="against", layers=list(layers),
                            caption=caption, region=tuple(region))
    svg = out_dir / f"{stem}.svg"
    svg.write_text("\n".join(parts), encoding="utf-8")
    png = svg.with_suffix(".png")
    made = rasterise(svg.resolve(), png.resolve(), WIDTH_PX, height_px,
                     browser=browser)
    return SideBySide(png if made else svg, tuple(region), list(layers),
                      changes, pour_layer)
