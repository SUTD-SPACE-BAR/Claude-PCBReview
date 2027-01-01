"""Runs under KiCad's own Python: lay found routes on a COPY of a board.

    <kicad python> kicadwrite.py copy.kicad_pcb plan.json

`autoroute` is the only caller. It makes the copy, and the plan says which board
it is a copy of: the original is refused. The tracks and vias of the routed nets
that lie inside the box are taken off, the new ones are laid, the pours are
filled again and the copy is saved.
"""

import json
import os
import sys

import pcbnew


def main(path, plan_path):
    with open(plan_path, encoding="utf-8") as handle:
        plan = json.load(handle)
    if os.path.realpath(path) == os.path.realpath(plan["copy_of"]):
        raise SystemExit("refusing to write to the board itself")
    board = pcbnew.LoadBoard(path)
    mm = pcbnew.FromMM
    x0, y0, x1, y1 = plan["region"]
    gone = set(plan["nets"])

    def inside(point):
        # the same test, in the same millimetres, as Board.without_routing
        x, y = round(point.x / 1e6, 6), round(point.y / 1e6, 6)
        return x0 <= x <= x1 and y0 <= y <= y1

    for item in list(board.GetTracks()):
        if item.GetNetname() not in gone:
            continue
        via = item.Type() == pcbnew.PCB_VIA_T
        if (inside(item.GetPosition()) if via
                else inside(item.GetStart()) and inside(item.GetEnd())):
            board.Delete(item)
    nets = board.GetNetsByName()
    for net, layer, ax, ay, bx, by, width in plan["tracks"]:
        track = pcbnew.PCB_TRACK(board)
        track.SetStart(pcbnew.VECTOR2I(mm(ax), mm(ay)))
        track.SetEnd(pcbnew.VECTOR2I(mm(bx), mm(by)))
        track.SetWidth(mm(width))
        track.SetLayer(board.GetLayerID(layer))
        track.SetNet(nets[net])
        board.Add(track)
    for net, x, y, size, drill in plan["vias"]:
        via = pcbnew.PCB_VIA(board)
        via.SetPosition(pcbnew.VECTOR2I(mm(x), mm(y)))
        via.SetWidth(mm(size))
        via.SetDrill(mm(drill))
        via.SetNet(nets[net])
        board.Add(via)
    pcbnew.SaveBoard(path, board)
    # Filled in a board read afresh, so the fill sees exactly what was saved.
    board = pcbnew.LoadBoard(path)
    pcbnew.ZONE_FILLER(board).Fill(board.Zones())
    pcbnew.SaveBoard(path, board)


if __name__ == "__main__":
    main(*sys.argv[1:3])
