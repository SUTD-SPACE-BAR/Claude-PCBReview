"""A small invented board, written by hand, for tests that need real geometry.

No board ships with this tool and none can, so a test that needs copper draws
its own: 40 x 20 mm unless told otherwise, and small enough that the right
answer can be worked out on paper. It goes through `Board(dict)`, the same
constructor an extraction goes through.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

from shapely.geometry import box

from pcbreview.model import Board

FOUR = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
TWO = ("F.Cu", "B.Cu")


def rings(shape) -> list[dict]:
    return [dict(outer=[list(c) for c in p.exterior.coords],
                 holes=[[list(c) for c in h.coords] for h in p.interiors])
            for p in getattr(shape, "geoms", [shape])]


class Maker:
    """Chainable: `Maker().track(...).via(...).board()`."""

    def __init__(self, layers=FOUR, size=(0, 0, 40, 20)):
        self.layers, self.size, self.names = list(layers), size, [""]
        self.tracks, self.vias, self.zones, self.parts = [], [], [], {}

    def net(self, name: str) -> int:
        if name not in self.names:
            self.names.append(name)
        return self.names.index(name)

    def track(self, net, layer, *points, w=0.2):
        for a, b in zip(points, points[1:]):
            self.tracks.append(dict(
                id=len(self.tracks), net=self.net(net), layer=layer,
                width_mm=w, kind="segment", start=a, end=b))
        return self

    def via(self, net, x, y, w=0.45, drill=0.3, layers=None):
        on = list(layers or self.layers)
        self.vias.append(dict(
            id=1000 + len(self.vias), net=self.net(net), pos=(x, y),
            drill_mm=drill, via_type="through", top_layer=on[0],
            bottom_layer=on[-1], layers=on,
            width_by_layer={l: w for l in on}))
        return self

    def pad(self, ref, number, net, x, y, w=1.0, h=1.0, layer="F.Cu",
            lib="R_0402", value="", function="", kind="", hole=0.0,
            body=None, height=None, openings=None):
        on = self.layers if hole else [layer]
        part = self.parts.setdefault(ref, dict(
            ref=ref, value=value, lib_id=f"x:{lib}", pos=(x, y),
            orientation_deg=0, layer=layer, pads=[]))
        if body is not None:
            part["body"] = rings(body)
        if height is not None:
            part["height_mm"] = height
        part["pads"].append(dict(
            number=str(number), net=self.net(net), net_name=net, shape="rect",
            attribute="pth" if hole else "smd", pos=(x, y), size_mm=(w, h),
            orientation_deg=0, drill_mm=(hole, hole), layers=list(on),
            copper_layers=list(on), pin_function=function, pin_type=kind,
            polygon=rings(box(x - w / 2, y - h / 2, x + w / 2, y + h / 2)),
            openings=openings or {}))
        return self

    def pour(self, net, layer, shape, name=""):
        self.zones.append(dict(
            id=len(self.zones), net=self.net(net), net_name=net, name=name,
            is_rule_area=False, priority=0, min_thickness_mm=0.2,
            layers=[layer], outline=rings(shape), fills={layer: rings(shape)}))
        return self

    def area(self, layers, shape, forbids=("tracks", "vias"), name="keepout"):
        zone = dict(id=len(self.zones), net=0, net_name="", name=name,
                    is_rule_area=True, priority=0, min_thickness_mm=0.2,
                    layers=list(layers), outline=rings(shape), fills={})
        if forbids is not None:
            zone["forbids"] = list(forbids)
        self.zones.append(zone)
        return self

    def data(self) -> dict:
        pads_by_net: dict[str, list] = {}
        for part in self.parts.values():
            for pad in part["pads"]:
                if pad["net"]:
                    pads_by_net.setdefault(str(pad["net"]), []).append(
                        f"{part['ref']}.{pad['number']}")
        return dict(
            source={}, board=dict(thickness_mm=1.6, outline=dict(
                polygons=rings(box(*self.size)))),
            copper_layers=[dict(name=l) for l in self.layers],
            nets=[dict(code=k, name=n) for k, n in enumerate(self.names) if n],
            tracks=self.tracks, vias=self.vias, zones=self.zones,
            footprints=list(self.parts.values()),
            connectivity=dict(pads_by_net=pads_by_net))

    def board(self, stackup: bool = False) -> Board:
        board = Board(self.data())
        return with_stackup(board) if stackup else board


def with_stackup(board: Board) -> Board:
    """Bind the shipped stackup with this many layers, as the tool does it."""
    from pcbreview import stackups
    from pcbreview.stackup import load_and_validate

    entry = next(e for e in stackups.load().entries
                 if e.copper_layers == len(board.copper_layers))
    with tempfile.TemporaryDirectory() as directory:
        done = stackups.apply(entry, Path(directory, "t.kicad_pcb"),
                              board.copper_layers)
        board.bind_stackup(load_and_validate(done.path,
                                             board.copper_layers)[0])
    return board
