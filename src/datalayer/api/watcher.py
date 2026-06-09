import os
import time
import threading
from pathlib import Path
from datalayer.api.helpers import (
    db_pipeline_lock,
    PROJECT_ROOT,
    DB_PATH,
    OUT_DIR,
    build_sqlite_db_internal,
    build_postgres_db_internal,
    get_db_connection,
)
from datalayer.metadata_setup.loop.orchestrator import Orchestrator
from datalayer.metadata_setup import SchemaCollector, ProfilerCollector
from datalayer.security_boundary import BoundaryGateway, PrivacyTier
from datalayer.metadata_setup.ledger import LedgerStore

class DataDirectoryWatcher:
    def __init__(self, interval: float = 3.0):
        self.interval = interval
        self.data_dir = PROJECT_ROOT / "data"
        self.stop_event = threading.Event()
        self.thread = None
        self.file_states = {}  # maps file path -> (mtime, size)
        
    def start(self):
        if not self.data_dir.exists():
            self.data_dir.mkdir(parents=True, exist_ok=True)
            print(f"[Watcher] Created data directory at {self.data_dir}")
            
        # Initialize file states so we don't trigger a run immediately on startup 
        # unless files actually change afterward, or if the database is missing.
        self.file_states = self._get_current_states()
        
        self.stop_event.clear()
        self.thread = threading.Thread(target=self._run_loop, daemon=True)
        self.thread.start()
        print("[Watcher] Background file watcher started.")

    def stop(self):
        if self.thread and self.thread.is_alive():
            print("[Watcher] Stopping background file watcher...")
            self.stop_event.set()
            self.thread.join(timeout=2.0)
            print("[Watcher] Background file watcher stopped.")

    def _get_current_states(self) -> dict:
        states = {}
        for csv_file in self.data_dir.glob("*.csv"):
            try:
                stat = csv_file.stat()
                states[str(csv_file)] = (stat.st_mtime, stat.st_size)
            except Exception:
                pass
        return states

    def _run_loop(self):
        while not self.stop_event.wait(self.interval):
            try:
                current_states = self._get_current_states()
                if self._has_changes(current_states):
                    print("[Watcher] Changes detected in data/ directory. Triggering pipeline...")
                    self.file_states = current_states
                    self._trigger_pipeline()
            except Exception as e:
                print(f"[Watcher] Error in watcher loop: {e}")

    def _has_changes(self, current_states: dict) -> bool:
        # Check for added or modified files
        for path, state in current_states.items():
            if path not in self.file_states:
                print(f"[Watcher] New file detected: {Path(path).name}")
                return True
            if self.file_states[path] != state:
                print(f"[Watcher] File modified: {Path(path).name}")
                return True
                
        # Check for removed files
        for path in self.file_states:
            if path not in current_states:
                print(f"[Watcher] File removed: {Path(path).name}")
                return True
                
        return False

    def _trigger_pipeline(self):
        # Acquire global db/pipeline lock
        with db_pipeline_lock:
            try:
                dsn = os.environ.get("POSTGRES_DSN") or os.environ.get("AZURE_POSTGRES_DSN")
                
                # 1. Rebuild database from CSV
                print("[Watcher] Rebuilding database tables from CSV...")
                if dsn:
                    build_postgres_db_internal(dsn)
                    db_type = "PostgreSQL"
                else:
                    build_sqlite_db_internal()
                    db_type = "SQLite"
                print(f"[Watcher] Database successfully reloaded for {db_type}.")

                # 2. Setup perception pipeline / orchestrator
                print("[Watcher] Initializing orchestrator perception pipeline...")
                conn = get_db_connection()
                OUT_DIR.mkdir(exist_ok=True)
                
                # Determine hypothesizer brain (default to hybrid/llm if key exists, else heuristic)
                if os.environ.get("GEMINI_API_KEY"):
                    try:
                        from datalayer.metadata_setup.inference.llm import LLMHypothesizer, make_gemini_client
                        from datalayer.metadata_setup.inference.hybrid_hypothesizer import HybridHypothesizer
                        llm = LLMHypothesizer(make_gemini_client())
                        brain = HybridHypothesizer(llm_hypothesizer=llm)
                        brain_name = "hybrid"
                    except Exception as e:
                        print(f"[Watcher] Failed to initialize LLM brain: {e}. Falling back to Heuristic.")
                        from datalayer.metadata_setup.inference.hypothesizer import HeuristicHypothesizer
                        brain = HeuristicHypothesizer()
                        brain_name = "heuristic"
                else:
                    from datalayer.metadata_setup.inference.hypothesizer import HeuristicHypothesizer
                    brain = HeuristicHypothesizer()
                    brain_name = "heuristic"
                    
                if dsn:
                    from datalayer.metadata_setup.db import PostgresDatabase
                    db_conn = PostgresDatabase(conn, schema="public")
                else:
                    db_conn = conn

                # Clean up claims for tables that are no longer in the active CSV files
                from datalayer.api.helpers import _clean_identifier
                active_tables = set()
                for csv_path in self.data_dir.glob("*.csv"):
                    active_tables.add(csv_path.stem)
                    active_tables.add(_clean_identifier(csv_path.stem))
                
                ledger_store = LedgerStore(OUT_DIR)
                all_claims = ledger_store.all()
                filtered_claims = []
                for c in all_claims:
                    table_name = c.target.split(".", 1)[0]
                    if table_name in active_tables:
                        filtered_claims.append(c)
                
                if len(filtered_claims) < len(all_claims):
                    import json
                    from datalayer.metadata_setup.ledger.store import _claim_key, _claim_to_dict
                    ordered = sorted(filtered_claims, key=_claim_key)
                    ledger_store.path.write_text(
                        json.dumps([_claim_to_dict(c) for c in ordered], indent=2, sort_keys=True)
                        + "\n"
                    )
                    print(f"[Watcher] Cleaned up deleted/moved tables from ledger.json. Claims: {len(all_claims)} -> {len(filtered_claims)}")

                orch = Orchestrator(
                    collectors=[SchemaCollector(db_conn), ProfilerCollector(db_conn)],
                    gateway=BoundaryGateway(PrivacyTier.METADATA_ONLY),
                    ledger=ledger_store,
                    hypothesizer=brain,
                )
                
                # 3. Run the analysis pass
                claims = orch.run_pass()
                conn.close()
                
                # 4. Update dictionary.md
                dict_path = OUT_DIR / "dictionary.md"
                dict_path.write_text(orch.ledger.render_dictionary())
                
                print(f"[Watcher] Pipeline auto-run completed! Inferred {len(claims)} claims using '{brain_name}' brain.")
            except Exception as e:
                print(f"[Watcher] Pipeline auto-run failed: {e}")
