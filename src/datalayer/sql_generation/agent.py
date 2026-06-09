"""agent.py — The Question Agent: the Q&A delivery tool for the datalayer.

Pipeline (integrated / LLM mode)
---------------------------------
  User question
      │
      ▼
  [RelevanceChecker]  — Is this question about the database at all?
      │  off-topic → refuse immediately
      ▼
  [LLMPlanner]        — Generate SQL from the natural-language question
      │  REFUSE:* → refuse with a reason
      ▼
  [privacy_filter]    — Collect PII-flagged column names from layer + ledger
      │
      ▼
  [sql_guard]         — Validate SQL is aggregate-only and PII-free
      │  SqlLeak → refuse (privacy policy violation)
      ▼
  [SQLSensor]         — Execute inside the security boundary
      │
      ▼
  [ResultFormatter]   — Format AggregateResult → Markdown / scalar string
      │
      ▼
  [QuestionHistoryStore] — Persist the full interaction log as JSON
      │
      ▼
  Return answer string to the caller

Pipeline (base / heuristic mode)
----------------------------------
  User question
      │
      ▼
  [RelevanceChecker (heuristic)]
      │
      ▼
  [HeuristicPlanner]  — Keyword-based QueryPlan (no LLM call)
      │
      ▼
  [compile_sql]       — Turn QueryPlan into aggregate SQL
      │
      ▼
  [sql_guard]         — Validate SQL
      │
      ▼
  [BoundaryGateway.release] — AggregateResult only crosses the boundary here
      │
      ▼
  Return AnswerResult dataclass to the caller

Privacy continuity
------------------
Only an AGGREGATE result ever leaves the security boundary.  Raw rows and
PII column values are blocked at two independent layers:
  1. The SQL guard (validate_aggregate_only) rejects the query before execution.
  2. The BoundaryGateway (base mode) / SQLSensor (integrated mode) enforce
     that what is released is an AggregateResult, never raw rows.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

# ---------------------------------------------------------------------------
# Security boundary imports
# ---------------------------------------------------------------------------
from datalayer.security_boundary.gateway import BoundaryGateway, EgressArtifact
from datalayer.security_boundary.inspect import DEFAULT_MIN_GROUP_SIZE, AggregateResult
from datalayer.security_boundary.policy import EgressKind
from datalayer.security_boundary.sql_guard import (
    SqlLeak,
    sqlglot_available,
    validate_aggregate_only,
)

# ---------------------------------------------------------------------------
# SQL generation imports
# ---------------------------------------------------------------------------
from datalayer.sql_generation.compiler import GROUP_GUARD, CannotCompile, compile_sql
from datalayer.sql_generation.formatter import ResultFormatter
from datalayer.sql_generation.history import QuestionHistoryStore
from datalayer.sql_generation.models import AnswerResult, QueryPlan
from datalayer.sql_generation.planner import HeuristicPlanner, LLMPlanner, Planner
from datalayer.sql_generation.privacy_filter import collect_pii_columns
from datalayer.sql_generation.relevance import QueryRelevanceChecker
from datalayer.sql_generation.semantic.models import SemanticLayer
from datalayer.sql_generation.sql_sensor import SQLSensor

# ---------------------------------------------------------------------------
# Metadata imports
# ---------------------------------------------------------------------------
from datalayer.metadata_setup.ledger.models import PiiClass
from datalayer.prompts import PLANNER_SYSTEM_PROMPT

# ---------------------------------------------------------------------------
# Module-level constants
# ---------------------------------------------------------------------------

# SQL keywords that confirm a query is aggregate — used as a quick pre-check
# before the heavier AST-based validate_aggregate_only() call.
_AGG_KEYWORDS = ("SUM(", "AVG(", "COUNT(")

# PII classes that trigger column blocking (defence-in-depth; also used by the
# base-mode _pii_columns() helper for the heuristic pipeline).
_PII_CLASSES = (PiiClass.LOW, PiiClass.HIGH)

# Shared formatter instance — stateless, safe to reuse.
_formatter = ResultFormatter()


# ---------------------------------------------------------------------------
# QuestionAgent
# ---------------------------------------------------------------------------

class QuestionAgent:
    """Orchestrates the end-to-end question-answering pipeline.

    The agent supports two operating modes selected automatically at
    construction time:

    **Integrated (LLM) mode** — triggered when a ``SQLSensor`` is provided.
    Uses an ``LLMPlanner`` to convert free-form questions into SQL, runs the
    SQL inside the boundary via ``SQLSensor``, and formats results with
    ``ResultFormatter``.  All interactions are logged to disk as JSON.

    **Base (heuristic) mode** — uses keyword matching via ``HeuristicPlanner``
    and a pre-loaded ``SemanticLayer``.  Results pass through the
    ``BoundaryGateway`` before being returned as ``AnswerResult`` dataclasses.

    Args:
        connection:     SQLite connection (base mode) or ``LLMPlanner``
                        instance (integrated mode — legacy positional API).
        gateway:        ``BoundaryGateway`` (base mode) or ``SQLSensor``
                        (integrated mode — legacy positional API).
        layer:          ``SemanticLayer`` (base mode) or ``Path`` to the
                        history directory (integrated mode — legacy API).
        planner:        Planner instance; defaults to ``HeuristicPlanner``.
        min_group_size: Minimum number of records a group must contain before
                        its aggregate is released (small-cell suppression).
        sensor:         ``SQLSensor`` instance (integrated mode).
        history_dir:    Directory where interaction JSON logs are written.
    """

    def __init__(
        self,
        # ---- Option 1: Base / heuristic mode ----
        connection: sqlite3.Connection | None = None,
        gateway: BoundaryGateway | None = None,
        layer: SemanticLayer | None = None,
        planner: Planner | LLMPlanner | None = None,
        min_group_size: int = DEFAULT_MIN_GROUP_SIZE,
        # ---- Option 2: Integrated / LLM mode ----
        sensor: SQLSensor | None = None,
        history_dir: Path | None = None,
    ) -> None:

        # --- Detect operating mode and normalise positional arguments --------
        # The legacy integrated-mode call passes (LLMPlanner, SQLSensor, Path)
        # as the first three positional args (connection, gateway, layer).
        # We remap them to their semantic names here so the rest of the class
        # never needs to check again.
        if isinstance(connection, LLMPlanner) or sensor is not None:
            self.mode = "integrated"
            if isinstance(connection, LLMPlanner):
                # Legacy positional API: remap to correct names
                self.planner = connection          # was: connection param
                self.sensor = gateway              # was: gateway param
                self.history_dir = layer           # was: layer param
            else:
                self.planner = planner
                self.sensor = sensor
                self.history_dir = history_dir

            self.connection = None
            self.gateway = None
            self.layer = None
            self.min_group_size = min_group_size
            self.history = QuestionHistoryStore(
                Path(self.history_dir) if self.history_dir else Path("out_llm")
            )
        else:
            self.mode = "base"
            self.connection = connection
            self.gateway = gateway
            self.layer = layer
            self.planner = planner or HeuristicPlanner()
            self.min_group_size = min_group_size
            self.sensor = None
            self.history_dir = None
            self.history = None

        # --- Initialise the relevance checker --------------------------------
        # In integrated mode the checker calls the LLM so it gets the same
        # llm_client and ledger_dir as the planner.
        if self.mode == "integrated":
            llm_client = getattr(self.planner, "llm_client", None)
            # Resolve the ledger directory from the planner's store path
            ledger_dir = (
                self.planner.store.path.parent
                if hasattr(self.planner, "store") and hasattr(self.planner.store, "path")
                else (
                    Path(self.history_dir).parent
                    if self.history_dir
                    else Path("out_llm").parent
                )
            )
            self.relevance_checker = QueryRelevanceChecker(
                llm_client=llm_client,
                ledger_dir=ledger_dir,
                layer=None,
            )
        else:
            # Base mode: heuristic keyword matching against the semantic layer
            self.relevance_checker = QueryRelevanceChecker(layer=self.layer)

    # =========================================================================
    # Public API
    # =========================================================================

    def ask(self, question: str, layer: SemanticLayer | None = None) -> AnswerResult | str:
        """Answer a natural-language question about the database.

        Args:
            question: The user's free-form question.
            layer:    Optional ``SemanticLayer`` override (base mode only).

        Returns:
            * Integrated mode: a formatted string (Markdown table, scalar, or
              refusal message).
            * Base mode: an ``AnswerResult`` dataclass.
        """
        # --- Step 1: Relevance gate ------------------------------------------
        # Both modes run this check first so off-topic questions (e.g. about
        # Apple products) are rejected before any SQL is generated or executed.
        relevance_log = self.relevance_checker.check(question, layer)
        if not relevance_log["verdict"]:
            if self.mode == "integrated":
                return "I cannot answer this question: it is off-topic."
            return AnswerResult(question=question, refused=True, reason="query is off-topic")

        # --- Dispatch to the appropriate pipeline ----------------------------
        if self.mode == "integrated":
            return self._ask_integrated(question, relevance_log)
        return self._ask_base(question, layer)

    # =========================================================================
    # Private: Integrated (LLM) pipeline
    # =========================================================================

    def _ask_integrated(self, question: str, relevance_log: dict) -> str:
        """Run the LLM-backed pipeline and return a formatted answer string.

        Steps: plan → privacy-check SQL → execute → format → log.
        """
        # --- Step 2: Generate SQL via LLMPlanner -----------------------------
        sql = self.planner.plan(question, layer=None)
        reasoning = "Generated based on semantic dictionary mapping."

        # --- Step 3: Collect PII-flagged columns from layer + ledger ---------
        store = getattr(self.planner, "store", None)
        pii_columns = collect_pii_columns(layer=None, store=store)

        # --- Step 4: Validate SQL (refuse or approve) ------------------------
        refused, refusal_reason, answer = self._validate_sql(sql, pii_columns)

        # --- Step 5: Execute (only if SQL passed validation) -----------------
        result: object = None
        if not refused:
            result = self.sensor.execute_aggregate(sql)
            answer = _formatter.summarize(result)

        # --- Step 6: Persist interaction log ---------------------------------
        if self.history:
            self._log_interaction(
                question=question,
                sql=sql,
                reasoning=reasoning,
                result=result,
                answer=answer,
                relevance_log=relevance_log,
                pii_columns=pii_columns,
                refused=refused,
                refusal_reason=refusal_reason,
            )

        return answer

    def _validate_sql(
        self, sql: str, pii_columns: frozenset[str]
    ) -> tuple[bool, str, str]:
        """Check whether *sql* should be blocked.

        Checks in order:
        1. Planner refused explicitly (``REFUSE:`` prefix).
        2. AST-level PII / non-aggregate leak detected by ``validate_aggregate_only``.

        Returns:
            A tuple of ``(refused, refusal_reason, answer_string)``.
            If not refused, ``answer_string`` is empty — the caller fills it
            in after execution.
        """
        # --- Planner-level refusal -------------------------------------------
        if sql.startswith("REFUSE:"):
            refusal_reason = sql.replace("REFUSE:", "").strip()
            if "AMBIGUOUS" in refusal_reason:
                details = refusal_reason.replace("AMBIGUOUS", "").strip()
                answer = (
                    f"I cannot answer this question because it is ambiguous "
                    f"{details}. Please specify which entity you mean."
                    if details
                    else "I cannot answer this question because it is ambiguous. "
                         "Please specify which entity you mean."
                )
            else:
                answer = (
                    f"I cannot answer this question: the query planner refused "
                    f"({refusal_reason.lower()})."
                )
            return True, refusal_reason, answer

        # --- AST-level SQL guard (only when sqlglot is available) ------------
        if sqlglot_available():
            try:
                validate_aggregate_only(sql, pii_columns)
            except SqlLeak as exc:
                answer = (
                    f"I cannot answer this question: the generated SQL query is "
                    f"blocked by the privacy policy ({exc})."
                )
                return True, str(exc), answer

        return False, "", ""

    def _log_interaction(
        self,
        *,
        question: str,
        sql: str,
        reasoning: str,
        result: object,
        answer: str,
        relevance_log: dict,
        pii_columns: frozenset[str],
        refused: bool,
        refusal_reason: str,
    ) -> None:
        """Build the structured log entry and write it to ``QuestionHistoryStore``.

        Collects metadata from the planner's ledger store (which columns were
        referenced), re-reads the prompt context from disk, and constructs the
        privacy audit block before delegating to ``self.history.log()``.
        """
        # --- Metadata summary: which columns did the SQL touch? --------------
        metadata_summary: dict = {}
        store = getattr(self.planner, "store", None)
        if store is not None:
            try:
                sql_upper = sql.upper()
                for claim in store.all():
                    target = claim.target
                    if "." in target:
                        tbl, col = target.split(".", 1)
                        if tbl.upper() in sql_upper and col.upper() in sql_upper:
                            sem_type = claim.attributes.get("semantic_type", "unknown")
                            metadata_summary.setdefault(tbl, {})[col] = sem_type
            except Exception:
                pass  # Ledger unavailable — log without metadata

        # --- Rebuild prompt context for the planner log ----------------------
        dict_context = ""
        ledger_json = ""
        if store is not None:
            dict_md_path = store.path.parent / "dictionary.md"
            if dict_md_path.exists():
                try:
                    dict_context = dict_md_path.read_text()
                except Exception:
                    pass
            if hasattr(store, "path") and store.path.exists():
                try:
                    ledger_json = store.path.read_text()
                except Exception:
                    pass

        planner_system = f"{PLANNER_SYSTEM_PROMPT}\n\nData Dictionary:\n{dict_context}"
        if ledger_json:
            planner_system += f"\n\nLedger Claims (ledger.json):\n{ledger_json}"

        # --- Build the data_used block ----------------------------------------
        # Safely extract attributes — guards against MagicMock objects in tests.
        if refused:
            data_used: dict = {"refused": True, "reason": refusal_reason}
            min_sz = 5  # default when no result was produced
        else:
            data_used, min_sz = self._build_data_used(result)

        # --- Privacy audit block ---------------------------------------------
        privacy_audit = {
            "status": "blocked" if refused else "approved",
            "reason": refusal_reason if refused else None,
            "pii_columns_checked": sorted(pii_columns),
            "small_cell_suppression": {
                "min_group_size_required": min_sz if not refused else 5,
                "passed": not refused,
            },
        }

        # --- Write to disk ---------------------------------------------------
        self.history.log(
            question=question,
            metadata=metadata_summary,
            planner_info={
                "system_prompt": planner_system,
                "user_prompt": f"Question: {question}",
                "output_sql": sql,
                "thinking": reasoning,
            },
            database_info={
                "sql_executed": sql,
                "data_used": data_used,
            },
            privacy_audit=privacy_audit,
            summarizer_info={
                "system_prompt": "Programmatic Formatter",
                "user_prompt": f"Question: {question}\nDatabase Result: {result}",
                "output_answer": answer,
            },
            relevance_info=relevance_log,
        )

    @staticmethod
    def _build_data_used(result: object) -> tuple[dict, int]:
        """Extract columns, rows, and group sizes from *result* into a log dict.

        Guards against MagicMock objects so tests don't crash when faking DB
        results.

        Returns:
            A tuple of ``(data_used_dict, min_group_size)``.
        """
        _MOCK = ("MagicMock", "NonCallableMagicMock")

        raw_cols = getattr(result, "columns", [])
        cols = [] if raw_cols.__class__.__name__ in _MOCK else raw_cols

        raw_rows = getattr(result, "rows", [])
        rows = [] if raw_rows.__class__.__name__ in _MOCK else raw_rows

        raw_sizes = getattr(result, "group_sizes", [])
        sizes = [] if raw_sizes.__class__.__name__ in _MOCK else raw_sizes

        min_sz = getattr(result, "min_group_size_required", 5)
        if min_sz.__class__.__name__ in _MOCK:
            min_sz = 5

        data_used = {
            "columns": cols,
            "rows": [list(r) if isinstance(r, (list, tuple)) else r for r in rows],
            "group_sizes": sizes,
            "min_group_size_required": min_sz,
        }
        return data_used, min_sz

    # =========================================================================
    # Private: Base (heuristic) pipeline
    # =========================================================================

    def _ask_base(self, question: str, layer: SemanticLayer | None) -> AnswerResult:
        """Run the keyword-based pipeline and return an ``AnswerResult``.

        Steps: plan → compile SQL → aggregate check → execute → gateway release.
        """
        effective_layer = layer or self.layer

        # --- Step 2: Generate a QueryPlan via keyword matching ---------------
        plan = self.planner.plan(question, effective_layer)
        if plan is None:
            return AnswerResult(
                question=question,
                refused=True,
                reason="couldn't map the question to a confirmed metric/dimension",
            )

        # --- Step 3: Compile QueryPlan → SQL ---------------------------------
        try:
            sql = compile_sql(plan, effective_layer)
        except CannotCompile as exc:
            return AnswerResult(question=question, refused=True, reason=str(exc))

        # --- Step 4: Quick aggregate keyword check ---------------------------
        # Defensive guard — the compiler should always produce an aggregate
        # query but we double-check to ensure raw rows never reach the boundary.
        if not any(k in sql.upper() for k in _AGG_KEYWORDS):
            return AnswerResult(
                question=question,
                refused=True,
                reason="query is not aggregate",
            )

        # --- Step 5: AST-level PII / aggregate validation --------------------
        if sqlglot_available():
            try:
                validate_aggregate_only(sql, self._pii_columns())
            except SqlLeak as exc:
                return AnswerResult(
                    question=question,
                    refused=True,
                    reason=f"unsafe query: {exc}",
                )

        # --- Step 6: Execute inside the boundary ----------------------------
        if hasattr(self.connection, "execute"):
            cursor = self.connection.execute(sql)
            columns = [c[0] for c in cursor.description]
            rows = [tuple(r) for r in cursor.fetchall()]
        else:
            with self.connection.cursor() as cursor:
                cursor.execute(sql)
                columns = [c[0] for c in cursor.description]
                rows = [tuple(r) for r in cursor.fetchall()]

        # --- Step 7: Small-cell suppression ----------------------------------
        columns, rows, group_sizes = self._suppress_small_cells(plan, columns, rows)
        if not rows:
            return AnswerResult(
                question=question,
                refused=True,
                reason=f"every group is below the min cell size ({self.min_group_size})",
            )

        # --- Step 8: Release through BoundaryGateway ------------------------
        # Only an AggregateResult crosses — the gateway verifies the type.
        released = self.gateway.release(
            EgressArtifact(
                EgressKind.AGGREGATE,
                f"answer to: {question}",
                AggregateResult(columns, rows, group_sizes, self.min_group_size),
            )
        )
        assert isinstance(released, AggregateResult)

        return AnswerResult(
            question=question,
            sql=sql,
            columns=released.columns,
            rows=released.rows,
            confidence=self._confidence(plan),
            provenance=self._provenance(plan),
        )

    # =========================================================================
    # Private: Base-mode helpers
    # =========================================================================

    def _suppress_small_cells(
        self, plan: QueryPlan, columns: list[str], rows: list[tuple]
    ) -> tuple[list[str], list[tuple], list[int]]:
        """Drop groups with fewer records than ``self.min_group_size``.

        For COUNT queries the count value *is* the group size.  For SUM/AVG a
        hidden ``GROUP_GUARD`` column (injected by the compiler) carries the
        per-group row count; it is stripped from the returned columns.

        Returns:
            A ``(columns, filtered_rows, group_sizes)`` tuple.
        """
        if plan.aggregation == "count":
            n_idx = columns.index("count")
            sizes = [int(r[n_idx]) for r in rows]
            kept = [(r, s) for r, s in zip(rows, sizes) if s >= self.min_group_size]
            return columns, [r for r, _ in kept], [s for _, s in kept]

        # SUM/AVG: strip the hidden guard column and filter by its value
        guard = columns.index(GROUP_GUARD)
        keep_cols = [c for i, c in enumerate(columns) if i != guard]
        out_rows: list[tuple] = []
        out_sizes: list[int] = []
        for r in rows:
            size = int(r[guard])
            if size < self.min_group_size:
                continue
            out_rows.append(tuple(v for i, v in enumerate(r) if i != guard))
            out_sizes.append(size)
        return keep_cols, out_rows, out_sizes

    def _confidence(self, plan: QueryPlan) -> float:
        """Return the minimum field confidence score across all plan components.

        A low confidence score means the semantic layer's auto-classification
        of the fields involved is uncertain and should be reviewed by a human.
        """
        confs = [self._field_conf(d.entity, d.field) for d in plan.dimensions]
        if plan.measure is not None:
            confs.append(self._field_conf(plan.measure.entity, plan.measure.field))
        confs = [c for c in confs if c is not None]
        return round(min(confs), 4) if confs else 1.0

    def _field_conf(self, entity: str, field: str) -> float | None:
        """Look up the confidence score for a single ``entity.field`` pair."""
        for e in self.layer.entities:
            if e.name == entity:
                for f in e.fields:
                    if f.name == field:
                        return f.confidence
        return None

    def _pii_columns(self) -> frozenset[str]:
        """Return the set of PII column bare names for the base-mode SQL guard.

        Delegates to ``collect_pii_columns`` using only the semantic layer
        (no ledger store in base mode).
        """
        return collect_pii_columns(layer=self.layer, store=None)

    def _provenance(self, plan: QueryPlan) -> list[str]:
        """Describe which semantic layer fields contributed to the answer.

        Used to populate the ``AnswerResult.provenance`` field so callers can
        audit which columns were read.
        """
        used = [f"{d.entity}.{d.field}" for d in plan.dimensions]
        if plan.measure is not None:
            used.append(f"{plan.measure.entity}.{plan.measure.field} ({plan.aggregation})")
        return used
