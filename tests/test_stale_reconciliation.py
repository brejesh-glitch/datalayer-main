import json
import tempfile
from pathlib import Path
import pytest
from datalayer.metadata_setup.ledger.models import Claim, Evidence, EvidenceSource, PiiClass, SignOff, VerificationState
from datalayer.metadata_setup.ledger.store import LedgerStore
from datalayer.metadata_setup.loop.orchestrator import Orchestrator
from datalayer.security_boundary.gateway import BoundaryGateway, PrivacyTier
from datalayer.sql_generation.semantic.compiler import is_usable


def test_reconcile_stale_claims():
    with tempfile.TemporaryDirectory() as tmpdir:
        store = LedgerStore(Path(tmpdir))
        
        # Create initial claims
        claim1 = Claim(
            target="users.id",
            attributes={"semantic_type": "identifier"},
            confidence=0.9,
            pii_class=PiiClass.NONE,
            verification_state=VerificationState.AUTO_CONFIRMED,
            sign_off=SignOff.NOT_REQUIRED
        )
        claim2 = Claim(
            target="users.deleted_column",
            attributes={"semantic_type": "free_text"},
            confidence=0.6,
            pii_class=PiiClass.NONE,
            verification_state=VerificationState.UNVERIFIED,
            sign_off=SignOff.PENDING
        )
        
        store.upsert(claim1)
        store.upsert(claim2)
        
        # Reconcile when only users.id is active
        store.reconcile_stale_claims(active_claim_ids={"users.id"})
        
        claims = {c.target: c for c in store.all()}
        
        # Verify active claim is untouched
        assert claims["users.id"].verification_state == VerificationState.AUTO_CONFIRMED
        
        # Verify stale claim is archived
        stale = claims["users.deleted_column"]
        assert stale.verification_state == VerificationState.ARCHIVED
        assert any(e.detail == "Source data was removed" for e in stale.evidence)
        assert not is_usable(stale)


def test_orchestrator_ledger_backup_and_reconcile():
    import sqlite3
    from datalayer.metadata_setup import SchemaCollector, ProfilerCollector
    from synthetic_db import build

    conn = build(sqlite3.connect(":memory:"))
    
    with tempfile.TemporaryDirectory() as tmpdir:
        ledger_dir = Path(tmpdir)
        store = LedgerStore(ledger_dir)
        
        # Create an orchestrator
        orch = Orchestrator(
            collectors=[SchemaCollector(conn), ProfilerCollector(conn)],
            gateway=BoundaryGateway(PrivacyTier.METADATA_ONLY),
            ledger=store,
        )
        
        # First pass (no ledger exists yet)
        claims = orch.run_pass()
        
        backup_dir = ledger_dir / "backups"
        assert not backup_dir.exists() or len(list(backup_dir.glob("*.json"))) == 0
        
        # Now ledger exists. Write a dummy dictionary.md to test backup.
        dict_file = ledger_dir / "dictionary.md"
        dict_file.write_text("Hello dictionary")

        # Run a second pass and verify backups are created.
        orch.run_pass()
        
        assert backup_dir.exists()
        backups = list(backup_dir.glob("ledger_backup_*.json"))
        assert len(backups) == 1
        
        dict_backups = list(backup_dir.glob("dictionary_backup_*.md"))
        assert len(dict_backups) == 1
        assert dict_backups[0].read_text() == "Hello dictionary"
        
        # Verify backup content is valid json and contains target fields
        backup_content = json.loads(backups[0].read_text())
        assert len(backup_content) > 0
        assert "target" in backup_content[0]
