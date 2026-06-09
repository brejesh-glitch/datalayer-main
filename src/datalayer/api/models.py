from pydantic import BaseModel
from typing import Optional

class ResolveClaimRequest(BaseModel):
    target: str
    approved: bool
    note: Optional[str] = None
    correction: Optional[str] = None

class AskRequest(BaseModel):
    question: str

class AnalyzeRequest(BaseModel):
    brain: Optional[str] = "heuristic"  # heuristic, llm, hybrid

class ConfigUpdateRequest(BaseModel):
    postgres_dsn: Optional[str] = None
    gemini_api_key: Optional[str] = None
