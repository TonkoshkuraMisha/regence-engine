"""Platform wheel with the engine inside (docs/GUIDE.md §9).

    uv run python -m tools.wheel dist/regence_engine-0.2.0-py3-none-any.whl build/bin/regence_engine \
        manylinux_2_28_x86_64 -o dist

Takes the pure-Python wheel of ``uv build`` and the portable engine binary that the same CI job built and checked,
and writes ``regence_engine-<version>-py3-none-<platform>.whl``: the binary lands in ``regence_sdk/bin/``, where
``find_engine_binary`` looks first. The pure wheel is not modified. The output is reproducible (fixed timestamps).
"""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import io
import re
import sys
import zipfile
from pathlib import Path

_PLATFORM = re.compile(r"(win_(amd64|arm64)|manylinux_\d+_\d+_[a-z0-9_]+|macosx_\d+_\d+_[a-z0-9_]+)")
_PURE_NAME = re.compile(r"(?P<stem>[^-]+-[^-]+)-py3-none-any\.whl")
_ZIP_TIME = (2020, 1, 1, 0, 0, 0)


class WheelError(RuntimeError):
    pass


def _record_line(name: str, data: bytes) -> list[str]:
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
    return [name, f"sha256={digest}", str(len(data))]


def _entry(name: str, mode: int) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name, date_time=_ZIP_TIME)
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = mode << 16
    return info


def add_engine(pure: Path, engine: Path, platform: str, out_dir: Path) -> Path:
    """Writes the platform wheel to *out_dir* and returns its path."""
    if not _PLATFORM.fullmatch(platform):
        raise WheelError(f"{platform!r} is not a platform tag (e.g. win_amd64, manylinux_2_28_x86_64)")
    named = _PURE_NAME.fullmatch(pure.name)
    if named is None:
        raise WheelError(f"{pure.name} is not a pure py3-none-any wheel")
    if not engine.is_file():
        raise WheelError(f"engine binary not found: {engine}")

    with zipfile.ZipFile(pure) as src:
        names = [n for n in src.namelist() if not n.endswith("/")]
        wheel_files = [n for n in names if n.endswith(".dist-info/WHEEL")]
        record_files = [n for n in names if n.endswith(".dist-info/RECORD")]
        if len(wheel_files) != 1 or len(record_files) != 1:
            raise WheelError(f"{pure.name} has no single .dist-info/WHEEL and RECORD")
        wheel_text = src.read(wheel_files[0]).decode("utf-8")
        if "Root-Is-Purelib: true" not in wheel_text or "Tag: py3-none-any" not in wheel_text:
            raise WheelError(f"{pure.name} is not a pure wheel (it already has a platform tag)")
        target = f"regence_sdk/bin/{engine.name}"
        if target in names:
            raise WheelError(f"{pure.name} already contains {target}; not a pure wheel")
        tag = f"py3-none-{platform}"
        new_wheel = wheel_text.replace("Root-Is-Purelib: true", "Root-Is-Purelib: false").replace(
            "Tag: py3-none-any", f"Tag: {tag}"
        )
        contents: dict[str, bytes] = {n: src.read(n) for n in names if n != record_files[0]}
        modes = {n: (src.getinfo(n).external_attr >> 16) or 0o644 for n in contents}
    contents[wheel_files[0]] = new_wheel.encode("utf-8")
    contents[target] = engine.read_bytes()
    modes[target] = 0o755

    rows = [_record_line(n, d) for n, d in contents.items()] + [[record_files[0], "", ""]]
    buffer = io.StringIO()
    csv.writer(buffer, lineterminator="\n").writerows(rows)

    out_dir.mkdir(parents=True, exist_ok=True)
    result = out_dir / f"{named.group('stem')}-{tag}.whl"
    with zipfile.ZipFile(result, "w") as dst:
        for name, data in contents.items():
            dst.writestr(_entry(name, modes[name]), data)
        dst.writestr(_entry(record_files[0], 0o644), buffer.getvalue().encode("utf-8"))
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("wheel", type=Path, help="pure-Python wheel from `uv build`")
    parser.add_argument("engine", type=Path, help="portable engine binary")
    parser.add_argument("platform", help="platform tag: win_amd64 or manylinux_2_28_x86_64")
    parser.add_argument("-o", "--out", type=Path, required=True, help="output directory")
    parser.add_argument("--remove-pure", action="store_true", help="delete the pure wheel afterwards")
    args = parser.parse_args(argv)
    try:
        result = add_engine(args.wheel, args.engine, args.platform, args.out)
    except WheelError as err:
        print(f"wheel: {err}", file=sys.stderr)
        return 1
    if args.remove_pure:
        args.wheel.unlink()
    print(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
