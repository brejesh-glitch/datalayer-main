"""Versioned store for the evidence ledger.

Persists claims as a single deterministic JSON document (sorted keys, stable order)
so git diffs are meaningful => drift detection for free. Renders a human-readable
Markdown data dictionary from the claims. JSON keeps runtime deps at zero; the
format can be swapped for per-claim YAML later without touching callers.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from datalayer.metadata_setup.ledger.models import (
    Claim,
    Evidence,
    EvidenceSource,
    PiiClass,
    SignOff,
    VerificationState,
)


def _claim_key(claim: Claim) -> str:
    """One current claim per schema object. Keying on the target alone (not
    target+semantic_type) means a re-run that *changes* a column's inferred type
    overwrites the stale claim instead of leaving a duplicate behind — which is what
    makes the git diff a true drift signal rather than an ever-growing pile."""
    return claim.target


def _claim_to_dict(claim: Claim) -> dict[str, object]:
    return {
        "target": claim.target,
        "attributes": claim.attributes,
        "confidence": claim.confidence,
        "pii_class": claim.pii_class.value,
        "verification_state": claim.verification_state.value,
        "sign_off": claim.sign_off.value,
        "tier": claim.tier,
        "created_at": claim.created_at.isoformat(),
        "evidence": [
            {"source": e.source.value, "detail": e.detail, "weight": e.weight}
            for e in claim.evidence
        ],
    }


def _claim_from_dict(d: dict[str, object]) -> Claim:
    kwargs: dict[str, object] = {}
    if d.get("created_at"):
        kwargs["created_at"] = datetime.fromisoformat(str(d["created_at"]))
    return Claim(
        target=str(d["target"]),
        attributes=dict(d["attributes"]),  # type: ignore[arg-type]
        confidence=float(d["confidence"]),  # type: ignore[arg-type]
        pii_class=PiiClass(d["pii_class"]),
        verification_state=VerificationState(d["verification_state"]),
        sign_off=SignOff(d["sign_off"]),
        tier=int(d["tier"]),  # type: ignore[arg-type]
        evidence=[
            Evidence(EvidenceSource(e["source"]), e["detail"], float(e["weight"]))
            for e in d.get("evidence", [])  # type: ignore[union-attr]
        ],
        **kwargs,  # type: ignore[arg-type]
    )


class LedgerStore:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "ledger.json"

    def all(self) -> list[Claim]:
        if not self.path.exists():
            return []
        raw = json.loads(self.path.read_text())
        return [_claim_from_dict(d) for d in raw]

    def get(self, target: str) -> list[Claim]:
        return [c for c in self.all() if c.target == target]

    def upsert(self, claim: Claim) -> None:
        claims = {_claim_key(c): c for c in self.all()}
        claims[_claim_key(claim)] = claim
        ordered = sorted(claims.values(), key=_claim_key)
        self.path.write_text(
            json.dumps([_claim_to_dict(c) for c in ordered], indent=2, sort_keys=True)
            + "\n"
        )

    def reconcile_stale_claims(self, active_claim_ids: set[str]) -> None:
        """Mark claims that are no longer active in the database as archived."""
        all_claims = self.all()
        updated = False
        for claim in all_claims:
            if claim.target not in active_claim_ids and claim.verification_state != VerificationState.ARCHIVED:
                claim.verification_state = VerificationState.ARCHIVED
                claim.evidence.append(
                    Evidence(
                        source=EvidenceSource.SME_INPUT,
                        detail="Source data was removed",
                        weight=0.0,
                    )
                )
                updated = True
        
        if updated:
            ordered = sorted(all_claims, key=_claim_key)
            self.path.write_text(
                json.dumps([_claim_to_dict(c) for c in ordered], indent=2, sort_keys=True)
                + "\n"
            )

    def render_dictionary(self) -> str:
        """Render confirmed/known claims as a Markdown data dictionary by table."""
        by_table: dict[str, list[Claim]] = {}
        for c in self.all():
            table = c.target.split(".")[0]
            by_table.setdefault(table, []).append(c)

        lines = ["# Data Dictionary", ""]
        for table in sorted(by_table):
            lines.append(f"## {table}")
            lines.append("")
            lines.append("| Column | Semantic type | Conf. | PII | Status | Sign-off |")
            lines.append("|---|---|---:|---|---|---|")
            for c in sorted(by_table[table], key=lambda x: x.target):
                col = c.target.split(".", 1)[1] if "." in c.target else c.target
                stype = str(c.attributes.get("semantic_type", "—"))
                ref = c.attributes.get("references")
                if ref:
                    stype += f" → {ref}"
                lines.append(
                    f"| {col} | {stype} | {c.confidence:.2f} | {c.pii_class.value} "
                    f"| {c.verification_state.value} | {c.sign_off.value} |"
                )
            lines.append("")
        return "\n".join(lines)
