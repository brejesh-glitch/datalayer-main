import sys
import os
from pathlib import Path

# Add src to Python path for reliability
_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parent / "src"))

import uvicorn
from datalayer.api.helpers import DB_PATH, OUT_DIR

if __name__ == "__main__":
    dsn = os.environ.get("POSTGRES_DSN") or os.environ.get("AZURE_POSTGRES_DSN")
    if not dsn and not DB_PATH.exists():
        print(f"Warning: SQLite database ({DB_PATH}) not found.")
        print("Please build it first with: python examples/setup_database.py")
        print("Creating directory configuration...")
        OUT_DIR.mkdir(exist_ok=True)
        
    port = int(os.environ.get("PORT", 8000))
    print("Starting datalayer API Server...")
    print(f"Local dashboard url: http://127.0.0.1:{port}")
    uvicorn.run("datalayer.api.main:app", host="127.0.0.1", port=port, reload=True)
