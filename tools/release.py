"""Tag-driven release (docs/GUIDE.md §9): check the versions, write the notes, package the CI artifacts.

    uv run python -m tools.release check v0.2.0           # versions and CHANGELOG agree with the tag
    uv run python -m tools.release notes v0.2.0 -o notes.md
    uv run python -m tools.release package v0.2.0 --windows win --linux lin -o release

CI runs all three on a tag `v*` after every other job passed, then `gh release create`. A tag
`vX.Y.Z-rc.N` (or `-alpha`/`-beta`) is a pre-release: its CHANGELOG section may still be undated.
Archives are reproducible (fixed timestamps and owners), so SHA256SUMS.txt depends only on the contents.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import re
import shutil
import sys
import tarfile
import tomllib
import zipfile
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

WINDOWS_WHEEL_PLATFORM = "win_amd64"
LINUX_WHEEL_PLATFORM = "manylinux_2_28_x86_64"
_TAG = re.compile(r"v(?P<version>\d+\.\d+\.\d+)(?P<pre>-(?:rc|alpha|beta)\.?\d+)?")
_ZIP_TIME = (1980, 1, 1, 0, 0, 0)
_SYSTEM = """\
### System requirements

- Engine binaries: an x86-64 CPU with AVX2 (about 2015 and newer); Windows 10 or newer, or Linux with glibc 2.28 or
  newer (Ubuntu 20.04+, Debian 10+, RHEL/Rocky/Alma 8+). Other systems build from source (README).
- Python SDK: Python 3.12+, `pip install regence_engine-*.whl`; point it at the engine with `REGENCE_ENGINE_PATH`.
- Verify downloads with `sha256sum -c SHA256SUMS.txt`.
"""


class ReleaseError(Exception):
    """The repository or the artifacts are not fit for the requested release."""


@dataclass(frozen=True)
class ReleaseInfo:
    tag: str
    version: str  # X.Y.Z, the version inside the code
    prerelease: bool

    @property
    def label(self) -> str:
        """Version as it appears in archive names: the tag without its leading `v`."""
        return self.tag[1:]


def read_versions(root: Path) -> dict[str, str]:
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    sdk = re.search(r'^__version__ = "([^"]+)"', (root / "regence_sdk" / "__init__.py").read_text("utf-8"), re.M)
    if sdk is None:
        raise ReleaseError("cannot read regence_sdk.__version__")
    return {
        "VERSION": (root / "VERSION").read_text(encoding="utf-8").strip(),
        "pyproject.toml": str(project),
        "regence_sdk.__version__": sdk.group(1),
    }


def _section_header(changelog: str, version: str) -> re.Match[str] | None:
    return re.search(rf"^## \[{re.escape(version)}\] — (.+)$", changelog, re.M)


def check(root: Path, tag: str) -> ReleaseInfo:
    found = _TAG.fullmatch(tag)
    if found is None:
        raise ReleaseError(f"tag {tag!r} is not vX.Y.Z or vX.Y.Z-rc.N / -alpha.N / -beta.N")
    info = ReleaseInfo(tag=tag, version=found["version"], prerelease=found["pre"] is not None)
    problems = [f"{where} = {v}" for where, v in read_versions(root).items() if v != info.version]
    if problems:
        raise ReleaseError(f"tag {tag} wants version {info.version}, but " + ", ".join(problems))
    header = _section_header((root / "CHANGELOG.md").read_text(encoding="utf-8"), info.version)
    if header is None:
        raise ReleaseError(f"CHANGELOG.md has no section [{info.version}]")
    if not info.prerelease and re.fullmatch(r"\d{4}-\d{2}-\d{2}", header.group(1).strip()) is None:
        raise ReleaseError(
            f"CHANGELOG.md section [{info.version}] has no release date ({header.group(1).strip()!r}); "
            "date it, or tag a pre-release vX.Y.Z-rc.N"
        )
    return info


def changelog_section(changelog: str, version: str) -> str:
    header = _section_header(changelog, version)
    if header is None:
        raise ReleaseError(f"CHANGELOG.md has no section [{version}]")
    rest = changelog[header.end() :]
    following = re.search(r"^## \[", rest, re.M)
    return (rest[: following.start()] if following else rest).strip()


def release_notes(root: Path, info: ReleaseInfo) -> str:
    body = changelog_section((root / "CHANGELOG.md").read_text(encoding="utf-8"), info.version)
    parts = [body, _SYSTEM]
    if info.prerelease:
        parts.insert(0, f"**Pre-release {info.label}** of {info.version}, for testing; not the final release.")
    return "\n\n".join(parts).rstrip() + "\n"


def _require(path: Path) -> Path:
    if not path.is_file():
        raise ReleaseError(f"artifact file missing: {path}")
    return path


def _bundle(artifact: Path, binary: str) -> list[tuple[str, Path]]:
    names = [f"build/bin/{binary}", "LICENSE", "THIRD_PARTY_NOTICES.md"]
    return [(Path(n).name, _require(artifact / n)) for n in names]


def _write_zip(target: Path, folder: str, files: list[tuple[str, Path]]) -> None:
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for name, source in files:
            entry = zipfile.ZipInfo(f"{folder}/{name}", date_time=_ZIP_TIME)
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry.external_attr = 0o644 << 16
            z.writestr(entry, source.read_bytes())


def _write_tar_gz(target: Path, folder: str, files: list[tuple[str, Path]], executable: str) -> None:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as t:
        for name, source in files:
            data = source.read_bytes()
            entry = tarfile.TarInfo(f"{folder}/{name}")
            entry.size = len(data)
            entry.mode = 0o755 if name == executable else 0o644
            entry.mtime = 0
            t.addfile(entry, io.BytesIO(data))
    with target.open("wb") as f, gzip.GzipFile(filename="", mode="wb", fileobj=f, mtime=0) as gz:
        gz.write(raw.getvalue())


def _platform_wheel(artifact: Path, version: str, platform: str) -> Path:
    """The one platform wheel (engine inside) that a CI job's `dist/` must hold."""
    dist = artifact / "dist"
    wheels = sorted(dist.glob(f"regence_engine-{version}-py3-none-{platform}.whl"))
    if len(wheels) != 1:
        raise ReleaseError(
            f"expected one regence_engine-{version} wheel for {platform} in {dist}, "
            f"found {[w.name for w in sorted(dist.glob('*.whl'))]}"
        )
    return wheels[0]


def package(info: ReleaseInfo, *, windows: Path, linux: Path, out: Path) -> list[Path]:
    """Release files from the downloaded CI artifacts `regence-windows` and `regence-linux`."""
    out.mkdir(parents=True, exist_ok=True)
    win_name = f"regence_engine-{info.label}-windows-x86_64"
    lin_name = f"regence_engine-{info.label}-linux-x86_64"
    win_files = _bundle(windows, "regence_engine.exe")
    lin_files = _bundle(linux, "regence_engine")
    python = [
        _platform_wheel(windows, info.version, WINDOWS_WHEEL_PLATFORM),
        _platform_wheel(linux, info.version, LINUX_WHEEL_PLATFORM),
        _require(linux / "dist" / f"regence_engine-{info.version}.tar.gz"),  # the sdist: the Linux job's copy
    ]
    _write_zip(out / f"{win_name}.zip", win_name, win_files)
    _write_tar_gz(out / f"{lin_name}.tar.gz", lin_name, lin_files, "regence_engine")
    files = [out / f"{win_name}.zip", out / f"{lin_name}.tar.gz"]
    for source in python:
        files.append(Path(shutil.copyfile(source, out / source.name)))
    sums = out / "SHA256SUMS.txt"
    sums.write_text(
        "".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n" for p in sorted(files)),
        encoding="utf-8",
        newline="\n",
    )
    return [*files, sums]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--root", type=Path, default=ROOT, help="repository root (default: this checkout)")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check", help="versions and CHANGELOG agree with the tag").add_argument("tag")
    n = sub.add_parser("notes", help="release notes from CHANGELOG.md")
    n.add_argument("tag")
    n.add_argument("-o", "--out", type=Path, required=True)
    p = sub.add_parser("package", help="archives, wheel, sdist and SHA256SUMS.txt from the CI artifacts")
    p.add_argument("tag")
    p.add_argument("--windows", type=Path, required=True, help="downloaded artifact regence-windows")
    p.add_argument("--linux", type=Path, required=True, help="downloaded artifact regence-linux")
    p.add_argument("-o", "--out", type=Path, required=True)
    a = parser.parse_args(argv)
    try:
        info = check(a.root, a.tag)
        if a.cmd == "check":
            kind = "pre-release" if info.prerelease else "release"
            print(f"{a.tag}: {kind} of version {info.version}, versions and CHANGELOG.md agree")
        elif a.cmd == "notes":
            a.out.write_text(release_notes(a.root, info), encoding="utf-8", newline="\n")
            print(f"{a.out}: notes of {info.version}")
        else:
            for path in package(info, windows=a.windows, linux=a.linux, out=a.out):
                print(path)
    except ReleaseError as err:
        print(f"release: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
