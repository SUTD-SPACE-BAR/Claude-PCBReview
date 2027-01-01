"""What did an edit do to KiCad's DRC, its ERC and the netlist?

    python -m pcbreview.kicaddiff old/board.kicad_pcb new/board.kicad_pcb

A board in progress carried 88 known DRC messages and 704 ERC messages. "88
violations" says nothing after an edit; "two new ones, sixteen gone" does. This
runs KiCad on both projects and prints only the difference, and beside it every
pin that is on another net — the list that once showed three capacitors had
moved to another supply together with the one pin that was meant to.

Messages are matched by rule type and by what they are about, each item with
its position to 0.1 mm. Lengths, areas and priorities are cut out of the
wording first, because KiCad words those differently after a refill.

**Opens and shorts are matched by net alone.** KiCad reports an open as the two
nearest pieces of copper, and a short as the first pair of shapes it met, and
both choices move when anything near them does. Matched by position, one
unrouted net that had been unrouted all along read as one gone and one new.

Each project is copied to a temporary folder before KiCad opens it. `kicad-cli`
may write beside the files it reads, and nothing here writes into a project.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import sexpdata

from pcbreview.drc import DrcError, find_kicad_cli

#: The groups in KiCad's DRC report, and what each is called here.
DRC_GROUPS = {"violations": "DRC violations",
              "unconnected_items": "unconnected items",
              "schematic_parity": "board against schematic"}
ERC = "ERC"
TIMEOUT_S = 300.0

#: Only what KiCad needs to open the project. Copying a whole folder once
#: copied 900 MB of STEP models to read two text files.
_NEEDED = (".kicad_pcb", ".kicad_sch", ".kicad_pro", ".kicad_dru", ".kicad_sym",
           ".kicad_wks")
_NEEDED_NAMES = ("sym-lib-table", "fp-lib-table")
_SKIPPED_DIRS = ("-backups", ".history", ".git")

_VARIABLE_WORDS = re.compile(
    r"\s*\((?:priority|length|area)[^)]*\)|, (?:length|priority|area) [^,]*")


@dataclass
class KicadState:
    """What KiCad says about one project."""
    messages: dict[str, Counter] = field(default_factory=dict)
    #: "U1.3" -> net name, from KiCad's own netlist export
    pins: dict[str, str] = field(default_factory=dict)
    #: group -> why KiCad produced nothing for it
    unavailable: dict[str, str] = field(default_factory=dict)
    #: identity -> KiCad's own words for one message that has it
    words: dict[tuple, str] = field(default_factory=dict)


@dataclass
class KicadDiff:
    #: group -> (count before, count after, messages gone, messages new)
    groups: dict[str, tuple[int, int, Counter, Counter]] = field(
        default_factory=dict)
    #: "U1.3" -> (net before, net after); `None` is a pin that was not there
    pins: dict[str, tuple[str | None, str | None]] = field(default_factory=dict)
    unavailable: dict[str, str] = field(default_factory=dict)
    words: dict[tuple, str] = field(default_factory=dict)

    @property
    def new_count(self) -> int:
        return sum(sum(new.values()) for *_, new in self.groups.values())


#: Rules whose items KiCad picks out of many that would do equally well.
_BY_NET = ("unconnected_items", "shorting_items")
_NET_IN_BRACKETS = re.compile(r"\[([^\]]*)\]")


def identity(violation: dict) -> tuple:
    """The same fault in two runs."""
    # Of all the names a net has, KiCad reports whichever pair it met first, and
    # that differs between two runs on one schematic. They are only counted.
    if violation.get("type") == "multiple_net_names":
        return violation["type"], violation.get("severity", ""), ()
    items = []
    if violation.get("type") in _BY_NET:
        nets = {net for item in violation.get("items", [])
                for net in _NET_IN_BRACKETS.findall(item.get("description", ""))}
        if nets:
            return (violation["type"], violation.get("severity", ""),
                    tuple((f"net {net}", None, None) for net in sorted(nets)))
    for item in violation.get("items", []):
        pos = item.get("pos") or {}
        items.append((_VARIABLE_WORDS.sub("", item.get("description", "")),
                      round(pos.get("x", 0.0), 1), round(pos.get("y", 0.0), 1)))
    return (violation.get("type", "unknown"),
            violation.get("severity", ""), tuple(sorted(items)))


def netlist_pins(text_: str) -> dict[str, str]:
    """{"R1.2": net name} from a KiCad S-expression netlist."""
    def word(x):
        return x.value() if isinstance(x, sexpdata.Symbol) else str(x)

    out = {}
    for section in sexpdata.loads(text_)[1:]:
        if word(section[0]) != "nets":
            continue
        for net in section[1:]:
            name = next((word(i[1]) for i in net[1:]
                         if word(i[0]) == "name" and len(i) > 1), "")
            for item in net[1:]:
                if word(item[0]) != "node":
                    continue
                node = {word(j[0]): word(j[1]) for j in item[1:] if len(j) > 1}
                if "ref" in node and "pin" in node:
                    out[f"{node['ref']}.{node['pin']}"] = name
    return out


def _copy_project(source: Path, target: Path) -> None:
    """The files KiCad needs, keeping sub-folders: sheets may live in one."""
    for path in source.rglob("*"):
        relative = path.relative_to(source)
        if any(part.endswith(_SKIPPED_DIRS) or part.startswith(".")
               for part in relative.parts[:-1]):
            continue
        if path.is_file() and (path.suffix in _NEEDED
                               or path.name in _NEEDED_NAMES):
            (target / relative).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target / relative)


#: mm: no sheet is this small, and the largest one, A0, is 1189 mm wide.
_NO_SHEET_MM = 12.0


def _in_mm(report: dict) -> dict:
    """An ERC report with its positions in real millimetres.

    KiCad 10 writes them a hundred times too small, although the file says mm:
    a symbol at 152.4, 101.6 is given as 1.524, 1.016. When everything on
    every sheet fits inside 12 mm that has happened, and it is put right here;
    a KiCad that fixes it is left alone.
    """
    points = [item["pos"] for sheet in report.get("sheets", [])
              for violation in sheet.get("violations", [])
              for item in violation.get("items", []) if item.get("pos")]
    if points and all(abs(p[k]) < _NO_SHEET_MM for p in points for k in "xy"):
        for p in points:
            p["x"], p["y"] = p["x"] * 100, p["y"] * 100
    return report


def state_of(board: str | Path, kicad_cli: str | None = None) -> KicadState:
    """Run DRC, ERC and the netlist export on a copy of the board's project."""
    board = Path(board)
    if not board.exists():
        raise DrcError(f"board not found: {board}")
    cli = find_kicad_cli(kicad_cli)
    out = KicadState()

    def count(violations) -> Counter:
        for violation in violations:
            out.words[identity(violation)] = "; ".join(
                f"{item.get('description', '')} at "
                f"({(item.get('pos') or {}).get('x', 0):g}, "
                f"{(item.get('pos') or {}).get('y', 0):g})"
                for item in violation.get("items", []))
        return Counter(identity(v) for v in violations)

    def call(*arguments) -> str:
        done = subprocess.run([cli, *map(str, arguments)], capture_output=True,
                              text=True, timeout=TIMEOUT_S)
        return (done.stderr.strip() or done.stdout.strip()
                or f"exit {done.returncode}")

    with tempfile.TemporaryDirectory(prefix="pcbreview-kicad-") as directory:
        there = Path(directory)
        _copy_project(board.resolve().parent, there)
        pcb = there / board.name
        sheet = pcb.with_suffix(".kicad_sch")
        report = there / "drc.json"
        arguments = ["pcb", "drc", "--format", "json", "--severity-all",
                     "--refill-zones", "-o", report]
        if sheet.exists():
            arguments.append("--schematic-parity")
        said = call(*arguments, pcb)
        if report.exists():
            data = json.loads(report.read_text(encoding="utf-8"))
            for key, name in DRC_GROUPS.items():
                out.messages[name] = count(data.get(key) or [])
        else:
            raise DrcError(f"KiCad produced no DRC report for {board.name}: "
                           f"{said}")
        if not sheet.exists():
            why = f"there is no {sheet.name} beside the board"
            out.unavailable = {ERC: why, "netlist": why,
                               DRC_GROUPS["schematic_parity"]: why}
            out.messages.pop(DRC_GROUPS["schematic_parity"], None)
            return out
        erc, net = there / "erc.json", there / "board.net"
        said = call("sch", "erc", "--format", "json", "--severity-all", "-o",
                    erc, sheet)
        if erc.exists():
            data = _in_mm(json.loads(erc.read_text(encoding="utf-8")))
            out.messages[ERC] = count(
                [v for page in data.get("sheets", [])
                 for v in page.get("violations", [])])
        else:
            out.unavailable[ERC] = said
        said = call("sch", "export", "netlist", "-o", net, sheet)
        if net.exists():
            out.pins = netlist_pins(net.read_text(encoding="utf-8"))
        else:
            out.unavailable["netlist"] = said
    return out


def diff(before: KicadState, after: KicadState) -> KicadDiff:
    """Only what one of the two has and the other has not."""
    out = KicadDiff(unavailable={**before.unavailable, **after.unavailable},
                    words=after.words)
    for name in (*DRC_GROUPS.values(), ERC):
        if name in out.unavailable:
            continue
        a, b = before.messages.get(name, Counter()), after.messages.get(
            name, Counter())
        out.groups[name] = (sum(a.values()), sum(b.values()), a - b, b - a)
    if "netlist" not in out.unavailable:
        for pin in sorted(set(before.pins) | set(after.pins)):
            pair = before.pins.get(pin), after.pins.get(pin)
            if pair[0] != pair[1]:
                out.pins[pin] = pair
    return out


def compare(old: str | Path, new: str | Path,
            kicad_cli: str | None = None) -> KicadDiff:
    """KiCad over both projects, at the same time, and the difference."""
    with ThreadPoolExecutor(2) as pool:
        before, after = pool.map(lambda b: state_of(b, kicad_cli), (old, new))
    return diff(before, after)


def _say(message: tuple, words: dict) -> str:
    kind, severity, items = message
    where = words.get(message) or "; ".join(item[0] for item in items)
    return f"[{severity or 'message'}] {kind}: {where}"


def text(result: KicadDiff) -> str:
    out = []
    for name, (was, now, gone, new) in result.groups.items():
        out.append(f"{name}: {was} -> {now}, {sum(gone.values())} gone, "
                   f"{sum(new.values())} NEW")
        out += [f"    NEW {_say(m, result.words)}"
                for m in sorted(new.elements(), key=repr)]
    for name, why in result.unavailable.items():
        out.append(f"{name}: NOT COMPARED — {why}")
    if "netlist" not in result.unavailable:
        out.append(f"pins on another net: {len(result.pins)}")
        out += [f"    {pin}: {was or '(not there)'} -> {now or '(not there)'}"
                for pin, (was, now) in result.pins.items()]
    return "\n".join(out)


USAGE = """\
usage: python -m pcbreview.kicaddiff <old.kicad_pcb> <new.kicad_pcb>

Runs KiCad's DRC, ERC and netlist export on a COPY of each project and prints
only new messages, how many went away, and every pin that changed net. Point it
at two folders, or at two copies of the board; each needs its schematic beside
it for the ERC and the netlist.
"""


def main(argv: list[str]) -> int:
    from pcbreview import console_utf8

    console_utf8()
    if len(argv) != 3 or "--help" in argv or "-h" in argv:
        sys.stderr.write(USAGE)
        return 0 if ("--help" in argv or "-h" in argv) else 2
    try:
        print(text(compare(argv[1], argv[2])))
    except (DrcError, subprocess.TimeoutExpired) as exc:
        sys.stderr.write(f"{exc}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
