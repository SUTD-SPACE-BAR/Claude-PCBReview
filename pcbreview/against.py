"""What did this edit change, and did it break anything?

    python -m pcbreview.against <project | board> <old board | folder | git revision>

That question comes up after every edit, and a review does not answer it: a
review looks at one board. This looks at two and prints one block:

1. **what changed** — tracks, vias, pads, parts, pours, nets (`boarddiff`);
2. **ground** — tracks and vias nobody touched that lost theirs (`grounddiff`);
3. **power pours** — whether a cut made one resist more (`squeeze`);
4. **KiCad** — only the NEW DRC and ERC messages, and every pin that is on
   another net now (`kicaddiff`);
5. **findings** — which of pcbreview's own are new, gone, worse or better;
6. **pictures** — before and after, side by side, one per place that changed.

`python -m pcbreview.run <project> --against <old>` prints the same block above
the full review.

The old version
---------------
A `.kicad_pcb`, a project folder, or a **git revision** of the board you name
first: `HEAD`, `HEAD~3`, a tag, a hash. A revision is written to a temporary
folder with `git show`; the checkout is not touched.

Both boards are reviewed with the **new** project's stackup and manifests, so
that the only thing that differs is the design. Comparing a run that had a
thermal manifest with one that had none would report the manifest.
"""

from __future__ import annotations

import os
import pickle
import re
import subprocess
import sys
import tempfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from pathlib import Path

from pcbreview import boarddiff, grounddiff, kicaddiff, squeeze
from pcbreview.findings import SEVERITY_ORDER

#: A finding's score has to move by this share to be called worse or better.
SCORE_MOVED = 0.10
#: Pictures of the change. Past this they stop being looked at; the rest are
#: counted and any one can be drawn with `pcbreview.render --against`.
MAX_PICTURES = 8
#: The largest board tried took four minutes with nothing cached.
REVIEW_TIMEOUT_S = 1800.0

_NUMBER = re.compile(r"[-+]?\d+(?:\.\d+)?")


class AgainstError(Exception):
    """Raised when there is nothing to compare with, and says why."""


@dataclass
class FindingChange:
    was: object | None
    now: object | None
    verdict: str                 # new | gone | worse | better


@dataclass
class ChangeReport:
    old: str
    new: str
    changes: boarddiff.Changes
    ground: grounddiff.GroundDiff | None
    squeezed: tuple = ((), ())
    kicad: kicaddiff.KicadDiff | None = None
    findings: list[FindingChange] | None = None
    pictures: list = field(default_factory=list)
    pictures_left_out: int = 0
    #: what could not be compared, and why
    notes: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Finding the old version
# ---------------------------------------------------------------------------

def _git(directory: Path, *arguments) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(directory), *arguments],
                          capture_output=True, timeout=60)


def _from_git(board: Path, revision: str, target: Path) -> Path:
    """The board's folder as it was at `revision`, written into `target`."""
    folder = board.resolve().parent
    top = _git(folder, "rev-parse", "--show-toplevel")
    known = _git(folder, "rev-parse", "--verify", "--quiet", "--end-of-options",
                 f"{revision}^{{commit}}")
    if top.returncode or known.returncode:
        raise AgainstError(
            f"{revision!r} is not a file, not a folder, and not a git revision "
            f"of the project in {folder}")
    root = Path(top.stdout.decode().strip()).resolve()
    commit = known.stdout.decode().strip()
    inside = folder.relative_to(root).as_posix()
    listed = _git(root, "ls-tree", "-r", "-z", "--name-only", commit, "--",
                  "." if inside == "." else inside)
    wanted = [name for name in listed.stdout.decode().split("\0")
              if name.endswith(kicaddiff._NEEDED)
              or Path(name).name in kicaddiff._NEEDED_NAMES]
    for name in wanted:
        relative = Path(name) if inside == "." else Path(name).relative_to(inside)
        out = target / relative
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(_git(root, "show", f"{commit}:{name}").stdout)
    old = target / board.name
    if not old.exists():
        raise AgainstError(f"{board.name} was not in {inside} at {revision}")
    return old


def old_board(spec: str, board: Path, workdir: Path) -> Path:
    """The `.kicad_pcb` that `spec` means."""
    from pcbreview import pipeline

    path = Path(spec)
    if path.is_dir():
        same = path / board.name
        if same.exists():
            return same
        try:
            return pipeline.discover(path).board
        except pipeline.PipelineError as exc:
            raise AgainstError(str(exc)) from exc
    if path.is_file():
        if path.suffix != ".kicad_pcb":
            raise AgainstError(f"{path.name} is not a .kicad_pcb")
        return path
    return _from_git(board, spec, workdir)


# ---------------------------------------------------------------------------
# Findings
# ---------------------------------------------------------------------------

def _names(finding) -> list[str]:
    """The nets a finding is about. A board-wide one keeps them in its numbers."""
    nets = finding.nets or (finding.measurement or {}).get("nets") or ()
    return sorted(n for n in nets if n)


def _finding_key(finding) -> tuple:
    """What a finding is about, with every measured number taken out.

    `review.compare` keys on the title, and titles carry their measurement:
    "detours around 12.30 mm" against "12.31 mm" is one finding, and there it
    reads as one resolved and one new.
    """
    return (finding.check, tuple(_names(finding)),
            _NUMBER.sub("#", finding.title))


def _pair_leftovers(was: dict, now: dict) -> None:
    """Match findings that name another set of nets but say the same thing.

    "3 nets are left open: A, B, C" and "4 nets are left open: A, B, C, D" are
    one finding that grew. Only where exactly one such finding is left over on
    each side, so nothing is paired on a guess.
    """
    def shape(key):
        check, nets, title = key
        for net in sorted(nets, key=len, reverse=True):
            title = title.replace(_NUMBER.sub("#", net), "*")
        return check, re.sub(r"\*(?:, \*)+", "*", title)

    left = [defaultdict(list), defaultdict(list)]
    for side, mine, other in ((0, was, now), (1, now, was)):
        for key in mine:
            if key not in other:
                left[side][shape(key)].append(key)
    for name, old in left[0].items():
        new = left[1].get(name, [])
        if len(old) == 1 and len(new) == 1:
            was[new[0]] = was.pop(old[0])


def compare_findings(before, after) -> list[FindingChange]:
    """New, gone, worse and better. A finding that did not move is not listed."""
    was, now = defaultdict(list), defaultdict(list)
    for source, table in ((before, was), (after, now)):
        for finding in source:
            if finding.severity != "info":
                table[_finding_key(finding)].append(finding)
    # `info` on one side and above it on the other is a real change, so the
    # quiet twin of every key that is loud on either side is looked up too.
    quiet = [{_finding_key(f): f for f in source if f.severity == "info"}
             for source in (before, after)]
    out = []
    _pair_leftovers(was, now)
    for key in {**was, **now}:
        a = sorted(was.get(key, []), key=lambda f: f.rank)
        b = sorted(now.get(key, []), key=lambda f: f.rank)
        for k in range(max(len(a), len(b))):
            old = a[k] if k < len(a) else quiet[0].get(key) if not a else None
            new = b[k] if k < len(b) else quiet[1].get(key) if not b else None
            if old is None or new is None:
                out.append(FindingChange(old, new, "new" if old is None else "gone"))
                continue
            step = SEVERITY_ORDER[old.severity] - SEVERITY_ORDER[new.severity]
            moved = new.score - old.score
            more = len(_names(new)) - len(_names(old))
            if step == 0 and more:
                # The same statement about more nets, or about fewer.
                moved = more * max(old.score, 1.0)
            if step == 0 and abs(moved) <= SCORE_MOVED * max(old.score, 1e-9):
                continue
            worse = step > 0 or (step == 0 and moved > 0)
            out.append(FindingChange(old, new, "worse" if worse else "better"))
    order = {"new": 0, "worse": 1, "better": 2, "gone": 3}

    def rank(change):
        subject = change.now or change.was
        return (order[change.verdict], *subject.rank, subject.title)

    return sorted(out, key=rank)


def _review_old(project, old: Path, **kwargs):
    """Every finding on the old board, with the new project's inputs."""
    from pcbreview import pipeline

    sheet = old.with_suffix(".kicad_sch")
    before = replace(project, root=old.parent, board=old,
                     schematic=sheet if sheet.exists() else None,
                     bom=None, notes=())
    return _all(pipeline.review(before, **kwargs))


def _review_old_beside(project, old: Path, **kwargs):
    """`_review_old` in a process of its own, started now and read later.

    A review is one long calculation, so two in one process take turns: on a
    large board the pair took over three minutes. This is a plain subprocess,
    run from a thread of the caller's, and not a `ProcessPoolExecutor`, which on
    macOS re-runs the caller's own script when that has no `__main__` guard.
    """
    from pcbreview.pipeline import PipelineError

    home = str(Path(__file__).resolve().parent.parent)
    path = os.pathsep.join(filter(None, (home, os.environ.get("PYTHONPATH"))))
    program = (
         "import pickle, sys; from pcbreview import against, pipeline, solvestore\n"
         "project, old, kwargs = pickle.load(sys.stdin.buffer)\n"
         "if kwargs.pop('own_store', 0): "
         "kwargs['solve_store'] = solvestore.open_default() or False\n"
         "sys.stdout = sys.stderr\n"
         "try: said = against._review_old(project, old, **kwargs)\n"
         "except pipeline.PipelineError as exc: said = str(exc)\n"
         "pickle.dump(said, sys.__stdout__.buffer)")
    # An open store is a database connection and does not travel. The file does:
    # the child opens the same one, and the store is made for several readers.
    if kwargs.get("solve_store"):
        kwargs = {**kwargs, "own_store": True}
        del kwargs["solve_store"]
    sent = pickle.dumps((project, old, kwargs))

    def answer():
        try:
            child = subprocess.run(
                [sys.executable, "-c", program], input=sent,
                capture_output=True, env={**os.environ, "PYTHONPATH": path},
                timeout=REVIEW_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            raise PipelineError(f"the old board's review took more than "
                                f"{REVIEW_TIMEOUT_S / 60:.0f} minutes") from None
        if child.returncode:
            raise PipelineError("the old board's review stopped: "
                                + child.stderr.decode(errors="replace")[-300:])
        found = pickle.loads(child.stdout)
        if isinstance(found, str):
            raise PipelineError(found)
        return found

    return answer


# ---------------------------------------------------------------------------
# The whole answer
# ---------------------------------------------------------------------------

def _pictures(report: ChangeReport, before, after, out_dir, nets) -> None:
    from pcbreview import sidebyside
    from pcbreview.render import RenderError

    spots = boarddiff.places(report.changes, before, after)
    report.pictures_left_out = max(0, len(spots) - MAX_PICTURES)

    def draw(numbered):
        k, spot = numbered
        named = [*nets, *(n for n in spot.nets if n not in nets)]
        about = ", ".join(spot.nets[:4]) or "parts moved"
        try:
            return sidebyside.draw(
                before, after, out_dir, nets=named, layers=[spot.layer],
                region=spot.region, changes=report.changes,
                name=f"{k + 1:02d}-change-{spot.layer.replace('.', '')}",
                caption=f"{spot.layer}: {spot.count} change(s) — {about}")
        except (RenderError, OSError) as exc:
            return f"a picture of {spot.layer} could not be drawn: {exc}"

    # Nearly all of a picture is one browser starting up, so a few start at once.
    with ThreadPoolExecutor(3) as pool:
        for made in pool.map(draw, enumerate(spots[:MAX_PICTURES])):
            (report.notes if isinstance(made, str)
             else report.pictures).append(made)


def compare(project, spec: str, *, result=None, run_kicad: bool = True,
            run_review: bool = True, pictures_dir=None, draw: bool = True,
            nets=(), connectors=(), region=None, **review_kwargs) -> ChangeReport:
    """Everything in the module docstring, as one object.

    `result` is the new board's `pipeline.ReviewResult` when the caller has
    one already, so `run --against` does not review the new board twice.
    `region` compares one board of a panel; KiCad's messages are then still
    the whole panel's, and the report says so.
    """
    from pcbreview import pipeline, powerpaths
    from pcbreview import pictures as pictures_module
    from pcbreview.probe import load

    # The pool is the inner of the two, so it has finished reading the old
    # board before the folder holding it is deleted.
    with (tempfile.TemporaryDirectory(prefix="pcbreview-against-") as directory,
          ThreadPoolExecutor(1) as pool, ThreadPoolExecutor(1) as pool_old):
        old = old_board(spec, project.board, Path(directory))
        if old.resolve() == project.board.resolve():
            raise AgainstError("the old and the new board are the same file")
        before = load(old, project.stackup)
        after = load(project.board, project.stackup)
        if region is not None:
            before, after = (_one_board(b, region) for b in (before, after))
            review_kwargs["region"] = region
        report = ChangeReport(spec, str(project.board),
                              boarddiff.compare(before, after), None)
        if region is not None:
            report.notes.append("only the region was compared, except KiCad's "
                                "messages and pins, which are the whole file's")
        try:
            report.ground = grounddiff.compare(before, after, connectors)
        except ValueError as exc:
            report.notes.append(f"ground was not compared: {exc}")
        paths = ()
        if project.powerpaths:
            try:
                paths = powerpaths.load(project.powerpaths).paths
            except powerpaths.PowerPathError as exc:
                report.notes.append(f"the power-path manifest was not used: {exc}")
        report.squeezed = squeeze.compare(before, after,
                                          report.changes.pours_changed, paths)
        # KiCad works in its own processes, so it runs beside the reviews.
        kicad = (pool.submit(kicaddiff.compare, old, project.board)
                 if run_kicad else None)
        if kicad is None:
            report.notes.append("KiCad's messages were not compared: "
                                "--no-kicad")
        if run_review and project.stackup is None:
            report.notes.append(
                "findings were not compared: no fabrication stackup is bound, "
                "and the audit refuses without one")
        elif run_review:
            try:
                if result is None:
                    beside = pool_old.submit(
                        _review_old_beside(project, old, **review_kwargs))
                    result = pipeline.review(project, **review_kwargs)
                    earlier = beside.result()
                else:
                    earlier = _review_old(project, old, **review_kwargs)
            except pipeline.PipelineError as exc:
                report.notes.append(f"findings were not compared: {exc}")
            else:
                report.findings = compare_findings(
                    earlier, _all(result))
        else:
            report.notes.append("findings were not compared: --no-review")
        if kicad is not None:
            try:
                report.kicad = kicad.result()
            except (kicaddiff.DrcError, subprocess.TimeoutExpired) as exc:
                report.notes.append(f"KiCad's messages were not compared: {exc}")
        if draw:
            if pictures_dir is None:
                pictures_dir = pictures_module.default_dir(project.board)
                pictures_dir = pictures_dir.with_name(
                    pictures_dir.name + "-against")
                pictures_module._empty(pictures_dir)
            _pictures(report, before, after, pictures_dir, nets)
    return report


def _one_board(board, region):
    """The part of the panel in question, with the stackup it had."""
    cut = board.cropped(region)
    if board.stackup is not None:
        cut.bind_stackup(board.stackup)
    return cut


def _all(result) -> list:
    found = list(result.layout.findings)
    if result.schematic is not None:
        found += list(result.schematic.findings)
    # KiCad's own messages are compared one by one in `kicaddiff`; as findings
    # they are one per rule type, which would say the same thing less exactly.
    # A BOM is the new board's only, so what it says is no difference between two.
    return [f for f in found if f.check not in ("drc", "bom_parity")]


_BAR = "=" * 74


def _finding_lines(changes: list[FindingChange]) -> list[str]:
    tally = {v: sum(1 for c in changes if c.verdict == v)
             for v in ("new", "worse", "better", "gone")}
    out = ["pcbreview's findings: " + ", ".join(
        f"{count} {verdict}" for verdict, count in tally.items())]
    for change in changes:
        subject = change.now or change.was
        moved = ""
        if change.verdict in ("worse", "better"):
            moved = (f" (was {change.was.severity}, {change.was.score:.1f}x its "
                     f"threshold; now {change.now.severity}, "
                     f"{change.now.score:.1f}x)")
        out.append(f"    {change.verdict.upper():6s} [{subject.severity}] "
                   f"{subject.title}{moved}")
    return out


def text(report: ChangeReport) -> str:
    """The block, in the order the module docstring gives."""
    out = [_BAR, f"WHAT CHANGED — {Path(report.new).name} against {report.old}",
           _BAR, "", boarddiff.text(report.changes), ""]
    if report.ground is not None:
        out += [grounddiff.text(report.ground), ""]
    out += [squeeze.text(*map(list, report.squeezed)), ""]
    if report.kicad is not None:
        out += [kicaddiff.text(report.kicad), ""]
    if report.findings is not None:
        out += [*_finding_lines(report.findings), ""]
    if report.notes:
        out += ["NOT COMPARED — this is not a pass"]
        out += [f"    {note}" for note in report.notes] + [""]
    if report.pictures:
        out.append(f"before/after pictures: {len(report.pictures)} — show each "
                   f"one, and look at it first")
        out += [f"    {picture}" for picture in report.pictures]
        if report.pictures_left_out:
            out.append(f"    {report.pictures_left_out} more place(s) changed; "
                       f"draw one with `python -m pcbreview.render <new> <out> "
                       f"--against <old> --around x,y,r`")
        out.append("")
    return "\n".join(out)


USAGE = """\
usage: python -m pcbreview.against <project | board.kicad_pcb> <old> [options]

<old> is a .kicad_pcb, a project folder, or a git revision of the board you
name first: HEAD, HEAD~3, a tag, a hash. Nothing is checked out.

  --net NET          colour this net and its pours in the pictures. Repeatable
  --connector REF    also compare this connector's signal contacts with their
                     nearest ground contact. Repeatable
  --pictures DIR     where the before/after pictures go (default: the OS cache)
  --no-pictures      draw none
  --no-review        skip pcbreview's own findings, which cost two reviews
  --no-kicad         skip KiCad's DRC, ERC and netlist
"""


def main(argv: list[str]) -> int:
    from pcbreview import console_utf8, pipeline, solvestore

    console_utf8()
    if "--help" in argv or "-h" in argv:
        print(USAGE)
        return 0
    repeated = {"--net": [], "--connector": []}
    pictures_dir, positional, flags, index = None, [], set(), 1
    while index < len(argv):
        argument = argv[index]
        if argument in (*repeated, "--pictures"):
            if index + 1 >= len(argv):
                sys.stderr.write(f"{argument} needs a value\n")
                return 2
            if argument == "--pictures":
                pictures_dir = Path(argv[index + 1])
            else:
                repeated[argument].append(argv[index + 1])
            index += 2
            continue
        if argument.startswith("--"):
            flags.add(argument)
        else:
            positional.append(argument)
        index += 1
    unknown = flags - {"--no-pictures", "--no-review", "--no-kicad"}
    if unknown or len(positional) != 2:
        sys.stderr.write((f"not understood: {', '.join(sorted(unknown))}\n"
                          if unknown else "") + USAGE)
        return 2
    try:
        project = pipeline.discover(positional[0])
        store = solvestore.open_default()
        try:
            report = compare(
                project, positional[1], run_kicad="--no-kicad" not in flags,
                run_review="--no-review" not in flags,
                draw="--no-pictures" not in flags, pictures_dir=pictures_dir,
                nets=repeated["--net"], connectors=repeated["--connector"],
                solve_store=store if store is not None else False)
        finally:
            if store is not None:
                store.close()
    except (AgainstError, pipeline.PipelineError) as exc:
        sys.stderr.write(f"{exc}\n")
        return 2
    print(text(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
