"""Tests for the Question Agent: cross-table aggregates, gating, and refusals."""

import sqlite3
import tempfile
from pathlib import Path

import pytest

from datalayer.metadata_setup import ProfilerCollector, SchemaCollector
from datalayer.metadata_setup.escalation import apply_resolution
from datalayer.security_boundary import BoundaryGateway, PrivacyTier
from datalayer.metadata_setup.ledger.models import SignOff
from datalayer.metadata_setup.ledger.store import LedgerStore
from datalayer.metadata_setup.loop.orchestrator import Orchestrator
from datalayer.sql_generation import QuestionAgent
from datalayer.sql_generation.semantic import compile_semantic_layer
from synthetic_db import build


def _run(approve: bool):
    conn = build(sqlite3.connect(":memory:"))
    with tempfile.TemporaryDirectory() as tmp:
        orch = Orchestrator(
            collectors=[SchemaCollector(conn), ProfilerCollector(conn)],
            gateway=BoundaryGateway(PrivacyTier.METADATA_ONLY),
            ledger=LedgerStore(Path(tmp)),
        )
        claims = orch.run_pass()
    if approve:
        for c in claims:
            if c.sign_off is SignOff.PENDING:
                apply_resolution(c, approved=True)
    layer = compile_semantic_layer(claims)
    agent = QuestionAgent(conn, BoundaryGateway(PrivacyTier.METADATA_ONLY), layer)
    return agent


@pytest.fixture
def agent():
    return _run(approve=True)


def test_sum_by_dimension_joins_across_inferred_fk(agent):
    ans = agent.ask("total amount by status")
    assert not ans.refused
    assert "JOIN" in ans.sql and "GROUP BY" in ans.sql
    assert "status" in ans.columns
    assert ans.rows  # one aggregate row per status
    assert "orders.amount (sum)" in ans.provenance
    assert ans.confidence > 0


def test_count_entity(agent):
    ans = agent.ask("how many orders")
    assert not ans.refused
    assert ans.columns == ["count"]
    assert ans.rows[0][0] == 60


def test_refuses_unknown_question(agent):
    ans = agent.ask("what is the average tenure by region")
    assert ans.refused
    assert ans.reason


def test_gating_refuses_until_signed_off():
    # without sign-off, amount is PENDING => no sum_amount metric => agent refuses
    agent = _run(approve=False)
    ans = agent.ask("total amount by status")
    assert ans.refused
