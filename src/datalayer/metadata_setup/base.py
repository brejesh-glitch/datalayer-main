"""Collector contract.

Collectors run *inside* the client boundary. They read whatever they're allowed
to (schema, data, artifacts) and emit only privacy-safe EgressArtifacts, which are
then released through the Boundary Gateway. A collector must never return raw
values — that invariant is enforced again at the gateway as defense in depth.
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from datalayer.security_boundary.gateway import EgressArtifact


@runtime_checkable
class Collector(Protocol):
    name: str

    def collect(self) -> list[EgressArtifact]:
        """Produce privacy-safe artifacts describing the data, never the data."""
        ...
