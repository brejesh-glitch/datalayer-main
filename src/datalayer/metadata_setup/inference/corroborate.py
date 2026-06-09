"""Fold Tier-1/Tier-2 evidence into already-hypothesized claims.

Usage facts (query log, dbt, BI) and sensor observations are *independent* of the
structural/lexical signals the hypothesizer used, so when they AGREE with a claim
they raise its confidence by noisy-OR — and only ever raise it (monotonic). This runs
after `hypothesize` and before `verify`, so a corroborated claim can clear the
auto-confirm bar and skip needless sign-off.

It is brain-agnostic: it augments whatever claims a `Hypothesizer` produced, so it
works for the heuristic and the LLM hypothesizer alike.
"""

from __future__ import annotations

from collections import defaultdict

from datalayer.metadata_setup.types import ArtifactFact, EvidenceBundle
from datalayer.metadata_setup.inference.confidence import noisy_or
from datalayer.metadata_setup.ledger.models import Claim, Evidence, EvidenceSource, VerificationState

_FACT_SOURCE = {
    "join": EvidenceSource.QUERY_LOG,
    "filter": EvidenceSource.QUERY_LOG,
    "described": EvidenceSource.TRANSFORM_CODE,
    "bi_metric": EvidenceSource.BI_DEFINITION,
    "bi_dimension": EvidenceSource.BI_DEFINITION,
}
_CATEGORICAL = {"categorical_enum", "boolean_flag", "status"}
_MEASURE = {"currency_amount", "numeric_measure"}


def _fact_agrees(claim: Claim, fact: ArtifactFact) -> bool:
    """Whether a usage fact corroborates the claim's asserted semantic type."""
    stype = claim.attributes.get("semantic_type")
    if fact.fact == "join":
        return stype == "foreign_key" and fact.references == claim.attributes.get("references")
    if fact.fact in ("filter", "bi_dimension"):
        return stype in _CATEGORICAL
    if fact.fact == "bi_metric":
        return stype in _MEASURE
    if fact.fact == "described":
        return isinstance(stype, str) and stype.split("_")[0] in fact.detail.lower()
    return False


def _by_target(items):
    grouped = defaultdict(list)
    for it in items:
        grouped[it.target].append(it)
    return grouped


def apply_usage_evidence(claims: list[Claim], bundle: EvidenceBundle) -> list[Claim]:
    facts = _by_target(bundle.artifact_facts)
    observations = _by_target(bundle.sensor_observations)

    for claim in claims:
        extra: list[Evidence] = []
        for fact in facts.get(claim.target, []):
            if _fact_agrees(claim, fact):
                extra.append(Evidence(_FACT_SOURCE[fact.fact], fact.detail, fact.weight))

        sensor_confirmed = False
        for obs in observations.get(claim.target, []):
            if obs.matches and obs.hypothesis_type == claim.attributes.get("semantic_type"):
                examples = ", ".join(obs.redacted_examples)
                extra.append(
                    Evidence(
                        EvidenceSource.SENSOR_OBSERVATION,
                        f"sensor: {obs.match_ratio:.0%} match {obs.hypothesis_type}"
                        + (f" (e.g. {examples})" if examples else ""),
                        weight=obs.weight,
                    )
                )
                sensor_confirmed = True

        if not extra:
            continue
        claim.evidence.extend(extra)
        # usage/sensor are independent of structure -> noisy-OR with the existing
        # (already correlation-discounted) structural confidence. Monotonic: rises only.
        claim.confidence = noisy_or([claim.confidence, *(e.weight for e in extra)])
        if sensor_confirmed and claim.verification_state is VerificationState.UNVERIFIED:
            claim.verification_state = VerificationState.SENSOR_CONFIRMED

    return claims
