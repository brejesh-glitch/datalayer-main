"""Structural types produced by collectors and consumed by inference.

These describe data *about* the data — schema shape and statistical fingerprints —
and are privacy-safe by construction: no raw values are ever stored here. Pattern
matching is reduced to *ratios*, distinct values to *counts*, etc.
"""

from __future__ import annotations

from dataclasses import dataclass, field

@dataclass(frozen=True)
class TableFingerprint:
    """A privacy-safe statistical summary of an entire table."""
    
    table: str
    row_count: int
    column_count: int
    primary_keys: list[str]
    density: float  # Fraction of all cells (rows * cols) that are NOT null

@dataclass(frozen=True)
class SchemaColumn:
    name: str
    declared_type: str
    nullable: bool
    primary_key: bool


@dataclass(frozen=True)
class SchemaTable:
    name: str
    columns: list[SchemaColumn]


@dataclass(frozen=True)
class SchemaMetadata:
    tables: list[SchemaTable]

    def column(self, table: str, column: str) -> SchemaColumn | None:
        for t in self.tables:
            if t.name == table:
                for c in t.columns:
                    if c.name == column:
                        return c
        return None


@dataclass(frozen=True)
class ColumnFingerprint:
    """A privacy-safe statistical summary of a single column."""

    table: str
    name: str
    declared_type: str
    row_count: int
    null_count: int
    distinct_count: int
    primary_key: bool
    min_length: int | None = None
    max_length: int | None = None
    # pattern name -> fraction of non-null values that fully match it (0..1)
    pattern_matches: dict[str, float] = field(default_factory=dict)

    
    @property
    def target(self) -> str:
        return f"{self.table}.{self.name}"

    @property
    def non_null_count(self) -> int:
        return self.row_count - self.null_count

    @property
    def null_pct(self) -> float:
        return self.null_count / self.row_count if self.row_count else 0.0

    @property
    def distinct_ratio(self) -> float:
        return self.distinct_count / self.non_null_count if self.non_null_count else 0.0

    @property
    def is_unique(self) -> bool:
        return self.non_null_count > 0 and self.distinct_count == self.non_null_count


@dataclass(frozen=True)
class InclusionDependency:
    """Evidence that one column's values are (mostly) contained in another's.

    `coverage` is the fraction of LHS distinct values found in RHS distinct values.
    A high coverage to a unique RHS column is a strong foreign-key signal.
    """

    lhs: str  # "table.column"
    rhs: str  # "table.column"
    coverage: float
    rhs_unique: bool


@dataclass(frozen=True)
class ArtifactFact:
    """A privacy-safe fact derived from a Tier-1 artifact (query log, dbt model, BI
    definition) — identifiers, counts and roles, never raw data values.

    `fact` is one of: "join" (this column is joined to `references`), "filter" (used
    as a predicate/dimension), "described" (`detail` is model documentation),
    "bi_metric"/"bi_dimension" (its role in a BI tool). Usage is *independent* of
    structure, so a fact that agrees with a structural claim raises its confidence
    (see `inference.corroborate`).
    """

    target: str                      # "table.column"
    fact: str
    detail: str
    weight: float = 0.3
    references: str | None = None    # for a "join" fact: the joined "table.column"


@dataclass(frozen=True)
class SensorObservation:
    """Sanitized, structured output of an in-boundary Tier-2 sensor answering one
    narrow question. The sensor is the brain's *eyes*: it reports a match ratio and a
    few REDACTED examples — never raw values, and never its own free-form reasoning.
    """

    target: str                      # "table.column"
    hypothesis_type: str             # the semantic_type the brain asked about
    matches: bool
    match_ratio: float
    redacted_examples: list[str] = field(default_factory=list)
    regex: str | None = None
    weight: float = 0.6


@dataclass(frozen=True)
class EvidenceBundle:
    """Everything Perceive gathered for one pass, already through the gateway."""

    schema: SchemaMetadata
    fingerprints: list[ColumnFingerprint]
    inclusion_dependencies: list[InclusionDependency]
    table_fingerprints: list[TableFingerprint] = field(default_factory=list)
    artifact_facts: list[ArtifactFact] = field(default_factory=list)
    sensor_observations: list[SensorObservation] = field(default_factory=list)

    def fingerprint(self, target: str) -> ColumnFingerprint | None:
        for fp in self.fingerprints:
            if fp.target == target:
                return fp
        return None

    # Optional: A helper method for table fingerprints
    def table_fingerprint(self, table: str) -> TableFingerprint | None:
        for tfp in self.table_fingerprints:
            if tfp.table == table:
                return tfp
        return None


# Register the allowed payload schema for each EgressKind with the Boundary Gateway's
# inspector. Done here (the producer side) so the gateway never imports collectors —
# importing this module is what arms the gateway's fail-closed type check.
from datalayer.security_boundary.inspect import (  # noqa: E402
    Instance,
    ListOf,
    register_schema,
)
from datalayer.security_boundary.policy import EgressKind  # noqa: E402

register_schema(EgressKind.METADATA, Instance(SchemaMetadata))
register_schema(EgressKind.FINGERPRINT, ListOf(ColumnFingerprint))
register_schema(EgressKind.TABLE_FINGERPRINT, ListOf(TableFingerprint))
register_schema(EgressKind.AGGREGATE, ListOf(InclusionDependency))
register_schema(EgressKind.ARTIFACT_FACT, ListOf(ArtifactFact))
register_schema(EgressKind.SENSOR_OBSERVATION, ListOf(SensorObservation))
