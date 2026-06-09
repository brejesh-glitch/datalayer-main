"""Integration test: full Perceive->Hypothesize->Verify->Persist over synthetic data."""

import sqlite3
import tempfile
from pathlib import Path

import pytest

from datalayer.metadata_setup import ProfilerCollector, SchemaCollector
from datalayer.security_boundary import BoundaryGateway, PrivacyTier
from datalayer.metadata_setup.ledger.models import PiiClass, SignOff, VerificationState
from datalayer.metadata_setup.ledger.store import LedgerStore
from datalayer.metadata_setup.loop.orchestrator import Orchestrator
from synthetic_db import build


@pytest.fixture
def claims_by_target():
    conn = build(sqlite3.connect(":memory:"))
    with tempfile.TemporaryDirectory() as tmp:
        orch = Orchestrator(
            collectors=[SchemaCollector(conn), ProfilerCollector(conn)],
            gateway=BoundaryGateway(PrivacyTier.METADATA_ONLY),
            ledger=LedgerStore(Path(tmp)),
        )
        claims = orch.run_pass()
    return {c.target: c for c in claims}


def test_foreign_key_detected_and_auto_confirmed(claims_by_target):
    fk = claims_by_target["orders.cust_ref_id"]
    assert fk.attributes["semantic_type"] == "foreign_key"
    assert fk.attributes["references"] == "customers.id"
    assert fk.verification_state is VerificationState.AUTO_CONFIRMED


def test_pii_columns_classified_and_routed_for_signoff(claims_by_target):
    ssn = claims_by_target["customers.ssn"]
    assert ssn.attributes["semantic_type"] == "ssn"
    assert ssn.pii_class is PiiClass.HIGH
    assert ssn.sign_off is SignOff.PENDING  # high-PII always needs sign-off

    email = claims_by_target["customers.email"]
    assert email.attributes["semantic_type"] == "email"
    assert email.pii_class is PiiClass.HIGH


def test_primary_keys_are_identifiers(claims_by_target):
    assert claims_by_target["customers.id"].attributes["semantic_type"] == "identifier"
    assert claims_by_target["orders.id"].attributes["semantic_type"] == "identifier"


def test_financial_column_is_high_stakes(claims_by_target):
    amount = claims_by_target["orders.amount"]
    assert amount.attributes["semantic_type"] == "currency_amount"
    assert amount.attributes.get("high_stakes") is True
    assert amount.sign_off is SignOff.PENDING  # financial => sign-off required


def test_status_is_categorical(claims_by_target):
    assert claims_by_target["customers.status"].attributes["semantic_type"] == "categorical_enum"


def test_ledger_persists_and_renders(claims_by_target):
    # rendering exercised separately to keep the fixture simple
    conn = build(sqlite3.connect(":memory:"))
    with tempfile.TemporaryDirectory() as tmp:
        orch = Orchestrator(
            collectors=[SchemaCollector(conn), ProfilerCollector(conn)],
            gateway=BoundaryGateway(PrivacyTier.METADATA_ONLY),
            ledger=LedgerStore(Path(tmp)),
        )
        orch.run_pass()
        assert len(orch.ledger.all()) == len(claims_by_target)
        doc = orch.ledger.render_dictionary()
        assert "# Data Dictionary" in doc
        assert "customers" in doc and "orders" in doc
