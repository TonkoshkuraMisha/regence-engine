"""Coaching phrases in each supported language (ARCHITECTURE §7).

`CoachInterpreter` decides *what* to say (classification, root causes, which feature changed); a `CoachTexts`
implementation decides *how* to say it. Russian is the reference language; English says the same things.
Moves (`b` best, `p` played) are SAN strings; piece counts are by piece type (`queens`, `rooks`, `bishops`,
`knights`, `pawns`).
"""

from __future__ import annotations

from typing import Literal, Protocol

from .schemas import MoveClassification, TablebaseWdl

Language = Literal["ru", "en"]
LANGUAGES: tuple[Language, ...] = ("ru", "en")
PawnWeakness = Literal["isolated_pawns", "doubled_pawns", "backward_pawns"]

# --------------------------------------------------------------------------- Russian helpers
# Accusative forms (one / few / many) for "вы теряете ..." and "забирает ...".
PIECE_FORMS_RU: dict[str, tuple[str, str, str]] = {
    "queens": ("ферзя", "ферзя", "ферзей"),
    "rooks": ("ладью", "ладьи", "ладей"),
    "bishops": ("слона", "слона", "слонов"),
    "knights": ("коня", "коня", "коней"),
    "pawns": ("пешку", "пешки", "пешек"),
}
MOVE_FORMS_RU = ("ход", "хода", "ходов")
PAWN_FORMS_RU = ("пешку", "пешки", "пешек")


def ru_plural(n: int, forms: tuple[str, str, str]) -> str:
    """Russian plural form for ``n``: (1 ход, 2 хода, 5 ходов)."""
    n = abs(n)
    if n % 10 == 1 and n % 100 != 11:
        return forms[0]
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return forms[1]
    return forms[2]


def ru_count(n: int, forms: tuple[str, str, str]) -> str:
    """``"ферзя"`` for 1, ``"2 ладьи"``, ``"5 пешек"``."""
    return forms[0] if n == 1 else f"{n} {ru_plural(n, forms)}"


def join_ru(items: list[str]) -> str:
    """``["ферзя", "коня", "пешку"]`` -> ``"ферзя, коня и пешку"``."""
    if len(items) <= 1:
        return "".join(items)
    return f"{', '.join(items[:-1])} и {items[-1]}"


def format_pawns(cp: int) -> str:
    """Centipawns as pawns with a decimal comma: 812 -> ``"8,1 пешки"``."""
    return f"{cp / 100:.1f}".replace(".", ",") + " пешки"


# --------------------------------------------------------------------------- English helpers
PIECE_NAMES_EN: dict[str, tuple[str, str]] = {
    "queens": ("queen", "queens"),
    "rooks": ("rook", "rooks"),
    "bishops": ("bishop", "bishops"),
    "knights": ("knight", "knights"),
    "pawns": ("pawn", "pawns"),
}


def en_plural(n: int, forms: tuple[str, str]) -> str:
    return forms[0] if abs(n) == 1 else forms[1]


def en_count(n: int, forms: tuple[str, str]) -> str:
    """``"a queen"`` for 1, ``"2 rooks"``."""
    return f"a {forms[0]}" if n == 1 else f"{n} {forms[1]}"


def join_en(items: list[str]) -> str:
    """``["a queen", "a knight", "2 pawns"]`` -> ``"a queen, a knight and 2 pawns"``."""
    if len(items) <= 1:
        return "".join(items)
    return f"{', '.join(items[:-1])} and {items[-1]}"


def format_pawns_en(cp: int) -> str:
    """Centipawns as pawns with a decimal point: 812 -> ``"8.1 pawns"``, 100 -> ``"1.0 pawn"``."""
    text = f"{cp / 100:.1f}"
    return f"{text} pawn" if text == "1.0" else f"{text} pawns"


CLASSIFICATION_EN: dict[MoveClassification, str] = {
    MoveClassification.BEST: "the best move",
    MoveClassification.EXCELLENT: "an excellent move",
    MoveClassification.GOOD: "a good move",
    MoveClassification.INACCURACY: "an inaccuracy",
    MoveClassification.MISTAKE: "a mistake",
    MoveClassification.BLUNDER: "a blunder",
}


# --------------------------------------------------------------------------- interface
class CoachTexts(Protocol):
    """Every phrase the coach can produce. Each returns one or more complete sentences."""

    # material
    def material_bishop_pair(self, b: str, p: str) -> str: ...
    def material_worse_trades(self, b: str, p: str) -> str: ...
    def material_missed_win(self, b: str, p: str, pawns: int) -> str: ...
    def material_bad_trade(self, b: str, p: str, given: dict[str, int], got: dict[str, int], pawns: int) -> str: ...
    def material_loss(self, b: str, p: str, lost: dict[str, int]) -> str: ...
    # mates
    def missed_mate(self, n: int, line: list[str]) -> str: ...
    def allows_mate(self, p: str, n: int, line: list[str]) -> str: ...
    # threats
    def threats_hanging(self, p: str, n: int) -> str: ...
    def threats_attacked_by_cheaper(self, p: str) -> str: ...
    def threats_missed_hanging(self, b: str, p: str) -> str: ...
    def threats_generic(self, b: str, p: str) -> str: ...
    # king safety
    def king_shield(self, p: str) -> str: ...
    def king_open_files(self, p: str) -> str: ...
    def king_pressure(self, p: str, attackers: int) -> str: ...
    def king_less_pressure(self, b: str, p: str) -> str: ...
    def king_generic(self, b: str, p: str) -> str: ...
    # pawn structure
    def pawn_weakness(self, p: str, weakness: PawnWeakness) -> str: ...
    def pawn_lost_passer(self, b: str, p: str) -> str: ...
    def pawn_allows_passer(self, p: str) -> str: ...
    def pawn_chain(self, p: str) -> str: ...
    def pawn_generic(self, b: str, p: str) -> str: ...
    # mobility, space and outposts
    def mobility_cramped(self, b: str, p: str, squares: int) -> str: ...
    def mobility_opponent(self, b: str, p: str) -> str: ...
    def outpost(self, b: str, p: str) -> str: ...
    def rook_open_file(self, b: str, p: str) -> str: ...
    def space(self, p: str) -> str: ...
    def activity_generic(self, b: str, p: str) -> str: ...
    def generic(self, b: str, p: str) -> str: ...
    # endgame tablebases
    def tablebase_insight(self, p: str, b: str, played: TablebaseWdl, was_won: bool) -> str: ...
    def summary_best_tablebase(self, p: str, wdl: TablebaseWdl) -> str: ...
    # summary
    def summary_best(self, p: str) -> str: ...
    def summary_best_mate(self, p: str, n: int) -> str: ...
    def summary_head_mate(self, p: str, cls: MoveClassification) -> str: ...
    def summary_head(self, p: str, cls: MoveClassification, delta_cp: int, b: str) -> str: ...
    def summary_fallback(self, b: str) -> str: ...
    # game report
    def side_name(self, side: Literal["white", "black"]) -> str: ...
    def report_side(
        self, side: Literal["white", "black"], accuracy: int, errors: dict[MoveClassification, int]
    ) -> str: ...


# --------------------------------------------------------------------------- Russian
_WEAKNESS_RU: dict[PawnWeakness, str] = {
    "isolated_pawns": "изолированную пешку",
    "doubled_pawns": "сдвоенные пешки",
    "backward_pawns": "отсталую пешку",
}
_ERRORS_RU: tuple[tuple[MoveClassification, tuple[str, str, str]], ...] = (
    (MoveClassification.BLUNDER, ("грубая ошибка", "грубые ошибки", "грубых ошибок")),
    (MoveClassification.MISTAKE, ("ошибка", "ошибки", "ошибок")),
    (MoveClassification.INACCURACY, ("неточность", "неточности", "неточностей")),
)


FIFTY_MOVE_RULE_RU = "по правилу 50 ходов"
_TB_RESULT_RU: dict[TablebaseWdl, str] = {
    "win": "позиция выиграна",
    "cursed_win": f"это ничья {FIFTY_MOVE_RULE_RU} (выигрыш не успеть оформить)",
    "draw": "это ничья",
    "blessed_loss": f"это ничья {FIFTY_MOVE_RULE_RU} (проигрыш не успеют оформить)",
    "loss": "позиция проиграна при любом ходе",
}
_TB_AFTER_RU: dict[TablebaseWdl, str] = {
    "win": "позиция выиграна",
    "cursed_win": f"выигрыш уже не успеть оформить: ничья {FIFTY_MOVE_RULE_RU}",
    "draw": "ничья",
    "blessed_loss": "позиция проиграна, и спасает только правило 50 ходов: ничья",
    "loss": "проигрыш",
}


class RussianTexts:
    def _pieces(self, counts: dict[str, int]) -> str:
        return join_ru([ru_count(n, PIECE_FORMS_RU[k]) for k, n in counts.items()])

    def _pawns(self, n: int) -> str:
        return f"{n} {ru_plural(n, PAWN_FORMS_RU)}"

    def material_bishop_pair(self, b: str, p: str) -> str:
        return f"{p} лишает вас преимущества двух слонов, которое сохраняет {b}."

    def material_worse_trades(self, b: str, p: str) -> str:
        return f"Размены после {p} менее выгодны для вас, чем после {b}."

    def material_missed_win(self, b: str, p: str, pawns: int) -> str:
        return f"{p} упускает выигрыш материала: после {b} вы были бы в плюсе ещё примерно на {self._pawns(pawns)}."

    def material_bad_trade(self, b: str, p: str, given: dict[str, int], got: dict[str, int], pawns: int) -> str:
        return (
            f"{p} ведёт к невыгодному размену: вы отдаёте {self._pieces(given)} за {self._pieces(got)} — "
            f"в сумме примерно на {self._pawns(pawns)} меньше, чем после {b}."
        )

    def material_loss(self, b: str, p: str, lost: dict[str, int]) -> str:
        return f"После {p} и форсированного продолжения вы теряете {self._pieces(lost)}; ход {b} этого избегает."

    def missed_mate(self, n: int, line: list[str]) -> str:
        return f"Вы упустили форсированный мат в {n} {ru_plural(n, MOVE_FORMS_RU)}: {' '.join(line)}."

    def allows_mate(self, p: str, n: int, line: list[str]) -> str:
        return f"После {p} соперник ставит мат в {n} {ru_plural(n, MOVE_FORMS_RU)}: {' '.join(line)}."

    def threats_hanging(self, p: str, n: int) -> str:
        return f"После {p} у вас незащищённых фигур под ударом: {n}."

    def threats_attacked_by_cheaper(self, p: str) -> str:
        return f"После {p} ваши фигуры попадают под удар более дешёвых фигур соперника."

    def threats_missed_hanging(self, b: str, p: str) -> str:
        return f"{b} использовал бы незащищённые фигуры соперника, а после {p} он успевает их укрепить."

    def threats_generic(self, b: str, p: str) -> str:
        return f"{p} даёт сопернику больше угроз, чем {b}."

    def king_shield(self, p: str) -> str:
        return f"{p} ослабляет пешечное прикрытие вашего короля."

    def king_open_files(self, p: str) -> str:
        return f"{p} открывает линии перед вашим королём."

    def king_pressure(self, p: str, attackers: int) -> str:
        return f"После {p} фигуры соперника усиливают давление на вашего короля (атакующих фигур: {attackers})."

    def king_less_pressure(self, b: str, p: str) -> str:
        return f"{p} ослабляет давление на короля соперника, которое сохраняет {b}."

    def king_generic(self, b: str, p: str) -> str:
        return f"После {p} ваш король в меньшей безопасности, чем после {b}."

    def pawn_weakness(self, p: str, weakness: PawnWeakness) -> str:
        return f"{p} создаёт в вашем лагере {_WEAKNESS_RU[weakness]}."

    def pawn_lost_passer(self, b: str, p: str) -> str:
        return f"{p} теряет проходную пешку, которую сохраняет {b}."

    def pawn_allows_passer(self, p: str) -> str:
        return f"{p} позволяет сопернику получить проходную пешку."

    def pawn_chain(self, p: str) -> str:
        return f"{p} ослабляет вашу пешечную цепь."

    def pawn_generic(self, b: str, p: str) -> str:
        return f"После {p} ваша пешечная структура хуже, чем после {b}."

    def mobility_cramped(self, b: str, p: str, squares: int) -> str:
        return f"{p} сковывает ваши фигуры: доступных полей на {squares} меньше, чем после {b}."

    def mobility_opponent(self, b: str, p: str) -> str:
        return f"{p} даёт фигурам соперника больше свободы, чем {b}."

    def outpost(self, b: str, p: str) -> str:
        return f"{b} занимает сильный форпост, а {p} — нет."

    def rook_open_file(self, b: str, p: str) -> str:
        return f"{b} выводит ладью на открытую линию, а после {p} она остаётся пассивной."

    def space(self, p: str) -> str:
        return f"{p} уступает сопернику пространство в центре."

    def activity_generic(self, b: str, p: str) -> str:
        return f"{p} уступает ходу {b} в активности и пространстве."

    def generic(self, b: str, p: str) -> str:
        return f"{p} ухудшает расстановку фигур и пешек по сравнению с {b}."

    def tablebase_insight(self, p: str, b: str, played: TablebaseWdl, was_won: bool) -> str:
        before, kept = ("выиграна", "выигрыш") if was_won else ("ничейная", "ничью")
        return f"По таблицам Syzygy позиция была {before}, а после {p} — {_TB_AFTER_RU[played]}. {b} сохранял {kept}."

    def summary_best_tablebase(self, p: str, wdl: TablebaseWdl) -> str:
        return f"{p} — лучший ход: по таблицам Syzygy {_TB_RESULT_RU[wdl]}."

    def summary_best(self, p: str) -> str:
        return f"{p} — лучший ход."

    def summary_best_mate(self, p: str, n: int) -> str:
        return f"{p} — лучший ход: он ведёт к мату в {n} {ru_plural(n, MOVE_FORMS_RU)}."

    def summary_head_mate(self, p: str, cls: MoveClassification) -> str:
        return f"{p} — {cls.label_ru}."

    def summary_head(self, p: str, cls: MoveClassification, delta_cp: int, b: str) -> str:
        return f"{p} — {cls.label_ru}: на {format_pawns(delta_cp)} слабее, чем {b}."

    def summary_fallback(self, b: str) -> str:
        return f"Ход {b} сохраняет лучшую позицию."

    def side_name(self, side: Literal["white", "black"]) -> str:
        return "Белые" if side == "white" else "Чёрные"

    def report_side(self, side: Literal["white", "black"], accuracy: int, errors: dict[MoveClassification, int]) -> str:
        named = [f"{errors[c]} {ru_plural(errors[c], forms)}" for c, forms in _ERRORS_RU if errors.get(c)]
        tail = ", ".join(named) if named else "без ошибок"
        return f"{self.side_name(side)}: точность {accuracy} %, {tail}."


# --------------------------------------------------------------------------- English
_WEAKNESS_EN: dict[PawnWeakness, str] = {
    "isolated_pawns": "an isolated pawn",
    "doubled_pawns": "doubled pawns",
    "backward_pawns": "a backward pawn",
}
_ERRORS_EN: tuple[tuple[MoveClassification, tuple[str, str]], ...] = (
    (MoveClassification.BLUNDER, ("blunder", "blunders")),
    (MoveClassification.MISTAKE, ("mistake", "mistakes")),
    (MoveClassification.INACCURACY, ("inaccuracy", "inaccuracies")),
)


_TB_RESULT_EN: dict[TablebaseWdl, str] = {
    "win": "the position is won",
    "cursed_win": "it is a draw by the 50-move rule (the win cannot be completed in time)",
    "draw": "it is a draw",
    "blessed_loss": "it is a draw by the 50-move rule (the loss cannot be completed in time)",
    "loss": "the position is lost whatever you play",
}
_TB_AFTER_EN: dict[TablebaseWdl, str] = {
    "win": "it is won",
    "cursed_win": "the win can no longer be completed in time: a draw by the 50-move rule",
    "draw": "it is a draw",
    "blessed_loss": "it is lost, and only the 50-move rule saves it: a draw",
    "loss": "it is lost",
}


class EnglishTexts:
    def _pieces(self, counts: dict[str, int]) -> str:
        return join_en([en_count(n, PIECE_NAMES_EN[k]) for k, n in counts.items()])

    def _pawns(self, n: int) -> str:
        return f"{n} {en_plural(n, ('pawn', 'pawns'))}"

    def _moves(self, n: int) -> str:
        return f"{n} {en_plural(n, ('move', 'moves'))}"

    def material_bishop_pair(self, b: str, p: str) -> str:
        return f"{p} gives up the bishop pair, which {b} keeps."

    def material_worse_trades(self, b: str, p: str) -> str:
        return f"The trades after {p} are less favourable for you than after {b}."

    def material_missed_win(self, b: str, p: str, pawns: int) -> str:
        return f"{p} misses a material gain: after {b} you would be about {self._pawns(pawns)} further ahead."

    def material_bad_trade(self, b: str, p: str, given: dict[str, int], got: dict[str, int], pawns: int) -> str:
        return (
            f"{p} leads to a bad trade: you give {self._pieces(given)} for {self._pieces(got)}, "
            f"about {self._pawns(pawns)} less in total than after {b}."
        )

    def material_loss(self, b: str, p: str, lost: dict[str, int]) -> str:
        return f"After {p} and the forced continuation you lose {self._pieces(lost)}; {b} avoids this."

    def missed_mate(self, n: int, line: list[str]) -> str:
        return f"You missed a forced mate in {self._moves(n)}: {' '.join(line)}."

    def allows_mate(self, p: str, n: int, line: list[str]) -> str:
        return f"After {p} your opponent mates in {self._moves(n)}: {' '.join(line)}."

    def threats_hanging(self, p: str, n: int) -> str:
        return f"After {p} you have undefended pieces under attack: {n}."

    def threats_attacked_by_cheaper(self, p: str) -> str:
        return f"After {p} your pieces come under attack from cheaper enemy pieces."

    def threats_missed_hanging(self, b: str, p: str) -> str:
        return f"{b} would exploit your opponent's undefended pieces; after {p} they have time to protect them."

    def threats_generic(self, b: str, p: str) -> str:
        return f"{p} gives your opponent more threats than {b}."

    def king_shield(self, p: str) -> str:
        return f"{p} weakens the pawn shield of your king."

    def king_open_files(self, p: str) -> str:
        return f"{p} opens lines in front of your king."

    def king_pressure(self, p: str, attackers: int) -> str:
        return f"After {p} the enemy pieces increase the pressure on your king (attacking pieces: {attackers})."

    def king_less_pressure(self, b: str, p: str) -> str:
        return f"{p} eases the pressure on the enemy king, which {b} keeps up."

    def king_generic(self, b: str, p: str) -> str:
        return f"After {p} your king is less safe than after {b}."

    def pawn_weakness(self, p: str, weakness: PawnWeakness) -> str:
        return f"{p} creates {_WEAKNESS_EN[weakness]} in your camp."

    def pawn_lost_passer(self, b: str, p: str) -> str:
        return f"{p} loses a passed pawn that {b} keeps."

    def pawn_allows_passer(self, p: str) -> str:
        return f"{p} lets your opponent get a passed pawn."

    def pawn_chain(self, p: str) -> str:
        return f"{p} weakens your pawn chain."

    def pawn_generic(self, b: str, p: str) -> str:
        return f"After {p} your pawn structure is worse than after {b}."

    def mobility_cramped(self, b: str, p: str, squares: int) -> str:
        return f"{p} cramps your pieces: {squares} fewer squares available than after {b}."

    def mobility_opponent(self, b: str, p: str) -> str:
        return f"{p} gives the enemy pieces more freedom than {b}."

    def outpost(self, b: str, p: str) -> str:
        return f"{b} occupies a strong outpost, {p} does not."

    def rook_open_file(self, b: str, p: str) -> str:
        return f"{b} brings a rook to an open file; after {p} it stays passive."

    def space(self, p: str) -> str:
        return f"{p} gives up space in the centre."

    def activity_generic(self, b: str, p: str) -> str:
        return f"{p} is less active and gains less space than {b}."

    def generic(self, b: str, p: str) -> str:
        return f"{p} places your pieces and pawns worse than {b}."

    def tablebase_insight(self, p: str, b: str, played: TablebaseWdl, was_won: bool) -> str:
        before, kept = ("won", "the win") if was_won else ("drawn", "the draw")
        return f"By the Syzygy tablebases the position was {before}; after {p} {_TB_AFTER_EN[played]}. {b} kept {kept}."

    def summary_best_tablebase(self, p: str, wdl: TablebaseWdl) -> str:
        return f"{p} is the best move: by the Syzygy tablebases {_TB_RESULT_EN[wdl]}."

    def summary_best(self, p: str) -> str:
        return f"{p} is the best move."

    def summary_best_mate(self, p: str, n: int) -> str:
        return f"{p} is the best move: it mates in {self._moves(n)}."

    def summary_head_mate(self, p: str, cls: MoveClassification) -> str:
        return f"{p} is {CLASSIFICATION_EN[cls]}."

    def summary_head(self, p: str, cls: MoveClassification, delta_cp: int, b: str) -> str:
        return f"{p} is {CLASSIFICATION_EN[cls]}: {format_pawns_en(delta_cp)} worse than {b}."

    def summary_fallback(self, b: str) -> str:
        return f"{b} keeps the better position."

    def side_name(self, side: Literal["white", "black"]) -> str:
        return "White" if side == "white" else "Black"

    def report_side(self, side: Literal["white", "black"], accuracy: int, errors: dict[MoveClassification, int]) -> str:
        named = [f"{errors[c]} {en_plural(errors[c], forms)}" for c, forms in _ERRORS_EN if errors.get(c)]
        tail = ", ".join(named) if named else "no mistakes"
        return f"{self.side_name(side)}: accuracy {accuracy}%, {tail}."


def coach_texts(language: Language) -> CoachTexts:
    if language == "ru":
        return RussianTexts()
    if language == "en":
        return EnglishTexts()
    raise ValueError(f"unsupported language {language!r}; supported: {', '.join(LANGUAGES)}")
