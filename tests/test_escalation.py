"""Tests for the SME question queue and resolution loop."""

from datalayer.metadata_setup.escalation import (
    apply_resolution,
    build_question_queue,
    priority,
    value_score,
)
from datalayer.metadata_setup.ledger.models import Claim, PiiClass, SignOff, VerificationState


def _claim(target, stype, conf, pii=PiiClass.NONE, signoff=SignOff.PENDING, **attrs):
    a = {"semantic_type": stype, **attrs}
    return Claim(target=target, attributes=a, confidence=conf, pii_class=pii, sign_off=signoff)


def test_queue_only_includes_pending_and_is_ranked():
    pending_ssn = _claim("u.ssn", "ssn", 0.99, pii=PiiClass.HIGH)
    pending_unknown = _claim("u.x", "free_text", 0.3)
    confirmed = _claim("u.id", "identifier", 0.75, signoff=SignOff.NOT_REQUIRED)

    queue = build_question_queue([pending_ssn, pending_unknown, confirmed])
    targets = [q.target for q in queue]

    assert "u.id" not in targets  # not pending => excluded
    assert set(targets) == {"u.ssn", "u.x"}
    # ranked by priority descending
    assert queue[0].priority >= queue[1].priority


def test_high_value_claim_outranks_low_value_at_equal_uncertainty():
    ssn = _claim("u.ssn", "ssn", 0.5, pii=PiiClass.HIGH)
    misc = _claim("u.misc", "free_text", 0.5)
    assert priority(ssn) > priority(misc)


def test_value_score_floors_pii_and_financial():
    assert value_score(_claim("u.ssn", "ssn", 0.9, pii=PiiClass.HIGH)) >= 0.9
    assert value_score(_claim("o.amount", "currency_amount", 0.9, high_stakes=True)) >= 0.9


def test_apply_resolution_approve_and_reject():
    c = _claim("u.x", "free_text", 0.4)
    apply_resolution(c, approved=True, note="it's a comment field")
    assert c.verification_state is VerificationState.SME_CONFIRMED
    assert c.sign_off is SignOff.APPROVED
    assert c.confidence >= 0.9
    assert c.attributes["sme_note"] == "it's a comment field"

    d = _claim("u.y", "email", 0.6)
    apply_resolution(d, approved=False)
    assert d.verification_state is VerificationState.CONTRADICTED
    assert d.sign_off is SignOff.REJECTED
