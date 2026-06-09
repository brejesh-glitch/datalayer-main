"""Confidence from independent agreement.

The framework's trust model: a claim's confidence is *not* any single signal but
the degree to which independent signals concur. We combine evidence weights with a
noisy-OR — each additional independent signal reduces the remaining doubt. A name
hint (0.6) plus a strong pattern match (0.85) yields ~0.94; either alone stays
modest, which is exactly the behavior we want.

`noisy_or` is correct *only when the signals are independent*. They often aren't:
a column named ``user_email`` matches the email regex precisely *because* it holds
emails — name and content are two views of one underlying fact, not two independent
votes. Treating them as independent double-counts the evidence and inflates
confidence into the auto-confirm band on false positives. `fuse` adds a correlation
discount for exactly those cases; `noisy_or` is `fuse(..., correlation=0.0)`.
"""

from __future__ import annotations

from collections.abc import Iterable


def noisy_or(weights: Iterable[float]) -> float:
    """Combine independent evidence weights in [0,1]: 1 - prod(1 - w)."""
    remaining_doubt = 1.0
    for w in weights:
        w = max(0.0, min(1.0, w))
        remaining_doubt *= 1.0 - w
    return round(1.0 - remaining_doubt, 4)


def fuse(weights: Iterable[float], correlation: float = 0.0) -> float:
    """Combine evidence weights with a correlation discount in [0, 1].

    ``correlation=0`` reproduces `noisy_or` exactly (signals treated as fully
    independent). ``correlation=1`` collapses to ``max`` (signals treated as fully
    redundant — agreeing tells you nothing new). In between, each *additional*
    signal beyond the strongest contributes only ``(1 - correlation)`` of its
    weight, so correlated corroboration raises confidence but cannot compound it the
    way independent corroboration does.
    """
    c = max(0.0, min(1.0, correlation))
    ordered = sorted((max(0.0, min(1.0, w)) for w in weights), reverse=True)
    if not ordered:
        return 0.0
    combined = ordered[0]
    for w in ordered[1:]:
        combined = 1.0 - (1.0 - combined) * (1.0 - w * (1.0 - c))
    return round(combined, 4)
