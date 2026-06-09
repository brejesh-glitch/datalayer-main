from __future__ import annotations

import re
from pathlib import Path
from datalayer.sql_generation.semantic.models import SemanticLayer
from datalayer.prompts import RELEVANCE_SYSTEM_PROMPT


class QueryRelevanceChecker:
    def __init__(
        self,
        llm_client: callable | None = None,
        ledger_dir: Path | None = None,
        layer: SemanticLayer | None = None,
    ) -> None:
        self.llm_client = llm_client
        self.ledger_dir = ledger_dir
        self.layer = layer

    # ------------------------------------------------------------------
    # Public helpers
    # ------------------------------------------------------------------

    def is_related(self, question: str, layer: SemanticLayer | None = None) -> bool:
        """Return True when the question is relevant to the database schema."""
        return self.check(question, layer)["verdict"]

    def check(self, question: str, layer: SemanticLayer | None = None) -> dict:
        """Return a structured log dict with verdict, reason, prompts and raw response.

        Keys returned:
            verdict          (bool)   – True = related, False = off-topic
            method           (str)    – "llm" | "heuristic"
            system_prompt    (str)    – system prompt sent to the LLM (or empty)
            user_prompt      (str)    – user prompt sent to the LLM (or empty)
            raw_response     (str)    – raw LLM text reply (or empty)
            reason           (str)    – human-readable explanation
        """
        if self.llm_client and self.ledger_dir:
            return self._check_llm(question)
        return self._check_heuristic(question, layer or self.layer)

    # ------------------------------------------------------------------
    # Private implementations
    # ------------------------------------------------------------------

    def _check_llm(self, question: str) -> dict:
        """LLM-backed relevance check — returns a full log dict."""
        schema_context = ""
        if self.ledger_dir:
            dict_md_path = self.ledger_dir / "dictionary.md"
            if dict_md_path.exists():
                try:
                    schema_context = dict_md_path.read_text()
                except Exception:
                    pass

        system_prompt = RELEVANCE_SYSTEM_PROMPT.format(schema_context=schema_context)
        user_prompt = f"Question: {question}"
        raw_response = ""

        try:
            raw_response = self.llm_client(system_prompt, user_prompt)
            cleaned = raw_response.strip().upper()
            if "UNRELATED" in cleaned:
                verdict = False
                reason = "LLM classified question as UNRELATED to the database schema."
            elif "RELATED" in cleaned:
                verdict = True
                reason = "LLM classified question as RELATED to the database schema."
            else:
                # Ambiguous reply — fall back to heuristic
                fallback = self._check_heuristic(question, self.layer)
                return {
                    **fallback,
                    "method": "llm+heuristic_fallback",
                    "system_prompt": system_prompt,
                    "user_prompt": user_prompt,
                    "raw_response": raw_response,
                    "reason": f"LLM reply was ambiguous ('{raw_response.strip()[:80]}'); fell back to heuristic. " + fallback["reason"],
                }
        except Exception as exc:
            fallback = self._check_heuristic(question, self.layer)
            return {
                **fallback,
                "method": "llm+heuristic_fallback",
                "system_prompt": system_prompt,
                "user_prompt": user_prompt,
                "raw_response": "",
                "reason": f"LLM call failed ({exc}); fell back to heuristic. " + fallback["reason"],
            }

        return {
            "verdict": verdict,
            "method": "llm",
            "system_prompt": system_prompt,
            "user_prompt": user_prompt,
            "raw_response": raw_response,
            "reason": reason,
        }

    def _check_heuristic(self, question: str, layer: SemanticLayer | None = None) -> dict:
        """Keyword-based relevance check — returns a full log dict."""
        if not layer:
            return {
                "verdict": True,
                "method": "heuristic",
                "system_prompt": "",
                "user_prompt": question,
                "raw_response": "",
                "reason": "No semantic layer provided; defaulting to related.",
            }

        q = question.lower()
        words = set(re.findall(r"\w+", q))

        valid_keywords: set[str] = set()
        for entity in layer.entities:
            valid_keywords.add(entity.name.lower())
            valid_keywords.add(entity.name.lower().rstrip("s"))
            for field in entity.fields:
                valid_keywords.add(field.name.lower())
        for metric in layer.metrics:
            valid_keywords.add(metric.name.lower())
            valid_keywords.add(metric.field.lower())
        for dim in layer.dimensions:
            valid_keywords.add(dim.name.lower())
            valid_keywords.add(dim.field.lower())

        matched = words & valid_keywords
        verdict = bool(matched)
        if verdict:
            reason = f"Heuristic matched keyword(s): {sorted(matched)}."
        else:
            reason = "Heuristic found no database keywords in the question."

        return {
            "verdict": verdict,
            "method": "heuristic",
            "system_prompt": "",
            "user_prompt": question,
            "raw_response": "",
            "reason": reason,
        }
