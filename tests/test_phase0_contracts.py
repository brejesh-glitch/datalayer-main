"""Phase 0 tests — exercise the parts that have real logic (gateway + sign-off).

Collectors and the loop are stubs (NotImplementedError), so they are not tested
here; their tests arrive with their Phase 1 implementations.
"""

import pytest

from datalayer.metadata_setup.types import ColumnFingerprint
from datalayer.security_boundary import (
    BoundaryGateway,
    EgressArtifact,
    EgressKind,
    EgressViolation,
    PrivacyTier,
)
from datalayer.metadata_setup.ledger import Claim, PiiClass


def test_raw_value_never_crosses_at_any_tier():
    for tier in PrivacyTier:
        gw = BoundaryGateway(tier)
        assert gw.permits(EgressKind.RAW_VALUE) is False
        with pytest.raises(EgressViolation):
            gw.release(
                EgressArtifact(EgressKind.RAW_VALUE, "rows from orders", [1, 2, 3])
            )


def test_metadata_only_tier_blocks_artifact_facts():
    gw = BoundaryGateway(PrivacyTier.METADATA_ONLY)
    fps = [ColumnFingerprint("orders", "id", "INTEGER", 10, 0, 10, True)]
    assert gw.release(EgressArtifact(EgressKind.FINGERPRINT, "fp", fps)) is fps
    with pytest.raises(EgressViolation):
        gw.release(EgressArtifact(EgressKind.ARTIFACT_FACT, "join from logs", "x"))


def test_sensor_tier_permits_sensor_observations():
    gw = BoundaryGateway(PrivacyTier.SENSOR)
    assert gw.permits(EgressKind.SENSOR_OBSERVATION) is True


def test_sign_off_required_only_when_it_changes_outcomes():
    high_conf_safe = Claim(target="orders.id", attributes={}, confidence=0.95)
    assert high_conf_safe.requires_sign_off() is False

    low_conf = Claim(target="orders.x", attributes={}, confidence=0.4)
    assert low_conf.requires_sign_off() is True

    pii = Claim(target="users.ssn", attributes={}, confidence=0.95, pii_class=PiiClass.HIGH)
    assert pii.requires_sign_off() is True

    financial = Claim(
        target="ledger.amount", attributes={"high_stakes": True}, confidence=0.95
    )
    assert financial.requires_sign_off() is True
