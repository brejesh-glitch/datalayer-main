"""Tier-1 collectors (query log / dbt / BI) and the corroboration they drive.

Headline (the item's done-when): a claim's confidence demonstrably increases when a
query-log fact corroborates a structural one.
"""

import sqlite3
import tempfile
from pathlib import Path

import pytest

from datalayer.metadata_setup import (
    BIDefinitionCollector,
    DbtManifestCollector,
    ProfilerCollector,
    QueryLogCollector,
    SchemaCollector,
)
from datalayer.metadata_setup.types import ArtifactFact, EvidenceBundle, SchemaMetadata
from datalayer.security_boundary import BoundaryGateway, EgressKind, PrivacyTier
from datalayer.security_boundary.gateway import EgressArtifact, EgressViolation
from datalayer.metadata_setup.inference.corroborate import apply_usage_evidence
from datalayer.metadata_setup.ledger.models import Claim, Evidence, EvidenceSource, PiiClass
from datalayer.metadata_setup.ledger.store import LedgerStore
from datalayer.metadata_setup.loop.orchestrator import Orchestrator
from synthetic_db import build

sqlglot = pytest.importorskip("sqlglot")  # QueryLogCollector needs it

_QUERIES = [
    "SELECT o.id, c.status FROM orders o JOIN customers c ON o.cust_ref_id = c.id "
    "WHERE c.status = 'active'",
    "SELECT c.status, COUNT(*) FROM orders o JOIN customers c ON o.cust_ref_id = c.id "
    "GROUP BY c.status",
]


# --- collectors emit derived facts, never raw data ----------------------------

def test_query_log_extracts_join_and_filter_facts():
    facts = QueryLogCollector(_QUERIES).collect()[0].payload
    joins = {(f.target, f.references) for f in facts if f.fact == "join"}
    assert ("orders.cust_ref_id", "customers.id") in joins
    assert ("customers.id", "orders.cust_ref_id") in joins  # both directions
    filters = {f.target for f in facts if f.fact == "filter"}
    assert "customers.status" in filters


def test_dbt_manifest_extracts_descriptions():
    manifest = {
        "nodes": {
            "model.shop.customers": {
                "resource_type": "model",
                "name": "customers",
                "columns": {"status": {"description": "Customer account status"}},
            }
        }
    }
    facts = DbtManifestCollector(manifest).collect()[0].payload
    assert facts[0].target == "customers.status"
    assert facts[0].fact == "described"
    assert "status" in facts[0].detail.lower()


def test_bi_definitions_extract_metric_and_dimension_roles():
    defs = {
        "metrics": [{"column": "orders.amount", "name": "revenue"}],
        "dimensions": [{"column": "customers.status", "name": "status"}],
    }
    facts = {f.fact: f for f in BIDefinitionCollector(defs).collect()[0].payload}
    assert facts["bi_metric"].target == "orders.amount"
    assert facts["bi_dimension"].target == "customers.status"


# --- corroboration: usage facts raise confidence when they agree --------------

def _fk_claim(conf=0.85):
    return Claim(
        target="orders.cust_ref_id",
        attributes={"semantic_type": "foreign_key", "references": "customers.id"},
        confidence=conf,
        evidence=[Evidence(EvidenceSource.INCLUSION_DEPENDENCY, "structural", 0.85)],
        pii_class=PiiClass.NONE,
    )


def _bundle_with_facts(facts):
    return EvidenceBundle(SchemaMetadata([]), [], [], artifact_facts=facts)


def test_query_log_join_fact_raises_fk_confidence():
    claim = _fk_claim(0.85)
    fact = ArtifactFact("orders.cust_ref_id", "join", "joined in 9 queries", 0.6,
                        references="customers.id")
    apply_usage_evidence([claim], _bundle_with_facts([fact]))
    assert claim.confidence == pytest.approx(0.94)  # noisy_or(0.85, 0.6)
    assert any(e.source is EvidenceSource.QUERY_LOG for e in claim.evidence)


def test_join_fact_to_wrong_target_does_not_corroborate():
    claim = _fk_claim(0.85)
    fact = ArtifactFact("orders.cust_ref_id", "join", "joined elsewhere", 0.6,
                        references="products.id")  # different referenced table
    apply_usage_evidence([claim], _bundle_with_facts([fact]))
    assert claim.confidence == 0.85  # unchanged: usage must AGREE to count


def test_bi_dimension_fact_raises_categorical_confidence():
    claim = Claim("customers.status", {"semantic_type": "categorical_enum"}, 0.5,
                  [Evidence(EvidenceSource.VALUE_DISTRIBUTION, "low cardinality", 0.5)])
    fact = ArtifactFact("customers.status", "bi_dimension", "BI dimension", 0.45)
    apply_usage_evidence([claim], _bundle_with_facts([fact]))
    assert claim.confidence > 0.5
    assert any(e.source is EvidenceSource.BI_DEFINITION for e in claim.evidence)


# --- end to end through the orchestrator at Tier 1 ----------------------------

def _run(collectors, tier=PrivacyTier.ARTIFACTS):
    conn = build(sqlite3.connect(":memory:"))
    with tempfile.TemporaryDirectory() as tmp:
        orch = Orchestrator(
            collectors=[c(conn) if callable(c) else c for c in collectors],
            gateway=BoundaryGateway(tier),
            ledger=LedgerStore(Path(tmp)),
        )
        return {c.target: c for c in orch.run_pass()}


def test_end_to_end_query_log_adds_independent_evidence_to_fk():
    base = _run([SchemaCollector, ProfilerCollector])
    withlog = _run(
        [SchemaCollector, ProfilerCollector, QueryLogCollector(_QUERIES)]
    )
    fk_base = base["orders.cust_ref_id"]
    fk_log = withlog["orders.cust_ref_id"]
    # the query-log run carries an extra, independent QUERY_LOG evidence item
    assert any(e.source is EvidenceSource.QUERY_LOG for e in fk_log.evidence)
    assert not any(e.source is EvidenceSource.QUERY_LOG for e in fk_base.evidence)
    assert fk_log.confidence >= fk_base.confidence


def test_tier0_blocks_artifact_facts():
    """A Tier-1 fact must not cross at METADATA_ONLY — the gateway fails closed."""
    gw = BoundaryGateway(PrivacyTier.METADATA_ONLY)
    art = EgressArtifact(EgressKind.ARTIFACT_FACT, "facts", [])
    with pytest.raises(EgressViolation):
        gw.release(art)
