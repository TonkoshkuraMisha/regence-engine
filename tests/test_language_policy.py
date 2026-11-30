"""Language policy (owner decision 2026-11-30, CLAUDE.md §4): coaching is English (default) and Ukrainian only.

Russian must not appear anywhere in the repository. The guard looks for the letters Russian has and Ukrainian does
not (yo, hard sign, yery, reversed e) in every tracked text file, and checks the coach's language list.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from regence_sdk.coach_texts import LANGUAGES

ROOT = Path(__file__).resolve().parent.parent
# Code points, so this file itself stays clean: yo, hard sign, yery, reversed e (small and capital).
RUSSIAN_ONLY = frozenset(chr(c) for c in (0x451, 0x401, 0x44A, 0x42A, 0x44B, 0x42B, 0x44D, 0x42D))


def _tracked_text_files() -> list[Path]:
    names = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, check=True, capture_output=True, text=True, encoding="utf-8"
    ).stdout.split("\0")
    files = []
    for name in filter(None, names):
        path = ROOT / name
        if not path.is_file():
            continue
        try:
            path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue  # binary: books, fixtures
        files.append(path)
    return files


def test_no_russian_letters_in_tracked_files() -> None:
    offenders = []
    for path in _tracked_text_files():
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if RUSSIAN_ONLY.intersection(line):
                offenders.append(f"{path.relative_to(ROOT).as_posix()}:{number}")
    assert not offenders, offenders[:20]


def test_the_coach_speaks_english_and_ukrainian() -> None:
    assert LANGUAGES == ("en", "uk")
