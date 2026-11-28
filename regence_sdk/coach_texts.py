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
# Tactics (M16): whether the played move allowed the motif or the best move had it; piece names by type.
TacticKind = Literal["allowed", "missed"]
PieceName = Literal["king", "queen", "rook", "bishop", "knight", "pawn", "piece"]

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
# One piece in the cases the tactic phrases need: nominative, genitive, dative, accusative, instrumental.
PIECE_CASES_RU: dict[PieceName, tuple[str, str, str, str, str]] = {
    "king": ("король", "короля", "королю", "короля", "королём"),
    "queen": ("ферзь", "ферзя", "ферзю", "ферзя", "ферзём"),
    "rook": ("ладья", "ладьи", "ладье", "ладью", "ладьёй"),
    "bishop": ("слон", "слона", "слону", "слона", "слоном"),
    "knight": ("конь", "коня", "коню", "коня", "конём"),
    "pawn": ("пешка", "пешки", "пешке", "пешку", "пешкой"),
    "piece": ("фигура", "фигуры", "фигуре", "фигуру", "фигурой"),
}
_GEN, _DAT, _ACC, _INS = 1, 2, 3, 4
_FEMININE_RU: frozenset[PieceName] = frozenset({"rook", "pawn", "piece"})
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
    # plain phrases for beginners (player level below 1200, ARCHITECTURE §7): no evaluation terms
    def simple_lose_material(self, lost: dict[str, int]) -> str: ...
    def simple_missed_material(self, b: str) -> str: ...
    def simple_bad_trade(self) -> str: ...
    def simple_unprotected(self) -> str: ...
    def simple_attacked(self) -> str: ...
    def simple_missed_capture(self, b: str) -> str: ...
    def simple_safer(self, b: str) -> str: ...
    def simple_king_pawns(self) -> str: ...
    def simple_king_line(self) -> str: ...
    def simple_king_attack(self) -> str: ...
    def simple_king_safer(self, b: str) -> str: ...
    def simple_weak_pawns(self) -> str: ...
    def simple_lose_runner(self) -> str: ...
    def simple_allows_runner(self) -> str: ...
    def simple_activity(self, b: str) -> str: ...
    # typical at your level (M18): shares in percent, bands as Lichess ratings
    def typical_share(self, share: int) -> str: ...
    def typical_rare(self) -> str: ...
    def typical_strong(self, band: int, san: str, share: int, same: bool) -> str: ...
    # sparring (M18, regence-coach spar)
    def spar_hint(self) -> str: ...
    def spar_bot(self, san: str) -> str: ...
    def spar_illegal(self, move: str) -> str: ...
    def spar_result(self, result: str) -> str: ...
    # endgame tablebases
    def tablebase_insight(self, p: str, b: str, played: TablebaseWdl, was_won: bool) -> str: ...
    def summary_best_tablebase(self, p: str, wdl: TablebaseWdl) -> str: ...
    # summary
    def summary_best(self, p: str) -> str: ...
    def summary_best_mate(self, p: str, n: int) -> str: ...
    def summary_head_mate(self, p: str, cls: MoveClassification) -> str: ...
    def summary_head(self, p: str, cls: MoveClassification, delta_cp: int, b: str) -> str: ...
    def summary_fallback(self, b: str) -> str: ...
    # tactics (M16): `san` is the motif's move, squares are coordinates such as "e4"
    def tactic_hanging(self, kind: TacticKind, san: str, piece: PieceName, square: str) -> str: ...
    def tactic_fork(
        self, kind: TacticKind, san: str, piece: PieceName, targets: list[tuple[PieceName, str]]
    ) -> str: ...
    def tactic_skewer(
        self, kind: TacticKind, san: str, front: tuple[PieceName, str], back: tuple[PieceName, str]
    ) -> str: ...
    def tactic_pin(
        self, kind: TacticKind, san: str, pinner: tuple[PieceName, str], pinned: tuple[PieceName, str]
    ) -> str: ...
    def tactic_discovered(
        self, kind: TacticKind, san: str, source: tuple[PieceName, str], target: tuple[PieceName, str]
    ) -> str: ...
    def tactic_discovered_check(self, kind: TacticKind, san: str) -> str: ...
    def tactic_trapped(self, kind: TacticKind, san: str, piece: PieceName, square: str) -> str: ...
    def tactic_deflection(self, kind: TacticKind, san: str, defender: PieceName, square: str) -> str: ...
    def tactic_double_check(self, kind: TacticKind, san: str) -> str: ...
    def tactic_attraction(self, kind: TacticKind, san: str, square: str, lured: PieceName) -> str: ...
    def tactic_back_rank_mate(self, kind: TacticKind, san: str) -> str: ...
    def tactic_smothered_mate(self, kind: TacticKind, san: str) -> str: ...
    def tactic_intermezzo(self, kind: TacticKind, san: str, square: str) -> str: ...
    def tactic_x_ray(self, kind: TacticKind, san: str, slider: tuple[PieceName, str], square: str) -> str: ...
    def tactic_overloaded(
        self, kind: TacticKind, san: str, guard: tuple[PieceName, str], first: str, second: str
    ) -> str: ...
    def threat_ignored(self, san: str, motif: str | None) -> str: ...
    # player profile (M18)
    def profile_header(self, player: str | None, games: int, moves: int, accuracy: float | None, acpl: int) -> str: ...
    def profile_errors(self, counts: dict[MoveClassification, int]) -> str: ...
    def profile_phase(self, phase: str, moves: int, errors_count: int, accuracy: float | None) -> str: ...
    def profile_time(self, bucket: str, moves: int, errors_count: int) -> str: ...
    def profile_weaknesses_title(self) -> str: ...
    def profile_no_weakness(self) -> str: ...
    def profile_weakness(self, kind: str, name: str, count: int) -> str: ...
    # game report
    def side_name(self, side: Literal["white", "black"]) -> str: ...
    def report_side(
        self, side: Literal["white", "black"], accuracy: int, errors: dict[MoveClassification, int]
    ) -> str: ...


# The motif an ignored threat carries out, as a noun phrase.
_MOTIF_NOUNS_RU: dict[str, str] = {
    "hanging_piece": "взятие незащищённой фигуры",
    "fork": "вилка",
    "pin": "связка",
    "deflection": "отвлечение",
    "trapped_piece": "ловля фигуры",
    "skewer": "сквозной удар",
    "discovered_attack": "вскрытое нападение",
    "discovered_check": "вскрытый шах",
    "double_check": "двойной шах",
    "attraction": "завлечение",
    "back_rank_mate": "мат по последней горизонтали",
    "smothered_mate": "спёртый мат",
    "intermezzo": "промежуточный ход",
    "x_ray": "рентген",
    "overloaded_defender": "перегрузка защитника",
}
_MOTIF_NOUNS_EN: dict[str, str] = {
    "hanging_piece": "winning an undefended piece",
    "fork": "a fork",
    "pin": "a pin",
    "deflection": "a deflection",
    "trapped_piece": "trapping a piece",
    "skewer": "a skewer",
    "discovered_attack": "a discovered attack",
    "discovered_check": "a discovered check",
    "double_check": "a double check",
    "attraction": "a decoy",
    "back_rank_mate": "a back-rank mate",
    "smothered_mate": "a smothered mate",
    "intermezzo": "an intermezzo",
    "x_ray": "an x-ray",
    "overloaded_defender": "an overloaded defender",
}

# Player profile (M18): motifs as plural nouns (what one keeps allowing or missing), domains, phases, time.
_MOTIF_PLURAL_RU: dict[str, str] = {
    "hanging_piece": "потерю незащищённых фигур",
    "fork": "вилки",
    "pin": "связки",
    "skewer": "сквозные удары",
    "discovered_attack": "вскрытые нападения",
    "discovered_check": "вскрытые шахи",
    "double_check": "двойные шахи",
    "removal_of_defender": "уничтожение защитника",
    "deflection": "отвлечения",
    "attraction": "завлечения",
    "trapped_piece": "ловлю фигур",
    "mate": "маты",
    "back_rank_mate": "маты по последней горизонтали",
    "smothered_mate": "спёртые маты",
    "intermezzo": "промежуточные ходы",
    "x_ray": "удары рентгеном",
    "overloaded_defender": "перегрузку защитников",
}
_MOTIF_PLURAL_EN: dict[str, str] = {
    "hanging_piece": "hanging pieces",
    "fork": "forks",
    "pin": "pins",
    "skewer": "skewers",
    "discovered_attack": "discovered attacks",
    "discovered_check": "discovered checks",
    "double_check": "double checks",
    "removal_of_defender": "the removal of a defender",
    "deflection": "deflections",
    "attraction": "decoys",
    "trapped_piece": "trapped pieces",
    "mate": "mates",
    "back_rank_mate": "back-rank mates",
    "smothered_mate": "smothered mates",
    "intermezzo": "intermezzos",
    "x_ray": "x-rays",
    "overloaded_defender": "overloaded defenders",
}
_DOMAINS_RU: dict[str, str] = {
    "material": "материал",
    "psqt": "расстановка фигур",
    "pawn_structure": "пешечная структура",
    "mobility": "подвижность фигур",
    "king_safety": "безопасность короля",
    "threats": "угрозы",
    "space_and_outposts": "пространство и форпосты",
    "tempo": "темп",
    "mate": "маты",
}
_DOMAINS_EN: dict[str, str] = {
    "material": "material",
    "psqt": "piece placement",
    "pawn_structure": "pawn structure",
    "mobility": "piece mobility",
    "king_safety": "king safety",
    "threats": "threats",
    "space_and_outposts": "space and outposts",
    "tempo": "tempo",
    "mate": "mates",
}
_PHASES_RU = {"opening": "Дебют", "middlegame": "Миттельшпиль", "endgame": "Эндшпиль"}
_PHASES_EN = {"opening": "Opening", "middlegame": "Middlegame", "endgame": "Endgame"}
_RANGE = chr(0x2013)  # en dash between the numbers of a range
_TIME_RU = {
    "fast": "Быстрые ходы (меньше 10 с)",
    "normal": f"Ходы за 10{_RANGE}60 с",
    "slow": "Долгие ходы (больше 60 с)",
}
_TIME_EN = {"fast": "Fast moves (under 10 s)", "normal": f"Moves of 10{_RANGE}60 s", "slow": "Long moves (over 60 s)"}
_ERROR_FORMS_RU = ("ошибка", "ошибки", "ошибок")
_GAME_FORMS_RU = ("партия", "партии", "партий")


def _pct(value: float | None) -> str:
    return "—" if value is None else f"{value:.0f} %"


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

    def simple_lose_material(self, lost: dict[str, int]) -> str:
        return f"Вы теряете {self._pieces(lost)}."

    def simple_missed_material(self, b: str) -> str:
        return f"Можно было выиграть материал: {b}."

    def simple_bad_trade(self) -> str:
        return "Размен невыгоден: вы отдаёте больше, чем получаете."

    def simple_unprotected(self) -> str:
        return "Ваша фигура осталась без защиты."

    def simple_attacked(self) -> str:
        return "Вашу фигуру атакует более слабая фигура соперника."

    def simple_missed_capture(self, b: str) -> str:
        return f"Можно было забрать фигуру без защиты: {b}."

    def simple_safer(self, b: str) -> str:
        return f"После {b} ваши фигуры были бы в безопасности."

    def simple_king_pawns(self) -> str:
        return "Пешки перед вашим королём стали слабее."

    def simple_king_line(self) -> str:
        return "Перед вашим королём открылась линия для атаки."

    def simple_king_attack(self) -> str:
        return "Соперник получает атаку на вашего короля."

    def simple_king_safer(self, b: str) -> str:
        return f"Ход {b} лучше защищает вашего короля."

    def simple_weak_pawns(self) -> str:
        return "Ваши пешки стали слабее."

    def simple_lose_runner(self) -> str:
        return "Вы теряете пешку, которая могла дойти до ферзя."

    def simple_allows_runner(self) -> str:
        return "У соперника появляется пешка, которая может дойти до ферзя."

    def simple_activity(self, b: str) -> str:
        return f"Ваши фигуры стоят хуже, чем после {b}."

    def typical_share(self, share: int) -> str:
        return f"Так играют {share} % игроков вашего уровня."

    def typical_rare(self) -> str:
        return "Игроки вашего уровня так почти не играют."

    def spar_hint(self) -> str:
        return "Вводите ходы как e4, Nf3 или e2e4; resign — сдаться."

    def spar_bot(self, san: str) -> str:
        return f"Regence отвечает: {san}."

    def spar_illegal(self, move: str) -> str:
        return f"Ход {move} невозможен в этой позиции."

    def spar_result(self, result: str) -> str:
        return f"Партия окончена: {result}."

    def typical_strong(self, band: int, san: str, share: int, same: bool) -> str:
        if same:
            return f"Игроки от {band} (Lichess) тоже чаще всего выбирают этот ход ({share} %)."
        return f"Игроки от {band} (Lichess) чаще всего выбирают {san} ({share} %)."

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

    def tactic_hanging(self, kind: TacticKind, san: str, piece: PieceName, square: str) -> str:
        what = f"{PIECE_CASES_RU[piece][_ACC]} на {square} без размена: {san}."
        return f"Соперник забирает {what}" if kind == "allowed" else f"Можно было забрать {what}"

    def tactic_fork(self, kind: TacticKind, san: str, piece: PieceName, targets: list[tuple[PieceName, str]]) -> str:
        hit = join_ru([f"{PIECE_CASES_RU[p][_DAT]} на {sq}" for p, sq in targets])
        by = PIECE_CASES_RU[piece][_INS]
        if kind == "allowed":
            return f"Соперник отвечает вилкой {by}: {san} бьёт сразу по {hit}."
        return f"Была вилка {by}: {san} с ударом сразу по {hit}."

    def tactic_skewer(
        self, kind: TacticKind, san: str, front: tuple[PieceName, str], back: tuple[PieceName, str]
    ) -> str:
        away = f"после ухода {PIECE_CASES_RU[front[0]][_GEN]} с {front[1]}"
        lost = f"{PIECE_CASES_RU[back[0]][_ACC]} на {back[1]}"
        if kind == "allowed":
            return f"Соперник отвечает сквозным ударом {san}: {away} вы теряете {lost}."
        return f"Был сквозной удар {san}: {away} можно было забрать {lost}."

    def tactic_pin(
        self, kind: TacticKind, san: str, pinner: tuple[PieceName, str], pinned: tuple[PieceName, str]
    ) -> str:
        what = f"{PIECE_CASES_RU[pinned[0]][_ACC]} на {pinned[1]}"
        line = f"с линии {PIECE_CASES_RU[pinner[0]][_GEN]} на {pinner[1]}"
        if kind == "allowed":
            return f"Соперник использует связку {san}: {what} нельзя увести {line}."
        return f"Была связка {san}: {what} нельзя было увести {line}."

    def tactic_discovered(
        self, kind: TacticKind, san: str, source: tuple[PieceName, str], target: tuple[PieceName, str]
    ) -> str:
        hit = f"{PIECE_CASES_RU[source[0]][_GEN]} с {source[1]} по {PIECE_CASES_RU[target[0]][_DAT]} на {target[1]}"
        if kind == "allowed":
            return f"Соперник отвечает вскрытым нападением {san}: открывается удар {hit}."
        return f"Было вскрытое нападение {san}: открывался удар {hit}."

    def tactic_discovered_check(self, kind: TacticKind, san: str) -> str:
        return f"Соперник отвечает вскрытым шахом {san}." if kind == "allowed" else f"Был вскрытый шах {san}."

    def tactic_trapped(self, kind: TacticKind, san: str, piece: PieceName, square: str) -> str:
        what = PIECE_CASES_RU[piece][_ACC]
        if kind == "allowed":
            return f"Соперник ловит {what} на {square} ходом {san}: безопасных полей не остаётся."
        return f"Можно было поймать {what} соперника на {square} ходом {san}: безопасных полей не оставалось."

    def tactic_deflection(self, kind: TacticKind, san: str, defender: PieceName, square: str) -> str:
        whom = PIECE_CASES_RU[defender][_ACC]
        if kind == "allowed":
            yours = "вашу" if defender in _FEMININE_RU else "вашего"
            return f"Соперник отвлекает {yours} {whom} ходом {san}, и поле {square} остаётся без защиты."
        return f"Было отвлечение {san}: {whom} соперника уводило с защиты поля {square}."

    def tactic_double_check(self, kind: TacticKind, san: str) -> str:
        return f"Соперник отвечает двойным шахом {san}." if kind == "allowed" else f"Был двойной шах {san}."

    def tactic_attraction(self, kind: TacticKind, san: str, square: str, lured: PieceName) -> str:
        whom = PIECE_CASES_RU[lured][_ACC]
        if kind == "allowed":
            yours = "вашу" if lured in _FEMININE_RU else "вашего"
            return f"Соперник жертвует на {square} ({san}) и завлекает туда {yours} {whom}."
        return f"Была завлекающая жертва {san}: она выводила {whom} соперника на {square} под удар."

    def tactic_back_rank_mate(self, kind: TacticKind, san: str) -> str:
        if kind == "allowed":
            return f"Соперник ставит мат по последней горизонтали: {san}."
        return f"Был мат по последней горизонтали: {san}."

    def tactic_smothered_mate(self, kind: TacticKind, san: str) -> str:
        return f"Соперник ставит спёртый мат: {san}." if kind == "allowed" else f"Был спёртый мат: {san}."

    def tactic_intermezzo(self, kind: TacticKind, san: str, square: str) -> str:
        if kind == "allowed":
            return f"Соперник не берёт на {square} сразу: сначала промежуточный ход {san}."
        return f"Был промежуточный ход {san}: сначала он, и только потом взятие на {square}."

    def tactic_x_ray(self, kind: TacticKind, san: str, slider: tuple[PieceName, str], square: str) -> str:
        who = f"{PIECE_CASES_RU[slider[0]][0]} на {slider[1]}"
        if kind == "allowed":
            return f"Соперник берёт на {square} с рентгеном ({san}): {who} бьёт это поле сквозь вашу фигуру."
        hit = "била" if slider[0] in _FEMININE_RU else "бил"
        return f"Был рентген {san}: {who} {hit} поле {square} сквозь фигуру соперника."

    def tactic_overloaded(
        self, kind: TacticKind, san: str, guard: tuple[PieceName, str], first: str, second: str
    ) -> str:
        fem = guard[0] in _FEMININE_RU
        name = PIECE_CASES_RU[guard[0]][0]
        if kind == "allowed":
            yours, loaded, it = ("Ваша", "перегружена", "она") if fem else ("Ваш", "перегружен", "он")
            return f"{yours} {name} на {guard[1]} {loaded}: после {san} {it} не может защищать и {first}, и {second}."
        could = "могла" if fem else "мог"
        return (
            f"Был перегруженный защитник: после {san} {name} соперника на {guard[1]} не {could} защищать "
            f"и {first}, и {second}."
        )

    def threat_ignored(self, san: str, motif: str | None) -> str:
        noun = _MOTIF_NOUNS_RU.get(motif or "")
        return f"Ход не отвечает на угрозу {san} ({noun})." if noun else f"Ход не отвечает на угрозу {san}."

    def profile_header(self, player: str | None, games: int, moves: int, accuracy: float | None, acpl: int) -> str:
        who = f"Профиль игрока {player}" if player else "Профиль"
        return (
            f"{who}: {games} {ru_plural(games, _GAME_FORMS_RU)}, {moves} {ru_plural(moves, MOVE_FORMS_RU)}, "
            f"точность {_pct(accuracy)}, средняя потеря {acpl} сантипешек за ход."
        )

    def profile_errors(self, counts: dict[MoveClassification, int]) -> str:
        parts = [f"{forms[1]} — {counts.get(cls, 0)}" for cls, forms in _ERRORS_RU]
        return "Ошибки: " + ", ".join(parts) + "."

    def profile_phase(self, phase: str, moves: int, errors_count: int, accuracy: float | None) -> str:
        if moves == 0:
            return f"{_PHASES_RU[phase]}: ходов нет."
        errs = f"{errors_count} {ru_plural(errors_count, _ERROR_FORMS_RU)}"
        return f"{_PHASES_RU[phase]}: точность {_pct(accuracy)}, {errs} на {moves} {ru_plural(moves, MOVE_FORMS_RU)}."

    def profile_time(self, bucket: str, moves: int, errors_count: int) -> str:
        errs = f"{errors_count} {ru_plural(errors_count, _ERROR_FORMS_RU)}"
        return f"{_TIME_RU[bucket]}: {errs} на {moves} {ru_plural(moves, MOVE_FORMS_RU)}."

    def profile_weaknesses_title(self) -> str:
        return "Главные слабости:"

    def profile_no_weakness(self) -> str:
        return "Повторяющихся слабостей не видно (ни одна причина не встретилась дважды)."

    def profile_weakness(self, kind: str, name: str, count: int) -> str:
        n = f"{count} {ru_plural(count, _ERROR_FORMS_RU)}"
        if kind == "allowed":
            return f"Вы часто допускаете {_MOTIF_PLURAL_RU.get(name, name)}: {n}."
        if kind == "missed":
            return f"Вы часто упускаете {_MOTIF_PLURAL_RU.get(name, name)}: {n}."
        return f"Слабое место — {_DOMAINS_RU.get(name, name)}: {n}."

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

    def simple_lose_material(self, lost: dict[str, int]) -> str:
        return f"You lose {self._pieces(lost)}."

    def simple_missed_material(self, b: str) -> str:
        return f"You could have won material: {b}."

    def simple_bad_trade(self) -> str:
        return "A bad trade: you give more than you get."

    def simple_unprotected(self) -> str:
        return "One of your pieces is left unprotected."

    def simple_attacked(self) -> str:
        return "A weaker enemy piece attacks one of yours."

    def simple_missed_capture(self, b: str) -> str:
        return f"You could have taken an unprotected piece: {b}."

    def simple_safer(self, b: str) -> str:
        return f"After {b} your pieces would be safe."

    def simple_king_pawns(self) -> str:
        return "The pawns in front of your king get weaker."

    def simple_king_line(self) -> str:
        return "A line opens towards your king."

    def simple_king_attack(self) -> str:
        return "Your opponent gets an attack on your king."

    def simple_king_safer(self, b: str) -> str:
        return f"{b} keeps your king safer."

    def simple_weak_pawns(self) -> str:
        return "Your pawns get weaker."

    def simple_lose_runner(self) -> str:
        return "You lose a pawn that could have become a queen."

    def simple_allows_runner(self) -> str:
        return "Your opponent gets a pawn that can become a queen."

    def simple_activity(self, b: str) -> str:
        return f"Your pieces stand worse than after {b}."

    def typical_share(self, share: int) -> str:
        return f"At your level {share} % of players play this."

    def typical_rare(self) -> str:
        return "Players at your level almost never play this."

    def spar_hint(self) -> str:
        return "Enter moves as e4, Nf3 or e2e4; resign gives up."

    def spar_bot(self, san: str) -> str:
        return f"Regence plays {san}."

    def spar_illegal(self, move: str) -> str:
        return f"The move {move} is not possible here."

    def spar_result(self, result: str) -> str:
        return f"Game over: {result}."

    def typical_strong(self, band: int, san: str, share: int, same: bool) -> str:
        if same:
            return f"Players rated {band}+ (Lichess) also choose it most often ({share} %)."
        return f"Players rated {band}+ (Lichess) most often choose {san} ({share} %)."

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

    def tactic_hanging(self, kind: TacticKind, san: str, piece: PieceName, square: str) -> str:
        if kind == "allowed":
            return f"Your opponent wins the {piece} on {square} for nothing: {san}."
        return f"You could have won the {piece} on {square} for nothing: {san}."

    def tactic_fork(self, kind: TacticKind, san: str, piece: PieceName, targets: list[tuple[PieceName, str]]) -> str:
        hit = join_en([f"the {p} on {sq}" for p, sq in targets])
        if kind == "allowed":
            return f"Your opponent replies with a {piece} fork: {san} hits {hit}."
        return f"There was a {piece} fork: {san} hits {hit}."

    def tactic_skewer(
        self, kind: TacticKind, san: str, front: tuple[PieceName, str], back: tuple[PieceName, str]
    ) -> str:
        if kind == "allowed":
            return (
                f"Your opponent replies with the skewer {san}: once your {front[0]} on {front[1]} moves, "
                f"you lose the {back[0]} on {back[1]}."
            )
        return (
            f"There was a skewer, {san}: once the {front[0]} on {front[1]} moved, "
            f"the {back[0]} on {back[1]} could be taken."
        )

    def tactic_pin(
        self, kind: TacticKind, san: str, pinner: tuple[PieceName, str], pinned: tuple[PieceName, str]
    ) -> str:
        if kind == "allowed":
            return (
                f"Your opponent uses a pin, {san}: your {pinned[0]} on {pinned[1]} cannot leave the line of the "
                f"{pinner[0]} on {pinner[1]}."
            )
        return (
            f"There was a pin, {san}: the {pinned[0]} on {pinned[1]} could not leave the line of the "
            f"{pinner[0]} on {pinner[1]}."
        )

    def tactic_discovered(
        self, kind: TacticKind, san: str, source: tuple[PieceName, str], target: tuple[PieceName, str]
    ) -> str:
        hit = f"the {source[0]} on {source[1]}"
        if kind == "allowed":
            return (
                f"Your opponent replies with a discovered attack, {san}: {hit} now hits the {target[0]} on {target[1]}."
            )
        return f"There was a discovered attack, {san}: {hit} would hit the {target[0]} on {target[1]}."

    def tactic_discovered_check(self, kind: TacticKind, san: str) -> str:
        if kind == "allowed":
            return f"Your opponent replies with a discovered check, {san}."
        return f"There was a discovered check, {san}."

    def tactic_trapped(self, kind: TacticKind, san: str, piece: PieceName, square: str) -> str:
        if kind == "allowed":
            return f"Your opponent traps your {piece} on {square} with {san}: it has no safe square."
        return f"You could have trapped the {piece} on {square} with {san}: it had no safe square."

    def tactic_deflection(self, kind: TacticKind, san: str, defender: PieceName, square: str) -> str:
        if kind == "allowed":
            return f"Your opponent deflects your {defender} with {san}, and {square} is left unguarded."
        return f"There was a deflection, {san}: it drew the opponent's {defender} away from guarding {square}."

    def tactic_double_check(self, kind: TacticKind, san: str) -> str:
        if kind == "allowed":
            return f"Your opponent replies with a double check, {san}."
        return f"There was a double check, {san}."

    def tactic_attraction(self, kind: TacticKind, san: str, square: str, lured: PieceName) -> str:
        if kind == "allowed":
            return f"Your opponent sacrifices on {square} ({san}) to lure your {lured} there."
        return f"There was a decoy sacrifice, {san}, luring the opponent's {lured} to {square}."

    def tactic_back_rank_mate(self, kind: TacticKind, san: str) -> str:
        if kind == "allowed":
            return f"Your opponent mates on the back rank: {san}."
        return f"There was a back-rank mate: {san}."

    def tactic_smothered_mate(self, kind: TacticKind, san: str) -> str:
        if kind == "allowed":
            return f"Your opponent gives a smothered mate: {san}."
        return f"There was a smothered mate: {san}."

    def tactic_intermezzo(self, kind: TacticKind, san: str, square: str) -> str:
        if kind == "allowed":
            return f"Your opponent does not take back on {square} at once: first the intermezzo {san}."
        return f"There was an intermezzo, {san}, before taking back on {square}."

    def tactic_x_ray(self, kind: TacticKind, san: str, slider: tuple[PieceName, str], square: str) -> str:
        if kind == "allowed":
            return (
                f"Your opponent takes on {square} with an x-ray, {san}: the {slider[0]} on {slider[1]} hits that "
                "square through your piece."
            )
        return f"There was an x-ray, {san}: the {slider[0]} on {slider[1]} hit {square} through the opponent's piece."

    def tactic_overloaded(
        self, kind: TacticKind, san: str, guard: tuple[PieceName, str], first: str, second: str
    ) -> str:
        if kind == "allowed":
            return (
                f"Your {guard[0]} on {guard[1]} is overloaded: after {san} it cannot guard both {first} and {second}."
            )
        return (
            f"There was an overloaded defender: after {san} the opponent's {guard[0]} on {guard[1]} could not "
            f"guard both {first} and {second}."
        )

    def threat_ignored(self, san: str, motif: str | None) -> str:
        noun = _MOTIF_NOUNS_EN.get(motif or "")
        return f"The move ignores the threat {san} ({noun})." if noun else f"The move ignores the threat {san}."

    def profile_header(self, player: str | None, games: int, moves: int, accuracy: float | None, acpl: int) -> str:
        who = f"Profile of {player}" if player else "Profile"
        return (
            f"{who}: {games} {en_plural(games, ('game', 'games'))}, {moves} {en_plural(moves, ('move', 'moves'))}, "
            f"accuracy {_pct(accuracy)}, average loss {acpl} centipawns per move."
        )

    def profile_errors(self, counts: dict[MoveClassification, int]) -> str:
        parts = [f"{forms[1]} {counts.get(cls, 0)}" for cls, forms in _ERRORS_EN]
        return "Errors: " + ", ".join(parts) + "."

    def profile_phase(self, phase: str, moves: int, errors_count: int, accuracy: float | None) -> str:
        if moves == 0:
            return f"{_PHASES_EN[phase]}: no moves."
        errs = f"{errors_count} {en_plural(errors_count, ('error', 'errors'))}"
        return (
            f"{_PHASES_EN[phase]}: accuracy {_pct(accuracy)}, {errs} in {moves} {en_plural(moves, ('move', 'moves'))}."
        )

    def profile_time(self, bucket: str, moves: int, errors_count: int) -> str:
        return (
            f"{_TIME_EN[bucket]}: {errors_count} {en_plural(errors_count, ('error', 'errors'))} "
            f"in {moves} {en_plural(moves, ('move', 'moves'))}."
        )

    def profile_weaknesses_title(self) -> str:
        return "Main weaknesses:"

    def profile_no_weakness(self) -> str:
        return "No recurring weakness (no cause occurs twice)."

    def profile_weakness(self, kind: str, name: str, count: int) -> str:
        n = f"{count} {en_plural(count, ('error', 'errors'))}"
        if kind == "allowed":
            return f"You often allow {_MOTIF_PLURAL_EN.get(name, name)}: {n}."
        if kind == "missed":
            return f"You often miss {_MOTIF_PLURAL_EN.get(name, name)}: {n}."
        return f"Weak spot: {_DOMAINS_EN.get(name, name)}, {n}."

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
