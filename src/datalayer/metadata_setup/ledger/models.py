"""The evidence ledger's data contracts.

A *claim* is an inferred fact about a schema object, born with a confidence score
and citations to the *evidence* behind it. Confidence comes from independent
sources agreeing — never from a single signal. These types are the load-bearing
contract of the whole framework, so they are concrete (not stubs).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum


class EvidenceSource(str, Enum):
    """Where a piece of evidence came from. All are privacy-safe by construction."""

    NAME_SIMILARITY = "name_similarity"
    PATTERN_SIGNATURE = "pattern_signature"
    INCLUSION_DEPENDENCY = "inclusion_dependency"
    FUNCTIONAL_DEPENDENCY = "functional_dependency"
    VALUE_DISTRIBUTION = "value_distribution"
    QUERY_LOG = "query_log"          # Tier 1
    TRANSFORM_CODE = "transform_code"  # Tier 1 (dbt/ETL)
    BI_DEFINITION = "bi_definition"   # Tier 1
    SENSOR_OBSERVATION = "sensor_observation"  # Tier 2
    LLM_RATIONALE = "llm_rationale"   # hosted brain reasoning over fingerprints
    SME_INPUT = "sme_input"           # human


class VerificationState(str, Enum):
    UNVERIFIED = "unverified"
    AUTO_CONFIRMED = "auto_confirmed"
    SENSOR_CONFIRMED = "sensor_confirmed"
    SME_CONFIRMED = "sme_confirmed"
    CONTRADICTED = "contradicted"
    ARCHIVED = "archived"


class SignOff(str, Enum):
    NOT_REQUIRED = "not_required"
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"


class PiiClass(str, Enum):
    NONE = "none"
    LOW = "low"
    HIGH = "high"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class Evidence:
    """A single privacy-safe observation supporting (or contradicting) a claim."""

    source: EvidenceSource
    detail: str
    # Strength of this single signal in [0, 1]; combined across sources for confidence.
    weight: float = 0.5


@dataclass
class Claim:
    """An inferred fact about a schema object, with its evidence trail and state.

    `target` is a dotted path, e.g. "orders.cust_ref_id" (table.column) or
    "orders" (table). `attributes` carries the actual assertion(s), e.g.
    {"semantic_type": "foreign_key", "references": "customers.id", ...}.
    """

    target: str
    attributes: dict[str, object]
    confidence: float
    evidence: list[Evidence] = field(default_factory=list)
    pii_class: PiiClass = PiiClass.UNKNOWN
    verification_state: VerificationState = VerificationState.UNVERIFIED
    sign_off: SignOff = SignOff.PENDING
    tier: int = 0
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))

    def requires_sign_off(
        self, low_confidence_threshold: float = 0.7
    ) -> bool:
        """Sign-off is mandatory only where it changes outcomes: low-confidence
        claims, or high-stakes ones (PII-flagged or financial — flagged via
        attributes["high_stakes"]). High-confidence, low-stakes claims auto-confirm.
        """
        if self.confidence < low_confidence_threshold:
            return True
        if self.pii_class is PiiClass.HIGH:
            return True
        return bool(self.attributes.get("high_stakes", False))
