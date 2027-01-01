"""The same nets routed several ways, next to each other, to choose by eye.

    python -m pcbreview.router <board> NET ... --region ... --reroute \
        --parallel 0,0.15,0.4 --picture DIR

Length and vias are numbers and a score can rank them. Whether routing *looks*
right is not one, and the person who has to live with the board is the judge. So
this draws the routing the board has and every proposal in the same crop, at the
same scale and in the same colours, with the measures under each.

One colour per **layer** and not per net: the question is which tracks run
together, and tracks that share a colour are the ones that can. A track in a
ground layer is red wherever it is, because that is the one to notice.
"""

from __future__ import annotations

import html
from pathlib import Path

from shapely.geometry import LineString, Point, box
from shapely.ops import unary_union

from pcbreview.render import RenderError, path_data, rasterise
from pcbreview.sidebyside import BACKGROUND, BOARD, OTHER, TEXT

#: Told apart by eye on the dark board, and none of them red.
LAYERS = ("#FFB000", "#38BDF8", "#F472B6", "#7CFF6B", "#C79BFF", "#FFE9A8")
IN_GROUND = "#FF3B30"
VIA = "#FFFFFF"
WIDTH_PX = 2200
#: Shares of a panel's width: the space between two, and half a track at least.
GAP = 0.05
THIN = 0.0024
#: A region this much wider than it is high is drawn in two columns.
WIDE = 1.6


def colours(view) -> dict[str, str]:
    """{layer: colour}, signal layers in stack order."""
    signal = [l for l in view.board.copper_layers if l not in view.grounds]
    out = {l: LAYERS[i % len(LAYERS)] for i, l in enumerate(signal)}
    out.update({l: IN_GROUND for l in view.grounds})
    return out


def _panel(view, routes, colour) -> str:
    frame = box(*view.region)

    def path(shape, fill, opacity=1.0):
        shape = shape.intersection(frame)
        if shape.is_empty:
            return ""
        return (f'<path d="{path_data(shape)}" fill="{fill}" '
                f'fill-opacity="{opacity}" fill-rule="evenodd"/>')

    board, mine = view.board, set(view.nets)
    used = {t[0] for r in routes for t in r.tracks} | set(view.layers)
    out = [path(board.outline, BOARD)]
    out.append(path(unary_union([t.copper for t in board.tracks
                                 if t.net_name not in mine and t.layer in used
                                 and t.copper.intersects(frame)]), OTHER, 0.42))
    out.append(path(unary_union([p.copper for p in board.pads
                                 if p.copper.intersects(frame)]), OTHER, 0.95))
    # Ground layers last, so that a track in one is never hidden.
    order = [l for l in reversed(board.copper_layers) if l not in view.grounds]
    for layer in [*order, *view.grounds]:
        # Never thinner than an eye can follow, or a wide region is a haze, and
        # never so wide that two tracks side by side look like one.
        half = min(max(view.rules["track"] / 2 + 0.03,
                       (view.region[2] - view.region[0]) * THIN),
                   0.35 * view.spacing)
        # What is wider than the rest is drawn as wide as it is.
        slim = view.rules["track"] + 1e-6
        lines = [LineString([t[1:3], t[3:5]]).buffer(
                     max(half, t[5] / 2) if len(t) > 5 and t[5] > slim else half)
                 for r in routes for t in r.tracks if t[0] == layer]
        if lines:
            out.append(path(unary_union(lines), colour[layer]))
    vias = [Point(v[:2]).buffer(view.rules["via"] / 2) for r in routes for v in r.vias]
    holes = [Point(v[:2]).buffer(view.rules["drill"] / 2) for r in routes for v in r.vias]
    if vias:
        out.append(path(unary_union(vias), VIA))
        out.append(path(unary_union(holes), BACKGROUND))
    mine_pads = [p.copper for net in view.nets for p in board.pads_on_net(net)]
    if mine_pads:
        out.append(path(unary_union(mine_pads), VIA, 0.85))
    return "".join(out)


def _lines(score) -> list[str]:
    said = [f"{score.mm:.0f} mm, {score.vias} vias",
            f"parallel {score.tidiness.parallel:.0%}, "
            f"evenly spaced {score.tidiness.even:.0%}"]
    if score.ground.grounds:
        said.append(f"in a ground layer {score.ground.in_ground_mm:.0f} mm")
        said.append(f"fast over a gap {score.ground.over_gap_mm:.0f} mm")
    return said


def draw(view, solutions, out_dir, name: str, browser: str | None = None):
    """`solutions` are (title, routes, score). Returns the PNG, or the SVG when
    there is no browser to turn it into one."""
    if not solutions:
        raise RenderError("nothing to draw")
    x0, y0, x1, y1 = view.region
    wide, high = x1 - x0, y1 - y0
    gap, size = wide * GAP, wide * 0.042
    rows = max(len(_lines(score)) for _, _, score in solutions) + 1
    head = size * (1.45 * rows + 0.6)
    colour = colours(view)
    used = [l for l in view.board.copper_layers
            if any(t[0] == l for _, routes, _ in solutions
                   for r in routes for t in r.tracks)]
    foot = size * 2.2
    columns = 2 if wide > WIDE * high and len(solutions) > 2 else len(solutions)
    size *= columns / max(columns, 4) if columns == 2 else 1.0
    head = size * (1.45 * rows + 0.6)
    foot = size * 2.2
    lines_of = -(-len(solutions) // columns)
    total_w = columns * wide + (columns + 1) * gap
    total_h = lines_of * (head + high) + foot
    body = [f'<rect width="{total_w:.3f}" height="{total_h:.3f}" '
            f'fill="{BACKGROUND}"/>']

    def text(x, y, said, weight="normal", fill=TEXT):
        return (f'<text x="{x:.3f}" y="{y:.3f}" font-size="{size:.3f}" '
                f'font-weight="{weight}" fill="{fill}" '
                f'font-family="Helvetica, Arial, sans-serif">'
                f'{html.escape(said)}</text>')

    for k, (title, routes, score) in enumerate(solutions):
        left = gap + (k % columns) * (wide + gap)
        top = (k // columns) * (head + high)
        body.append(text(left, top + size * 1.4, title, "bold"))
        for i, line in enumerate(_lines(score)):
            body.append(text(left, top + size * 1.4 * (i + 2) + size * 0.1, line,
                             fill="#C9D4E5"))
        body.append(f'<g transform="translate({left - x0:.3f} '
                    f'{top + head - y0:.3f})">'
                    f'{_panel(view, routes, colour)}</g>')
    x = gap
    for layer in used:
        label = layer + (" (ground layer)" if layer in view.grounds else "")
        body.append(f'<rect x="{x:.3f}" y="{total_h - foot + size * 0.75:.3f}" '
                    f'width="{size:.3f}" height="{size * 0.8:.3f}" '
                    f'fill="{colour[layer]}"/>')
        body.append(text(x + size * 1.3, total_h - foot + size * 1.5, label))
        x += size * (2.6 + 0.56 * len(label))
    width = WIDTH_PX
    height = round(width * total_h / total_w)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    svg, png = out_dir / f"{name}.svg", out_dir / f"{name}.png"
    svg.write_text(f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" '
                   f'height="{height}" viewBox="0 0 {total_w:.3f} {total_h:.3f}">'
                   + "".join(body) + "</svg>", encoding="utf-8")
    return png if rasterise(svg, png, width, height, browser) else svg
