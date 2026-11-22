"""Pinned external inputs of the match tools (ARCHITECTURE §9.1, §9.5).

Every download is checked against its SHA-256 before use; anchors are pinned to commit SHAs.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Download:
    url: str
    sha256: str
    member: str  # path inside the archive of the file we use


FASTCHESS_VERSION = "v1.8.3-alpha"
_FASTCHESS_BASE = f"https://github.com/Disservin/fastchess/releases/download/{FASTCHESS_VERSION}"

FASTCHESS = {
    "win32": Download(
        url=f"{_FASTCHESS_BASE}/fastchess-windows-x86-64.zip",
        sha256="e4c66cceec4122d0638022da55e6841487a1dd9a4819685893749dbd7c645033",
        member="fastchess-windows-x86-64/fastchess.exe",
    ),
    "linux": Download(
        url=f"{_FASTCHESS_BASE}/fastchess-linux-x86-64.tar",
        sha256="7ab4879eda78de88f210d87c04c65f9ea274d20e18d4f1745c6a3ddd8ef35d7e",
        member="fastchess-linux-x86-64/fastchess",
    ),
}

BOOKS_COMMIT = "37751b08db745aa02babfa74056dd1168b9da803"  # official-stockfish/books (CC0-1.0)
_BOOKS_BASE = f"https://raw.githubusercontent.com/official-stockfish/books/{BOOKS_COMMIT}"

SPRT_BOOK = Download(
    url=f"{_BOOKS_BASE}/UHO_Lichess_4852_v1.epd.zip",
    sha256="4e298f11e8acfa106babe02968f2e61582145e7874c59284690b20b9650e0e07",
    member="UHO_Lichess_4852_v1.epd",
)
GAUNTLET_BOOK = Download(
    url=f"{_BOOKS_BASE}/noob_3moves.epd.zip",
    sha256="68fe2691e0876d0de54fffb68c797e752138d5ed363beab2ac6ca34be68ee9f3",
    member="noob_3moves.epd",
)


@dataclass(frozen=True)
class Anchor:
    name: str
    tag: str
    commit: str
    rating: float  # CCRL Blitz (404), as of 2026-11-18
    uncertainty: float  # the list's +- (treated as one standard deviation)


STASH_REPO = "https://github.com/mhouppin/stash-bot.git"  # GPL-3.0: binaries used as opponents only

ANCHORS = (
    Anchor("stash-14", "v14", "d87eaa36ffdf778ba1fee05ce34861f89ac610e9", 2058.0, 20.0),
    Anchor("stash-17", "v17.0", "f85863d68b2f20812f8e1b330cd2613212a1b12a", 2296.0, 19.0),
    Anchor("stash-19", "v19.0", "de408a3e8d8ffbd41f4b1608b19f18c69eac2512", 2472.0, 18.0),
    Anchor("stash-21", "v21.0", "6dc8c9cdefaa43e3d82a7c59cd2a5f93bcbd9d5a", 2713.0, 14.0),
    Anchor("stash-25", "v25.0", "664849453d3fa0b5b60869325a3764921c902512", 2932.0, 18.0),
)


# The Syzygy files that tests/test_syzygy.py needs (about 230 KB), from the Lichess mirror of the 3-4-5 set.
_SYZYGY_BASE = "https://tablebase.lichess.ovh/tables/standard"
_SYZYGY_TEST_SHA256 = {
    "KQvK.rtbw": "517667dff787162dbb1ed9d5d6484d30ee854e686ee0675c08d99ecf045d2d50",
    "KQvK.rtbz": "71ea9444fa5bd42897d781a0c356975ea6f23e0f65a4254e470897031c161c8c",
    "KQvKN.rtbw": "ba07bd47c6eaa20904b595f43e171c6fc70fcc056cb33696fe12ed254c546100",
    "KQvKN.rtbz": "0e99385bbd903975f8511751379079aa3b6663dd093f43b9ac951a97bd938371",
    "KRvKB.rtbw": "69b247cb390ffcd729cf5fe5c40f8a24803190bf67b108b8f05b8b08b26a6a72",
    "KRvKB.rtbz": "4fa644478a516e1425b22a740ddefc4d54e51298250b8208d26073df3638630b",
    # Reached by captures from the ones above: Fathom's DTZ probes need them too.
    "KRvK.rtbw": "386fbde73308e49a4207836922c68b30b664e83c5a37f7fa37305a15cd16f2f1",
    "KRvK.rtbz": "cab59f42e75c2a25da3939231850a79fa838593fff5c28d7772da92062ed965a",
    "KBvK.rtbw": "bc0d8ab3560de9038460f0e8f61e3b7efd3e3d0327d19ae0387c0da7ddeb244d",
    "KBvK.rtbz": "6246c8a5c643eec9d4758d55ed843e31cc28a9b82a6f630c1c950d8b7755975b",
    "KNvK.rtbw": "9d3518b12df3d2006441df758bce31e961346e70a11920aaad75c647003bb6e7",
    "KNvK.rtbz": "0e49a0f2810a131c32fc14872e83044aa9810ce2c86df071851512077291fc25",
}
SYZYGY_TEST_TABLES = tuple(
    Download(
        url=f"{_SYZYGY_BASE}/3-4-5-{'wdl' if name.endswith('.rtbw') else 'dtz'}/{name}",
        sha256=sha,
        member=name,
    )
    for name, sha in _SYZYGY_TEST_SHA256.items()
)
