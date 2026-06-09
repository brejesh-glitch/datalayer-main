"""PostgreSQL Database Loader and Setup Script.

1. Connects to PostgreSQL database.
2. Dynamically infers table schemas from CSV headers and data types.
3. Loads data from data/ directory to the PostgreSQL database tables.
"""

import sys
import csv
import os
from pathlib import Path

# Add src to python path for reliability
_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parent / "src"))

try:
    import psycopg2
except ImportError:
    print("Error: Postgres support is missing. Run: pip install psycopg2-binary")
    sys.exit(1)

def _looks_int(v: str) -> bool:
    try:
        int(v)
        return True
    except ValueError:
        return False

def _looks_float(v: str) -> bool:
    try:
        float(v)
        return True
    except ValueError:
        return False

def _infer_type(values: list[str]) -> str:
    seen = [v for v in values if v != ""]
    if not seen:
        return "TEXT"
    if all(_looks_int(v) for v in seen):
        return "INTEGER"
    if all(_looks_float(v) for v in seen):
        return "DOUBLE PRECISION"
    return "TEXT"

def _clean_identifier(name: str) -> str:
    import re
    cleaned = re.sub(r"\W+", "_", name.strip().lower()).strip("_")
    if cleaned[0].isdigit():
        cleaned = f"c_{cleaned}"
    return cleaned

def upload_csvs_to_postgres(dsn: str, schema: str = "public"):
    from urllib.parse import urlparse, urlunparse
    
    target_db = "datalayer"
    parsed = urlparse(dsn)
    
    default_dsn = urlunparse(parsed._replace(path="/postgres"))
    print(f"Connecting to default 'postgres' database to ensure target database '{target_db}' exists...")
    try:
        sys_conn = psycopg2.connect(default_dsn)
    except Exception:
        sys_conn = psycopg2.connect(dsn)
        
    sys_conn.autocommit = True
    with sys_conn.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (target_db,))
        exists = cur.fetchone()
        if not exists:
            print(f"Creating database '{target_db}'...")
            cur.execute(f'CREATE DATABASE "{target_db}"')
        else:
            print(f"Database '{target_db}' already exists.")
    sys_conn.close()

    print(f"Connecting to target database '{target_db}'...")
    target_dsn = urlunparse(parsed._replace(path=f"/{target_db}"))
    conn = psycopg2.connect(target_dsn)
    conn.autocommit = True
    
    csv_dir = _HERE.parent / "data"
    if not csv_dir.exists():
        print(f"Error: 'data' folder containing CSV files not found at {csv_dir}.")
        sys.exit(1)
        
    for csv_path in csv_dir.glob("*.csv"):
        table_name = _clean_identifier(csv_path.stem)
        print(f"Loading {csv_path.name} -> table {schema}.{table_name}...")
        
        try:
            with open(csv_path, "r", encoding="utf-8") as f:
                reader = csv.reader(f)
                headers = [h.strip() for h in next(reader)]
                rows = list(reader)
        except UnicodeDecodeError:
            with open(csv_path, "r", encoding="latin-1") as f:
                reader = csv.reader(f)
                headers = [h.strip() for h in next(reader)]
                rows = list(reader)
                
        cleaned_headers = [_clean_identifier(h) for h in headers]
        col_types = []
        pk_col = None
        
        for header in cleaned_headers:
            if header == "id" or header.endswith("_id"):
                pk_col = header
                break
                
        for col_idx, header in enumerate(cleaned_headers):
            t = _infer_type([r[col_idx] for r in rows if col_idx < len(r)])
            
            if header == pk_col:
                col_types.append(f'"{header}" {t} PRIMARY KEY')
            else:
                col_types.append(f'"{header}" {t}')
                
        with conn.cursor() as cur:
            cur.execute(f'DROP TABLE IF EXISTS "{schema}"."{table_name}" CASCADE')
            
            create_sql = f'CREATE TABLE "{schema}"."{table_name}" ({", ".join(col_types)})'
            cur.execute(create_sql)
            
            cols_str = ", ".join([f'"{h}"' for h in cleaned_headers])
            placeholders = ", ".join(["%s"] * len(cleaned_headers))
            insert_sql = f'INSERT INTO "{schema}"."{table_name}" ({cols_str}) VALUES ({placeholders})'
            
            processed_rows = [
                [(val.strip() if val.strip() != "" else None) for val in r]
                for r in rows
            ]
            cur.executemany(insert_sql, processed_rows)
            print(f"Successfully loaded {len(rows)} rows into {schema}.{table_name}")

    conn.close()
    print("Database upload completed successfully!")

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

if __name__ == "__main__":
    load_dotenv()
    dsn = os.environ.get("POSTGRES_DSN") or os.environ.get("AZURE_POSTGRES_DSN")
    if not dsn:
        print("Error: POSTGRES_DSN environment variable is not set in .env or the shell.")
        print("Format: postgresql://<user>:<password>@<host>:5432/<dbname>?sslmode=require")
        sys.exit(1)
        
    upload_csvs_to_postgres(dsn)
