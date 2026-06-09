"""Tier-2 sensor: the in-boundary 'eyes'. The brain commands a narrow check; only a
sanitized, structured observation crosses; folding it into a claim raises confidence.
"""

import sqlite3
import tempfile
from pathlib import Path

import pytest

from datalayer.metadata_setup import (
    ProfilerCollector,
    RegexSensor,
    SchemaCollector,
    SensorCollector,
    SensorRequest,
)
from datalayer.metadata_setup.sensor import _redact
from datalayer.metadata_setup.types import EvidenceBundle, SchemaMetadata, SensorObservation
from datalayer.security_boundary import BoundaryGateway, EgressKind, PrivacyTier
from datalayer.security_boundary.gateway import EgressArtifact, EgressViolation
from datalayer.metadata_setup.inference.corroborate import apply_usage_evidence
from datalayer.metadata_setup.ledger.models import Claim, Evidence, EvidenceSource, PiiClass, VerificationState
from datalayer.metadata_setup.ledger.store import LedgerStore
from datalayer.metadata_setup.loop.orchestrator import Orchestrator
from synthetic_db import build


# --- the sensor sanitizes: ratios + redacted examples, never raw values -------

def test_redact_keeps_shape_drops_content():
    assert _redact("90210-1234") == "#####-####"
    assert _redact("user1@x.com") == "XXXX#@X.XXX"


def test_regex_sensor_reports_ratio_and_redacted_examples():
    sensor = RegexSensor()
    values = ["100-10-1000", "101-11-1001", "102-12-1002", "not-an-ssn"]
    obs = sensor.observe(SensorRequest("customers.ssn", "ssn"), values)
    # 3 of 4 match -> 0.75, below the 0.8 floor, so not a confirmation
    assert obs.match_ratio == 0.75
    assert not obs.matches
    # examples are redacted: shape preserved, no original digits survive
    assert obs.redacted_examples and all("#" in e for e in obs.redacted_examples)
    raw = "".join(obs.redacted_examples)
    assert "100" not in raw and "1000" not in raw


def test_regex_sensor_confirms_clean_column():
    sensor = RegexSensor()
    values = [f"{100+i:03d}-{10+i:02d}-{1000+i:04d}" for i in range(10)]
    obs = sensor.observe(SensorRequest("customers.ssn", "ssn"), values)
    assert obs.matches and obs.match_ratio == 1.0


# --- corroboration: a confirming observation lifts confidence + marks state ---

def test_sensor_observation_folds_into_matching_claim():
    claim = Claim("customers.ssn", {"semantic_type": "ssn"}, 0.6,
                  [Evidence(EvidenceSource.PATTERN_SIGNATURE, "pattern", 0.6)],
                  pii_class=PiiClass.HIGH)
    obs = SensorObservation("customers.ssn", "ssn", matches=True, match_ratio=1.0,
                            redacted_examples=["###-##-####"], weight=0.8)
    bundle = EvidenceBundle(SchemaMetadata([]), [], [], sensor_observations=[obs])
    apply_usage_evidence([claim], bundle)
    assert claim.confidence == pytest.approx(0.92)  # noisy_or(0.6, 0.8)
    assert claim.verification_state is VerificationState.SENSOR_CONFIRMED
    assert any(e.source is EvidenceSource.SENSOR_OBSERVATION for e in claim.evidence)


def test_non_matching_observation_does_not_corroborate():
    claim = Claim("customers.ssn", {"semantic_type": "ssn"}, 0.6, [])
    obs = SensorObservation("customers.ssn", "ssn", matches=False, match_ratio=0.1)
    bundle = EvidenceBundle(SchemaMetadata([]), [], [], sensor_observations=[obs])
    apply_usage_evidence([claim], bundle)
    assert claim.confidence == 0.6  # unconfirmed -> unchanged


# --- a fake sensor proves the brain<->sensor contract end to end --------------

class _FakeSensor:
    """Stands in for a local model: answers yes with redacted examples, no raw data."""

    def observe(self, request: SensorRequest, values: list[object]) -> SensorObservation:
        assert values  # it DID see in-boundary values...
        return SensorObservation(
            request.target, request.hypothesis_type, matches=True, match_ratio=0.99,
            redacted_examples=["###-##-####"], weight=0.85,  # ...but returns none of them
        )


def test_end_to_end_sensor_observation_reaches_a_claim():
    conn = build(sqlite3.connect(":memory:"))
    requests = [SensorRequest("customers.ssn", "ssn")]
    with tempfile.TemporaryDirectory() as tmp:
        orch = Orchestrator(
            collectors=[
                SchemaCollector(conn),
                ProfilerCollector(conn),
                SensorCollector(conn, requests, sensor=_FakeSensor()),
            ],
            gateway=BoundaryGateway(PrivacyTier.SENSOR),
            ledger=LedgerStore(Path(tmp)),
        )
        claims = {c.target: c for c in orch.run_pass()}
    ssn = claims["customers.ssn"]
    assert any(e.source is EvidenceSource.SENSOR_OBSERVATION for e in ssn.evidence)


def test_sensor_observation_blocked_below_tier2():
    """A sanitized observation still may not cross at Tier 1 — only Tier 2 permits it."""
    gw = BoundaryGateway(PrivacyTier.ARTIFACTS)
    art = EgressArtifact(EgressKind.SENSOR_OBSERVATION, "obs", [])
    with pytest.raises(EgressViolation):
        gw.release(art)
