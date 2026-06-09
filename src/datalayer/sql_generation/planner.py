"""planner.py — Question-to-SQL planners for the Question Agent.

This module provides two planners:

``HeuristicPlanner`` (base mode)
    A simple keyword-based planner that maps common words in the question
    (``"amount"``, ``"order"``, ``"status"``, etc.) to entities and metrics
    defined in the ``SemanticLayer``.  Requires no LLM call and no API key.
    Used in unit tests and as a fallback when no LLM client is configured.

``LLMPlanner`` (integrated mode)
    Uses an injected ``llm_client`` callable to translate a free-form question
    into a SQL string.  Reads the data dictionary (``dictionary.md``) and
    ledger claims (``ledger.json``) from disk to provide schema context to
    the LLM.  Returns raw SQL — a sibling class in ``llm_planner.py`` returns
    a structured ``QueryPlan`` instead.

Note on naming
--------------
There are two classes named ``LLMPlanner`` in the codebase:
* **This file** (``planner.py``) — generates raw SQL, used by the integrated
  pipeline inside ``QuestionAgent``.
* ``llm_planner.py`` — generates a structured ``QueryPlan``, used in the
  base-mode pipeline when a ``SemanticLayer`` is available.

The alias ``QueryPlanner = LLMPlanner`` at the bottom is kept for backward
compatibility with any external code that imported the old name.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Protocol

from datalayer.metadata_setup.ledger.store import LedgerStore
from datalayer.sql_generation.models import QueryPlan
from datalayer.sql_generation.semantic.models import SemanticLayer
from datalayer.prompts import PLANNER_SYSTEM_PROMPT

_log = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Planner protocol
# ---------------------------------------------------------------------------

class Planner(Protocol):
    """Structural type (Protocol) that any planner must satisfy.

    A planner converts a natural-language *question* into a ``QueryPlan``.
    Returning ``None`` signals that the question cannot be mapped — the agent
    will refuse to answer rather than guess.
    """

    def plan(self, question: str, layer: SemanticLayer) -> QueryPlan | None:
        ...


# ---------------------------------------------------------------------------
# HeuristicPlanner — keyword-based, no LLM
# ---------------------------------------------------------------------------

class HeuristicPlanner:
    """Keyword-based planner for the base/heuristic operating mode.

    Scans the question for well-known words (``"amount"``, ``"price"``,
    ``"order"``, ``"sale"``, ``"status"``) and maps them to aggregation types,
    root entities, and dimensions in the semantic layer.

    Limitations
    -----------
    This planner is intentionally simple — it handles demo and test cases.
    For production use, replace it with ``LLMPlanner`` (integrated mode) or
    the ``llm_planner.LLMPlanner`` (semantic-layer mode).
    """

    def plan(self, question: str, layer: SemanticLayer) -> QueryPlan | None:
        """Map *question* to a ``QueryPlan`` using keyword heuristics.

        Args:
            question: The user's natural-language question.
            layer:    The confirmed semantic layer (provides metrics/dimensions).

        Returns:
            A ``QueryPlan`` if the question can be mapped, or ``None`` if no
            mapping is found (the agent will refuse the question).
        """
        q = question.lower()

        # --- Detect aggregation type ----------------------------------------
        # Default to COUNT; switch to SUM if financial keywords are present.
        metric = None
        agg = "count"
        if "amount" in q or "price" in q:
            agg = "sum"
            # Look for a metric whose name contains "amount" or "price"
            for m in layer.metrics:
                if "amount" in m.name.lower() or "price" in m.name.lower():
                    metric = m
                    break

        # --- Detect root entity from metric or fallback keywords ------------
        root_entity = metric.entity if metric else None
        if not root_entity:
            if "order" in q:
                root_entity = "orders"
            elif "sale" in q:
                root_entity = "sales"
            elif "employee" in q:
                root_entity = "employees"
            else:
                # Cannot determine root entity — refuse
                return None

        # --- Detect GROUP BY dimensions from keywords -----------------------
        dimensions = []
        if "status" in q:
            for d in layer.dimensions:
                if "status" in d.name.lower():
                    dimensions.append(d)

        return QueryPlan(
            aggregation=agg,
            root_entity=root_entity,
            measure=metric,
            dimensions=dimensions,
        )


# ---------------------------------------------------------------------------
# SQL cleaning utility
# ---------------------------------------------------------------------------

def _clean_sql(sql: str) -> str:
    """Strip markdown code fences, surrounding quotes, and JSON wrappers from *sql*.

    LLMs sometimes wrap their SQL output in Markdown code blocks (````sql``),
    quote characters, or even JSON objects.  This function normalises those
    responses to a bare SQL string.

    Args:
        sql: The raw string returned by the LLM.

    Returns:
        A clean SQL string with no surrounding decorations.
    """
    # Unescape common JSON/markdown escapes (like literal \n or escaped quotes)
    sql = sql.replace("\\n", "\n").replace("\\t", "\t").replace('\\"', '"').replace("\\'", "'").replace("\\`", "`")
    sql = sql.strip()

    # Remove Markdown code fences (```sql ... ``` or ``` ... ```)
    if sql.startswith("```"):
        lines = sql.splitlines()
        if lines[0].startswith("```"):
            lines = lines[1:]          # drop the opening ``` line
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]         # drop the closing ``` line
        sql = "\n".join(lines).strip()

    # Strip surrounding quote / backtick characters iteratively
    # (some models add multiple layers of quoting)
    changed = True
    while changed:
        changed = False
        sql_stripped = sql.strip()
        if len(sql_stripped) >= 2:
            first = sql_stripped[0]
            last = sql_stripped[-1]
            if first == last and first in ('"', "'", "`"):
                sql_stripped = sql_stripped[1:-1]
                changed = True
        sql = sql_stripped

    # Unwrap JSON if the LLM returned {"sql": "..."} or ["SELECT ..."]
    if sql.startswith("{") or sql.startswith("["):
        import json
        try:
            data = json.loads(sql)
            if isinstance(data, dict) and "sql" in data:
                sql = data["sql"].strip()
            elif isinstance(data, list) and data and isinstance(data[0], str):
                sql = data[0].strip()
        except Exception:
            pass  # Not valid JSON — keep as-is

    # Run the quote-stripping pass again in case JSON unwrapping introduced new quotes
    changed = True
    while changed:
        changed = False
        sql_stripped = sql.strip()
        if len(sql_stripped) >= 2:
            first = sql_stripped[0]
            last = sql_stripped[-1]
            if first == last and first in ('"', "'", "`"):
                sql_stripped = sql_stripped[1:-1]
                changed = True
        sql = sql_stripped

    return sql


# ---------------------------------------------------------------------------
# LLMPlanner — integrated mode, generates raw SQL
# ---------------------------------------------------------------------------

class LLMPlanner:
    """LLM-backed planner for the integrated operating mode.

    Unlike ``llm_planner.LLMPlanner`` (which returns a structured
    ``QueryPlan``), this class directly generates a SQL string.  It reads the
    data dictionary and ledger claims from disk and provides them as context
    in the system prompt so the LLM generates schema-grounded queries.

    Args:
        ledger_dir:  Path to the directory containing ``ledger.json`` and
                     ``dictionary.md`` (written by the metadata setup phase).
        llm_client:  A callable with signature
                     ``(system_prompt: str, user_prompt: str) -> str``.
                     This keeps the planner provider-agnostic.
    """

    def __init__(self, ledger_dir: Path, llm_client: callable) -> None:
        # LedgerStore wraps ledger.json — provides .all() for claim iteration
        self.store = LedgerStore(ledger_dir)
        self.llm_client = llm_client

    def plan(self, question: str, layer: SemanticLayer | None = None) -> str:
        """Translate *question* into a SQL string via the LLM.

        Builds a system prompt that includes:
        * The base ``PLANNER_SYSTEM_PROMPT`` (rules, output format, etc.)
        * The full data dictionary from ``dictionary.md``
        * All ledger claims from ``ledger.json``

        Args:
            question: The user's natural-language question.
            layer:    Unused in this implementation (present for API symmetry
                      with the heuristic planner).

        Returns:
            A SQL string (possibly prefixed with ``REFUSE:`` if the LLM
            determines the question cannot be answered).
        """
        # --- Load schema context from disk ----------------------------------
        dict_md_path = self.store.path.parent / "dictionary.md"
        schema_context = ""
        if dict_md_path.exists():
            try:
                schema_context = dict_md_path.read_text()
            except Exception:
                pass  # Proceed without context rather than crashing

        ledger_json_content = ""
        if self.store.path.exists():
            try:
                ledger_json_content = self.store.path.read_text()
            except Exception:
                pass

        # --- Build system prompt with schema context -----------------------
        system_prompt = f"{PLANNER_SYSTEM_PROMPT}\n\nData Dictionary:\n{schema_context}"
        if ledger_json_content:
            system_prompt += f"\n\nLedger Claims (ledger.json):\n{ledger_json_content}"

        user_prompt = f"Question: {question}"

        # --- Call LLM and clean the response --------------------------------
        sql_query = self.llm_client(system_prompt, user_prompt)
        _log.info("Generated SQL: %s", sql_query)
        return _clean_sql(sql_query)


# Alias kept for backward compatibility with older import sites.
QueryPlanner = LLMPlanner
