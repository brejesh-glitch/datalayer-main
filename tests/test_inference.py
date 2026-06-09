"""Unit tests for the inference layer: confidence combiner + name/pattern hints."""

from datalayer.metadata_setup.inference.confidence import noisy_or
from datalayer.metadata_setup.inference.patterns import VALUE_PATTERNS, name_hint
from datalayer.metadata_setup.ledger.models import PiiClass


def test_noisy_or_rewards_independent_agreement():
    assert noisy_or([0.6]) == 0.6
    # two independent signals compound but never exceed 1
    assert noisy_or([0.6, 0.85]) > 0.85
    assert noisy_or([0.6, 0.85]) < 1.0
    assert noisy_or([]) == 0.0


def test_name_hint_flags_pii_for_ssn_and_email():
    assert name_hint("customer_ssn").semantic_type == "ssn"
    assert name_hint("customer_ssn").pii_class is PiiClass.HIGH
    assert name_hint("contact_email").semantic_type == "email"
    assert name_hint("contact_email").pii_class is PiiClass.HIGH
    assert name_hint("random_blob") is None


def test_value_patterns_match_expected_shapes():
    assert VALUE_PATTERNS["email"][0].fullmatch("a@b.com")
    assert VALUE_PATTERNS["ssn_us"][0].fullmatch("123-45-6789")
    assert not VALUE_PATTERNS["ssn_us"][0].fullmatch("12-345-6789")
    assert VALUE_PATTERNS["datetime_iso"][0].fullmatch("2025-11-20T10:30:00")
