"""Tests for the audit-driven hardening pass.

Covers: correlated-signal confidence fusion, anchored numeric patterns (no false
PII on integer ids), gateway deep payload inspection + small-cell suppression, the
LLM-as-one-capped-signal rule, the ledger update-not-duplicate key, SME correction,
and PII masking in the BI publisher.
"""

import json
import sqlite3
import tempfile
from pathlib import Path

import pytest

from datalayer.metadata_setup import ProfilerCollector, SchemaCollector
from datalayer.metadata_setup.types import ColumnFingerprint
from datalayer.metadata_setup.escalation import apply_resolution
from datalayer.security_boundary import (
    AggregateResult,
    BoundaryGateway,
    EgressArtifact,
    EgressKind,
    EgressViolation,
    PrivacyTier,
)
from datalayer.metadata_setup.inference.confidence import fuse, noisy_or
from datalayer.metadata_setup.inference.llm import LLM_SINGLE_SIGNAL_CAP, LLMHypothesizer
from datalayer.metadata_setup.inference.patterns import VALUE_PATTERNS
from datalayer.metadata_setup.ledger.models import (
    Claim,
    EvidenceSource,
    SignOff,
    VerificationState,
)
from datalayer.metadata_setup.ledger.store import LedgerStore
from datalayer.metadata_setup.loop.orchestrator import Orchestrator
from datalayer.sql_generation import QuestionAgent
from datalayer.sql_generation.semantic import compile_semantic_layer
from datalayer.sql_generation.semantic.publisher import BIPublisher
from synthetic_db import build


# --- confidence: correlation discount -----------------------------------------
def test_fuse_independent_matches_noisy_or():
    assert fuse([0.6, 0.85], correlation=0.0) == noisy_or([0.6, 0.85])


def test_fuse_discounts_correlated_signals():
    independent = fuse([0.6, 0.85], correlation=0.0)
    correlated = fuse([0.6, 0.85], correlation=0.5)
    redundant = fuse([0.6, 0.85], correlation=1.0)
    # correlated corroboration helps less than independent, never more than the max
    assert redundant == 0.85
    assert 0.85 < correlated < independent


# --- patterns: anchored so integer ids aren't false PII ------------------------
def test_integer_ids_do_not_match_phone_or_zip():
    phone = VALUE_PATTERNS["phone_us"][0]
    zipc = VALUE_PATTERNS["zipcode_us"][0]
    # bare digit runs (typical integer ids) must NOT be read as phone/postal
    assert not phone.fullmatch("5551234567")
    assert not zipc.fullmatch("12345")
    # genuinely-formatted values still match
    assert phone.fullmatch("555-123-4567")
    assert zipc.fullmatch("12345-6789")


# --- gateway: deep payload inspection -----------------------------------------
def test_gateway_rejects_raw_rows_mislabeled_as_metadata():
    gw = BoundaryGateway(PrivacyTier.METADATA_ONLY)
    with pytest.raises(EgressViolation):
        gw.release(EgressArtifact(EgressKind.METADATA, "smuggled rows", [(1, "a"), (2, "b")]))


def test_gateway_rejects_raw_column_mislabeled_as_fingerprint():
    gw = BoundaryGateway(PrivacyTier.METADATA_ONLY)
    with pytest.raises(EgressViolation):
        gw.release(EgressArtifact(EgressKind.FINGERPRINT, "raw col", ["a@b.com", "c@d.com"]))


def test_gateway_allows_registered_fingerprint_payload():
    # A FINGERPRINT payload must be list[ColumnFingerprint] (the registered schema);
    # a bare stat dict is now rejected as an unrecognized shape (see #13 hardening).
    gw = BoundaryGateway(PrivacyTier.METADATA_ONLY)
    payload = [ColumnFingerprint("orders", "id", "INTEGER", 10, 0, 10, True)]
    assert gw.release(EgressArtifact(EgressKind.FINGERPRINT, "stats", payload)) is payload
    with pytest.raises(EgressViolation):
        gw.release(EgressArtifact(EgressKind.FINGERPRINT, "stats", {"null_pct": 0.0}))


def test_gateway_suppresses_small_cell_aggregate():
    gw = BoundaryGateway(PrivacyTier.METADATA_ONLY)
    leaky = AggregateResult(["status", "n"], [("vip", 1)], group_sizes=[1],
                            min_group_size_required=5)
    with pytest.raises(EgressViolation):
        gw.release(EgressArtifact(EgressKind.AGGREGATE, "per-status count", leaky))

    safe = AggregateResult(["status", "n"], [("active", 20)], group_sizes=[20],
                           min_group_size_required=5)
    assert gw.release(EgressArtifact(EgressKind.AGGREGATE, "ok", safe)) is safe


# --- question agent: k-anonymity suppression ----------------------------------
def _agent(min_group_size: int) -> QuestionAgent:
    conn = build(sqlite3.connect(":memory:"))
    with tempfile.TemporaryDirectory() as tmp:
        orch = Orchestrator(
            collectors=[SchemaCollector(conn), ProfilerCollector(conn)],
            gateway=BoundaryGateway(PrivacyTier.METADATA_ONLY),
            ledger=LedgerStore(Path(tmp)),
        )
        claims = orch.run_pass()
    for c in claims:
        if c.sign_off is SignOff.PENDING:
            apply_resolution(c, approved=True)
    layer = compile_semantic_layer(claims)
    return QuestionAgent(conn, BoundaryGateway(PrivacyTier.METADATA_ONLY), layer,
                         min_group_size=min_group_size)


def test_agent_refuses_when_all_groups_below_min_cell():
    # ~20 orders per status; demand 1000 per group => everything suppressed => refuse
    ans = _agent(min_group_size=1000).ask("total amount by status")
    assert ans.refused
    assert "cell size" in ans.reason


def test_agent_answers_when_groups_meet_min_cell():
    ans = _agent(min_group_size=5).ask("total amount by status")
    assert not ans.refused
    assert "_group_n" not in ans.columns          # guard column is stripped
    assert ans.rows


# --- LLM hypothesizer: one capped signal, corroborated by structure -----------
def _bundle():
    from datalayer.metadata_setup.types import EvidenceBundle

    conn = build(sqlite3.connect(":memory:"))
    gw = BoundaryGateway(PrivacyTier.METADATA_ONLY)
    schema = fps = deps = None
    for collector in (SchemaCollector(conn), ProfilerCollector(conn)):
        for art in collector.collect():
            payload = gw.release(art)
            if art.kind is EgressKind.METADATA:
                schema = payload
            elif art.kind is EgressKind.FINGERPRINT:
                fps = payload
            elif art.kind is EgressKind.AGGREGATE:
                deps = payload
    return EvidenceBundle(schema, fps, deps)


def test_uncorroborated_llm_confidence_is_capped():
    canned = json.dumps([
        {"target": "orders.notes", "semantic_type": "free_text",
         "confidence": 0.99, "pii_class": "none", "rationale": "looks like prose"},
        {"target": "customers.ssn", "semantic_type": "ssn",
         "confidence": 0.99, "pii_class": "high", "rationale": "ssn format"},
    ])
    claims = {c.target: c for c in LLMHypothesizer(lambda s, u: canned).hypothesize(_bundle())}

    # free_text has no independent structural signal -> stays at/below the cap,
    # so a self-graded 0.99 cannot auto-confirm.
    assert claims["orders.notes"].confidence <= LLM_SINGLE_SIGNAL_CAP

    # ssn IS corroborated by the value-pattern match -> confidence climbs past it.
    ssn = claims["customers.ssn"]
    assert ssn.confidence > LLM_SINGLE_SIGNAL_CAP
    assert any(e.source is EvidenceSource.PATTERN_SIGNATURE for e in ssn.evidence)


# --- ledger: re-run updates, never duplicates ---------------------------------
def test_ledger_updates_claim_on_type_change(tmp_path):
    store = LedgerStore(tmp_path)
    store.upsert(Claim(target="t.col", attributes={"semantic_type": "free_text"}, confidence=0.3))
    store.upsert(Claim(target="t.col", attributes={"semantic_type": "email"}, confidence=0.9))

    claims = store.all()
    assert len(claims) == 1                       # not two stale rows
    assert claims[0].attributes["semantic_type"] == "email"


def test_ledger_persists_provenance(tmp_path):
    c = Claim(target="t.col", attributes={"semantic_type": "email"}, confidence=0.9, tier=2)
    LedgerStore(tmp_path).upsert(c)
    raw = json.loads((tmp_path / "ledger.json").read_text())[0]
    assert raw["tier"] == 2
    assert raw["created_at"]                       # timestamp survives the round-trip
    assert LedgerStore(tmp_path).all()[0].tier == 2


# --- escalation: SME correction channel ---------------------------------------
def test_sme_correction_rewrites_and_confirms():
    c = Claim(target="u.zip5", attributes={"semantic_type": "numeric_measure"}, confidence=0.3)
    apply_resolution(c, approved=False, correction={"semantic_type": "postal_code"})

    assert c.attributes["semantic_type"] == "postal_code"   # knowledge kept, not dropped
    assert c.verification_state is VerificationState.SME_CONFIRMED
    assert c.sign_off is SignOff.APPROVED
    assert any(e.source is EvidenceSource.SME_INPUT for e in c.evidence)


# --- publisher: high-PII masking ----------------------------------------------
def test_publisher_masks_high_pii_columns(tmp_path):
    conn = build(sqlite3.connect(":memory:"))
    orch = Orchestrator(
        collectors=[SchemaCollector(conn), ProfilerCollector(conn)],
        gateway=BoundaryGateway(PrivacyTier.METADATA_ONLY),
        ledger=LedgerStore(tmp_path),
    )
    claims = orch.run_pass()
    for c in claims:                               # SME approves everything incl. ssn
        if c.sign_off is SignOff.PENDING:
            apply_resolution(c, approved=True)

    files = BIPublisher().to_dbt(compile_semantic_layer(claims))
    staging = files["models/staging/stg_customers.sql"]
    assert "md5(" in staging and "PII:high" in staging   # ssn masked
    assert "ssn" in staging                               # column still present, just hashed
