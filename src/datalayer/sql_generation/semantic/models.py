"""Semantic-layer data model.

Compiled from the *confirmed* subset of the ledger: entities (tables), the
relationships between them (from foreign keys), and the metrics/dimensions implied
by column semantics. This is the contract Phase 3's Question Agent plans against.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from datalayer.metadata_setup.ledger.models import PiiClass


@dataclass(frozen=True)
class Field:
    name: str
    semantic_type: str
    pii_class: PiiClass
    confidence: float


@dataclass(frozen=True)
class Entity:
    name: str
    primary_key: str | None
    fields: list[Field]


@dataclass(frozen=True)
class Relationship:
    from_entity: str
    from_field: str
    to_entity: str
    to_field: str


@dataclass(frozen=True)
class Metric:
    name: str
    entity: str
    field: str
    kind: str  # "sum" | "avg"

    @property
    def expression(self) -> str:
        return f"{self.kind}({self.field})"


@dataclass(frozen=True)
class Dimension:
    name: str
    entity: str
    field: str
    kind: str  # "categorical" | "time" | "boolean"


@dataclass(frozen=True)
class SemanticLayer:
    entities: list[Entity] = field(default_factory=list)
    relationships: list[Relationship] = field(default_factory=list)
    metrics: list[Metric] = field(default_factory=list)
    dimensions: list[Dimension] = field(default_factory=list)
