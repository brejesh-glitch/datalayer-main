"""Interactive Q&A Agent Script.

Allows asking questions over the configured SQLite database (data.db) 
using the compiled semantic definitions from out/, logging session-wise
interactions to out_llm/qa_history.json.
"""

import sys
import os
from pathlib import Path

# Add src and root to python path for reliability
_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parent / "src"))
sys.path.insert(0, str(_HERE.parent))

import sqlite3  # noqa: E402
from datalayer.security_boundary.gateway import BoundaryGateway, PrivacyTier  # noqa: E402
from datalayer.sql_generation.planner import LLMPlanner as QueryPlanner  # noqa: E402
from datalayer.sql_generation.sql_sensor import SQLSensor  # noqa: E402
from datalayer.sql_generation.agent import QuestionAgent  # noqa: E402
from datalayer.metadata_setup.inference.llm import make_gemini_client  # noqa: E402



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

def main() -> int:
    load_dotenv()
    
    out_dir = Path("out")
    if not (out_dir / "ledger.json").exists():
        print(f"Error: Semantic layer ledger not found under {out_dir}. Please run setup pipeline first.")
        return 1

    dsn = os.environ.get("POSTGRES_DSN") or os.environ.get("AZURE_POSTGRES_DSN")
    
    if dsn:
        print(f"Connecting to PostgreSQL database: {dsn.split('@')[-1]}...")
        try:
            import psycopg2
            connection = psycopg2.connect(dsn)
        except ImportError:
            print("Error: PostgreSQL driver is not installed. Run: pip install psycopg2-binary")
            return 1
    else:
        db_path = Path("data.db")
        if not db_path.exists():
            print(f"Error: SQLite database {db_path} not found. Please run setup_database.py first.")
            return 1
        print("Connecting to SQLite database (data.db)...")
        connection = sqlite3.connect(db_path)

    # 1. Initialize dependencies
    print("Starting Q&A Agent...")
    gateway = BoundaryGateway(PrivacyTier(0))
    llm_client = make_gemini_client()
    
    planner = QueryPlanner(out_dir, llm_client)
    sensor = SQLSensor(connection, gateway)
    
    # Logs sessions into out_llm/qa_history.json
    agent = QuestionAgent(planner, sensor, Path("out_llm"))

    # 2. Interactive Loop
    print("\nQuestion Agent ready. Type 'quit' to exit.")
    while True:
        try:
            question = input("Ask a question about your data > ")
            if question.strip().lower() in ("quit", "exit"):
                break
            if not question.strip():
                continue
                
            answer = agent.ask(question, layer=None)
            print(f"\nAgent: {answer}\n")
        except KeyboardInterrupt:
            break
        except Exception as e:
            print(f"Error: {e}")
            
    print("\nGoodbye!")
    return 0

if __name__ == "__main__":
    sys.exit(main())
