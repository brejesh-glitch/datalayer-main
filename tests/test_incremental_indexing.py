import json
import sqlite3
import tempfile
from pathlib import Path
import pytest

from datalayer.metadata_setup import ProfilerCollector, SchemaCollector
from datalayer.metadata_setup.ledger.models import Claim, PiiClass, SignOff, VerificationState
from datalayer.metadata_setup.ledger.store import LedgerStore
from datalayer.metadata_setup.loop.orchestrator import Orchestrator
from datalayer.security_boundary import BoundaryGateway, PrivacyTier


def create_initial_tables(conn: sqlite3.Connection):
    conn.execute("CREATE TABLE users (id INTEGER PRIMARY KEY, email TEXT, registered_at TEXT)")
    conn.execute("INSERT INTO users VALUES (1, 'alice@example.com', '2026-01-01')")
    conn.execute("INSERT INTO users VALUES (2, 'bob@example.com', '2026-01-02')")

    conn.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, user_id INTEGER, amount REAL)")
    conn.execute("INSERT INTO orders VALUES (10, 1, 99.99)")
    conn.execute("INSERT INTO orders VALUES (20, 2, 49.50)")
    conn.commit()


def add_new_table(conn: sqlite3.Connection):
    conn.execute("CREATE TABLE products (product_id INTEGER PRIMARY KEY, name TEXT, price REAL)")
    conn.execute("INSERT INTO products VALUES (100, 'Widget', 9.99)")
    conn.execute("INSERT INTO products VALUES (201, 'Gadget', 19.99)")
    conn.commit()


def test_incremental_indexing_flow(capsys):
    conn = sqlite3.connect(":memory:")
    create_initial_tables(conn)

    with tempfile.TemporaryDirectory() as tmpdir:
        ledger_dir = Path(tmpdir)
        store = LedgerStore(ledger_dir)

        # 1. Run first pass on users & orders
        orch = Orchestrator(
            collectors=[SchemaCollector(conn), ProfilerCollector(conn)],
            gateway=BoundaryGateway(PrivacyTier.METADATA_ONLY),
            ledger=store,
        )
        
        claims_p1 = orch.run_pass()
        p1_targets = {c.target for c in claims_p1}
        assert "users.email" in p1_targets
        assert "orders.amount" in p1_targets
        
        # Verify schema.json and profiler.json exist and contain both tables
        schema_path = ledger_dir / "schema.json"
        profiler_path = ledger_dir / "profiler.json"
        
        assert schema_path.exists()
        assert profiler_path.exists()
        
        schema_p1 = json.loads(schema_path.read_text())
        assert {t["name"] for t in schema_p1["tables"]} == {"users", "orders"}
        
        prof_p1 = json.loads(profiler_path.read_text())
        assert {fp["table"] for fp in prof_p1["fingerprints"]} == {"users", "orders"}

        # Clear stdout capture
        capsys.readouterr()

        # 2. Add new table products and run pass again
        add_new_table(conn)
        
        # Run second pass
        claims_p2 = orch.run_pass()
        p2_targets = {c.target for c in claims_p2}
        
        # Check standard output console print
        captured = capsys.readouterr()
        assert "Table users already processed, skipping..." in captured.out
        assert "Table orders already processed, skipping..." in captured.out
        assert "Table products already processed" not in captured.out

        # Verify products claims are present and active
        assert "products.name" in p2_targets
        assert "users.email" in p2_targets
        
        # Verify schema.json and profiler.json are merged complete
        schema_p2 = json.loads(schema_path.read_text())
        assert {t["name"] for t in schema_p2["tables"]} == {"users", "orders", "products"}
        
        prof_p2 = json.loads(profiler_path.read_text())
        assert {fp["table"] for fp in prof_p2["fingerprints"]} == {"users", "orders", "products"}

        # Verify ledger.json contains all claims and users/orders claims are NOT archived
        all_claims = {c.target: c for c in store.all()}
        assert all_claims["users.email"].verification_state != VerificationState.ARCHIVED
        assert all_claims["orders.amount"].verification_state != VerificationState.ARCHIVED
        assert all_claims["products.name"].verification_state != VerificationState.ARCHIVED

        # 3. Drop table users and run a third pass
        conn.execute("DROP TABLE users")
        conn.commit()

        capsys.readouterr()
        claims_p3 = orch.run_pass()
        p3_targets = {c.target for c in claims_p3}

        # Check console output logs: users should not be skipped anymore (since it's dropped)
        captured = capsys.readouterr()
        assert "Table users" not in captured.out
        assert "Table orders already processed, skipping..." in captured.out
        assert "Table products already processed, skipping..." in captured.out

        # Verify users table claims are now archived
        all_claims_p3 = {c.target: c for c in store.all()}
        assert all_claims_p3["users.email"].verification_state == VerificationState.ARCHIVED
        assert any(e.detail == "Source data was removed" for e in all_claims_p3["users.email"].evidence)

        # Verify orders and products remain active (not archived)
        assert all_claims_p3["orders.amount"].verification_state != VerificationState.ARCHIVED
        assert all_claims_p3["products.name"].verification_state != VerificationState.ARCHIVED
