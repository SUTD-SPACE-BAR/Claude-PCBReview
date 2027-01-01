"""What did a new cut through a pour do to its resistance?

A track run through a power plane leaves the plane connected, so DRC is happy,
and the current that used to flow straight now goes round. Whether that matters
is a resistance, and `dcflow` already computes one. This solves the same net
between the same pads on the old and the new board and reports the change.

**No current has to be declared.** The question is a ratio, and the solve is
linear, so 1 A in total gives the same ratio as the real load. Where the project
does have a power-path manifest for the net, its own terminals and currents are
used instead, because those are the ones that matter.

Without a manifest the terminals are inferred: every part on the net except
capacitors and test points, the source being the one with the most pad copper
on it. That is a guess about *where* the current goes, said in the result. It
is the same guess on both boards, so it cannot by itself make a difference.

Ground is left out unless it is declared. Its pour changes with every edit and
its current enters and leaves everywhere, so an inferred source and sink would
be measuring nothing anybody asked.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from pcbreview import dcflow
from pcbreview.intent import looks_like_ground
from pcbreview.model import Board

#: Changes smaller than this are the grid and KiCad's refill, not the edit.
#: Halving the grid moves a real board's drop by 0.3-7%, but the *same* grid
#: is used on both boards here, so most of that cancels.
REPORT_CHANGE = 0.05
#: More sinks than this and the solve is still one solve, but the list of
#: drops stops being readable. The largest by pad area are kept.
MAX_SINKS = 8
_NOT_A_LOAD = re.compile(r"^(C|TP|H|MH|FID|J?TP)\d", re.I)


@dataclass
class Squeeze:
    """One net's drop before and after, sink by sink."""
    net: str
    source: str
    #: sink -> (ohm before, ohm after); drop per ampere of the whole load
    sinks: dict[str, tuple[float, float]] = field(default_factory=dict)
    inferred: bool = True
    #: sinks that are not joined by copper, so there is nothing to compare
    left_out: list[str] = field(default_factory=list)

    @property
    def worst(self) -> tuple[str, float]:
        """The sink whose resistance grew the most, and by what fraction."""
        name = max(self.sinks, key=lambda s: self._change(s))
        return name, self._change(name)

    def _change(self, sink: str) -> float:
        was, now = self.sinks[sink]
        return now / was - 1.0 if was > 0 else 0.0


@dataclass
class NotCompared:
    net: str
    because: str


def _terminals(before: Board, after: Board, net: str):
    """(source, [sinks]) as part references present on this net in both boards."""
    def parts(board):
        area: dict[str, float] = {}
        for pad in board.pads_on_net(net):
            if not _NOT_A_LOAD.match(pad.ref):
                area[pad.ref] = area.get(pad.ref, 0.0) + pad.copper.area
        return area

    was, now = parts(before), parts(after)
    shared = sorted(set(was) & set(now), key=lambda r: (-now[r], r))
    return (shared[0], shared[1:MAX_SINKS + 1]) if len(shared) > 1 else (None, [])


def compare_net(before: Board, after: Board, net: str, path=None,
                cell_mm: float = dcflow.CELL_MM) -> Squeeze | NotCompared:
    """The same load on the same net of both boards."""
    if path is not None:
        source = list(path.source)
        sinks = [(list(s.pads), s.current_a) for s in path.sinks]
        names = [", ".join(s.pads) for s in path.sinks]
    else:
        first, others = _terminals(before, after, net)
        if first is None:
            return NotCompared(net, "fewer than two parts that are not "
                                    "capacitors sit on it in both versions")
        source = [first]
        sinks = [([ref], 1.0 / len(others)) for ref in others]
        names = others
    left_out: list[str] = []
    while True:
        total = sum(amps for _, amps in sinks)
        drops = []
        try:
            for which, board in (("old", before), ("new", after)):
                solved = dcflow.solve_path(board, net, source, sinks, cell_mm)
                drops.append([solved.drop_v[f"sink{k + 1}"] / total
                              for k in range(len(sinks))])
            break
        except dcflow.NotJoined as exc:
            # An open is KiCad's to report, and it does. Here it only means
            # this sink has no resistance to compare, so an inferred one is
            # dropped on both boards and named; a declared one is the user's
            # own statement that current goes there, so it is refused.
            apart = {int(name.removeprefix("sink")) - 1 for name in exc.terminals}
            left_out += [f"{names[k]} (open on the {which} board)"
                         for k in sorted(apart)]
            if path is not None or len(apart) == len(sinks):
                return NotCompared(net, "not joined to "
                                   f"{', '.join(source)}: {', '.join(left_out)}")
            sinks = [s for k, s in enumerate(sinks) if k not in apart]
            names = [n for k, n in enumerate(names) if k not in apart]
        except (dcflow.FlowError, KeyError) as exc:
            return NotCompared(net, f"on the {which} board: {exc}")
    return Squeeze(net, ", ".join(source),
                   {name: (a, b) for name, a, b in zip(names, *drops)},
                   inferred=path is None, left_out=left_out)


def compare(before: Board, after: Board, pours_changed: dict, paths=(),
            ) -> tuple[list[Squeeze], list[NotCompared]]:
    """Every non-ground net whose pour changed, worst first.

    `pours_changed` is `boarddiff.Changes.pours_changed`; `paths` a power-path
    manifest's paths.
    """
    declared = {p.net: p for p in paths}
    nets = sorted({net for net, _ in pours_changed if net})
    known = {n.name for n in before.nets.values()} & {
        n.name for n in after.nets.values()}
    done, not_done = [], []
    if before.stackup is None or after.stackup is None:
        return [], [NotCompared(n, "no stackup is bound, so copper has no "
                                   "thickness") for n in nets]
    for net in nets:
        if net not in known:
            not_done.append(NotCompared(net, "only one of the boards has it"))
            continue
        if looks_like_ground(net) and net not in declared:
            not_done.append(NotCompared(
                net, "ground is compared only when a power path is declared "
                     "for it"))
            continue
        result = compare_net(before, after, net, declared.get(net))
        (done if isinstance(result, Squeeze) else not_done).append(result)
    done.sort(key=lambda s: -s.worst[1])
    return done, not_done


def text(done: list[Squeeze], not_done: list[NotCompared]) -> str:
    grew = [s for s in done if s.worst[1] > REPORT_CHANGE]
    out = [f"power pours that now resist more: {len(grew)} "
           f"(of {len(done)} compared, listed past {REPORT_CHANGE:.0%})"]
    for s in grew:
        sink, change = s.worst
        was, now = s.sinks[sink]
        out.append(f"    {s.net}: {was * 1e3:.3f} -> {now * 1e3:.3f} mohm "
                   f"({change:+.0%}) from {s.source} to {sink}"
                   + (", terminals inferred" if s.inferred else ""))
    out += [f"    {s.net}: compared without {', '.join(s.left_out)}"
            for s in done if s.left_out]
    out += [f"    {n.net}: NOT COMPARED — {n.because}" for n in not_done]
    return "\n".join(out)
