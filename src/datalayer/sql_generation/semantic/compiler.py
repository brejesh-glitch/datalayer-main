"""Compile the confirmed ledger into a semantic layer.

Confidence-gated: only claims that are confirmed (auto/sensor/SME) or didn't need
sign-off in the first place are admitted. PENDING, REJECTED, and CONTRADICTED claims
are excluded — the layer would rather omit a column than expose an unverified guess
to downstream analytics.
"""

from __future__ import annotations

from datalayer.metadata_setup.ledger.models import Claim, SignOff, VerificationState
from datalayer.sql_generation.semantic.models import (
    Dimension,
    Entity,
    Field,
    Metric,
    Relationship,
    SemanticLayer,
)

_USABLE_STATES = {
    VerificationState.AUTO_CONFIRMED,
    VerificationState.SENSOR_CONFIRMED,
    VerificationState.SME_CONFIRMED,
}
_MEASURE_TYPES = {"currency_amount", "numeric_measure"}


def is_usable(claim: Claim) -> bool:
    if claim.verification_state is VerificationState.CONTRADICTED:
        return False
    if claim.verification_state is VerificationState.ARCHIVED:
        return False
    if claim.sign_off is SignOff.REJECTED:
        return False
    if claim.sign_off is SignOff.PENDING:
        return False
    return (
        claim.verification_state in _USABLE_STATES
        or claim.sign_off in (SignOff.APPROVED, SignOff.NOT_REQUIRED)
    )


def _table_of(target: str) -> str:
    return target.split(".", 1)[0]


def _column_of(target: str) -> str:
    return target.split(".", 1)[1] if "." in target else target


def compile_semantic_layer(claims: list[Claim]) -> SemanticLayer:
    usable = [c for c in claims if is_usable(c)]

    entities: dict[str, list[Field]] = {}
    primary_keys: dict[str, str] = {}
    relationships: list[Relationship] = []
    metrics: list[Metric] = []
    dimensions: list[Dimension] = []

    for c in usable:
        table, column = _table_of(c.target), _column_of(c.target)
        stype = str(c.attributes.get("semantic_type", "unknown"))
        entities.setdefault(table, []).append(
            Field(column, stype, c.pii_class, c.confidence)
        )

        if stype == "identifier" and table not in primary_keys:
            primary_keys[table] = column
        elif stype == "foreign_key":
            ref = str(c.attributes.get("references", ""))
            if "." in ref:
                relationships.append(
                    Relationship(table, column, _table_of(ref), _column_of(ref))
                )
        elif stype in _MEASURE_TYPES:
            metrics.append(Metric(f"sum_{column}", table, column, "sum"))
            metrics.append(Metric(f"avg_{column}", table, column, "avg"))
        elif stype == "categorical_enum":
            dimensions.append(Dimension(column, table, column, "categorical"))
        elif stype in ("date", "datetime"):
            dimensions.append(Dimension(column, table, column, "time"))
        elif stype == "boolean_flag":
            dimensions.append(Dimension(column, table, column, "boolean"))

    entity_objs = [
        Entity(name=t, primary_key=primary_keys.get(t), fields=fields)
        for t, fields in sorted(entities.items())
    ]
    return SemanticLayer(
        entities=entity_objs,
        relationships=relationships,
        metrics=metrics,
        dimensions=dimensions,
    )
