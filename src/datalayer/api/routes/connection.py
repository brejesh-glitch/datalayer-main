import os
from fastapi import APIRouter, HTTPException
from datalayer.api.models import ConfigUpdateRequest
from datalayer.api.helpers import (
    DB_PATH,
    get_db_connection,
    save_config,
    build_postgres_db_internal,
    build_sqlite_db_internal,
    db_pipeline_lock,
)

router = APIRouter(tags=["connection"])

@router.get("/api/connection-status")
def get_connection_status():
    """Check if the database connection is available and retrieve basic stats."""
    dsn = os.environ.get("POSTGRES_DSN") or os.environ.get("AZURE_POSTGRES_DSN") or ""
    db_exists = bool(dsn) or DB_PATH.exists()
    ledger_exists = (DB_PATH.parent / "out" / "ledger.json").exists()
    
    tables = []
    if db_exists:
        try:
            conn = get_db_connection()
            cursor = conn.cursor()
            if dsn:
                cursor.execute(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = %s AND table_type = 'BASE TABLE' "
                    "ORDER BY table_name",
                    ("public",)
                )
            else:
                cursor.execute("SELECT name FROM sqlite_master WHERE type='table';")
            tables = [r[0] for r in cursor.fetchall() if not r[0].startswith("sqlite_")]
            conn.close()
        except Exception as e:
            return {
                "status": "error",
                "message": f"Database error: {str(e)}",
                "db_exists": db_exists,
                "ledger_exists": ledger_exists,
                "postgres_dsn": dsn,
                "gemini_api_key": os.environ.get("GEMINI_API_KEY") or ""
            }

    return {
        "status": "connected" if db_exists else "disconnected",
        "db_path": "PostgreSQL Database" if dsn else str(DB_PATH.resolve()),
        "tables": tables,
        "ledger_exists": ledger_exists,
        "brain_configured": "llm" if "GEMINI_API_KEY" in os.environ else "heuristic",
        "postgres_dsn": dsn,
        "gemini_api_key": os.environ.get("GEMINI_API_KEY") or ""
    }

@router.post("/api/config")
def update_config(request: ConfigUpdateRequest):
    try:
        postgres_dsn = request.postgres_dsn.strip() if request.postgres_dsn and request.postgres_dsn.strip() else ""
        gemini_api_key = request.gemini_api_key.strip() if request.gemini_api_key and request.gemini_api_key.strip() else ""
        
        save_config(postgres_dsn, gemini_api_key)
        return {"status": "success", "message": "Configuration updated successfully."}
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to update configuration: {str(e)}")

@router.post("/api/setup-database")
def setup_database_endpoint():
    with db_pipeline_lock:
        try:
            dsn = os.environ.get("POSTGRES_DSN") or os.environ.get("AZURE_POSTGRES_DSN")
            if dsn:
                build_postgres_db_internal(dsn)
                db_type = "PostgreSQL"
            else:
                build_sqlite_db_internal()
                db_type = "SQLite"
            return {"status": "success", "message": f"Database successfully initialized/loaded for {db_type}."}
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Database initialization failed: {str(e)}")
