"""Verifier — cheap automated cross-checks, then sign-off routing.

Automated checks confirm claims that independent evidence makes near-certain
(a 100%-coverage inclusion dependency to a unique column; a near-total pattern
match). Everything else stays UNVERIFIED. Then the sign-off policy routes only the
claims where a human's attention changes the outcome (low-confidence, PII-high, or
financial) to PENDING; the rest are NOT_REQUIRED.

Escalation to the Tier-2 sensor or to SME interviews (for the still-ambiguous,
high-value claims) is the Phase 1+ extension that plugs in after this step.
"""

from __future__ import annotations

from datalayer.metadata_setup.types import EvidenceBundle
from datalayer.metadata_setup.inference.confidence import noisy_or
from datalayer.metadata_setup.inference.patterns import TYPE_TO_PATTERNS
from datalayer.metadata_setup.ledger.models import Claim, SignOff, VerificationState


class Verifier:
    def __init__(self, low_confidence_threshold: float = 0.7) -> None:
        self.low_confidence_threshold = low_confidence_threshold

    def verify(self, claims: list[Claim], bundle: EvidenceBundle) -> list[Claim]:
        for claim in claims:
            self._auto_check(claim, bundle)
            self._route_sign_off(claim)
        return claims

    def _auto_check(self, claim: Claim, bundle: EvidenceBundle) -> None:
        stype = claim.attributes.get("semantic_type")

        if stype == "foreign_key":
            for dep in bundle.inclusion_dependencies:
                if dep.lhs == claim.target and dep.rhs_unique and dep.coverage >= 0.99:
                    claim.verification_state = VerificationState.AUTO_CONFIRMED
                    claim.confidence = noisy_or([claim.confidence, 0.9])
                    return

        fp = bundle.fingerprint(claim.target)
        if fp is not None and isinstance(stype, str):
            for pname in TYPE_TO_PATTERNS.get(stype, []):
                if fp.pattern_matches.get(pname, 0.0) >= 0.98:
                    claim.verification_state = VerificationState.AUTO_CONFIRMED
                    claim.confidence = noisy_or([claim.confidence, 0.9])
                    return

    def _route_sign_off(self, claim: Claim) -> None:
        if claim.requires_sign_off(self.low_confidence_threshold):
            claim.sign_off = SignOff.PENDING
        else:
            claim.sign_off = SignOff.NOT_REQUIRED
