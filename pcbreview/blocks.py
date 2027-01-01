"""Findings that are the same finding, once in every copy of a repeated block.

Two identical modules double every finding, and a reader has to discover by
comparing titles that the second half of the list is the first half again. This
finds the copies and says so on the findings themselves: *"the same in both
copies"*. **Nothing is removed**: each finding stays where it was, at the
severity it was measured at, and carries a line naming its twins.

How a copy is recognised
------------------------
* A **sheet placed more than once** in the schematic. KiCad gives a symbol one
  UUID per file and a designator per placement, so `R12` in one copy and `R47` in
  the other are known to be the same resistor, and so are the nets on their pins.
* Without a schematic, **net names that differ only in one sheet name**:
  `/MotorA/GATE` and `/MotorB/GATE`. Weaker, and enough for the nets that are
  named; a net KiCad named itself is not matched.

Two findings are the same when, with every net, designator and coordinate put
into the first copy's words, the check, the severity and the title agree and the
score is within `SAME_SCORE`. A pair of copies whose routing really differs
therefore stays two findings, which is worth seeing: they were meant to be equal.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field

#: Copies routed alike still differ by a grid step here and there.
SAME_SCORE = 0.05
_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_WORD = re.compile(r"[A-Za-z]+\d+[A-Za-z]?")


@dataclass
class Block:
    """One sheet file placed several times."""
    name: str
    #: the placements' own names, the first being the one others are put into
    copies: list[str]
    #: copy -> {its net or designator: the first copy's}
    words: dict[str, dict[str, str]] = field(default_factory=dict)


def _from_schematic(schematic, board_net) -> list[Block]:
    """Blocks from sheets placed more than once, matched symbol by symbol."""
    placed = defaultdict(list)
    for sheet in schematic.sheets:
        if sheet.name_path:
            placed[sheet.path].append(sheet)
    net_of = {pin.key: net.name for net in schematic.nets for pin in net.pins}
    out = []
    for path, sheets in placed.items():
        if len(sheets) < 2:
            continue
        symbols = {s.index: {c.uuid: c for c in schematic.components
                             if c.sheet == s.index and c.uuid} for s in sheets}
        first, names = sheets[0], [s.label_prefix.strip("/") for s in sheets]
        block = Block(path.stem, names)
        for sheet, name in zip(sheets, names):
            words = {}
            for uuid, part in symbols[sheet.index].items():
                origin = symbols[first.index].get(uuid)
                if origin is None:
                    continue
                words[part.reference] = origin.reference
                for mine, theirs in zip(part.pins, origin.pins):
                    a, b = net_of.get(mine.key), net_of.get(theirs.key)
                    if a and b:
                        words[board_net(a) or a] = board_net(b) or b
            block.words[name] = words
        out.append(block)
    return out


def _from_names(nets) -> list[Block]:
    """Blocks from net names that differ in one sheet name only.

    Two sheets count as copies when most of what each holds, the other holds
    under the same name. Two sheets that both have a `CLK` are not copies.
    """
    holds = defaultdict(set)
    for net in nets:
        head, _, leaf = net.rpartition("/")
        if head.strip("/") and leaf:
            holds[head.strip("/")].add(leaf)
    out, used = [], set()
    for name in sorted(holds):
        if name in used or len(holds[name]) < 2:
            continue
        parent = name.rpartition("/")[0]
        copies = [name] + [
            other for other in sorted(holds)
            if other != name and other not in used
            and other.rpartition("/")[0] == parent
            and len(holds[name] & holds[other]) >= 0.8 * len(
                holds[name] | holds[other])]
        if len(copies) < 2:
            continue
        used |= set(copies)
        out.append(Block(name, copies, {
            copy: {f"/{copy}/{leaf}": f"/{name}/{leaf}"
                   for leaf in holds[copy] & holds[name]} for copy in copies}))
    return out


def find(board, schematic=None) -> list[Block]:
    """Every repeated block, from the schematic where it says so."""
    if schematic is not None:
        from pcbreview.intent import map_to_board

        mapping = map_to_board(schematic, board)
        found = _from_schematic(schematic, mapping.board_net)
        if found:
            return found
    return _from_names([n.name for n in board.nets.values() if n.name])


def _said(finding, words: dict[str, str]) -> tuple | None:
    """What a finding says, in the first copy's words; `None` if it is not
    about this copy at all."""
    title, touched = finding.title, False
    for net in sorted({n for n in finding.nets if n}, key=len, reverse=True):
        if net in words:
            touched = True
            title = title.replace(net, words[net])

    def designator(match):
        nonlocal touched
        if match[0] in words:
            touched = True
            return words[match[0]]
        return match[0]

    title = _WORD.sub(designator, title)
    if not touched:
        return None
    nets = tuple(sorted(words.get(n, n) for n in finding.nets if n))
    return finding.check, finding.severity, nets, _NUMBER.sub("#", title)


def mark(findings, blocks: list[Block]) -> int:
    """Say on each finding that has twins what they are. Returns how many do.

    The mark is a line of detail and `measurement["same_in"]`, the copies' names;
    `measurement["block_copy"]` is this finding's own. In every copy but the
    first, `measurement["twin_of"]` is the title of the first copy's finding, so
    a report can print the reasoning once and refer to it.
    """
    marked = 0
    for block in blocks:
        rows = defaultdict(lambda: defaultdict(list))
        for finding in findings:
            for copy in block.copies:
                said = _said(finding, block.words.get(copy, {}))
                if said is not None:
                    rows[said][copy].append(finding)
                    break
        for copies in rows.values():
            if len(copies) < 2:
                continue
            for k in range(max(len(found) for found in copies.values())):
                twins = {copy: sorted(found, key=lambda f: -f.score)[k]
                         for copy, found in copies.items() if k < len(found)}
                scores = [f.score for f in twins.values()]
                if (len(twins) < 2 or max(scores) - min(scores)
                        > SAME_SCORE * max(max(scores), 1e-9)):
                    continue
                every = len(twins) == len(block.copies)
                original = twins[min(twins, key=block.copies.index)]
                for copy, finding in twins.items():
                    if "same_in" in (finding.measurement or {}):
                        continue
                    others = [c for c in twins if c != copy]
                    finding.measurement = {**(finding.measurement or {}),
                                           "same_in": sorted(twins),
                                           "block": block.name,
                                           "block_copy": copy}
                    if finding is not original:
                        finding.measurement["twin_of"] = original.title
                    finding.detail = list(finding.detail) + [
                        (f"the same in {'both' if len(twins) == 2 else f'all {len(twins)}'}"
                         f" copies" if every else
                         f"the same in {len(twins)} of {len(block.copies)} "
                         f"copies")
                        + f" of this block: here in {copy}, and in "
                          f"{', '.join(others)}"]
                    marked += 1
    return marked
