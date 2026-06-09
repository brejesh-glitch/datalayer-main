"""Database and Semantic Layer Setup Script.

1. Loads CSV files from data/ directory into a SQLite database (data.db).
2. Runs the data understanding pipeline to infer types, verify relationships,
   and compile the semantic dictionary under out/.
"""

import sys
from pathlib import Path

# Add src to python path for reliability
_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parent / "src"))

import sqlite3  # noqa: E402
import csv  # noqa: E402
from datalayer.metadata_setup import SchemaCollector, ProfilerCollector, QueryLogCollector  # noqa: E402
from datalayer.security_boundary.gateway import BoundaryGateway, PrivacyTier  # noqa: E402
from datalayer.metadata_setup.ledger.store import LedgerStore  # noqa: E402
from datalayer.metadata_setup.loop.orchestrator import Orchestrator  # noqa: E402
from datalayer.sql_generation.semantic import BIPublisher, compile_semantic_layer  # noqa: E402

def build_sqlite_db():
    db_path = Path("data.db")
    if db_path.exists():
        db_path.unlink()
        
    print("Initializing SQLite database data.db...")
    conn = sqlite3.connect(db_path)
    
    csv_dir = Path("data")
    if not csv_dir.exists():
        print("Error: 'data' folder containing CSV files not found.")
        sys.exit(1)
        
    for csv_path in csv_dir.glob("*.csv"):
        table_name = csv_path.stem
        print(f"Loading {csv_path.name} -> table {table_name}")
        
        try:
            with open(csv_path, "r", encoding="utf-8") as f:
                reader = csv.reader(f)
                headers = next(reader)
                rows = list(reader)
        except UnicodeDecodeError:
            with open(csv_path, "r", encoding="latin-1") as f:
                reader = csv.reader(f)
                headers = next(reader)
                rows = list(reader)
        col_defs = []
            
        pk_col = None
        # Identify the primary key column (first column named 'id' or ending in '_id')
        for header in headers:
            if header.lower() == "id" or header.lower().endswith("_id"):
                pk_col = header
                break

        for col_idx, header in enumerate(headers):
            val = ""
            for r in rows:
                if len(r) > col_idx and r[col_idx].strip():
                    val = r[col_idx].strip()
                    break
            
            if not val:
                t = "TEXT"
            elif val.isdigit():
                t = "INTEGER"
            else:
                try:
                    float(val)
                    t = "REAL"
                except ValueError:
                    t = "TEXT"
            
            if header == pk_col:
                col_defs.append(f'"{header}" {t} PRIMARY KEY NOT NULL')
            else:
                col_defs.append(f'"{header}" {t}')
                
        conn.execute(f'DROP TABLE IF EXISTS "{table_name}"')
        create_sql = f'CREATE TABLE "{table_name}" ({", ".join(col_defs)})'
        try:
            conn.execute(create_sql)
        except Exception as e:
            print(f"FAILED SQL: {create_sql}")
            raise e
        
        cols_str = ", ".join([f'"{h}"' for h in headers])
        placeholders = ", ".join(["?"] * len(headers))
        insert_sql = f'INSERT INTO "{table_name}" ({cols_str}) VALUES ({placeholders})'
        # Convert empty values to None so SQLite stores them as true NULL values
        processed_rows = [[val.strip() if val.strip() != "" else None for val in r] for r in rows]
        conn.executemany(insert_sql, processed_rows)
            
    conn.commit()
    conn.close()
    print("SQLite database data.db successfully built!")

def run_semantic_pipeline():
    print("\nRunning semantic understanding pipeline with HybridHypothesizer...")
    conn = sqlite3.connect("data.db")
    out_dir = Path("out")
    out_dir.mkdir(exist_ok=True)
    
    from datalayer.metadata_setup.inference.llm import make_gemini_client, LLMHypothesizer
    from datalayer.metadata_setup.inference.hybrid_hypothesizer import HybridHypothesizer
    
    llm_client = make_gemini_client()
    llm_hyp = LLMHypothesizer(llm_client)
    hybrid_hyp = HybridHypothesizer(llm_hypothesizer=llm_hyp)
    
    orchestrator = Orchestrator(
        collectors=[
            SchemaCollector(conn),
            ProfilerCollector(conn),
        ],
        gateway=BoundaryGateway(PrivacyTier.ARTIFACTS),
        ledger=LedgerStore(out_dir),
        hypothesizer=hybrid_hyp,
    )
    
    claims = orchestrator.run_pass()
    conn.close()
    
    # Write dictionary.md
    dict_path = out_dir / "dictionary.md"
    dict_path.write_text(orchestrator.ledger.render_dictionary())
    
    # Compile and publish dbt / BI semantic files
    layer = compile_semantic_layer(claims)
    written = BIPublisher().write(layer, out_dir / "dbt")
    
    print(f"Discovered {len(claims)} claims and generated data dictionary under {out_dir}/")
    print(f"Published {len(written)} dbt files to {out_dir / 'dbt/'}")

if __name__ == "__main__":
    build_sqlite_db()
    run_semantic_pipeline()
    print("\nSetup finished successfully!")
