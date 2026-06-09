import os
import sys
import json
import csv
import re
import sqlite3
import threading
from pathlib import Path
from typing import Any, Optional
from fastapi import HTTPException
from urllib.parse import urlparse, urlunparse

# Path config relative to the project root
_HERE = Path(__file__).resolve().parent
PROJECT_ROOT = _HERE.parent.parent.parent # src/datalayer/api -> project root

DB_PATH = PROJECT_ROOT / "data.db"
OUT_DIR = PROJECT_ROOT / "out"

db_pipeline_lock = threading.Lock()

from datalayer.metadata_setup.ledger import LedgerStore
from datalayer.security_boundary import BoundaryGateway, PrivacyTier
from datalayer.sql_generation.semantic import compile_semantic_layer
from datalayer.sql_generation import QuestionAgent

def load_dotenv():
    # Find .env in project root
    env_path = PROJECT_ROOT / ".env"
    if env_path.exists():
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                os.environ[k.strip()] = v.strip()

# Run dotenv load immediately upon helper package import
load_dotenv()

def get_db_connection() -> Any:
    dsn = os.environ.get("POSTGRES_DSN") or os.environ.get("AZURE_POSTGRES_DSN")
    if dsn:
        try:
            import psycopg2
            conn = psycopg2.connect(dsn)
            conn.set_session(readonly=True, autocommit=True)
            return conn
        except ImportError:
            raise HTTPException(
                status_code=500,
                detail="PostgreSQL driver is not installed. Please run: pip install psycopg2-binary"
            )
        except Exception as e:
            raise HTTPException(
                status_code=500,
                detail=f"Failed to connect to PostgreSQL database: {str(e)}"
            )
    else:
        if not DB_PATH.exists():
            raise HTTPException(
                status_code=404,
                detail="SQLite database (data.db) not found. Please build it first using database setup controls."
            )
        # Open read-only for security as per datalayer architecture
        return sqlite3.connect(f"file:{DB_PATH.as_posix()}?mode=ro", uri=True)

def get_qa_agent(conn: Any, out_dir: Path):
    has_api_key = bool(os.environ.get("GEMINI_API_KEY"))
    
    # Load claims & compile semantic layer
    store = LedgerStore(out_dir)
    claims = store.all()
    layer = compile_semantic_layer(claims)
    
    if has_api_key:
        try:
            from datalayer.metadata_setup.inference.llm import make_gemini_client
            from datalayer.sql_generation.planner import LLMPlanner as QueryPlanner
            from datalayer.sql_generation.sql_sensor import SQLSensor
            
            llm_client = make_gemini_client()
            planner = QueryPlanner(out_dir, llm_client)
            sensor = SQLSensor(conn, BoundaryGateway(PrivacyTier.METADATA_ONLY))
            
            agent = QuestionAgent(
                planner=planner,
                sensor=sensor,
                history_dir=out_dir / "qa_history"
            )
            return agent, layer, "llm"
        except Exception as e:
            print(f"Failed to initialize LLM Q&A Agent: {e}. Falling back to Heuristic mode.")
            
    # Heuristic fallback
    agent = QuestionAgent(
        connection=conn,
        gateway=BoundaryGateway(PrivacyTier.METADATA_ONLY),
        layer=layer
    )
    return agent, layer, "heuristic"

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
        return "REAL"
    return "TEXT"

def _infer_type_pg(values: list[str]) -> str:
    seen = [v for v in values if v != ""]
    if not seen:
        return "TEXT"
    if all(_looks_int(v) for v in seen):
        return "INTEGER"
    if all(_looks_float(v) for v in seen):
        return "DOUBLE PRECISION"
    return "TEXT"

def _clean_identifier(name: str) -> str:
    cleaned = re.sub(r"\W+", "_", name.strip().lower()).strip("_")
    if cleaned[0].isdigit():
        cleaned = f"c_{cleaned}"
    return cleaned

def build_sqlite_db_internal():
    if DB_PATH.exists():
        try:
            DB_PATH.unlink()
        except Exception:
            pass
        
    conn = sqlite3.connect(DB_PATH.as_posix())
    csv_dir = PROJECT_ROOT / "data"
    if not csv_dir.exists():
        raise FileNotFoundError("CSV data directory 'data' not found.")
        
    for csv_path in csv_dir.glob("*.csv"):
        table_name = csv_path.stem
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
        conn.execute(f'CREATE TABLE "{table_name}" ({", ".join(col_defs)})')
        
        cols_str = ", ".join([f'"{h}"' for h in headers])
        placeholders = ", ".join(["?"] * len(headers))
        insert_sql = f'INSERT INTO "{table_name}" ({cols_str}) VALUES ({placeholders})'
        processed_rows = [[val.strip() if val.strip() != "" else None for val in r] for r in rows]
        conn.executemany(insert_sql, processed_rows)
            
    conn.commit()
    conn.close()

def build_postgres_db_internal(dsn: str, schema: str = "public"):
    import psycopg2
    target_db = "datalayer"
    parsed = urlparse(dsn)
    
    default_dsn = urlunparse(parsed._replace(path="/postgres"))
    try:
        sys_conn = psycopg2.connect(default_dsn)
    except Exception:
        sys_conn = psycopg2.connect(dsn)
        
    sys_conn.autocommit = True
    with sys_conn.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (target_db,))
        exists = cur.fetchone()
        if not exists:
            cur.execute(f'CREATE DATABASE "{target_db}"')
    sys_conn.close()

    target_dsn = urlunparse(parsed._replace(path=f"/{target_db}"))
    conn = psycopg2.connect(target_dsn)
    conn.autocommit = True
    
    csv_dir = PROJECT_ROOT / "data"
    if not csv_dir.exists():
        raise FileNotFoundError("CSV data directory 'data' not found.")
        
    # Drop tables that no longer correspond to any CSV files in the data directory
    active_tables = {_clean_identifier(csv_path.stem) for csv_path in csv_dir.glob("*.csv")}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = %s AND table_type = 'BASE TABLE'",
            (schema,)
        )
        db_tables = {row[0] for row in cur.fetchall()}
        to_drop = db_tables - active_tables
        for table in to_drop:
            print(f"[Watcher/Database] Dropping removed table: {table}")
            cur.execute(f'DROP TABLE IF EXISTS "{schema}"."{table}" CASCADE')

    for csv_path in csv_dir.glob("*.csv"):
        table_name = _clean_identifier(csv_path.stem)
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
            t = _infer_type_pg([r[col_idx] for r in rows if col_idx < len(r)])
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
            processed_rows = [[val.strip() if val.strip() != "" else None for val in r] for r in rows]
            cur.executemany(insert_sql, processed_rows)
            
    conn.close()

def save_config(postgres_dsn: Optional[str] = None, gemini_api_key: Optional[str] = None):
    env_path = PROJECT_ROOT / ".env"
    lines = []
    keys_written = set()
    if env_path.exists():
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                line_stripped = line.strip()
                if not line_stripped or line_stripped.startswith("#") or "=" not in line_stripped:
                    lines.append(line)
                    continue
                k, v = line_stripped.split("=", 1)
                k = k.strip()
                if k == "POSTGRES_DSN" and postgres_dsn is not None:
                    lines.append(f"POSTGRES_DSN = {postgres_dsn}\n")
                    keys_written.add("POSTGRES_DSN")
                elif k == "GEMINI_API_KEY" and gemini_api_key is not None:
                    lines.append(f"GEMINI_API_KEY = {gemini_api_key}\n")
                    keys_written.add("GEMINI_API_KEY")
                else:
                    lines.append(line)
    
    if "POSTGRES_DSN" not in keys_written and postgres_dsn is not None:
        lines.append(f"POSTGRES_DSN = {postgres_dsn}\n")
    if "GEMINI_API_KEY" not in keys_written and gemini_api_key is not None:
        lines.append(f"GEMINI_API_KEY = {gemini_api_key}\n")
        
    with open(env_path, "w", encoding="utf-8") as f:
        f.writelines(lines)
        
    if postgres_dsn is not None:
        os.environ["POSTGRES_DSN"] = postgres_dsn
    if gemini_api_key is not None:
        os.environ["GEMINI_API_KEY"] = gemini_api_key
