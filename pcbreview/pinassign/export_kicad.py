"""Export a region of a .kicad_pcb to JSON. Runs on KICAD'S Python (it needs pcbnew); problem.py calls it.

usage: export_kicad.py board.kicad_pcb out.json x0 y0 x1 y1 layer [layer ...]      coordinates in mm, layers like F.Cu
"""

import json, math, sys
import pcbnew

board, out = sys.argv[1:3]
x0, y0, x1, y1 = map(float, sys.argv[3:7])
b = pcbnew.LoadBoard(board)
mm = pcbnew.ToMM
layers = {b.GetLayerID(n): n for n in sys.argv[7:]}
every = list(layers.values())
near = lambda p, m=2: x0 - m < mm(p.x) < x1 + m and y0 - m < mm(p.y) < y1 + m
points = lambda o: [
    (mm(o.CPoint(i).x), mm(o.CPoint(i).y)) for i in range(o.PointCount())
]
G = dict(
    board=board.split("/")[-1],
    region=[x0, y0, x1, y1],
    layers=every,
    pads=[],
    tracks=[],
    vias=[],
    zones=[],
    edges=[],
    parts={},
)

for f in b.GetFootprints():
    box = f.GetBoundingBox(False)
    if not (
        mm(box.GetLeft()) < x1 + 2
        and mm(box.GetRight()) > x0 - 2
        and mm(box.GetTop()) < y1 + 2
        and mm(box.GetBottom()) > y0 - 2
    ):
        continue
    ref = f.GetReference()
    G["parts"][ref] = dict(
        x=mm(f.GetPosition().x),
        y=mm(f.GetPosition().y),
        rot=f.GetOrientationDegrees(),
        sheet=f.GetSheetname(),
        back=f.IsFlipped(),
        pads=f.GetPadCount(),
    )
    for p in f.Pads():
        q = p.GetPosition()
        hole = p.GetAttribute() in (pcbnew.PAD_ATTRIB_PTH, pcbnew.PAD_ATTRIB_NPTH)
        on = every if hole else [n for l, n in layers.items() if p.IsOnLayer(l)]
        if not near(q) or not on:
            continue
        s = pcbnew.SHAPE_POLY_SET()
        p.TransformShapeToPolygon(s, b.GetLayerID(on[0]), 0, 5000, pcbnew.ERROR_OUTSIDE)
        if s.OutlineCount():
            G["pads"].append(
                dict(
                    ref=ref,
                    num=p.GetNumber(),
                    net=p.GetNetname(),
                    x=mm(q.x),
                    y=mm(q.y),
                    layers=on,
                    poly=points(s.Outline(0)),
                    hole=hole,
                )
            )
for t in b.GetTracks():
    if t.GetClass() == "PCB_VIA":
        if near(t.GetPosition()):
            G["vias"].append(
                dict(
                    net=t.GetNetname(),
                    x=mm(t.GetPosition().x),
                    y=mm(t.GetPosition().y),
                    d=mm(t.GetWidth(pcbnew.F_Cu)),
                )
            )
    elif near(t.GetStart()) or near(t.GetEnd()):
        G["tracks"].append(
            dict(
                net=t.GetNetname(),
                layer=(
                    b.GetLayerName(t.GetLayer())
                    if t.GetLayer() not in layers
                    else layers[t.GetLayer()]
                ),
                a=(mm(t.GetStart().x), mm(t.GetStart().y)),
                b=(mm(t.GetEnd().x), mm(t.GetEnd().y)),
                w=mm(t.GetWidth()),
                len=mm(t.GetLength()),
            )
        )
for (
    z
) in (
    b.Zones()
):  # ground pours are left out: they give way when a trace goes through them
    if z.GetIsRuleArea() or z.GetNetname().split("/")[-1].upper() in (
        "GND",
        "GNDA",
        "AGND",
        "DGND",
        "PGND",
    ):
        continue
    for l in z.GetLayerSet().Seq():
        if l in layers:
            s = z.GetFilledPolysList(l)
            for i in range(s.OutlineCount()):
                P = points(s.Outline(i))
                if len(P) > 2 and any(
                    x0 - 2 < x < x1 + 2 and y0 - 2 < y < y1 + 2 for x, y in P
                ):
                    G["zones"].append(dict(net=z.GetNetname(), layer=layers[l], poly=P))
shapes = [
    d
    for d in b.GetDrawings()
    if d.GetLayer() == pcbnew.Edge_Cuts and d.GetClass() == "PCB_SHAPE"
] + [
    d
    for f in b.GetFootprints()
    for d in f.GraphicalItems()
    if d.GetLayer() == pcbnew.Edge_Cuts and d.GetClass() == "PCB_SHAPE"
]
for d in shapes:
    kind = d.ShowShape()
    if kind == "Arc":
        c, r = d.GetCenter(), mm(d.GetRadius())
        a0 = math.atan2(d.GetStart().y - c.y, d.GetStart().x - c.x)
        am = math.atan2(d.GetArcMid().y - c.y, d.GetArcMid().x - c.x)
        h = (am - a0 + math.pi) % (2 * math.pi) - math.pi
        P = [
            (
                mm(c.x) + r * math.cos(a0 + 2 * h * i / 12),
                mm(c.y) + r * math.sin(a0 + 2 * h * i / 12),
            )
            for i in range(13)
        ]
    elif kind == "Circle":
        c, r = d.GetCenter(), mm(d.GetRadius())
        P = [
            (
                mm(c.x) + r * math.cos(i * math.pi / 12),
                mm(c.y) + r * math.sin(i * math.pi / 12),
            )
            for i in range(25)
        ]
    elif kind == "Rect":
        a, e = d.GetStart(), d.GetEnd()
        P = [
            (mm(a.x), mm(a.y)),
            (mm(e.x), mm(a.y)),
            (mm(e.x), mm(e.y)),
            (mm(a.x), mm(e.y)),
            (mm(a.x), mm(a.y)),
        ]
    elif kind == "Polygon":
        o = d.GetPolyShape().Outline(0)
        P = points(o)
        P.append(P[0])
    else:
        P = [
            (mm(d.GetStart().x), mm(d.GetStart().y)),
            (mm(d.GetEnd().x), mm(d.GetEnd().y)),
        ]
    if any(x0 - 2 < x < x1 + 2 and y0 - 2 < y < y1 + 2 for x, y in P):
        G["edges"].append(P)
json.dump(G, open(out, "w"))
print(
    out,
    {
        k: len(v)
        for k, v in G.items()
        if isinstance(v, (list, dict)) and k not in ("region", "layers")
    },
)
