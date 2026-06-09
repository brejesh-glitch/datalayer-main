"""models.py — Core data models for the Question Agent pipeline.

These are simple, immutable dataclasses that flow through the pipeline.
They carry no business logic — they are plain data containers.

Design rationale
----------------
* ``frozen=True`` makes instances hashable and prevents accidental mutation
  after creation, which is important in a pipeline where multiple stages read
  the same object.
* Both dataclasses live here (not in ``agent.py``) so they can be imported by
  the planner, compiler, and tests without creating circular dependencies.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from datalayer.sql_generation.semantic.models import Dimension, Metric


@dataclass(frozen=True)
class QueryPlan:
    """A semantic query expressed over the confirmed semantic layer.

    A ``QueryPlan`` is a structured *intent* — not raw SQL.  The
    ``compiler.compile_sql`` function converts it into a SQL string; the
    agent executes that SQL and enforces privacy rules.

    Attributes:
        aggregation:  The aggregation to apply — one of ``"sum"``,
                      ``"avg"``, or ``"count"``.
        root_entity:  The primary entity (database table) to aggregate over.
                      For count plans this is the entity being counted.
        measure:      The ``Metric`` to aggregate (``None`` for count plans).
        dimensions:   Zero or more ``Dimension`` objects to group by.  An
                      empty list means the aggregation is computed globally
                      (no GROUP BY clause).
    """

    aggregation: str                         # "sum" | "avg" | "count"
    root_entity: str                         # e.g. "sales"
    measure: Metric | None                   # None for count plans
    dimensions: list[Dimension] = field(default_factory=list)


@dataclass(frozen=True)
class AnswerResult:
    """The result of a base-mode (heuristic) question-answering interaction.

    In integrated (LLM) mode the agent returns a plain string.  In base mode
    it returns this dataclass so callers can access the raw data alongside
    the formatted answer.

    Attributes:
        question:    The original natural-language question.
        refused:     ``True`` if the agent could not or would not answer.
        reason:      Human-readable explanation for a refusal (``None`` when
                     the query succeeded).
        sql:         The compiled SQL string (``None`` on refusal).
        columns:     Ordered list of column names in the result set.
        rows:        List of row tuples matching *columns*.
        confidence:  Minimum field-confidence score across all plan fields.
                     ``1.0`` when no confidence data is available.
        provenance:  List of ``"entity.field"`` strings describing which
                     semantic layer fields contributed to the answer.
    """

    question: str
    refused: bool = False
    reason: str | None = None
    sql: str | None = None
    columns: list[str] = field(default_factory=list)
    rows: list[tuple[object, ...]] = field(default_factory=list)
    confidence: float = 0.0
    provenance: list[str] = field(default_factory=list)
