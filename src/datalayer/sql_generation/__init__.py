"""sql_generation — Question answering over the confirmed semantic layer.

Public API
----------
``QuestionAgent``     — orchestrates the full question-answering pipeline.
``ResultFormatter``   — formats AggregateResult objects into display strings.
``collect_pii_columns`` — returns PII-flagged column names from layer/ledger.
``CannotCompile``     — raised when a QueryPlan cannot be converted to SQL.
``compile_sql``       — compiles a QueryPlan into an aggregate SQL string.
``AnswerResult``      — dataclass returned by the base-mode agent.
``QueryPlan``         — semantic query plan (metric + dimensions).
``HeuristicPlanner``  — keyword-based planner (no LLM).
``LLMPlanner``        — LLM-backed SQL planner (integrated mode).
``Planner``           — protocol / structural type for custom planners.
"""

from datalayer.sql_generation.agent import QuestionAgent
from datalayer.sql_generation.compiler import CannotCompile, compile_sql
from datalayer.sql_generation.formatter import ResultFormatter
from datalayer.sql_generation.llm_planner import LLMPlanner
from datalayer.sql_generation.models import AnswerResult, QueryPlan
from datalayer.sql_generation.planner import HeuristicPlanner, Planner
from datalayer.sql_generation.privacy_filter import collect_pii_columns

__all__ = [
    "QuestionAgent",
    "ResultFormatter",
    "collect_pii_columns",
    "CannotCompile",
    "compile_sql",
    "AnswerResult",
    "QueryPlan",
    "HeuristicPlanner",
    "LLMPlanner",
    "Planner",
]
