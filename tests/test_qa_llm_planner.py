"""Tests for the LLM planner using a deterministic fake client (no API key).

The key properties: (1) it plans free-form questions the keyword HeuristicPlanner
can't, and (2) it can only select among existing layer objects — referencing
anything not in the layer makes it refuse, never guess.
"""

import json
import sqlite3
import tempfile
from pathlib import Path

from datalayer.metadata_setup import ProfilerCollector, SchemaCollector
from datalayer.metadata_setup.escalation import apply_resolution
from datalayer.security_boundary import BoundaryGateway, PrivacyTier
from datalayer.metadata_setup.ledger.models import SignOff
from datalayer.metadata_setup.ledger.store import LedgerStore
from datalayer.metadata_setup.loop.orchestrator import Orchestrator
from datalayer.sql_generation import HeuristicPlanner, LLMPlanner, QuestionAgent
from datalayer.sql_generation.llm_planner import _layer_payload
from datalayer.sql_generation.semantic import compile_semantic_layer
from synthetic_db import build


def _conn_and_layer():
    conn = build(sqlite3.connect(":memory:"))
    with tempfile.TemporaryDirectory() as tmp:
        orch = Orchestrator(
            collectors=[SchemaCollector(conn), ProfilerCollector(conn)],
            gateway=BoundaryGateway(PrivacyTier.METADATA_ONLY),
            ledger=LedgerStore(Path(tmp)),
        )
        claims = orch.run_pass()
    for c in claims:  # sign off everything so amount becomes a usable metric
        if c.sign_off is SignOff.PENDING:
            apply_resolution(c, approved=True)
    return conn, compile_semantic_layer(claims)


def _fake(plan_obj):
    def client(system: str, user: str) -> str:
        return f"Here's the plan:\n```json\n{json.dumps(plan_obj)}\n```"

    return client


# A phrasing with none of the heuristic's trigger words ("total"/"sum"/the literal
# field name "amount" / the dimension name "status").
_HARD_Q = "How much do we bill, broken down by account standing?"


def test_heuristic_cannot_plan_the_hard_question():
    _, layer = _conn_and_layer()
    assert HeuristicPlanner().plan(_HARD_Q, layer) is None


def test_llm_planner_plans_multitable_question_heuristic_cannot():
    conn, layer = _conn_and_layer()
    planner = LLMPlanner(
        _fake({"aggregation": "sum", "metric": "sum_amount", "dimensions": ["status"]})
    )
    agent = QuestionAgent(
        conn, BoundaryGateway(PrivacyTier.METADATA_ONLY), layer, planner=planner
    )
    from unittest.mock import MagicMock
    agent.relevance_checker = MagicMock()
    agent.relevance_checker.is_related.return_value = True
    ans = agent.ask(_HARD_Q)
    assert not ans.refused
    assert "JOIN" in ans.sql and "GROUP BY" in ans.sql  # joined orders->customers
    assert "status" in ans.columns
    assert "orders.amount (sum)" in ans.provenance
    assert ans.confidence > 0


def test_llm_planner_count_with_root_entity():
    conn, layer = _conn_and_layer()
    planner = LLMPlanner(
        _fake({"aggregation": "count", "root_entity": "orders", "dimensions": []})
    )
    agent = QuestionAgent(
        conn, BoundaryGateway(PrivacyTier.METADATA_ONLY), layer, planner=planner
    )
    from unittest.mock import MagicMock
    agent.relevance_checker = MagicMock()
    agent.relevance_checker.is_related.return_value = True
    ans = agent.ask("how big is the order book?")
    assert not ans.refused
    assert ans.columns == ["count"]
    assert ans.rows[0][0] == 60


def test_refuses_when_metric_not_in_layer():
    """Safety property: the model naming a metric that doesn't exist must NOT produce
    a query — the planner returns None and the agent refuses."""
    _, layer = _conn_and_layer()
    planner = LLMPlanner(
        _fake({"aggregation": "sum", "metric": "sum_revenue", "dimensions": []})
    )
    assert planner.plan("total revenue", layer) is None


def test_refuses_when_dimension_not_in_layer():
    _, layer = _conn_and_layer()
    planner = LLMPlanner(
        _fake({"aggregation": "sum", "metric": "sum_amount", "dimensions": ["region"]})
    )
    assert planner.plan("amount by region", layer) is None


def test_refuses_on_null_aggregation():
    _, layer = _conn_and_layer()
    planner = LLMPlanner(_fake({"aggregation": None}))
    assert planner.plan("what is the meaning of life", layer) is None


def test_refuses_on_unparseable_reply():
    _, layer = _conn_and_layer()

    def client(system: str, user: str) -> str:
        return "I'm not sure how to answer that."

    assert LLMPlanner(client).plan("anything", layer) is None


def test_payload_is_metadata_only():
    """The prompt carries layer metadata and the question — never data values."""
    conn, layer = _conn_and_layer()
    payload = json.loads(_layer_payload("total amount by status", layer))
    assert set(payload) == {
        "question", "entities", "metrics", "dimensions", "relationships",
    }
    # entity fields expose names/semantic types only — no value-bearing keys
    for e in payload["entities"]:
        for f in e["fields"]:
            assert set(f) == {"name", "semantic_type"}
    # and none of the synthetic data values leak in
    assert "user1@example.com" not in json.dumps(payload)
