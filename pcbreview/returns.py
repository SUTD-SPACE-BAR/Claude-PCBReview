"""Which layers are ground, which nets are fast, and is the ground under them whole?

A fast edge comes back in the ground directly beneath its trace. A track laid in
that ground cuts it, and the return has to go round. So a board with some layers
for tracks and some for ground has one rule for the ground layers:

    **a track may use a ground layer only where no fast trace runs over it.**

This module holds the facts behind the rule, for `router` and for anyone who
wants to judge routing that is already there. It measures; it routes nothing.

What counts as a ground layer
-----------------------------
A layer that ground covers *and* that is little used for tracks. Ground cover
alone is not enough: many boards pour ground on every layer, and a signal layer
with ground around its tracks is not a plane. Measured on boards of two, four
and six layers, the two halves together picked the layers their designers meant,
and either half alone did not. `--ground` overrides it.

What counts as fast
-------------------
Clocks, SPI, USB, CAN, RF, and the wide parallel buses (SDIO, QSPI, LCD,
Ethernet), by the chip's own pin names first and the net's name second. Not
fast: I2C and UART, a chip select, a reset, an interrupt, an enable. Those edges
may be as steep, and they are rare and nothing samples on them. `--fast` and
`--slow` say otherwise.
"""

from __future__ import annotations

import fnmatch
import math
import re
from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np
import shapely
from shapely.geometry import box
from shapely.ops import unary_union

from pcbreview import netclass, pinfacts
from pcbreview.intent import looks_like_ground
from pcbreview.model import Board

#: A ground layer has this much of the board under ground, and this little of
#: the busiest layer's track length. The cover is low because a panel's scrap
#: and its cutouts count as board.
GROUND_COVER = 0.40
GROUND_TRACKS = 0.45

FAST_KINDS = ("clock", "spi", "usb", "can", "rf")
#: Buses `netclass` has no kind for, by a word in the net's name.
_FAST_WORDS = re.compile(
    r"\b(SDIO|SDMMC|SD|EMMC|QSPI|OSPI|OCTOSPI|HYPERBUS|LCD|RGB|DSI|CSI|MIPI|"
    r"LVDS|ETH|MII|RMII|RGMII|HDMI|I2S|TDM|SAI|FLASH|PSRAM|SDRAM|FMC|SWCLK|TCK)"
    r"\d*\b", re.I)
#: A line of a fast bus that carries no fast signal.
_SLOW_WORDS = re.compile(
    r"\b(N?CS\d*|SS|NSS|CSN|CSB|N?RST|N?RESET|DET|DETECT|CD|EN|ENA|ENABLE|"
    r"INT\d*|IRQ|DRDY|BUSY|READY|FAULT|FLT|BL|BACKLIGHT|DISP|PWM|WP|HOLD|BOOT|"
    r"PRESENT|VBUS|VCC|VDD|CC\d|SBU\d|SHIELD|ID|SHDN|STB|SLP|WAKE|[RT]XD?)\d*\b",
    re.I)
_CHIP_SELECT = re.compile(r"^(N?CS\d*|~?\{?CS\}?|SS|NSS|CSN|CSB|SPI_CS)$", re.I)

#: The return current is spread about this many heights to each side of its
#: trace: nine tenths of it, for a trace over a plane.
RETURN_HEIGHTS = 3.0
#: A ground on one side counts when at least this share of the return is in it.
RETURN_SHARE = 0.25
#: mm: taken as the height when no stackup is bound.
HEIGHT_MM = 0.2
STEP_MM = 0.1
#: mm a pour usually keeps from other copper; KiCad starts a zone with this.
POUR_GAP_MM = 0.5


@dataclass(frozen=True)
class _Pin:
    name: str
    reference: str = ""
    number: str = ""


def ground_layers(board: Board, region=None) -> list[str]:
    """The layers given over to ground, in stack order."""
    area = board.outline
    if region is not None:
        area = area.intersection(box(*region))
    if area.is_empty:
        return []
    busy, cover = {}, {}
    for layer in board.copper_layers:
        busy[layer] = sum(t.length_mm for t in board.tracks if t.layer == layer)
        cover[layer] = ground_copper(board, layer).intersection(area).area / area.area
    most = max(busy.values(), default=0.0)
    return [l for l in board.copper_layers
            if cover[l] >= GROUND_COVER and busy[l] <= GROUND_TRACKS * most]


def ground_copper(board: Board, layer: str):
    """Everything poured as ground on one layer.

    Where tracks were taken off the board (`without_routing`), the slots they cut
    are ground again: the pour is filled anew before anybody orders it. Without
    that, new routes were judged by the gaps of the old ones, and a trace over
    solid ground was told it had 3%.
    """
    def build():
        zones = [z for z in board.zones if not z.is_rule_area and layer in z.layers]
        ours = [z for z in zones if looks_like_ground(z.net_name)]
        filled = unary_union([z.fill_on(layer) for z in ours])
        tracks, vias = board.taken_off
        gone = [t.copper for t in tracks if t.layer == layer]
        gone += [v.pad_on(layer) for v in vias if layer in v.layers]
        if not gone or not ours:
            return filled
        back = unary_union(gone).buffer(POUR_GAP_MM + 0.15).intersection(
            unary_union([z.outline for z in ours]))
        others = [t.copper for t in board.tracks
                  if t.layer == layer and not looks_like_ground(t.net_name)]
        others += [v.pad_on(layer) for v in board.vias
                   if layer in v.layers and not looks_like_ground(v.net_name)]
        others += [p.copper for p in board.pads
                   if layer in p.copper_layers and not looks_like_ground(p.net_name)]
        others += [z.fill_on(layer) for z in zones
                   if not looks_like_ground(z.net_name)]
        kept = unary_union([s for s in others if s.intersects(back)])
        return filled.union(back.difference(kept.buffer(POUR_GAP_MM / 2)))

    return board.memo(("ground copper", layer), build)


def references(board: Board, grounds) -> dict[str, list[str]]:
    """{signal layer: the ground layers beside it that carry its return}.

    Between two grounds the return divides by distance, most of it in the near
    one. In a common six-layer build an inner signal layer has one ground at
    0.11 mm and one at 0.55 mm, and a track in the far one cuts a sixth of the
    return: it is not held against the trace.
    """
    stack = list(board.copper_layers)
    out = {}
    for i, layer in enumerate(stack):
        if layer in grounds:
            continue
        beside = [stack[j] for j in (i - 1, i + 1)
                  if 0 <= j < len(stack) and stack[j] in grounds]
        near = {g: 1.0 / max(height_mm(board, layer, g), 1e-6) for g in beside}
        out[layer] = [g for g in beside
                      if near[g] >= RETURN_SHARE * sum(near.values())]
    return out


def height_mm(board: Board, layer: str, ground: str) -> float:
    """From a signal layer to a ground layer, middle to middle."""
    from pcbreview.dcflow import FlowError, stack_geometry
    try:
        _, depth = stack_geometry(board)
    except FlowError:
        return HEIGHT_MM
    return abs(depth[layer] - depth[ground])


def why_fast(name: str, pins) -> str | None:
    """Why a net is fast, or `None`."""
    if (looks_like_ground(name) or pinfacts.looks_like_supply(name)
            or name.startswith("unconnected-")):
        return None
    # Its own name and not its sheet's: on a sheet called "Radio Shield" every
    # net would have a slow word in it.
    name = name.rsplit("/", 1)[-1] or name
    words = netclass._SEPARATORS.sub(" ", name)
    named = netclass._protocol_from_name(name)
    # A sensor with both buses calls its pins SCK and SDI whichever is wired.
    if _SLOW_WORDS.search(words) or (named and named[0] in ("i2c", "uart")):
        return None
    chips = [p for p in pins
             if not re.match(r"(J|P|CN|R|C|L|D|TP|FB|JP|SW)\d", p.reference)]
    if any(_CHIP_SELECT.match(p.name) for p in chips):
        return None
    found = netclass._protocol_from_pins(chips)
    # `GPS` or `LORA` in a name is the module it goes to, and not radio.
    if found is None and named and named[0] != "rf":
        found = named
    if found and found[0] in FAST_KINDS:
        return f"{found[0]}, {found[1]}"
    word = _FAST_WORDS.search(words)
    return f"`{word[0]}` in its name" if word else None


def fast_nets(board: Board, fast=(), slow=()) -> dict[str, str]:
    """{net: why it is fast}. `fast` and `slow` are the user's own patterns."""
    out = {}
    pins, called = defaultdict(list), pinfacts.pin_names(board)
    for pad in board.pads:
        if pad.net_name:
            pins[pad.net_name].append(_Pin(called.get(pad.designator, ""),
                                           pad.ref, pad.number))
    for net in board.nets.values():
        if any(fnmatch.fnmatchcase(net.name, p) for p in slow):
            continue
        if any(fnmatch.fnmatchcase(net.name, p) for p in fast):
            out[net.name] = "you said so"
            continue
        why = why_fast(net.name, pins[net.name])
        if why:
            out[net.name] = why
    return out


def corridor_mm(board: Board, layer: str, ground: str, track: float,
                clearance: float) -> float:
    """How near, centre to centre, a track in `ground` may come to a fast trace
    on `layer`: the half widths, the gap the pour keeps, and the return itself."""
    return (track + clearance
            + RETURN_HEIGHTS * height_mm(board, layer, ground))


# ---------------------------------------------------------------------------
# Measuring routing that is there
# ---------------------------------------------------------------------------

@dataclass
class ReturnReport:
    grounds: list[str]
    #: mm of track that is not ground, laid in the ground layers
    in_ground_mm: float = 0.0
    #: mm of fast track with no ground above or below it
    over_gap_mm: float = 0.0
    fast_mm: float = 0.0
    #: (fast net, layer, the net that cuts its ground, mm of the cut in all, x, y)
    cuts: list[tuple] = field(default_factory=list)


def _tracks(board: Board, extra, instead_of) -> list[tuple]:
    """(net, layer, centreline, width) with some nets' tracks swapped."""
    kept = [(t.net_name, t.layer, t.centreline, t.width_mm)
            for t in board.tracks if t.net_name not in instead_of]
    return kept + list(extra)


def measure(board: Board, nets=None, extra=(), instead_of=(), grounds=None,
            fast=None, region=None) -> ReturnReport:
    """How well the ground serves `nets`, or every net.

    `extra` is routing that is not on the board, as (net, layer, line, width);
    `instead_of` names the nets it replaces. The pour is as it was filled, and a
    new track in it is counted as a cut of its own, because the fill cannot know.
    """
    grounds = ground_layers(board) if grounds is None else list(grounds)
    fast = fast_nets(board) if fast is None else fast
    under = references(board, grounds)
    out = ReturnReport(grounds)
    rows = _tracks(board, extra, set(instead_of))
    if region is not None:
        frame = box(*region)
        rows = [r for r in rows if r[2].intersects(frame)]
    wanted = (lambda n: True) if nets is None else set(nets).__contains__
    cutting = defaultdict(list)
    for net, layer, line, width in rows:
        if layer in grounds and not looks_like_ground(net):
            cutting[layer].append((net, line, width))
            if wanted(net):
                out.in_ground_mm += line.length
    cuts: dict[tuple, list] = defaultdict(list)
    for net, layer, line, width in rows:
        if net not in fast or layer not in under:
            continue
        mine = wanted(net)
        if mine:
            out.fast_mm += line.length
            copper = unary_union([ground_copper(board, g) for g in under[layer]])
            count = max(1, math.ceil(line.length / STEP_MM))
            points = shapely.line_interpolate_point(
                line, (np.arange(count) + 0.5) * line.length / count)
            shapely.prepare(copper)
            bare = ~shapely.contains(copper, points)
            out.over_gap_mm += float(bare.sum()) * line.length / count
        for ground in under[layer]:
            for other, cut, cut_width in cutting[ground]:
                if other == net or not (mine or wanted(other)):
                    continue
                reach = (width / 2 + cut_width / 2
                         + RETURN_HEIGHTS * height_mm(board, layer, ground))
                if cut.distance(line) < reach:
                    cuts[net, layer, other].append(
                        cut.intersection(line.buffer(reach)))
    for (net, layer, other), parts in sorted(cuts.items()):
        whole = unary_union(parts)
        at = whole.representative_point()
        out.cuts.append((net, layer, other, round(whole.length, 2),
                         round(at.x, 2), round(at.y, 2)))
    return out
