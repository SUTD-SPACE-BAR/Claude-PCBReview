"""The skill's own documents: short where it must be, and naming only what exists.

`SKILL.md` was 12 700 words and is loaded whole, again, every time a long session
is condensed. It is now a core that sends the reader to a topic. Two things rot
in that arrangement and both are silent: the core grows back, and a topic names
a command that was renamed.
"""

import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CORE = ROOT / "SKILL.md"
TOPICS = sorted((ROOT / "docs" / "skill").glob("*.md"))
EVERY = [CORE, *TOPICS, ROOT / "README.md", ROOT / "REFERENCE.md",
         ROOT / "INSTALL.md"]


def test_the_core_stays_short():
    assert len(CORE.read_text(encoding="utf-8").split()) < 1900


def test_the_core_sends_the_reader_to_every_topic_and_only_to_real_ones():
    text = CORE.read_text(encoding="utf-8")
    named = set(re.findall(r"`(?:docs/skill/)?([a-z-]+\.md)`", text))
    have = {t.name for t in TOPICS}
    assert named <= have, f"no such topic: {named - have}"
    assert have <= named, f"nothing leads to: {have - named}"


@pytest.mark.parametrize("path", EVERY, ids=lambda p: p.name)
def test_every_command_that_is_named_exists(path):
    text = path.read_text(encoding="utf-8")
    modules = set(re.findall(r"-m (pcbreview(?:\.\w+)+)", text))
    missing = [m for m in modules if importlib.util.find_spec(m) is None]
    assert not missing


@pytest.mark.parametrize("path", TOPICS, ids=lambda p: p.name)
def test_every_file_a_topic_sends_you_to_exists(path):
    text = path.read_text(encoding="utf-8")
    for name in re.findall(r"`([a-z-]+\.md)`", text):
        assert (path.parent / name).exists() or (ROOT / name).exists(), name


def _flags(text: str) -> dict[str, set[str]]:
    """{module: every --flag written on a line that runs it}."""
    out: dict[str, set[str]] = {}
    joined = re.sub(r"\\\n\s*", " ", text)
    for line in joined.splitlines():
        found = re.search(r"-m pcbreview\.(\w+)(.*)", line)
        if found:
            out.setdefault(found[1], set()).update(
                re.findall(r"(?<!\S)(--[a-z][a-z-]*)", found[2].split("#")[0]))
    return out


@pytest.mark.parametrize("path", [CORE, *TOPICS], ids=lambda p: p.name)
def test_every_flag_that_is_shown_is_one_the_command_knows(path):
    for module, flags in _flags(path.read_text(encoding="utf-8")).items():
        spec = importlib.util.find_spec(f"pcbreview.{module}")
        source = Path(spec.origin).read_text(encoding="utf-8")
        if module == "pinassign":
            source = (Path(spec.origin).parent / "search.py").read_text()
        if module == "router":
            source += "--hole-clearance --hole-to-hole --edge --pitch"
        for flag in flags:
            assert flag in source, f"{path.name}: {module} has no {flag}"


def test_the_checks_that_run_are_the_checks_that_are_listed():
    from pcbreview.schematic_audit import CHECKS, INTENT_CHECKS

    text = (ROOT / "docs" / "skill" / "review.md").read_text(encoding="utf-8")
    audit = (ROOT / "pcbreview" / "audit.py").read_text(encoding="utf-8")
    layout = set(re.findall(r'\n    +run\("(\w+)"', audit))
    assert layout, "the audit's checks could not be read"
    for name in layout | set(INTENT_CHECKS) | {"raised_ground"}:
        assert f"`{name}`" in text, f"review.md does not list {name}"
    assert len(CHECKS) + len(INTENT_CHECKS) == 12
