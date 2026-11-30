"""Coaching phrases in each supported language (ARCHITECTURE §7).

`CoachInterpreter` decides *what* to say (classification, root causes, which feature changed); a `CoachTexts`
implementation decides *how* to say it. English is the reference language and the default; Ukrainian says the same
things. Moves (`b` best, `p` played) are SAN strings; piece counts are by piece type (`queens`, `rooks`, `bishops`,
`knights`, `pawns`). The Ukrainian chess terms follow the platform's Ukrainian catalog (тура, лінійний удар, зв’язка).
"""

from __future__ import annotations

from typing import Literal, Protocol

from .schemas import MoveClassification, TablebaseWdl

Language = Literal["en", "uk"]
LANGUAGES: tuple[Language, ...] = ("en", "uk")
PawnWeakness = Literal["isolated_pawns", "doubled_pawns", "backward_pawns"]
# Tactics (M16): whether the played move allowed the motif or the best move had it; piece names by type.
TacticKind = Literal["allowed", "missed"]
PieceName = Literal["king", "queen", "rook", "bishop", "knight", "pawn", "piece"]

# --------------------------------------------------------------------------- Ukrainian helpers
# Accusative forms (one / few / many) for "ви втрачаєте ..." and "забирає ...".
PIECE_FORMS_UK: dict[str, tuple[str, str, str]] = {
    "queens": ("ферзя", "ферзі", "ферзів"),
    "rooks": ("туру", "тури", "тур"),
    "bishops": ("слона", "слони", "слонів"),
    "knights": ("коня", "коні", "коней"),
    "pawns": ("пішака", "пішаки", "пішаків"),
}
MOVE_FORMS_UK = ("хід", "ходи", "ходів")
# One piece in the cases the tactic phrases need: nominative, genitive, dative (also the locative after "по"),
# accusative, instrumental.
PIECE_CASES_UK: dict[PieceName, tuple[str, str, str, str, str]] = {
    "king": ("король", "короля", "королю", "короля", "королем"),
    "queen": ("ферзь", "ферзя", "ферзю", "ферзя", "ферзем"),
    "rook": ("тура", "тури", "турі", "туру", "турою"),
    "bishop": ("слон", "слона", "слону", "слона", "слоном"),
    "knight": ("кінь", "коня", "коню", "коня", "конем"),
    "pawn": ("пішак", "пішака", "пішаку", "пішака", "пішаком"),
    "piece": ("фігура", "фігури", "фігурі", "фігуру", "фігурою"),
}
_GEN, _DAT, _ACC, _INS = 1, 2, 3, 4
_FEMININE_UK: frozenset[PieceName] = frozenset({"rook", "piece"})
# A material amount ("на 2 пішаки менше"): the nominative-like forms, unlike the accusative of a lost pawn.
PAWN_FORMS_UK = ("пішак", "пішаки", "пішаків")


def uk_plural(n: int, forms: tuple[str, str, str]) -> str:
    """Ukrainian plural form for ``n``: (1 хід, 2 ходи, 5 ходів)."""
    n = abs(n)
    if n % 10 == 1 and n % 100 != 11:
        return forms[0]
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return forms[1]
    return forms[2]


def uk_count(n: int, forms: tuple[str, str, str]) -> str:
    """``"ферзя"`` for 1, ``"2 тури"``, ``"5 пішаків"``."""
    return forms[0] if n == 1 else f"{n} {uk_plural(n, forms)}"


def join_uk(items: list[str]) -> str:
    """``["ферзя", "коня", "пішака"]`` -> ``"ферзя, коня і пішака"``."""
    if len(items) <= 1:
        return "".join(items)
    return f"{', '.join(items[:-1])} і {items[-1]}"


def format_pawns_uk(cp: int) -> str:
    """Centipawns as pawns with a decimal comma (a fraction takes the genitive): 812 -> ``"8,1 пішака"``."""
    return f"{cp / 100:.1f}".replace(".", ",") + " пішака"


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
_MOTIF_NOUNS_UK: dict[str, str] = {
    "hanging_piece": "взяття незахищеної фігури",
    "fork": "вилка",
    "pin": "зв’язка",
    "deflection": "відволікання",
    "trapped_piece": "ловля фігури",
    "skewer": "лінійний удар",
    "discovered_attack": "відкритий напад",
    "discovered_check": "відкритий шах",
    "double_check": "подвійний шах",
    "attraction": "заманювання",
    "back_rank_mate": "мат на останній горизонталі",
    "smothered_mate": "спертий мат",
    "intermezzo": "проміжний хід",
    "x_ray": "рентген",
    "overloaded_defender": "перевантаження захисника",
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
_MOTIF_PLURAL_UK: dict[str, str] = {
    "hanging_piece": "втрату незахищених фігур",
    "fork": "вилки",
    "pin": "зв’язки",
    "skewer": "лінійні удари",
    "discovered_attack": "відкриті напади",
    "discovered_check": "відкриті шахи",
    "double_check": "подвійні шахи",
    "removal_of_defender": "знищення захисника",
    "deflection": "відволікання",
    "attraction": "заманювання",
    "trapped_piece": "ловлю фігур",
    "mate": "мати",
    "back_rank_mate": "мати на останній горизонталі",
    "smothered_mate": "сперті мати",
    "intermezzo": "проміжні ходи",
    "x_ray": "удари рентгеном",
    "overloaded_defender": "перевантаження захисників",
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
_DOMAINS_UK: dict[str, str] = {
    "material": "матеріал",
    "psqt": "розстановка фігур",
    "pawn_structure": "пішакова структура",
    "mobility": "рухливість фігур",
    "king_safety": "безпека короля",
    "threats": "загрози",
    "space_and_outposts": "простір і форпости",
    "tempo": "темп",
    "mate": "мати",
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
_PHASES_UK = {"opening": "Дебют", "middlegame": "Мітельшпіль", "endgame": "Ендшпіль"}
_PHASES_EN = {"opening": "Opening", "middlegame": "Middlegame", "endgame": "Endgame"}
_RANGE = chr(0x2013)  # en dash between the numbers of a range
_TIME_UK = {
    "fast": "Швидкі ходи (менше 10 с)",
    "normal": f"Ходи за 10{_RANGE}60 с",
    "slow": "Довгі ходи (понад 60 с)",
}
_TIME_EN = {"fast": "Fast moves (under 10 s)", "normal": f"Moves of 10{_RANGE}60 s", "slow": "Long moves (over 60 s)"}
_ERROR_FORMS_UK = ("помилка", "помилки", "помилок")
_GAME_FORMS_UK = ("партія", "партії", "партій")


def _pct(value: float | None) -> str:
    return "—" if value is None else f"{value:.0f} %"


# --------------------------------------------------------------------------- Ukrainian
CLASSIFICATION_UK: dict[MoveClassification, str] = {
    MoveClassification.BEST: "найкращий хід",
    MoveClassification.EXCELLENT: "чудовий хід",
    MoveClassification.GOOD: "добрий хід",
    MoveClassification.INACCURACY: "неточність",
    MoveClassification.MISTAKE: "помилка",
    MoveClassification.BLUNDER: "груба помилка",
}
_WEAKNESS_UK: dict[PawnWeakness, str] = {
    "isolated_pawns": "ізольованого пішака",
    "doubled_pawns": "здвоєних пішаків",
    "backward_pawns": "відсталого пішака",
}
_ERRORS_UK: tuple[tuple[MoveClassification, tuple[str, str, str]], ...] = (
    (MoveClassification.BLUNDER, ("груба помилка", "грубі помилки", "грубих помилок")),
    (MoveClassification.MISTAKE, ("помилка", "помилки", "помилок")),
    (MoveClassification.INACCURACY, ("неточність", "неточності", "неточностей")),
)


FIFTY_MOVE_RULE_UK = "за правилом 50 ходів"
_TB_RESULT_UK: dict[TablebaseWdl, str] = {
    "win": "позиція виграна",
    "cursed_win": f"це нічия {FIFTY_MOVE_RULE_UK} (виграш не встигнути реалізувати)",
    "draw": "це нічия",
    "blessed_loss": f"це нічия {FIFTY_MOVE_RULE_UK} (програш не встигнуть реалізувати)",
    "loss": "позиція програна за будь-якого ходу",
}
_TB_AFTER_UK: dict[TablebaseWdl, str] = {
    "win": "позиція виграна",
    "cursed_win": f"виграш уже не встигнути реалізувати: нічия {FIFTY_MOVE_RULE_UK}",
    "draw": "нічия",
    "blessed_loss": "позиція програна, і рятує лише правило 50 ходів: нічия",
    "loss": "програш",
}


class UkrainianTexts:
    def _pieces(self, counts: dict[str, int]) -> str:
        return join_uk([uk_count(n, PIECE_FORMS_UK[k]) for k, n in counts.items()])

    def _pawns(self, n: int) -> str:
        return f"{n} {uk_plural(n, PAWN_FORMS_UK)}"

    def material_bishop_pair(self, b: str, p: str) -> str:
        return f"{p} позбавляє вас переваги двох слонів, яку зберігає {b}."

    def material_worse_trades(self, b: str, p: str) -> str:
        return f"Розміни після {p} менш вигідні для вас, ніж після {b}."

    def material_missed_win(self, b: str, p: str, pawns: int) -> str:
        return f"{p} упускає виграш матеріалу: після {b} ви були б у плюсі ще приблизно на {self._pawns(pawns)}."

    def material_bad_trade(self, b: str, p: str, given: dict[str, int], got: dict[str, int], pawns: int) -> str:
        return (
            f"{p} веде до невигідного розміну: ви віддаєте {self._pieces(given)} за {self._pieces(got)} — "
            f"загалом приблизно на {self._pawns(pawns)} менше, ніж після {b}."
        )

    def material_loss(self, b: str, p: str, lost: dict[str, int]) -> str:
        return f"Після {p} і форсованого продовження ви втрачаєте {self._pieces(lost)}; хід {b} цього уникає."

    def missed_mate(self, n: int, line: list[str]) -> str:
        return f"Ви пропустили форсований мат у {n} {uk_plural(n, MOVE_FORMS_UK)}: {' '.join(line)}."

    def allows_mate(self, p: str, n: int, line: list[str]) -> str:
        return f"Після {p} суперник ставить мат у {n} {uk_plural(n, MOVE_FORMS_UK)}: {' '.join(line)}."

    def threats_hanging(self, p: str, n: int) -> str:
        return f"Після {p} у вас незахищених фігур під ударом: {n}."

    def threats_attacked_by_cheaper(self, p: str) -> str:
        return f"Після {p} ваші фігури потрапляють під удар дешевших фігур суперника."

    def threats_missed_hanging(self, b: str, p: str) -> str:
        return f"{b} використав би незахищені фігури суперника, а після {p} він встигає їх укріпити."

    def threats_generic(self, b: str, p: str) -> str:
        return f"{p} дає суперникові більше загроз, ніж {b}."

    def king_shield(self, p: str) -> str:
        return f"{p} послаблює пішакове прикриття вашого короля."

    def king_open_files(self, p: str) -> str:
        return f"{p} відкриває лінії перед вашим королем."

    def king_pressure(self, p: str, attackers: int) -> str:
        return f"Після {p} фігури суперника посилюють тиск на вашого короля (атакувальних фігур: {attackers})."

    def king_less_pressure(self, b: str, p: str) -> str:
        return f"{p} послаблює тиск на короля суперника, який зберігає {b}."

    def king_generic(self, b: str, p: str) -> str:
        return f"Після {p} ваш король у меншій безпеці, ніж після {b}."

    def pawn_weakness(self, p: str, weakness: PawnWeakness) -> str:
        return f"{p} створює у вашому таборі {_WEAKNESS_UK[weakness]}."

    def pawn_lost_passer(self, b: str, p: str) -> str:
        return f"{p} втрачає прохідного пішака, якого зберігає {b}."

    def pawn_allows_passer(self, p: str) -> str:
        return f"{p} дозволяє суперникові отримати прохідного пішака."

    def pawn_chain(self, p: str) -> str:
        return f"{p} послаблює ваш пішаковий ланцюг."

    def pawn_generic(self, b: str, p: str) -> str:
        return f"Після {p} ваша пішакова структура гірша, ніж після {b}."

    def mobility_cramped(self, b: str, p: str, squares: int) -> str:
        return f"{p} сковує ваші фігури: доступних полів на {squares} менше, ніж після {b}."

    def mobility_opponent(self, b: str, p: str) -> str:
        return f"{p} дає фігурам суперника більше свободи, ніж {b}."

    def outpost(self, b: str, p: str) -> str:
        return f"{b} займає сильний форпост, а {p} — ні."

    def rook_open_file(self, b: str, p: str) -> str:
        return f"{b} виводить туру на відкриту лінію, а після {p} вона лишається пасивною."

    def space(self, p: str) -> str:
        return f"{p} поступається суперникові простором у центрі."

    def activity_generic(self, b: str, p: str) -> str:
        return f"{p} поступається ходу {b} в активності й просторі."

    def generic(self, b: str, p: str) -> str:
        return f"{p} погіршує розстановку фігур і пішаків порівняно з {b}."

    def simple_lose_material(self, lost: dict[str, int]) -> str:
        return f"Ви втрачаєте {self._pieces(lost)}."

    def simple_missed_material(self, b: str) -> str:
        return f"Можна було виграти матеріал: {b}."

    def simple_bad_trade(self) -> str:
        return "Розмін невигідний: ви віддаєте більше, ніж отримуєте."

    def simple_unprotected(self) -> str:
        return "Ваша фігура лишилася без захисту."

    def simple_attacked(self) -> str:
        return "Вашу фігуру атакує слабша фігура суперника."

    def simple_missed_capture(self, b: str) -> str:
        return f"Можна було забрати фігуру без захисту: {b}."

    def simple_safer(self, b: str) -> str:
        return f"Після {b} ваші фігури були б у безпеці."

    def simple_king_pawns(self) -> str:
        return "Пішаки перед вашим королем стали слабшими."

    def simple_king_line(self) -> str:
        return "Перед вашим королем відкрилася лінія для атаки."

    def simple_king_attack(self) -> str:
        return "Суперник отримує атаку на вашого короля."

    def simple_king_safer(self, b: str) -> str:
        return f"Хід {b} краще захищає вашого короля."

    def simple_weak_pawns(self) -> str:
        return "Ваші пішаки стали слабшими."

    def simple_lose_runner(self) -> str:
        return "Ви втрачаєте пішака, який міг дійти до ферзя."

    def simple_allows_runner(self) -> str:
        return "У суперника з’являється пішак, який може дійти до ферзя."

    def simple_activity(self, b: str) -> str:
        return f"Ваші фігури стоять гірше, ніж після {b}."

    def typical_share(self, share: int) -> str:
        return f"Так грають {share} % гравців вашого рівня."

    def typical_rare(self) -> str:
        return "Гравці вашого рівня так майже не грають."

    def spar_hint(self) -> str:
        return "Вводьте ходи як e4, Nf3 або e2e4; resign — здатися."

    def spar_bot(self, san: str) -> str:
        return f"Regence відповідає: {san}."

    def spar_illegal(self, move: str) -> str:
        return f"Хід {move} неможливий у цій позиції."

    def spar_result(self, result: str) -> str:
        return f"Партію завершено: {result}."

    def typical_strong(self, band: int, san: str, share: int, same: bool) -> str:
        if same:
            return f"Гравці від {band} (Lichess) теж найчастіше обирають цей хід ({share} %)."
        return f"Гравці від {band} (Lichess) найчастіше обирають {san} ({share} %)."

    def tablebase_insight(self, p: str, b: str, played: TablebaseWdl, was_won: bool) -> str:
        before, kept = ("виграна", "виграш") if was_won else ("нічийна", "нічию")
        return f"За таблицями Syzygy позиція була {before}, а після {p} — {_TB_AFTER_UK[played]}. {b} зберігав {kept}."

    def summary_best_tablebase(self, p: str, wdl: TablebaseWdl) -> str:
        return f"{p} — найкращий хід: за таблицями Syzygy {_TB_RESULT_UK[wdl]}."

    def summary_best(self, p: str) -> str:
        return f"{p} — найкращий хід."

    def summary_best_mate(self, p: str, n: int) -> str:
        return f"{p} — найкращий хід: він веде до мату в {n} {uk_plural(n, MOVE_FORMS_UK)}."

    def summary_head_mate(self, p: str, cls: MoveClassification) -> str:
        return f"{p} — {CLASSIFICATION_UK[cls]}."

    def summary_head(self, p: str, cls: MoveClassification, delta_cp: int, b: str) -> str:
        return f"{p} — {CLASSIFICATION_UK[cls]}: на {format_pawns_uk(delta_cp)} слабше, ніж {b}."

    def summary_fallback(self, b: str) -> str:
        return f"Хід {b} зберігає кращу позицію."

    def tactic_hanging(self, kind: TacticKind, san: str, piece: PieceName, square: str) -> str:
        what = f"{PIECE_CASES_UK[piece][_ACC]} на {square} без розміну: {san}."
        return f"Суперник забирає {what}" if kind == "allowed" else f"Можна було забрати {what}"

    def tactic_fork(self, kind: TacticKind, san: str, piece: PieceName, targets: list[tuple[PieceName, str]]) -> str:
        hit = join_uk([f"{PIECE_CASES_UK[p][_DAT]} на {sq}" for p, sq in targets])
        by = PIECE_CASES_UK[piece][_INS]
        if kind == "allowed":
            return f"Суперник відповідає вилкою {by}: {san} б’є одразу по {hit}."
        return f"Була вилка {by}: {san} з ударом одразу по {hit}."

    def tactic_skewer(
        self, kind: TacticKind, san: str, front: tuple[PieceName, str], back: tuple[PieceName, str]
    ) -> str:
        away = f"після відходу {PIECE_CASES_UK[front[0]][_GEN]} з {front[1]}"
        lost = f"{PIECE_CASES_UK[back[0]][_ACC]} на {back[1]}"
        if kind == "allowed":
            return f"Суперник відповідає лінійним ударом {san}: {away} ви втрачаєте {lost}."
        return f"Був лінійний удар {san}: {away} можна було забрати {lost}."

    def tactic_pin(
        self, kind: TacticKind, san: str, pinner: tuple[PieceName, str], pinned: tuple[PieceName, str]
    ) -> str:
        what = f"{PIECE_CASES_UK[pinned[0]][_ACC]} на {pinned[1]}"
        line = f"з лінії {PIECE_CASES_UK[pinner[0]][_GEN]} на {pinner[1]}"
        if kind == "allowed":
            return f"Суперник використовує зв’язку {san}: {what} не можна відвести {line}."
        return f"Була зв’язка {san}: {what} не можна було відвести {line}."

    def tactic_discovered(
        self, kind: TacticKind, san: str, source: tuple[PieceName, str], target: tuple[PieceName, str]
    ) -> str:
        hit = f"{PIECE_CASES_UK[source[0]][_GEN]} з {source[1]} по {PIECE_CASES_UK[target[0]][_DAT]} на {target[1]}"
        if kind == "allowed":
            return f"Суперник відповідає відкритим нападом {san}: відкривається удар {hit}."
        return f"Був відкритий напад {san}: відкривався удар {hit}."

    def tactic_discovered_check(self, kind: TacticKind, san: str) -> str:
        return f"Суперник відповідає відкритим шахом {san}." if kind == "allowed" else f"Був відкритий шах {san}."

    def tactic_trapped(self, kind: TacticKind, san: str, piece: PieceName, square: str) -> str:
        what = PIECE_CASES_UK[piece][_ACC]
        if kind == "allowed":
            return f"Суперник ловить {what} на {square} ходом {san}: безпечних полів не лишається."
        return f"Можна було впіймати {what} суперника на {square} ходом {san}: безпечних полів не лишалося."

    def tactic_deflection(self, kind: TacticKind, san: str, defender: PieceName, square: str) -> str:
        whom = PIECE_CASES_UK[defender][_ACC]
        if kind == "allowed":
            yours = "вашу" if defender in _FEMININE_UK else "вашого"
            return f"Суперник відволікає {yours} {whom} ходом {san}, і поле {square} лишається без захисту."
        return f"Було відволікання {san}: воно відводило {whom} суперника від захисту поля {square}."

    def tactic_double_check(self, kind: TacticKind, san: str) -> str:
        return f"Суперник відповідає подвійним шахом {san}." if kind == "allowed" else f"Був подвійний шах {san}."

    def tactic_attraction(self, kind: TacticKind, san: str, square: str, lured: PieceName) -> str:
        whom = PIECE_CASES_UK[lured][_ACC]
        if kind == "allowed":
            yours = "вашу" if lured in _FEMININE_UK else "вашого"
            return f"Суперник жертвує на {square} ({san}) і заманює туди {yours} {whom}."
        return f"Була заманювальна жертва {san}: вона виводила {whom} суперника на {square} під удар."

    def tactic_back_rank_mate(self, kind: TacticKind, san: str) -> str:
        if kind == "allowed":
            return f"Суперник ставить мат на останній горизонталі: {san}."
        return f"Був мат на останній горизонталі: {san}."

    def tactic_smothered_mate(self, kind: TacticKind, san: str) -> str:
        return f"Суперник ставить спертий мат: {san}." if kind == "allowed" else f"Був спертий мат: {san}."

    def tactic_intermezzo(self, kind: TacticKind, san: str, square: str) -> str:
        if kind == "allowed":
            return f"Суперник не б’є на {square} одразу: спершу проміжний хід {san}."
        return f"Був проміжний хід {san}: спершу він, і лише потім взяття на {square}."

    def tactic_x_ray(self, kind: TacticKind, san: str, slider: tuple[PieceName, str], square: str) -> str:
        who = f"{PIECE_CASES_UK[slider[0]][0]} на {slider[1]}"
        if kind == "allowed":
            return f"Суперник б’є на {square} з рентгеном ({san}): {who} б’є це поле крізь вашу фігуру."
        hit = "била" if slider[0] in _FEMININE_UK else "бив"
        return f"Був рентген {san}: {who} {hit} поле {square} крізь фігуру суперника."

    def tactic_overloaded(
        self, kind: TacticKind, san: str, guard: tuple[PieceName, str], first: str, second: str
    ) -> str:
        fem = guard[0] in _FEMININE_UK
        name = PIECE_CASES_UK[guard[0]][0]
        if kind == "allowed":
            yours, loaded, it = ("Ваша", "перевантажена", "вона") if fem else ("Ваш", "перевантажений", "він")
            return f"{yours} {name} на {guard[1]} {loaded}: після {san} {it} не може захищати і {first}, і {second}."
        could = "могла" if fem else "міг"
        return (
            f"Був перевантажений захисник: після {san} {name} суперника на {guard[1]} не {could} захищати "
            f"і {first}, і {second}."
        )

    def threat_ignored(self, san: str, motif: str | None) -> str:
        noun = _MOTIF_NOUNS_UK.get(motif or "")
        return f"Хід не відповідає на загрозу {san} ({noun})." if noun else f"Хід не відповідає на загрозу {san}."

    def profile_header(self, player: str | None, games: int, moves: int, accuracy: float | None, acpl: int) -> str:
        who = f"Профіль гравця {player}" if player else "Профіль"
        return (
            f"{who}: {games} {uk_plural(games, _GAME_FORMS_UK)}, {moves} {uk_plural(moves, MOVE_FORMS_UK)}, "
            f"точність {_pct(accuracy)}, середня втрата {acpl} сантипішаків за хід."
        )

    def profile_errors(self, counts: dict[MoveClassification, int]) -> str:
        parts = [f"{forms[1]} — {counts.get(cls, 0)}" for cls, forms in _ERRORS_UK]
        return "Помилки: " + ", ".join(parts) + "."

    def profile_phase(self, phase: str, moves: int, errors_count: int, accuracy: float | None) -> str:
        if moves == 0:
            return f"{_PHASES_UK[phase]}: ходів немає."
        errs = f"{errors_count} {uk_plural(errors_count, _ERROR_FORMS_UK)}"
        return f"{_PHASES_UK[phase]}: точність {_pct(accuracy)}, {errs} на {moves} {uk_plural(moves, MOVE_FORMS_UK)}."

    def profile_time(self, bucket: str, moves: int, errors_count: int) -> str:
        errs = f"{errors_count} {uk_plural(errors_count, _ERROR_FORMS_UK)}"
        return f"{_TIME_UK[bucket]}: {errs} на {moves} {uk_plural(moves, MOVE_FORMS_UK)}."

    def profile_weaknesses_title(self) -> str:
        return "Головні слабкості:"

    def profile_no_weakness(self) -> str:
        return "Повторюваних слабкостей не видно (жодна причина не трапилася двічі)."

    def profile_weakness(self, kind: str, name: str, count: int) -> str:
        n = f"{count} {uk_plural(count, _ERROR_FORMS_UK)}"
        if kind == "allowed":
            return f"Ви часто допускаєте {_MOTIF_PLURAL_UK.get(name, name)}: {n}."
        if kind == "missed":
            return f"Ви часто пропускаєте {_MOTIF_PLURAL_UK.get(name, name)}: {n}."
        return f"Слабке місце — {_DOMAINS_UK.get(name, name)}: {n}."

    def side_name(self, side: Literal["white", "black"]) -> str:
        return "Білі" if side == "white" else "Чорні"

    def report_side(self, side: Literal["white", "black"], accuracy: int, errors: dict[MoveClassification, int]) -> str:
        named = [f"{errors[c]} {uk_plural(errors[c], forms)}" for c, forms in _ERRORS_UK if errors.get(c)]
        tail = ", ".join(named) if named else "без помилок"
        return f"{self.side_name(side)}: точність {accuracy} %, {tail}."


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
    if language == "en":
        return EnglishTexts()
    if language == "uk":
        return UkrainianTexts()
    raise ValueError(f"unsupported language {language!r}; supported: {', '.join(LANGUAGES)}")
