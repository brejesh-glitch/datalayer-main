"""PostgreSQL Semantic Pipeline Orchestrator.

1. Connects to PostgreSQL in read-only mode (privacy-safe).
2. Runs the data understanding pipeline (Schema and Profiler collectors).
3. Renders a dictionary under out_postgres/ and publishes dbt semantic files.
"""

import sys
import os
from pathlib import Path

# Add src to python path
_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parent / "src"))

from datalayer.metadata_setup.sources import connect_postgres
from datalayer.metadata_setup import SchemaCollector, ProfilerCollector
from datalayer.security_boundary import BoundaryGateway, PrivacyTier
from datalayer.metadata_setup.ledger.store import LedgerStore
from datalayer.metadata_setup.loop.orchestrator import Orchestrator
from datalayer.sql_generation.semantic import compile_semantic_layer, BIPublisher

def load_dotenv():
    # Find .env in project root relative to this script
    env_path = Path(__file__).resolve().parent.parent / ".env"
    if env_path.exists():
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                os.environ[k.strip()] = v.strip()

def main():
    load_dotenv()
    dsn = os.environ.get("POSTGRES_DSN") or os.environ.get("AZURE_POSTGRES_DSN")
    if not dsn:
        print("Error: POSTGRES_DSN environment variable is not set in .env or the shell.")
        print("Format: postgresql://<user>:<password>@<host>:5432/<dbname>?sslmode=require")
        sys.exit(1)

    # 1. Connect to Postgres database in read-only mode (privacy-safe boundary constraint)
    print("Connecting to PostgreSQL in read-only mode...")
    db = connect_postgres(dsn, schema="public")

    # 2. Initialize orchestrator with collectors and boundary gateway
    out_dir = _HERE.parent / "out"
    out_dir.mkdir(exist_ok=True)
    
    orchestrator = Orchestrator(
        collectors=[
            SchemaCollector(db),
            ProfilerCollector(db),
        ],
        gateway=BoundaryGateway(PrivacyTier.METADATA_ONLY),
        ledger=LedgerStore(out_dir),
    )

    print("Running metadata setup & profiling loop...")
    claims = orchestrator.run_pass()

    # 3. Output results
    dict_path = out_dir / "dictionary.md"
    dict_path.write_text(orchestrator.ledger.render_dictionary())
    print(f"\nData dictionary successfully rendered under: {dict_path}")

    # 4. Compile semantic layer and publish dbt schemas
    layer = compile_semantic_layer(claims)
    dbt_written = BIPublisher().write(layer, out_dir / "dbt")
    print(f"Published {len(dbt_written)} dbt files to {out_dir / 'dbt/'}")

if __name__ == "__main__":
    main()
