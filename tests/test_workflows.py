"""GitHub Actions hygiene (L10): actions pinned to full commit SHAs, no ${{ }} expressions inside shell scripts."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = sorted([*(ROOT / ".github" / "workflows").glob("*.yml"),
                    *(ROOT / "registry").rglob(".github/workflows/*.yml")])


def _run_blocks(text: str):
    """(line number, script line) for every line of every ``run:`` value."""
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        m = re.match(r"^(\s*)(?:-\s+)?run:\s*(.*)$", lines[i])
        if not m:
            i += 1
            continue
        indent, rest = len(m.group(1)), m.group(2)
        if rest and rest[0] not in "|>":
            yield i + 1, rest
            i += 1
            continue
        i += 1
        while i < len(lines) and (not lines[i].strip() or len(lines[i]) - len(lines[i].lstrip()) > indent):
            yield i + 1, lines[i]
            i += 1


def test_there_are_workflows():
    assert len(WORKFLOWS) >= 5


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: str(p.relative_to(ROOT)))
def test_actions_are_pinned_to_commit_shas(path):
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        m = re.search(r"\buses:\s*(\S+)(.*)$", line)
        if not m or m.group(1).startswith("./"):
            continue
        ref, comment = m.group(1), m.group(2)
        assert re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", ref), f"{path.name}:{n} not pinned: {ref}"
        assert re.search(r"#\s*v\d", comment), f"{path.name}:{n} needs the tag in a comment"


@pytest.mark.parametrize("path", WORKFLOWS, ids=lambda p: str(p.relative_to(ROOT)))
def test_no_expressions_inside_shell_scripts(path):
    for n, line in _run_blocks(path.read_text(encoding="utf-8")):
        assert "${{" not in line, f"{path.name}:{n} interpolates an expression in run:; pass it through env:"
