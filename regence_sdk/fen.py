"""FEN utilities: validation and colour mirroring (used for symmetry checks)."""

from __future__ import annotations

_PIECES = frozenset("pnbrqkPNBRQK")
_EP_MIRROR = {"3": "6", "6": "3"}


def _check_placement(placement: str) -> list[str]:
    ranks = placement.split("/")
    if len(ranks) != 8:
        raise ValueError(f"invalid FEN placement (expected 8 ranks): {placement!r}")
    for rank in ranks:
        width = 0
        for ch in rank:
            if ch.isdigit() and ch not in "09":
                width += int(ch)
            elif ch in _PIECES:
                width += 1
            else:
                raise ValueError(f"invalid FEN character {ch!r} in rank {rank!r}")
        if width != 8:
            raise ValueError(f"invalid FEN rank width ({width}) in {rank!r}")
    return ranks


def mirror_fen(fen: str) -> str:
    """Flips the board vertically and swaps colours.

    Ranks are reversed, piece colours swapped, the side to move flipped, castling
    rights exchanged (white rights listed first) and the en-passant rank mapped
    3 <-> 6. Halfmove and fullmove counters, when present, are kept unchanged.
    The result is the colour-reversed but otherwise identical position, so for
    any symmetric evaluation ``eval(mirror_fen(f)) == -eval(f)`` (white POV).
    """
    fields = fen.split()
    if len(fields) not in (4, 6):
        raise ValueError(f"invalid FEN (expected 4 or 6 fields): {fen!r}")
    placement, stm, castling, ep = fields[:4]

    ranks = _check_placement(placement)
    new_placement = "/".join(rank.swapcase() for rank in reversed(ranks))

    if stm not in ("w", "b"):
        raise ValueError(f"invalid FEN side to move: {stm!r}")
    new_stm = "b" if stm == "w" else "w"

    if castling == "-":
        new_castling = "-"
    else:
        if not all(c.isalpha() for c in castling):
            raise ValueError(f"invalid FEN castling field: {castling!r}")
        swapped = castling.swapcase()
        new_castling = "".join(c for c in swapped if c.isupper()) + "".join(c for c in swapped if c.islower())

    if ep == "-":
        new_ep = "-"
    else:
        if len(ep) != 2 or ep[0] not in "abcdefgh" or ep[1] not in _EP_MIRROR:
            raise ValueError(f"invalid FEN en-passant square: {ep!r}")
        new_ep = ep[0] + _EP_MIRROR[ep[1]]

    return " ".join([new_placement, new_stm, new_castling, new_ep, *fields[4:]])
