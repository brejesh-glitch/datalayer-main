"""Tests for `datalayer review` — the interactive sign-off command."""

import sqlite3
import tempfile
from pathlib import Path

from datalayer.cli import review_ledger
from datalayer.metadata_setup import ProfilerCollector, SchemaCollector
from datalayer.metadata_setup.escalation import build_question_queue
from datalayer.security_boundary import BoundaryGateway, PrivacyTier
from datalayer.metadata_setup.ledger.models import Claim, PiiClass, SignOff, VerificationState
from datalayer.metadata_setup.ledger.store import LedgerStore
from datalayer.metadata_setup.loop.orchestrator import Orchestrator
from synthetic_db import build


def _seed_ledger(tmp: str) -> LedgerStore:
    """A real ledger with claims still awaiting sign-off."""
    conn = build(sqlite3.connect(":memory:"))
    store = LedgerStore(Path(tmp))
    Orchestrator(
        collectors=[SchemaCollector(conn), ProfilerCollector(conn)],
        gateway=BoundaryGateway(PrivacyTier.METADATA_ONLY),
        ledger=store,
    ).run_pass()
    assert build_question_queue(store.all())  # there is something to review
    return store


def _queue_targets(store: LedgerStore) -> list[str]:
    """Targets in the exact order `review_ledger` will present them (priority rank)."""
    return [q.target for q in build_question_queue(store.all())]


def _scripted(answers: list[str]):
    it = iter(answers)
    return lambda _prompt="": next(it)


def _reload(store: LedgerStore, target: str) -> Claim:
    return next(c for c in store.all() if c.target == target)


def test_approve_marks_claim_confirmed_and_persists():
    with tempfile.TemporaryDirectory() as tmp:
        store = _seed_ledger(tmp)
        targets = _queue_targets(store)
        # approve the first (highest-priority) claim, skip the rest
        review_ledger(tmp, ask=_scripted(["approve"] + ["skip"] * (len(targets) - 1)),
                      show=lambda *_: None)
        first = _reload(store, targets[0])
        assert first.sign_off is SignOff.APPROVED
        assert first.verification_state is VerificationState.SME_CONFIRMED


def test_reject_contradicts_claim():
    with tempfile.TemporaryDirectory() as tmp:
        store = _seed_ledger(tmp)
        targets = _queue_targets(store)
        review_ledger(tmp, ask=_scripted(["reject"] + ["skip"] * (len(targets) - 1)),
                      show=lambda *_: None)
        first = _reload(store, targets[0])
        assert first.sign_off is SignOff.REJECTED
        assert first.verification_state is VerificationState.CONTRADICTED


def test_correct_rewrites_semantic_type():
    with tempfile.TemporaryDirectory() as tmp:
        store = _seed_ledger(tmp)
        targets = _queue_targets(store)
        review_ledger(tmp, ask=_scripted(["correct postal_code"] + ["skip"] * (len(targets) - 1)),
                      show=lambda *_: None)
        first = _reload(store, targets[0])
        assert first.attributes["semantic_type"] == "postal_code"
        assert first.sign_off is SignOff.APPROVED


def test_quit_stops_without_resolving_rest():
    with tempfile.TemporaryDirectory() as tmp:
        store = _seed_ledger(tmp)
        before = len(_queue_targets(store))
        review_ledger(tmp, ask=_scripted(["quit"]), show=lambda *_: None)
        assert len(_queue_targets(store)) == before  # nothing changed


def test_correct_prompts_for_type_when_omitted():
    with tempfile.TemporaryDirectory() as tmp:
        store = _seed_ledger(tmp)
        targets = _queue_targets(store)
        # "correct" with no inline type -> a second prompt supplies it
        review_ledger(tmp, ask=_scripted(["correct", "ssn"] + ["skip"] * (len(targets) - 1)),
                      show=lambda *_: None)
        first = _reload(store, targets[0])
        assert first.attributes["semantic_type"] == "ssn"


def test_empty_queue_reports_nothing_to_review():
    with tempfile.TemporaryDirectory() as tmp:
        store = LedgerStore(Path(tmp))
        store.upsert(Claim("orders.id", {"semantic_type": "identifier"}, 0.99,
                           sign_off=SignOff.NOT_REQUIRED, pii_class=PiiClass.NONE))
        msgs: list[str] = []
        rc = review_ledger(tmp, ask=_scripted([]), show=msgs.append)
        assert rc == 0
        assert any("Nothing to review" in m for m in msgs)
