import os
from fastapi import APIRouter, HTTPException
from datalayer.api.models import AnalyzeRequest, ResolveClaimRequest
from datalayer.api.helpers import get_db_connection, OUT_DIR, db_pipeline_lock

from datalayer.metadata_setup import SchemaCollector, ProfilerCollector
from datalayer.security_boundary import BoundaryGateway, PrivacyTier
from datalayer.metadata_setup.ledger import LedgerStore
from datalayer.metadata_setup.loop.orchestrator import Orchestrator
from datalayer.metadata_setup import apply_resolution, build_question_queue
from datalayer.sql_generation.semantic import compile_semantic_layer, BIPublisher

router = APIRouter(tags=["pipeline"])

@router.post("/api/analyze")
def run_analysis(request: AnalyzeRequest):
    """Run the profile and schema collectors to generate the data dictionary ledger."""
    with db_pipeline_lock:
        try:
            conn = get_db_connection()
            OUT_DIR.mkdir(exist_ok=True)
            
            # Determine hypothesizer brain
            if request.brain == "llm":
                from datalayer.metadata_setup.inference.llm import LLMHypothesizer, make_gemini_client
                brain = LLMHypothesizer(make_gemini_client())
            elif request.brain == "hybrid":
                from datalayer.metadata_setup.inference.llm import LLMHypothesizer, make_gemini_client
                from datalayer.metadata_setup.inference.hybrid_hypothesizer import HybridHypothesizer
                llm = LLMHypothesizer(make_gemini_client())
                brain = HybridHypothesizer(llm_hypothesizer=llm)
            else:
                from datalayer.metadata_setup.inference.hypothesizer import HeuristicHypothesizer
                brain = HeuristicHypothesizer()
                
            dsn = os.environ.get("POSTGRES_DSN") or os.environ.get("AZURE_POSTGRES_DSN")
            if dsn:
                from datalayer.metadata_setup.db import PostgresDatabase
                db_conn = PostgresDatabase(conn, schema="public")
            else:
                db_conn = conn
	
            orch = Orchestrator(
                collectors=[SchemaCollector(db_conn), ProfilerCollector(db_conn)],
                gateway=BoundaryGateway(PrivacyTier.METADATA_ONLY),
                ledger=LedgerStore(OUT_DIR),
                hypothesizer=brain,
            )
            claims = orch.run_pass()
            conn.close()
            
            # Re-render dictionary.md
            dict_path = OUT_DIR / "dictionary.md"
            dict_path.write_text(orch.ledger.render_dictionary())
            
            return {
                "status": "success",
                "message": f"Inferred {len(claims)} claims successfully using '{request.brain}' brain.",
                "claims_count": len(claims)
            }
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Analysis failed: {str(e)}")

@router.get("/api/claims")
def get_claims():
    """Retrieve all claims currently recorded in the ledger."""
    store = LedgerStore(OUT_DIR)
    claims = store.all()
    
    result = []
    for c in claims:
        result.append({
            "target": c.target,
            "semantic_type": c.attributes.get("semantic_type", "unknown"),
            "references": c.attributes.get("references"),
            "confidence": c.confidence,
            "pii_class": c.pii_class.value,
            "verification_state": c.verification_state.value,
            "sign_off": c.sign_off.value,
            "tier": c.tier,
            "created_at": c.created_at.isoformat() if c.created_at else None,
            "evidence": [
                {"source": e.source.value, "detail": e.detail, "weight": e.weight}
                for e in c.evidence
            ]
        })
    return result

@router.get("/api/questions")
def get_questions():
    """Retrieve the SME question queue of pending/unverified claims."""
    store = LedgerStore(OUT_DIR)
    claims = store.all()
    queue = build_question_queue(claims)
    
    result = []
    for q in queue:
        result.append({
            "target": q.target,
            "question": q.question,
            "priority": q.priority,
            "semantic_type_guess": q.claim.attributes.get("semantic_type", "unknown"),
            "confidence": q.claim.confidence,
            "pii_class": q.claim.pii_class.value
        })
    return result

@router.post("/api/claims/resolve")
def resolve_claim(request: ResolveClaimRequest):
    """Resolve (approve, reject, or correct) a pending claim in the ledger."""
    store = LedgerStore(OUT_DIR)
    claims = store.all()
    
    claim = next((c for c in claims if c.target == request.target), None)
    if not claim:
        raise HTTPException(status_code=404, detail=f"Claim matching target '{request.target}' not found")
        
    corr_dict = {"semantic_type": request.correction} if request.correction else None
    
    try:
        updated_claim = apply_resolution(
            claim=claim,
            approved=request.approved,
            note=request.note,
            correction=corr_dict
        )
        store.upsert(updated_claim)
        
        # Update dictionary.md
        dict_path = OUT_DIR / "dictionary.md"
        dict_path.write_text(store.render_dictionary())
        
        return {
            "status": "success",
            "message": f"Claim for '{request.target}' successfully updated.",
            "target": request.target,
            "verification_state": updated_claim.verification_state.value,
            "sign_off": updated_claim.sign_off.value,
            "confidence": updated_claim.confidence,
            "semantic_type": updated_claim.attributes.get("semantic_type")
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to resolve claim: {str(e)}")

@router.post("/api/publish")
def publish_semantic():
    """Publish the confirmed semantic layer models to the output directory (dbt models)."""
    try:
        store = LedgerStore(OUT_DIR)
        claims = store.all()
        layer = compile_semantic_layer(claims)
        
        dbt_dir = OUT_DIR / "dbt"
        written_files = BIPublisher().write(layer, dbt_dir)
        
        return {
            "status": "success",
            "message": f"Successfully compiled and published {len(written_files)} dbt semantic model files.",
            "output_directory": str(dbt_dir.resolve()),
            "files": [p.name for p in written_files]
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to publish semantic layer: {str(e)}")
