"""Verification escalation — the SME question queue.

The verifier auto-confirms what independent evidence makes near-certain and routes
the rest to PENDING sign-off. This module turns those PENDING claims into a *ranked*
list of questions for a human, so attention is spent where it changes outcomes —
ordered by value x uncertainty, not top-to-bottom. Answers are applied back into
the claim, closing the loop.
"""

from __future__ import annotations

from dataclasses import dataclass

from datalayer.metadata_setup.inference.confidence import noisy_or
from datalayer.metadata_setup.ledger.models import (
    Claim,
    Evidence,
    EvidenceSource,
    SignOff,
    VerificationState,
)

# How much a wrong answer here would hurt — independent of how unsure we are.
_VALUE_BY_TYPE: dict[str, float] = {
    "ssn": 1.0,
    "foreign_key": 0.85,
    "currency_amount": 0.85,
    "email": 0.6,
    "phone": 0.6,
    "identifier": 0.6,
    "categorical_enum": 0.4,
}
_DEFAULT_VALUE = 0.35


def value_score(claim: Claim) -> float:
    """Importance of getting this claim right (0..1)."""
    score = _VALUE_BY_TYPE.get(str(claim.attributes.get("semantic_type", "")), _DEFAULT_VALUE)
    if claim.pii_class.value == "high" or claim.attributes.get("high_stakes"):
        score = max(score, 0.9)
    return score


def priority(claim: Claim) -> float:
    """value x uncertainty, with value always contributing so high-stakes claims
    don't sink to the bottom just because the model was confident."""
    uncertainty = 1.0 - claim.confidence
    return round(value_score(claim) * (0.25 + 0.75 * uncertainty), 4)


@dataclass(frozen=True)
class SmeQuestion:
    target: str
    question: str
    priority: float
    claim: Claim


def _question_text(claim: Claim) -> str:
    stype = str(claim.attributes.get("semantic_type", "unknown"))
    conf = claim.confidence
    if claim.pii_class.value == "high":
        return (
            f"`{claim.target}` is flagged HIGH PII (inferred {stype}, conf {conf:.2f}). "
            f"Confirm it holds this sensitive data and approve handling."
        )
    if stype == "foreign_key":
        ref = claim.attributes.get("references")
        return f"Confirm `{claim.target}` is a foreign key to {ref} (conf {conf:.2f})."
    if claim.attributes.get("high_stakes"):
        return (
            f"`{claim.target}` is inferred as {stype} feeding a metric (conf {conf:.2f}). "
            f"Confirm the meaning before it's relied on."
        )
    return f"What does `{claim.target}` represent? Best guess: {stype} (conf {conf:.2f})."


def build_question_queue(claims: list[Claim]) -> list[SmeQuestion]:
    """Ranked questions for every claim still awaiting sign-off."""
    questions = [
        SmeQuestion(c.target, _question_text(c), priority(c), c)
        for c in claims
        if c.sign_off is SignOff.PENDING
    ]
    questions.sort(key=lambda q: q.priority, reverse=True)
    return questions


def apply_resolution(
    claim: Claim,
    approved: bool,
    note: str | None = None,
    correction: dict[str, object] | None = None,
) -> Claim:
    """Apply an SME's answer back into the claim, closing the verification loop.

    Three outcomes:
    * **approve** — the model's claim was right; confirm and boost confidence.
    * **correct** — the model was wrong but the SME knows the answer
      (``correction={"semantic_type": "postal_code", ...}``). The corrected fact is
      an authoritative human signal, so the claim is *rewritten* and confirmed
      rather than discarded. This stops hard-won SME knowledge from leaking out of
      the system the way a bare reject does.
    * **reject** — the model was wrong and no correction was given; the claim is
      contradicted and drops out of the semantic layer.
    """
    if correction:
        claim.attributes.update(correction)
        claim.verification_state = VerificationState.SME_CONFIRMED
        claim.sign_off = SignOff.APPROVED
        claim.confidence = noisy_or([claim.confidence, 0.9])
        claim.evidence.append(
            Evidence(EvidenceSource.SME_INPUT, f"SME corrected: {correction}", weight=0.9)
        )
    elif approved:
        claim.verification_state = VerificationState.SME_CONFIRMED
        claim.sign_off = SignOff.APPROVED
        claim.confidence = noisy_or([claim.confidence, 0.9])
    else:
        claim.verification_state = VerificationState.CONTRADICTED
        claim.sign_off = SignOff.REJECTED
    if note:
        claim.attributes["sme_note"] = note
    return claim
