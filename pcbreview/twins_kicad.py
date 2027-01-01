"""The half of `twins` that runs on KICAD'S Python. Not imported by anything.

    <KiCad's python3> twins_kicad.py board.kicad_pcb x0,y0,x1,y1 dx,dy out.json turn

Reads finished shapes — copper with its pours, mask openings, paste and
silkscreen, as they would be plotted — which is why it uses `pcbnew` and not
the extraction: nothing here is measured, only compared.
"""

import json
import sys
from collections import Counter

import pcbnew

#: nm: a difference thinner than twice this is arc rounding.
THIN = 1000
#: nm: how finely arcs are cut up before comparing.
FINE = 2000


def shapes(board, layer, frame):
    """All finished shapes of one layer inside `frame`, as one polygon set."""
    out = pcbnew.SHAPE_POLY_SET()

    def add(item, grow=0):
        if not item.GetBoundingBox().Intersects(frame):
            return
        poly = pcbnew.SHAPE_POLY_SET()
        if hasattr(item, "TransformTextToPolySet"):
            item.TransformTextToPolySet(poly, 0, FINE, pcbnew.ERROR_INSIDE)
        else:
            item.TransformShapeToPolygon(poly, layer, grow, FINE,
                                         pcbnew.ERROR_INSIDE)
        out.Append(poly)

    mask = layer in (pcbnew.F_Mask, pcbnew.B_Mask)
    paste = layer in (pcbnew.F_Paste, pcbnew.B_Paste)
    for part in board.GetFootprints():
        for pad in part.Pads():
            if pad.IsOnLayer(layer):
                add(pad, pad.GetSolderMaskExpansion(layer) if mask
                    else pad.GetSolderPasteMargin(layer).x if paste else 0)
        # Reference and value text differ between copies by definition.
        for item in part.GraphicalItems():
            if item.GetLayer() == layer:
                add(item)
        # A pour, or a mask opening drawn as a zone, inside a footprint.
        for zone in part.Zones():
            if (not zone.GetIsRuleArea() and zone.IsOnLayer(layer)
                    and zone.GetBoundingBox().Intersects(frame)):
                out.Append(zone.GetFilledPolysList(layer))
    for item in board.GetDrawings():
        if item.GetLayer() == layer:
            add(item)
    if pcbnew.IsCopperLayer(layer):
        for track in board.GetTracks():
            if track.IsOnLayer(layer):
                add(track)
    for zone in board.Zones():
        if (not zone.GetIsRuleArea() and zone.IsOnLayer(layer)
                and zone.GetBoundingBox().Intersects(frame)):
            out.Append(zone.GetFilledPolysList(layer))
    out.Simplify()
    clip = pcbnew.SHAPE_POLY_SET()
    clip.NewOutline()
    for x, y in ((frame.GetLeft(), frame.GetTop()),
                 (frame.GetRight(), frame.GetTop()),
                 (frame.GetRight(), frame.GetBottom()),
                 (frame.GetLeft(), frame.GetBottom())):
        clip.Append(int(x), int(y))
    out.BooleanIntersection(clip)
    return out


def turned(x, y, turn):
    """(x, y) turned counter-clockwise on the screen, where y points down."""
    return {0: (x, y), 90: (y, -x), 180: (-x, -y), 270: (-y, x)}[turn]


def holes(board, frame, moved):
    """Every hole inside `frame`, put through `moved`, to 5 um."""
    found = Counter()
    items = [t for t in board.GetTracks() if t.GetClass() == "PCB_VIA"]
    items += [p for f in board.GetFootprints() for p in f.Pads() if p.HasHole()]
    for item in items:
        at = item.GetPosition()
        if not frame.Contains(at):
            continue
        if item.GetClass() == "PCB_VIA":
            size = (item.GetDrill(), item.GetDrill())
        else:
            size = (item.GetDrillSize().x, item.GetDrillSize().y)
        x, y = moved(at.x, at.y)
        # The two copies may be drawn a rounding apart, on either side of a 5 um
        # step, so a hole is looked up by its step and the steps are compared
        # with a neighbour allowed in `main`.
        found[(round(x / 5000), round(y / 5000)) + size] += 1
    return found


def main(argv):
    path, first, shift, target = argv[1:5]
    turn = int(argv[5]) if len(argv) > 5 else 0
    x0, y0, x1, y1 = (int(round(float(v) * 1e6)) for v in first.split(","))
    dx, dy = (int(round(float(v) * 1e6)) for v in shift.split(","))
    board = pcbnew.LoadBoard(path)
    size = pcbnew.VECTOR2I(x1 - x0, y1 - y0)
    one = pcbnew.BOX2I(pcbnew.VECTOR2I(x0, y0), size)
    cx, cy = (x0 + x1) // 2, (y0 + y1) // 2

    def moved(x, y):
        tx, ty = turned(x - cx, y - cy, turn)
        return tx + cx + dx, ty + cy + dy

    corners = [moved(x0, y0), moved(x1, y1)]
    left, top = (min(c[i] for c in corners) for i in (0, 1))
    right, bottom = (max(c[i] for c in corners) for i in (0, 1))
    two = pcbnew.BOX2I(pcbnew.VECTOR2I(left, top),
                       pcbnew.VECTOR2I(right - left, bottom - top))
    layers = [l for l in board.GetEnabledLayers().Seq() if pcbnew.IsCopperLayer(l)]
    layers += [pcbnew.F_Mask, pcbnew.B_Mask, pcbnew.F_Paste, pcbnew.B_Paste,
               pcbnew.F_SilkS, pcbnew.B_SilkS]
    rows = []
    for layer in layers:
        a, b = shapes(board, layer, one), shapes(board, layer, two)
        if turn:
            a.Rotate(pcbnew.EDA_ANGLE(turn, pcbnew.DEGREES_T),
                     pcbnew.VECTOR2I(cx, cy))
        a.Move(pcbnew.VECTOR2I(dx, dy))
        only = {"first": pcbnew.SHAPE_POLY_SET(a),
                "second": pcbnew.SHAPE_POLY_SET(b)}
        only["first"].BooleanSubtract(b)
        only["second"].BooleanSubtract(a)
        places, area = [], 0.0
        for which, poly in only.items():
            poly.Inflate(-THIN, pcbnew.CORNER_STRATEGY_ALLOW_ACUTE_CORNERS, 1000)
            area += poly.Area() / 1e12
            for i in range(poly.OutlineCount()):
                centre = poly.Outline(i).BBox().Centre()
                places.append({"only_in": which, "x": centre.x / 1e6,
                               "y": centre.y / 1e6,
                               "mm2": poly.Outline(i).Area() / 1e12})
        rows.append({"layer": board.GetLayerName(layer),
                     "mm2": a.Area() / 1e12, "different_mm2": area,
                     "places": sorted(places, key=lambda p: -p["mm2"])})
    a, b = holes(board, one, moved), holes(board, two, lambda x, y: (x, y))
    # Pair off the holes that fell one step apart.
    for x, y, *size in list((a - b).elements()):
        near = [(x + i, y + j, *size) for i in (-1, 0, 1) for j in (-1, 0, 1)]
        twin = next((n for n in near if b[n] > a[n]), None)
        if twin is not None:
            a[(x, y, *size)] -= 1
            a[twin] += 1
    odd = [{"only_in": which, "x": k[0] * 0.005, "y": k[1] * 0.005,
            "drill_mm": k[2] / 1e6}
           for which, extra in (("first", a - b), ("second", b - a))
           for k in extra.elements()]
    with open(target, "w") as handle:
        json.dump({"layers": rows, "holes": [sum(a.values()), sum(b.values())],
                   "holes_different": odd}, handle)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
