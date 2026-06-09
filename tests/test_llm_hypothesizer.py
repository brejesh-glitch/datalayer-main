"""Tests for the LLM hypothesizer using a deterministic fake client (no API key)."""

import json
import sqlite3

import pytest

from datalayer.metadata_setup import ProfilerCollector, SchemaCollector
from datalayer.security_boundary import BoundaryGateway, EgressKind, PrivacyTier
from datalayer.metadata_setup.inference.llm import (
    LLMHypothesizer,
    _evidence_payload,
    _extract_json_array,
    _safe_confidence,
)
from datalayer.metadata_setup.ledger.models import EvidenceSource, PiiClass
from synthetic_db import build


def _bundle():
    conn = build(sqlite3.connect(":memory:"))
    gw = BoundaryGateway(PrivacyTier.METADATA_ONLY)
    from datalayer.metadata_setup.types import EvidenceBundle

    schema = fps = deps = None
    for collector in (SchemaCollector(conn), ProfilerCollector(conn)):
        for art in collector.collect():
            payload = gw.release(art)
            if art.kind is EgressKind.METADATA:
                schema = payload
            elif art.kind is EgressKind.FINGERPRINT:
                fps = payload
            elif art.kind is EgressKind.AGGREGATE:
                deps = payload
    return EvidenceBundle(schema, fps, deps)


def test_payload_is_privacy_safe():
    payload = _evidence_payload(_bundle())
    # carries fingerprints/pattern ratios but no raw values
    assert "pattern_matches" in payload
    assert "user1@example.com" not in payload
    assert "555-010" not in payload


def test_payload_contains_only_allowlisted_fields():
    """Stronger than substring checks: the payload may carry ONLY these keys, so a
    future field that smuggles raw values (e.g. `sample_values`) fails this test."""
    payload = json.loads(_evidence_payload(_bundle()))
    assert set(payload) == {"columns", "inclusion_dependencies"}
    allowed_col_keys = {
        "target", "declared_type", "null_pct", "distinct_ratio",
        "is_unique", "primary_key", "pattern_matches",
    }
    for col in payload["columns"]:
        assert set(col) <= allowed_col_keys
    allowed_dep_keys = {"lhs", "rhs", "coverage", "rhs_unique"}
    for dep in payload["inclusion_dependencies"]:
        assert set(dep) <= allowed_dep_keys


def test_hypothesizer_parses_claims_from_fake_client():
    canned = json.dumps(
        [
            {
                "target": "customers.ssn",
                "semantic_type": "ssn",
                "confidence": 0.92,
                "pii_class": "high",
                "rationale": "matches SSN format",
            },
            {
                "target": "orders.amount",
                "semantic_type": "currency_amount",
                "confidence": 0.7,
                "pii_class": "none",
                "rationale": "monetary measure",
            },
        ]
    )

    def fake_client(system: str, user: str) -> str:
        return f"Here are my findings:\n{canned}\nDone."

    claims = {c.target: c for c in LLMHypothesizer(fake_client).hypothesize(_bundle())}

    ssn = claims["customers.ssn"]
    assert ssn.attributes["semantic_type"] == "ssn"
    assert ssn.pii_class is PiiClass.HIGH
    assert ssn.evidence[0].source is EvidenceSource.LLM_RATIONALE

    amount = claims["orders.amount"]
    assert amount.attributes["high_stakes"] is True  # financial type auto-flagged


# --- _extract_json_array: tolerate real-world response drift -------------------

_ONE = [{"target": "t.c", "semantic_type": "email", "confidence": 0.9}]


def test_extract_bare_array():
    assert _extract_json_array(json.dumps(_ONE)) == _ONE


def test_extract_array_in_prose():
    text = f"Sure! Here is the analysis:\n{json.dumps(_ONE)}\nLet me know if you need more."
    assert _extract_json_array(text) == _ONE


def test_extract_from_markdown_fence():
    text = f"```json\n{json.dumps(_ONE)}\n```"
    assert _extract_json_array(text) == _ONE


def test_extract_from_wrapper_object():
    text = json.dumps({"columns": _ONE})
    assert _extract_json_array(text) == _ONE


def test_extract_wrapper_object_in_prose_with_extra_arrays():
    # a greedy [.*] regex would over-match across the two arrays; the balanced scan
    # plus wrapper-key lookup must still pick the column array.
    text = 'Notes: ["a","b"]. Result: ' + json.dumps({"columns": _ONE, "warnings": []})
    assert _extract_json_array(text) == _ONE


def test_extract_single_object_not_array():
    assert _extract_json_array(json.dumps(_ONE[0])) == _ONE


def test_extract_tolerates_trailing_comma():
    text = '[{"target": "t.c", "semantic_type": "email", "confidence": 0.9},]'
    assert _extract_json_array(text) == _ONE


def test_extract_raises_on_no_json():
    with pytest.raises(ValueError):
        _extract_json_array("I could not determine the column meanings, sorry.")


def test_safe_confidence_handles_drift():
    assert _safe_confidence("0.8") == 0.8       # stringified number
    assert _safe_confidence(None) == 0.5        # missing/null -> default
    assert _safe_confidence("high") == 0.5      # non-numeric -> default
    assert _safe_confidence(2.0) == 1.0         # clamped to [0,1]
    assert _safe_confidence(-1) == 0.0


def test_hypothesizer_skips_malformed_items_without_failing_batch():
    """A targetless or junk item must not sink the whole batch — it's dropped, the
    good claims survive, and a null confidence falls back to the default."""
    canned = json.dumps(
        [
            {"semantic_type": "ssn", "confidence": 0.9},          # no target -> skip
            "not even an object",                                  # non-dict -> dropped
            {"target": "customers.ssn", "semantic_type": "ssn",
             "confidence": None, "pii_class": "bogus"},            # null conf, bad pii
        ]
    )

    def fake_client(system: str, user: str) -> str:
        return canned

    claims = LLMHypothesizer(fake_client).hypothesize(_bundle())
    targets = {c.target for c in claims}
    assert targets == {"customers.ssn"}
    only = claims[0]
    assert only.pii_class is PiiClass.UNKNOWN  # unparseable pii_class falls back
    assert only.evidence[0].source is EvidenceSource.LLM_RATIONALE


def test_make_gemini_client_raises_import_error(monkeypatch):
    import sys
    monkeypatch.setitem(sys.modules, "google", None)
    from datalayer.metadata_setup.inference.llm import make_gemini_client
    with pytest.raises(RuntimeError, match="the LLM brain needs the Google GenAI SDK"):
        make_gemini_client()

