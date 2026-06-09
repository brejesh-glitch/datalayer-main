"""reviewer.py — Interactive SME sign-off CLI for ledger claims.

This module provides a terminal-based workflow that lets a subject-matter
expert (SME) review pending PII and semantic-type claims in the metadata
ledger and approve, reject, or correct them.

When is this used?
------------------
After ``metadata_setup`` runs (during ``python3 examples/setup_database.py``),
the ledger contains automatically-classified claims with ``verification_state``
values of ``"unverified"`` or ``"auto_confirmed"``.  Claims with
``sign_off = "pending"`` require a human review before they can be promoted to
``"approved"``.  This CLI walks the claim queue ranked by review value
(high-uncertainty × high-impact claims first).

The ``ask`` and ``show`` parameters are injectable so the function can be
called in automated tests without spawning a real terminal.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from datalayer.metadata_setup.ledger.store import LedgerStore
from datalayer.metadata_setup.escalation import apply_resolution, build_question_queue

# Help text shown to the user at the start of the review session.
_REVIEW_HELP = (
    "Commands: [a]pprove · [r]eject · correct <type> · [s]kip · [q]uit"
)


def review_ledger(
    ledger_dir: str | Path,
    ask: Callable[[str], str] = input,
    show: Callable[[str], None] = print,
) -> int:
    """Walk the ledger's SME question queue and apply human resolutions.

    Presents each pending claim to the user one at a time, ranked by
    ``priority`` (a function of uncertainty × expected data volume impact).
    The user can approve, reject, correct the semantic type, skip, or quit.
    All applied resolutions are persisted back to the ledger JSON file.

    Args:
        ledger_dir: Path to the directory containing ``ledger.json``.
        ask:        Callable that reads a line of user input.  Defaults to
                    the built-in ``input()``.  Inject a fake for testing.
        show:       Callable that displays a message to the user.  Defaults
                    to ``print``.  Inject a fake for testing.

    Returns:
        Exit code — always ``0`` (success), for use as a CLI entry point.
    """
    store = LedgerStore(Path(ledger_dir))

    # Build the prioritised queue of claims awaiting sign-off.
    queue = build_question_queue(store.all())
    if not queue:
        show("Nothing to review — no claims awaiting sign-off.")
        return 0

    show(f"{len(queue)} claim(s) awaiting sign-off, ranked by value × uncertainty.")
    show(_REVIEW_HELP)

    resolved = 0
    for i, q in enumerate(queue, 1):
        # Display this claim's priority and text to the reviewer.
        show(f"\n[{i}/{len(queue)}] (priority {q.priority:.2f})\n{q.question}")
        cmd = ask("> ").strip().lower()

        # --- Process the reviewer's command ---------------------------------
        if cmd in ("q", "quit"):
            # Reviewer chose to stop early — persist what we have so far.
            break

        if cmd in ("", "s", "skip"):
            # Skip without changing the claim.
            continue

        if cmd in ("a", "approve", "y", "yes"):
            apply_resolution(q.claim, approved=True)

        elif cmd in ("r", "reject", "n", "no"):
            apply_resolution(q.claim, approved=False)

        elif cmd in ("c", "correct") or cmd.startswith(("correct ", "c ")):
            # Reviewer wants to correct the semantic_type to a specific value.
            parts = cmd.split(maxsplit=1)
            new_type = (
                parts[1] if len(parts) > 1
                else ask("corrected semantic_type > ").strip()
            )
            if not new_type:
                show("no type given; skipping")
                continue
            apply_resolution(q.claim, approved=True, correction={"semantic_type": new_type})

        else:
            show(f"unrecognized command {cmd!r}; skipping")
            continue

        # Persist the updated claim back to the ledger store.
        store.upsert(q.claim)
        resolved += 1

    show(f"\nResolved {resolved} of {len(queue)}. Ledger updated → {store.path}")
    return 0
