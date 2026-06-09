import json
from fastapi import APIRouter, HTTPException
from datalayer.api.models import AskRequest
from datalayer.api.helpers import get_db_connection, get_qa_agent, OUT_DIR
from datalayer.sql_generation.models import AnswerResult

router = APIRouter(tags=["query"])

@router.post("/api/ask")
def ask_question(request: AskRequest):
    """Ask a natural language question over the confirmed semantic layer."""
    conn = None
    try:
        conn = get_db_connection()
        agent, layer, mode = get_qa_agent(conn, OUT_DIR)
        
        ans = agent.ask(request.question)
        
        # Handle integrated LLM response format vs base Heuristic response format
        if isinstance(ans, AnswerResult):
            response_data = {
                "refused": ans.refused,
                "reason": ans.reason,
                "sql": ans.sql,
                "columns": ans.columns,
                "rows": ans.rows,
                "confidence": ans.confidence,
                "provenance": ans.provenance,
                "answer": "Generated SQL query executed successfully inside privacy boundary." if not ans.refused else ans.reason,
                "mode": mode
            }
        else:
            # It's in integrated mode, which returned a string (the summary). Let's extract details from history.
            response_data = {
                "refused": "blocked" in ans.lower() or "cannot answer" in ans.lower(),
                "reason": ans if ("blocked" in ans.lower() or "cannot answer" in ans.lower()) else None,
                "sql": None,
                "columns": [],
                "rows": [],
                "confidence": 1.0,
                "provenance": [],
                "answer": ans,
                "mode": mode
            }
            
            # Read detailed metadata from history if available
            if agent.history and agent.history.query_index > 1:
                try:
                    last_idx = agent.history.query_index - 1
                    log_file = agent.history.session_dir / f"query_{last_idx}.json"
                    if log_file.exists():
                        entry = json.loads(log_file.read_text())
                        db_exec = entry.get("database_execution", {})
                        data_used = db_exec.get("data_used", {})
                        refused = "blocked" in entry.get("privacy_audit", {}).get("status", "")
                        
                        response_data.update({
                            "refused": refused,
                            "reason": entry.get("privacy_audit", {}).get("reason") if refused else None,
                            "sql": db_exec.get("sql_executed"),
                            "columns": data_used.get("columns", []),
                            "rows": data_used.get("rows", []),
                            "provenance": list(entry.get("metadata_used", {}).keys()),
                        })
                except Exception as ex:
                    print(f"Error parsing history log: {ex}")
                    
        return response_data
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Error running Question Agent: {str(e)}")
    finally:
        if conn:
            conn.close()
