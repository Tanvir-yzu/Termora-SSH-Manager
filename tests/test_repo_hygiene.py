"""Repository hygiene (L11): no SQLite databases are committed."""
from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_no_database_files_are_tracked():
    if shutil.which("git") is None or not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    tracked = [f for f in out.splitlines() if re.search(r"\.db(-wal|-shm)?$", f)]
    assert tracked == [], f"database files are tracked: {tracked}"


def test_gitignore_covers_databases():
    lines = {line.strip() for line in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()}
    assert {"*.db", "*.db-wal", "*.db-shm"} <= lines
