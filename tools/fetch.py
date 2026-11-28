"""Downloads (SHA-256 checked) and anchor builds for the match tools, cached under `.cache/`."""

from __future__ import annotations

import argparse
import hashlib
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

from tools.pins import FASTCHESS, STASH_REPO, SYZYGY_TEST_TABLES, Anchor, Download

REPO_ROOT = Path(__file__).resolve().parents[1]
CACHE = REPO_ROOT / ".cache"
EXE = ".exe" if sys.platform == "win32" else ""


class FetchError(RuntimeError):
    """A download did not match its pin, or a build failed."""


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _download(d: Download) -> Path:
    archive = CACHE / "downloads" / d.url.rsplit("/", 1)[1]
    archive.parent.mkdir(parents=True, exist_ok=True)
    if not archive.exists() or sha256_of(archive) != d.sha256:
        partial = archive.with_suffix(archive.suffix + ".part")
        print(f"downloading {d.url}", file=sys.stderr)
        with urllib.request.urlopen(d.url, timeout=120) as response, partial.open("wb") as out:
            shutil.copyfileobj(response, out)
        got = sha256_of(partial)
        if got != d.sha256:
            raise FetchError(f"SHA-256 mismatch for {d.url}: expected {d.sha256}, got {got}")
        partial.replace(archive)
    return archive


def _extract_member(archive: Path, member: str, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    if archive.suffix == ".zip":
        with zipfile.ZipFile(archive) as z, z.open(member) as src, tmp.open("wb") as out:
            shutil.copyfileobj(src, out)
    else:
        with tarfile.open(archive) as t:
            member_file = t.extractfile(member)
            if member_file is None:
                raise FetchError(f"{member} is not a regular file in {archive}")
            with member_file, tmp.open("wb") as out:
                shutil.copyfileobj(member_file, out)
    tmp.replace(dest)
    return dest


def ensure_fastchess() -> Path:
    key = "win32" if sys.platform == "win32" else "linux"
    if key not in FASTCHESS or not (sys.platform == "win32" or sys.platform.startswith("linux")):
        raise FetchError(f"no pinned fastchess build for {sys.platform}")
    d = FASTCHESS[key]
    dest = CACHE / "bin" / f"fastchess{EXE}"
    stamp = dest.with_name(dest.name + ".sha256")
    if dest.exists() and stamp.exists() and stamp.read_text().strip() == d.sha256:
        return dest
    _extract_member(_download(d), d.member, dest)
    dest.chmod(0o755)
    stamp.write_text(d.sha256 + "\n")
    return dest


def ensure_book(d: Download) -> Path:
    dest = CACHE / "books" / d.member
    stamp = dest.with_name(dest.name + ".sha256")
    if dest.exists() and stamp.exists() and stamp.read_text().strip() == d.sha256:
        return dest
    _extract_member(_download(d), d.member, dest)
    stamp.write_text(d.sha256 + "\n")
    return dest


def _run(cmd: list[str], cwd: Path | None = None) -> str:
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise FetchError(f"command failed ({proc.returncode}): {' '.join(cmd)}\n{proc.stdout}\n{proc.stderr}")
    return proc.stdout


def ensure_anchor(anchor: Anchor) -> Path:
    """Builds an anchor from its pinned commit with the host C compiler (generic x86-64 + popcnt)."""
    dest = CACHE / "engines" / f"{anchor.name}{EXE}"
    if dest.exists():
        return dest
    src = CACHE / "src" / anchor.name
    if not (src / ".git").exists():
        src.mkdir(parents=True, exist_ok=True)
        _run(["git", "init", "-q"], cwd=src)
        _run(["git", "remote", "add", "origin", STASH_REPO], cwd=src)
    _run(["git", "fetch", "-q", "--depth", "1", "origin", anchor.commit], cwd=src)
    _run(["git", "checkout", "-q", "--detach", anchor.commit], cwd=src)
    head = _run(["git", "rev-parse", "HEAD"], cwd=src).strip()
    if head != anchor.commit:
        raise FetchError(f"{anchor.name}: checked out {head}, expected {anchor.commit}")
    root = src / "src" if (src / "src").is_dir() else src  # older tags keep sources at the top level
    sources = sorted(str(p.relative_to(root)) for p in root.rglob("*.c"))
    if not sources:
        raise FetchError(f"{anchor.name}: no C sources under {root}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = ["gcc", "-O3", "-std=gnu11", "-DNDEBUG", "-DUSE_PREFETCH", "-DUSE_POPCNT", "-msse3", "-mpopcnt"]
    include = ["-I", "include"] if (root / "include").is_dir() else ["-I", "."]
    cmd += [*include, *sources, "-o", str(dest), "-lpthread", "-lm"]
    if sys.platform == "win32":
        cmd.append("-static")
    _run(cmd, cwd=root)
    return dest


def ensure_test_tablebases() -> Path:
    """The Syzygy files the tests need (`tests/test_syzygy.py`), SHA-256 checked, in `.cache/syzygy`."""
    dest_dir = CACHE / "syzygy"
    dest_dir.mkdir(parents=True, exist_ok=True)
    for d in SYZYGY_TEST_TABLES:
        dest = dest_dir / d.member
        if not dest.exists() or sha256_of(dest) != d.sha256:
            shutil.copyfile(_download(d), dest)
    return dest_dir


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tools.fetch", description=__doc__)
    sub = parser.add_subparsers(dest="what", required=True)
    sub.add_parser("syzygy-test", help="download the test tablebases and print their directory")
    parser.parse_args(argv)
    print(ensure_test_tablebases())
    return 0


if __name__ == "__main__":
    sys.exit(main())
