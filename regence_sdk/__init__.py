"""Regence SDK: async orchestration, coaching and stylized bots for regence_engine."""

from .bot_selector import BotSelector, available_profiles, load_profile
from .coach_interpreter import CoachInterpreter
from .engine_client import (
    EngineClient,
    EngineCommandError,
    EngineError,
    EngineNotFoundError,
    find_engine_binary,
)
from .pgn import CoachedGame, PgnError, PgnGame, PgnMove, coach_game, parse_pgn, replay_game, write_pgn
from .schemas import (
    TERM_NAMES,
    Analysis,
    AnalyzeMoveResult,
    BestMove,
    BotDecision,
    BotProfile,
    Candidate,
    CoachingInsight,
    Complexity,
    DeltaTrace,
    EngineExplain,
    EvalTrace,
    MoveClassification,
    MoveExplanation,
    PerftResult,
    PersonalityEcho,
    ReplayPly,
    ReplayResult,
)

__version__ = "0.1.1"

__all__ = [
    "TERM_NAMES",
    "Analysis",
    "AnalyzeMoveResult",
    "BestMove",
    "BotDecision",
    "BotProfile",
    "BotSelector",
    "Candidate",
    "CoachInterpreter",
    "CoachedGame",
    "CoachingInsight",
    "Complexity",
    "DeltaTrace",
    "EngineClient",
    "EngineCommandError",
    "EngineError",
    "EngineExplain",
    "EngineNotFoundError",
    "EvalTrace",
    "MoveClassification",
    "MoveExplanation",
    "PerftResult",
    "PersonalityEcho",
    "PgnError",
    "PgnGame",
    "PgnMove",
    "ReplayPly",
    "ReplayResult",
    "__version__",
    "available_profiles",
    "coach_game",
    "find_engine_binary",
    "load_profile",
    "parse_pgn",
    "replay_game",
    "write_pgn",
]
