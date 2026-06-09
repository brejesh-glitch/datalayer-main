"""Tests for the gateway's fail-closed payload schema registry (#13).

A payload whose type doesn't match the schema registered for its kind — including an
opaque object the raw-shape check can't reason about — must be rejected.
"""

import pytest

# Importing collectors.types arms the registry (it registers the schemas on import).
from datalayer.metadata_setup.types import (
    ArtifactFact,
    ColumnFingerprint,
    InclusionDependency,
    SchemaMetadata,
)
from datalayer.security_boundary import BoundaryGateway, EgressKind, PrivacyTier
from datalayer.security_boundary.gateway import EgressArtifact, EgressViolation
from datalayer.security_boundary.inspect import (
    Instance,
    ListOf,
    PayloadRejected,
    inspect_egress,
    register_schema,
)


class _Opaque:
    """An arbitrary object that does not look like raw rows."""

    def __init__(self):
        self.note = "totally benign looking"


def test_opaque_object_is_rejected_even_though_it_is_not_raw_shaped():
    with pytest.raises(PayloadRejected):
        inspect_egress(EgressKind.METADATA, _Opaque())


def test_wrong_type_for_kind_is_rejected():
    # a dict is not list[ColumnFingerprint]
    with pytest.raises(PayloadRejected, match="does not match"):
        inspect_egress(EgressKind.FINGERPRINT, {"null_pct": 0.0})
    # a SchemaMetadata is not the FINGERPRINT schema
    with pytest.raises(PayloadRejected):
        inspect_egress(EgressKind.FINGERPRINT, SchemaMetadata([]))


def test_registered_types_pass():
    inspect_egress(EgressKind.METADATA, SchemaMetadata([]))
    inspect_egress(EgressKind.FINGERPRINT, [ColumnFingerprint("t", "c", "INT", 5, 0, 5, True)])
    inspect_egress(EgressKind.AGGREGATE, [InclusionDependency("a.x", "b.y", 1.0, True)])
    inspect_egress(EgressKind.ARTIFACT_FACT, [ArtifactFact("t.c", "join", "d", 0.3)])
    inspect_egress(EgressKind.ARTIFACT_FACT, [])  # empty list is a valid list[...]


def test_list_with_a_foreign_item_is_rejected():
    with pytest.raises(PayloadRejected):
        inspect_egress(EgressKind.FINGERPRINT, [ColumnFingerprint("t", "c", "INT", 5, 0, 5, True), 42])


def test_unknown_kind_fails_closed():
    """A kind with no registered schema is rejected, not waved through."""
    class _FakeKind:
        value = "made_up"

    with pytest.raises(PayloadRejected, match="no payload schema registered"):
        inspect_egress(_FakeKind(), object())  # type: ignore[arg-type]


def test_register_schema_extends_accepted_types():
    class _CustomFact:
        pass

    # before registering, a _CustomFact is not accepted for ARTIFACT_FACT
    with pytest.raises(PayloadRejected):
        inspect_egress(EgressKind.ARTIFACT_FACT, _CustomFact())
    register_schema(EgressKind.ARTIFACT_FACT, Instance(_CustomFact))
    inspect_egress(EgressKind.ARTIFACT_FACT, _CustomFact())  # now accepted


def test_gateway_release_enforces_registry():
    gw = BoundaryGateway(PrivacyTier.METADATA_ONLY)
    with pytest.raises(EgressViolation, match="rejected by inspection"):
        gw.release(EgressArtifact(EgressKind.METADATA, "opaque", _Opaque()))


def test_acceptor_describe():
    assert ListOf(ColumnFingerprint).describe() == "list[ColumnFingerprint]"
    assert Instance(SchemaMetadata).describe() == "SchemaMetadata"
