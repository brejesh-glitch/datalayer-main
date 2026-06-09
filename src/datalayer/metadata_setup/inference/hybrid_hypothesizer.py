"""Hybrid hypothesizer — combines heuristic with LLM for uncovered cases.

The hybrid approach uses heuristic as the first pass (fast, free, covers ~80% of cases).
For columns that the heuristic cannot confidently classify (low confidence, ambiguous),
it falls back to the LLM for deeper reasoning.
"""

from __future__ import annotations

import logging
from datalayer.metadata_setup.types import EvidenceBundle
from datalayer.metadata_setup.inference.hypothesizer import HeuristicHypothesizer, Hypothesizer
from datalayer.metadata_setup.ledger.models import Claim

_log = logging.getLogger(__name__)


class HybridHypothesizer:
    def __init__(
        self,
        llm_hypothesizer: Hypothesizer,
        heuristic_hypothesizer: Hypothesizer | None = None,
        threshold: float = 0.7,
    ) -> None:
        self.llm_hypothesizer = llm_hypothesizer
        self.heuristic_hypothesizer = heuristic_hypothesizer or HeuristicHypothesizer()
        self.threshold = threshold

    def hypothesize(self, bundle: EvidenceBundle) -> list[Claim]:
        # 1) Run heuristic hypothesizer
        heuristic_claims = self.heuristic_hypothesizer.hypothesize(bundle)

        # 2) Group claims by confidence
        unconfident_targets: set[str] = set()
        heuristic_map: dict[str, Claim] = {}

        for claim in heuristic_claims:
            heuristic_map[claim.target] = claim
            # If confidence is below threshold, it's ambiguous -> fallback to LLM
            if claim.confidence < self.threshold:
                unconfident_targets.add(claim.target)

        if not unconfident_targets:
            _log.info("hybrid: all columns confidently resolved by heuristic, skipping LLM fallback.")
            return heuristic_claims

        _log.info(
            "hybrid: %s of %s columns below threshold (%s); running LLM fallback for: %s",
            len(unconfident_targets),
            len(heuristic_claims),
            self.threshold,
            sorted(unconfident_targets),
        )

        # 3) Filter EvidenceBundle to only include fingerprints/dependencies for unconfident targets
        unconfident_fingerprints = [
            fp for fp in bundle.fingerprints if fp.target in unconfident_targets
        ]

        unconfident_dependencies = [
            dep
            for dep in bundle.inclusion_dependencies
            if dep.lhs in unconfident_targets or dep.rhs in unconfident_targets
        ]

        unconfident_facts = [
            f for f in bundle.artifact_facts if f.target in unconfident_targets
        ]
        unconfident_observations = [
            o
            for o in bundle.sensor_observations
            if o.target in unconfident_targets
        ]

        fallback_bundle = EvidenceBundle(
            schema=bundle.schema,
            fingerprints=unconfident_fingerprints,
            inclusion_dependencies=unconfident_dependencies,
            artifact_facts=unconfident_facts,
            sensor_observations=unconfident_observations,
        )

        # 4) Run LLM hypothesizer on fallback bundle
        llm_claims = self.llm_hypothesizer.hypothesize(fallback_bundle)
        llm_map = {c.target: c for c in llm_claims}

        # 5) Merge claims: prefer LLM claims for the fallback targets, otherwise keep heuristic
        merged_claims: list[Claim] = []
        for target, h_claim in heuristic_map.items():
            if target in unconfident_targets and target in llm_map:
                merged_claims.append(llm_map[target])
            else:
                merged_claims.append(h_claim)

        return merged_claims
