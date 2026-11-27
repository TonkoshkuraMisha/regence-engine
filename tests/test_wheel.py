"""tools.wheel: a platform wheel with the engine inside, and the SDK finding that bundled engine."""

from __future__ import annotations

import base64
import csv
import hashlib
import io
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

import regence_sdk.engine_client as engine_client
from regence_sdk import EngineNotFoundError, find_engine_binary
from tools import wheel

ROOT = Path(__file__).resolve().parent.parent
BINARY = "regence_engine.exe" if sys.platform == "win32" else "regence_engine"
DIST_INFO = "regence_engine-1.4.0.dist-info"


def _digest(data: bytes) -> str:
    return "sha256=" + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()


def _pure_wheel(folder: Path, tag: str = "py3-none-any", purelib: str = "true") -> Path:
    files = {
        "regence_sdk/__init__.py": b"__version__ = '1.4.0'\n",
        f"{DIST_INFO}/WHEEL": f"Wheel-Version: 1.0\nGenerator: uv\nRoot-Is-Purelib: {purelib}\nTag: {tag}\n".encode(),
        f"{DIST_INFO}/METADATA": b"Name: regence-engine\nVersion: 1.4.0\n",
    }
    record = "".join(f"{n},{_digest(d)},{len(d)}\n" for n, d in files.items()) + f"{DIST_INFO}/RECORD,,\n"
    path = folder / "regence_engine-1.4.0-py3-none-any.whl"
    with zipfile.ZipFile(path, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
        z.writestr(f"{DIST_INFO}/RECORD", record)
    return path


def _fake_engine(folder: Path) -> Path:
    path = folder / BINARY
    path.write_bytes(b"\x7fELF fake engine")
    return path


def test_platform_wheel_carries_the_engine(tmp_path: Path) -> None:
    pure, engine = _pure_wheel(tmp_path), _fake_engine(tmp_path)
    out = tmp_path / "out"
    result = wheel.add_engine(pure, engine, "manylinux_2_28_x86_64", out)
    assert result == out / "regence_engine-1.4.0-py3-none-manylinux_2_28_x86_64.whl"
    with zipfile.ZipFile(result) as z:
        assert z.testzip() is None
        assert z.read(f"regence_sdk/bin/{BINARY}") == engine.read_bytes()
        assert (z.getinfo(f"regence_sdk/bin/{BINARY}").external_attr >> 16) & 0o111 == 0o111
        assert z.read("regence_sdk/__init__.py") == b"__version__ = '1.4.0'\n"
        tags = dict(line.split(": ", 1) for line in z.read(f"{DIST_INFO}/WHEEL").decode().splitlines() if ": " in line)
        assert tags["Root-Is-Purelib"] == "false"
        assert tags["Tag"] == "py3-none-manylinux_2_28_x86_64"


def test_record_lists_every_file_with_its_hash(tmp_path: Path) -> None:
    result = wheel.add_engine(_pure_wheel(tmp_path), _fake_engine(tmp_path), "win_amd64", tmp_path / "out")
    with zipfile.ZipFile(result) as z:
        rows = list(csv.reader(io.StringIO(z.read(f"{DIST_INFO}/RECORD").decode())))
        listed = {r[0]: r for r in rows}
        assert set(listed) == {n for n in z.namelist() if not n.endswith("/")}
        for name, row in listed.items():
            if name == f"{DIST_INFO}/RECORD":
                assert row[1:] == ["", ""]
            else:
                data = z.read(name)
                assert row[1:] == [_digest(data), str(len(data))], name


def test_the_pure_wheel_is_left_untouched(tmp_path: Path) -> None:
    pure = _pure_wheel(tmp_path)
    before = pure.read_bytes()
    wheel.add_engine(pure, _fake_engine(tmp_path), "win_amd64", tmp_path / "out")
    assert pure.read_bytes() == before


def test_output_is_reproducible(tmp_path: Path) -> None:
    pure, engine = _pure_wheel(tmp_path), _fake_engine(tmp_path)
    a = wheel.add_engine(pure, engine, "win_amd64", tmp_path / "a").read_bytes()
    b = wheel.add_engine(pure, engine, "win_amd64", tmp_path / "b").read_bytes()
    assert a == b


@pytest.mark.parametrize("platform", ["any", "linux_x86_64", "py3-none-win_amd64", "", "win amd64"])
def test_rejects_a_platform_tag_that_is_not_a_platform(tmp_path: Path, platform: str) -> None:
    with pytest.raises(wheel.WheelError, match="platform"):
        wheel.add_engine(_pure_wheel(tmp_path), _fake_engine(tmp_path), platform, tmp_path / "out")


def test_rejects_a_wheel_that_is_not_pure(tmp_path: Path) -> None:
    with pytest.raises(wheel.WheelError, match="pure"):
        wheel.add_engine(_pure_wheel(tmp_path, purelib="false"), _fake_engine(tmp_path), "win_amd64", tmp_path / "o")


def test_rejects_a_missing_engine(tmp_path: Path) -> None:
    with pytest.raises(wheel.WheelError, match="engine"):
        wheel.add_engine(_pure_wheel(tmp_path), tmp_path / "nope", "win_amd64", tmp_path / "out")


def test_rejects_a_wheel_that_already_has_an_engine(tmp_path: Path) -> None:
    once = wheel.add_engine(_pure_wheel(tmp_path), _fake_engine(tmp_path), "win_amd64", tmp_path / "out")
    with pytest.raises(wheel.WheelError, match="pure"):
        wheel.add_engine(once, _fake_engine(tmp_path), "win_amd64", tmp_path / "again")


# ------------------------------------------------------------------ the SDK finds the bundled engine
def test_bundled_engine_comes_before_build_output_and_after_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundled, from_env = _fake_engine(tmp_path), tmp_path / "env_engine"
    from_env.write_bytes(b"x")
    monkeypatch.setattr(engine_client, "BUNDLED_ENGINE", bundled)
    monkeypatch.delenv(engine_client.ENGINE_PATH_ENV, raising=False)
    assert find_engine_binary() == bundled.resolve()
    monkeypatch.setenv(engine_client.ENGINE_PATH_ENV, str(from_env))
    assert find_engine_binary() == from_env.resolve()


def test_missing_bundled_engine_falls_through_to_the_not_found_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(engine_client, "BUNDLED_ENGINE", tmp_path / "absent")
    monkeypatch.setattr(engine_client, "_BINARY_NAME", "no_such_engine")
    monkeypatch.delenv(engine_client.ENGINE_PATH_ENV, raising=False)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(EngineNotFoundError, match="no_such_engine"):
        find_engine_binary()


# ------------------------------------------------------------------ the real thing, in a fresh virtual environment
@pytest.mark.slow
def test_wheel_installs_in_a_fresh_venv_and_coaches_a_pgn_without_environment(
    tmp_path: Path, engine_path: Path
) -> None:
    uv = shutil.which("uv")
    assert uv is not None
    dist = tmp_path / "dist"
    subprocess.run([uv, "build", "--wheel", "--out-dir", str(dist), str(ROOT)], check=True, capture_output=True)
    pure = next(dist.glob("*-py3-none-any.whl"))
    plat = "win_amd64" if sys.platform == "win32" else "manylinux_2_28_x86_64"
    platform_wheel = wheel.add_engine(pure, engine_path, plat, tmp_path / "platform")

    venv = tmp_path / "venv"
    subprocess.run([uv, "venv", "--python", "3.12", str(venv)], check=True, capture_output=True)
    scripts = venv / ("Scripts" if sys.platform == "win32" else "bin")
    python = scripts / ("python.exe" if sys.platform == "win32" else "python")
    subprocess.run(
        [uv, "pip", "install", "--python", str(python), str(platform_wheel)], check=True, capture_output=True
    )

    pgn = tmp_path / "game.pgn"
    pgn.write_text('[Event "t"]\n[Result "*"]\n\n1. e4 e5 2. Nf3 Nc6 *\n', encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in {engine_client.ENGINE_PATH_ENV, "PYTHONPATH"}}
    coach = scripts / ("regence-coach.exe" if sys.platform == "win32" else "regence-coach")
    done = subprocess.run(
        [str(coach), str(pgn), "--depth", "6", "--lang", "en"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=300,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert "1. e4" in done.stdout
    assert any(venv.glob(f"**/regence_sdk/bin/{BINARY}"))
