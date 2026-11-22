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
    TablebaseVerdict,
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
    "TablebaseVerdict",
    "__version__",
    "available_profiles",
    "find_engine_binary",
    "load_profile",
]
