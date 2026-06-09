"""Tests for the CSV loader and the CLI end-to-end (heuristic brain, no network)."""

from pathlib import Path

from datalayer.cli import main
from datalayer.metadata_setup import ProfilerCollector, SchemaCollector
from datalayer.security_boundary import BoundaryGateway, PrivacyTier
from datalayer.metadata_setup.ledger.store import LedgerStore
from datalayer.metadata_setup.loop.orchestrator import Orchestrator
from datalayer.metadata_setup.sources import load_csv_dir


def _write_csvs(d: Path) -> None:
    (d / "customers.csv").write_text(
        "id,email,status\n1,a@b.com,active\n2,c@d.com,churned\n3,e@f.com,active\n"
    )
    (d / "orders.csv").write_text(
        "id,cust_ref_id,amount\n1,1,9.99\n2,2,19.50\n3,1,4.00\n"
    )


def test_load_csv_dir_infers_types_and_tables(tmp_path):
    _write_csvs(tmp_path)
    conn = load_csv_dir(tmp_path)
    tables = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    )}
    assert tables == {"customers", "orders"}
    # id sniffed as INTEGER, email as TEXT
    types = {row[1]: row[2] for row in conn.execute('PRAGMA table_info("customers")')}
    assert types["id"] == "INTEGER"
    assert types["email"] == "TEXT"


def test_load_csv_single_file(tmp_path):
    (tmp_path / "orders.csv").write_text("id,amount\n1,9.99\n")
    conn = load_csv_dir(tmp_path / "orders.csv")
    tables = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table'"
    )}
    assert tables == {"orders"}



def test_pipeline_runs_on_loaded_csv(tmp_path):
    _write_csvs(tmp_path)
    conn = load_csv_dir(tmp_path)
    orch = Orchestrator(
        collectors=[SchemaCollector(conn), ProfilerCollector(conn)],
        gateway=BoundaryGateway(PrivacyTier.METADATA_ONLY),
        ledger=LedgerStore(tmp_path / "ledger"),
    )
    claims = {c.target: c for c in orch.run_pass()}
    assert claims["customers.email"].attributes["semantic_type"] == "email"
    # CSVs carry no PK declaration; the loader + hypothesizer must still treat each
    # table's own `id` as an identifier, not a mutual foreign key.
    assert claims["customers.id"].attributes["semantic_type"] == "identifier"
    assert claims["orders.id"].attributes["semantic_type"] == "identifier"
    assert claims["orders.cust_ref_id"].attributes["semantic_type"] == "foreign_key"
    assert claims["orders.cust_ref_id"].attributes["references"] == "customers.id"


def test_cli_writes_outputs(tmp_path, capsys):
    data = tmp_path / "data"
    data.mkdir()
    _write_csvs(data)
    out = tmp_path / "out"

    rc = main(["--csv-dir", str(data), "--out", str(out), "--publish"])
    assert rc == 0

    assert (out / "ledger.json").exists()
    assert (out / "dictionary.md").exists()
    assert (out / "dbt" / "models" / "staging" / "schema.yml").exists()

    printed = capsys.readouterr().out
    assert "# Data Dictionary" in printed
    assert "SME question queue" in printed


def test_load_env_loads_correctly(tmp_path, monkeypatch):
    import os
    from pathlib import Path
    from datalayer.cli import _load_env
    
    # Change working directory to tmp_path to isolate test
    monkeypatch.chdir(tmp_path)
    
    # Ensure KEY is not set
    monkeypatch.delenv("TEST_ENV_KEY", raising=False)
    
    # Write .env file
    p = Path(".env")
    p.write_text("TEST_ENV_KEY=some_val_123\n")
    _load_env()
    assert os.environ.get("TEST_ENV_KEY") == "some_val_123"

