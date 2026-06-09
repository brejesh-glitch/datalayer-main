"""Tests for semantic-layer compilation (incl. confidence gating) and BI publishing."""

import sqlite3
import tempfile
from pathlib import Path

import pytest

from datalayer.metadata_setup import ProfilerCollector, SchemaCollector
from datalayer.metadata_setup.escalation import apply_resolution
from datalayer.security_boundary import BoundaryGateway, PrivacyTier
from datalayer.metadata_setup.ledger.store import LedgerStore
from datalayer.metadata_setup.loop.orchestrator import Orchestrator
from datalayer.sql_generation.semantic import BIPublisher, compile_semantic_layer
from synthetic_db import build


@pytest.fixture
def claims():
    conn = build(sqlite3.connect(":memory:"))
    with tempfile.TemporaryDirectory() as tmp:
        orch = Orchestrator(
            collectors=[SchemaCollector(conn), ProfilerCollector(conn)],
            gateway=BoundaryGateway(PrivacyTier.METADATA_ONLY),
            ledger=LedgerStore(Path(tmp)),
        )
        return orch.run_pass()


def test_relationship_compiled_from_confirmed_fk(claims):
    layer = compile_semantic_layer(claims)
    rels = [(r.from_entity, r.from_field, r.to_entity, r.to_field) for r in layer.relationships]
    assert ("orders", "cust_ref_id", "customers", "id") in rels


def test_confidence_gating_excludes_pending_then_includes_after_signoff(claims):
    # orders.amount is PENDING (unverified currency) => no metric yet
    before = compile_semantic_layer(claims)
    assert not any(m.field == "amount" for m in before.metrics)

    # SME approves it
    for c in claims:
        if c.target == "orders.amount":
            apply_resolution(c, approved=True)
    after = compile_semantic_layer(claims)
    assert any(m.name == "sum_amount" and m.entity == "orders" for m in after.metrics)


def test_pending_pii_excluded_until_approved(claims):
    # customers.ssn is high-PII and PENDING => not exposed in the layer
    layer = compile_semantic_layer(claims)
    customers = next(e for e in layer.entities if e.name == "customers")
    assert "ssn" not in [f.name for f in customers.fields]


def test_publisher_emits_dbt_files_with_tests(claims):
    layer = compile_semantic_layer(claims)
    files = BIPublisher().to_dbt(layer)

    assert "models/staging/stg_orders.sql" in files
    assert "source('raw', 'orders')" in files["models/staging/stg_orders.sql"]

    schema = files["models/staging/schema.yml"]
    assert "relationships:" in schema           # FK test emitted
    assert "ref('stg_customers')" in schema
    assert "- unique" in schema                  # PK test emitted


def test_publisher_writes_to_disk(claims):
    layer = compile_semantic_layer(claims)
    with tempfile.TemporaryDirectory() as tmp:
        written = BIPublisher().write(layer, Path(tmp))
        assert written
        assert all(p.exists() for p in written)
        assert (Path(tmp) / "models/semantic/metrics.yml").exists()
