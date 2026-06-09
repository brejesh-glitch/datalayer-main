"""The Boundary Gateway: the single, auditable choke point for everything leaving
the client environment.

Every outbound artifact passes through here and is checked against the engagement's
declared privacy tier. RAW_VALUE is rejected unconditionally. The point is one
inspectable component a client security team can reason about — so every decision
is logged.

Two layers of defense: the *tier* decides whether a kind of artifact may leave at
all; the *inspector* (``gateway.inspect``) then verifies the payload actually
contains what its label claims, so a mislabeled raw payload fails closed instead of
crossing on the strength of its label alone.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass

from datalayer.security_boundary.inspect import PayloadRejected, inspect_egress
from datalayer.security_boundary.policy import ALLOWED_EGRESS, EgressKind, PrivacyTier

logger = logging.getLogger("datalayer.security_boundary")


class EgressViolation(Exception):
    """Raised when an artifact's kind is not permitted by the active tier, or its
    payload contradicts its declared kind."""


@dataclass(frozen=True)
class EgressArtifact:
    """A labeled payload attempting to cross the boundary. The label (`kind`) is
    asserted by the producing collector; the gateway trusts the label but logs it,
    so mislabeling is auditable rather than silent.
    """

    kind: EgressKind
    description: str
    payload: object


class BoundaryGateway:
    def __init__(
        self,
        tier: PrivacyTier,
        inspector: Callable[[EgressKind, object], None] = inspect_egress,
    ) -> None:
        self.tier = tier
        # The payload inspector (deep check). Injectable so an engagement can supply
        # a stricter, schema-aware inspector; defaults to the structural one.
        self.inspector = inspector

    def permits(self, kind: EgressKind) -> bool:
        if kind is EgressKind.RAW_VALUE:
            return False
        return kind in ALLOWED_EGRESS[self.tier]

    def release(self, artifact: EgressArtifact) -> object:
        """Return the payload if the active tier permits it *and* the payload's
        contents match its declared kind; otherwise raise.

        This is the only sanctioned way to move data out of the boundary.
        """
        if not self.permits(artifact.kind):
            logger.warning(
                "egress BLOCKED tier=%s kind=%s desc=%s",
                self.tier.name,
                artifact.kind.value,
                artifact.description,
            )
            raise EgressViolation(
                f"{artifact.kind.value!r} not permitted at tier {self.tier.name}"
            )
        try:
            self.inspector(artifact.kind, artifact.payload)
        except PayloadRejected as exc:
            logger.warning(
                "egress BLOCKED (payload) tier=%s kind=%s desc=%s reason=%s",
                self.tier.name,
                artifact.kind.value,
                artifact.description,
                exc,
            )
            raise EgressViolation(
                f"payload for {artifact.kind.value!r} rejected by inspection: {exc}"
            ) from exc
        logger.info(
            "egress OK tier=%s kind=%s desc=%s",
            self.tier.name,
            artifact.kind.value,
            artifact.description,
        )
        return artifact.payload
