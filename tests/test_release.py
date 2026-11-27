"""tools.release: the tag-driven release (docs/GUIDE.md §9) checks versions, writes notes and packages artifacts."""

from __future__ import annotations

import hashlib
import shutil
import stat
import tarfile
import zipfile
from pathlib import Path

import pytest

from tools import release

ROOT = Path(__file__).resolve().parent.parent

CHANGELOG = """# Changelog

Intro.

## [1.4.0] — {date}

The strength release.

### Strength

- Bench **123**.

## [1.3.0] — 2026-01-02

- Older.
"""


def _repo(
    tmp_path: Path, *, py: str = "1.4.0", sdk: str = "1.4.0", eng: str = "1.4.0", date: str = "2026-11-30"
) -> Path:
    (tmp_path / "regence_sdk").mkdir()
    (tmp_path / "pyproject.toml").write_text(f'[project]\nname = "regence-engine"\nversion = "{py}"\n', "utf-8")
    (tmp_path / "regence_sdk" / "__init__.py").write_text(f'__version__ = "{sdk}"\n', "utf-8")
    (tmp_path / "VERSION").write_text(f"{eng}\n", "utf-8")
    (tmp_path / "CHANGELOG.md").write_text(CHANGELOG.format(date=date), "utf-8")
    return tmp_path


def test_real_repository_versions_agree() -> None:
    versions = release.read_versions(ROOT)
    assert set(versions) == {"VERSION", "pyproject.toml", "regence_sdk.__version__"}
    assert len(set(versions.values())) == 1


def test_check_accepts_a_dated_final_release(tmp_path: Path) -> None:
    info = release.check(_repo(tmp_path), "v1.4.0")
    assert info == release.ReleaseInfo(tag="v1.4.0", version="1.4.0", prerelease=False)


@pytest.mark.parametrize("tag", ["v1.4.0-rc.1", "v1.4.0-rc1", "v1.4.0-beta.2"])
def test_check_accepts_a_prerelease_of_an_undated_version(tmp_path: Path, tag: str) -> None:
    info = release.check(_repo(tmp_path, date="unreleased (waiting for checks)"), tag)
    assert info.version == "1.4.0"
    assert info.prerelease


def test_check_rejects_an_undated_final_release(tmp_path: Path) -> None:
    with pytest.raises(release.ReleaseError, match=r"CHANGELOG\.md.*1\.4\.0.*date"):
        release.check(_repo(tmp_path, date="unreleased"), "v1.4.0")


def test_check_names_every_mismatching_version(tmp_path: Path) -> None:
    with pytest.raises(release.ReleaseError) as err:
        release.check(_repo(tmp_path, sdk="1.3.9", eng="1.4.1"), "v1.4.0")
    assert "regence_sdk.__version__ = 1.3.9" in str(err.value)
    assert "VERSION = 1.4.1" in str(err.value)
    assert "pyproject.toml" not in str(err.value)


@pytest.mark.parametrize("tag", ["1.4.0", "v1.4", "v1.4.0.1", "v1.4.0-", "v1.4.0-final", "release-1.4.0"])
def test_check_rejects_malformed_tags(tmp_path: Path, tag: str) -> None:
    with pytest.raises(release.ReleaseError, match="tag"):
        release.check(_repo(tmp_path), tag)


def test_check_rejects_a_version_missing_from_the_changelog(tmp_path: Path) -> None:
    repo = _repo(tmp_path, py="1.5.0", sdk="1.5.0", eng="1.5.0")
    with pytest.raises(release.ReleaseError, match=r"CHANGELOG\.md has no section \[1\.5\.0\]"):
        release.check(repo, "v1.5.0-rc.1")


def test_changelog_section_is_the_body_up_to_the_next_version() -> None:
    body = release.changelog_section(CHANGELOG.format(date="2026-11-30"), "1.4.0")
    assert body.startswith("The strength release.")
    assert "- Bench **123**." in body
    assert "Older" not in body
    assert "## [" not in body


def test_notes_carry_the_section_and_the_system_requirements(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    notes = release.release_notes(repo, release.check(repo, "v1.4.0"))
    assert notes.startswith("The strength release.")
    assert "AVX2" in notes
    assert "glibc 2.28" in notes
    assert "SHA256SUMS.txt" in notes
    assert "pre-release" not in notes


def test_prerelease_notes_say_so(tmp_path: Path) -> None:
    repo = _repo(tmp_path, date="unreleased")
    notes = release.release_notes(repo, release.check(repo, "v1.4.0-rc.1"))
    assert notes.splitlines()[0].startswith("**Pre-release")


WIN_WHEEL = "regence_engine-1.4.0-py3-none-win_amd64.whl"
LIN_WHEEL = "regence_engine-1.4.0-py3-none-manylinux_2_28_x86_64.whl"


def _artifact(root: Path, binary: str, content: bytes, wheel: bytes) -> Path:
    (root / "build" / "bin").mkdir(parents=True)
    (root / "build" / "bin" / binary).write_bytes(content)
    (root / "dist").mkdir()
    (root / "dist" / (WIN_WHEEL if binary.endswith(".exe") else LIN_WHEEL)).write_bytes(wheel)
    (root / "dist" / "regence_engine-1.4.0.tar.gz").write_bytes(b"sdist")
    for name in ("LICENSE", "THIRD_PARTY_NOTICES.md"):
        (root / name).write_text(name, "utf-8")
    return root


def _package(tmp_path: Path, tag: str = "v1.4.0") -> tuple[list[Path], Path]:
    win = _artifact(tmp_path / "win", "regence_engine.exe", b"MZ engine", b"wheel-w")
    lin = _artifact(tmp_path / "lin", "regence_engine", b"\x7fELF engine", b"wheel-l")
    out = tmp_path / "out"
    info = release.ReleaseInfo(tag=tag, version="1.4.0", prerelease="-" in tag)
    return release.package(info, windows=win, linux=lin, out=out), out


def test_package_builds_archives_and_checksums(tmp_path: Path) -> None:
    files, out = _package(tmp_path)
    names = sorted(p.name for p in files)
    assert names == [
        "SHA256SUMS.txt",
        "regence_engine-1.4.0-linux-x86_64.tar.gz",
        "regence_engine-1.4.0-py3-none-manylinux_2_28_x86_64.whl",
        "regence_engine-1.4.0-py3-none-win_amd64.whl",
        "regence_engine-1.4.0-windows-x86_64.zip",
        "regence_engine-1.4.0.tar.gz",
    ]
    with zipfile.ZipFile(out / "regence_engine-1.4.0-windows-x86_64.zip") as z:
        assert sorted(z.namelist()) == [
            "regence_engine-1.4.0-windows-x86_64/LICENSE",
            "regence_engine-1.4.0-windows-x86_64/THIRD_PARTY_NOTICES.md",
            "regence_engine-1.4.0-windows-x86_64/regence_engine.exe",
        ]
        assert z.read("regence_engine-1.4.0-windows-x86_64/regence_engine.exe") == b"MZ engine"
    with tarfile.open(out / "regence_engine-1.4.0-linux-x86_64.tar.gz") as t:
        member = t.getmember("regence_engine-1.4.0-linux-x86_64/regence_engine")
        assert member.mode & stat.S_IXUSR  # artifact downloads lose the executable bit
        extracted = t.extractfile(member)
        assert extracted is not None
        assert extracted.read() == b"\x7fELF engine"
    # One platform wheel per job (the engine inside); the sdist comes from the Linux job.
    assert (out / WIN_WHEEL).read_bytes() == b"wheel-w"
    assert (out / LIN_WHEEL).read_bytes() == b"wheel-l"


def test_checksums_match_the_files_in_sha256sum_format(tmp_path: Path) -> None:
    files, out = _package(tmp_path)
    lines = (out / "SHA256SUMS.txt").read_text("utf-8").splitlines()
    assert len(lines) == len(files) - 1
    for line in lines:
        digest, name = line.split("  ")
        assert hashlib.sha256((out / name).read_bytes()).hexdigest() == digest
    assert [line.split("  ")[1] for line in lines] == sorted(line.split("  ")[1] for line in lines)


def test_packaging_is_reproducible(tmp_path: Path) -> None:
    _, first = _package(tmp_path / "a")
    _, second = _package(tmp_path / "b")
    assert (first / "SHA256SUMS.txt").read_bytes() == (second / "SHA256SUMS.txt").read_bytes()
    # Two runs within one second agree anyway: also check that no wall-clock time is stored.
    gz = (first / "regence_engine-1.4.0-linux-x86_64.tar.gz").read_bytes()
    assert gz[4:8] == bytes(4)  # gzip header MTIME
    with tarfile.open(first / "regence_engine-1.4.0-linux-x86_64.tar.gz") as t:
        assert {m.mtime for m in t.getmembers()} == {0}
    with zipfile.ZipFile(first / "regence_engine-1.4.0-windows-x86_64.zip") as z:
        assert {i.date_time for i in z.infolist()} == {(1980, 1, 1, 0, 0, 0)}


def test_prerelease_archives_carry_the_tag(tmp_path: Path) -> None:
    files, _ = _package(tmp_path, tag="v1.4.0-rc.1")
    assert "regence_engine-1.4.0-rc.1-windows-x86_64.zip" in {p.name for p in files}


def test_package_refuses_a_wheel_of_another_version(tmp_path: Path) -> None:
    win = _artifact(tmp_path / "win", "regence_engine.exe", b"MZ", b"w")
    lin = _artifact(tmp_path / "lin", "regence_engine", b"ELF", b"w")
    shutil.move(lin / "dist" / LIN_WHEEL, lin / "dist" / LIN_WHEEL.replace("1.4.0", "1.3.0"))
    info = release.ReleaseInfo(tag="v1.4.0", version="1.4.0", prerelease=False)
    with pytest.raises(release.ReleaseError, match="wheel"):
        release.package(info, windows=win, linux=lin, out=tmp_path / "out")


def test_package_refuses_a_missing_binary(tmp_path: Path) -> None:
    win = _artifact(tmp_path / "win", "regence_engine.exe", b"MZ", b"w")
    lin = _artifact(tmp_path / "lin", "regence_engine", b"ELF", b"w")
    (win / "build" / "bin" / "regence_engine.exe").unlink()
    info = release.ReleaseInfo(tag="v1.4.0", version="1.4.0", prerelease=False)
    with pytest.raises(release.ReleaseError, match=r"regence_engine\.exe"):
        release.package(info, windows=win, linux=lin, out=tmp_path / "out")


def test_cli_check_and_notes(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    repo = _repo(tmp_path)
    notes = tmp_path / "notes.md"
    assert release.main(["--root", str(repo), "check", "v1.4.0"]) == 0
    assert "1.4.0" in capsys.readouterr().out
    assert release.main(["--root", str(repo), "notes", "v1.4.0", "-o", str(notes)]) == 0
    assert notes.read_text("utf-8").startswith("The strength release.")
    assert release.main(["--root", str(repo), "check", "v9.9.9"]) == 1
    assert "9.9.9" in capsys.readouterr().err


def test_ci_releases_only_from_a_green_tag_run() -> None:
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "tags: ['v*']" in workflow
    job = workflow.split("\n  release:\n", 1)[1]
    assert "needs: [windows-mingw, linux-gcc, sanitizers, fuzz, clang-tidy, pre-commit]" in job
    assert "if: startsWith(github.ref, 'refs/tags/v')" in job
    assert "python -m tools.release check" in job
    assert "gh release create" in job


def test_package_refuses_a_job_without_its_platform_wheel(tmp_path: Path) -> None:
    win = _artifact(tmp_path / "win", "regence_engine.exe", b"MZ", b"w")
    lin = _artifact(tmp_path / "lin", "regence_engine", b"ELF", b"w")
    (win / "dist" / WIN_WHEEL).unlink()
    info = release.ReleaseInfo(tag="v1.4.0", version="1.4.0", prerelease=False)
    with pytest.raises(release.ReleaseError, match="win_amd64"):
        release.package(info, windows=win, linux=lin, out=tmp_path / "out")
