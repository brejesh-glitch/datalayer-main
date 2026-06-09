"""privacy_filter.py — PII column detection for the SQL generation pipeline.

This module centralises the logic that decides which columns are considered
personally identifiable information (PII) and therefore must never appear as
raw values in a query result that crosses the security boundary.

Two sources are combined:

1. **SemanticLayer** — PII class is stored on each ``FieldDef`` when the
   semantic layer is loaded.  This covers the heuristic / rule-based mode.

2. **LedgerStore** — The metadata ledger records ``pii_class`` claims for every
   column discovered during the ``metadata_setup`` phase.  In integrated
   (LLM) mode the ledger is the authoritative source because it may include
   columns not yet registered in the semantic layer.

Both sources are union-ed so a column is blocked if *either* source flags it.

Usage::

    from datalayer.sql_generation.privacy_filter import collect_pii_columns

    blocked = collect_pii_columns(layer=layer, store=planner.store)
    validate_aggregate_only(sql, blocked)
"""

from __future__ import annotations

from datalayer.metadata_setup.ledger.models import PiiClass

# ---------------------------------------------------------------------------
# The PII severity levels that trigger blocking.
# PiiClass.NONE and PiiClass.UNKNOWN are NOT blocked — unknown columns are
# surfaced by the planner's metadata dictionary and reviewed by humans first.
# ---------------------------------------------------------------------------
_BLOCKED_PII_CLASSES = (PiiClass.LOW, PiiClass.HIGH)


def collect_pii_columns(
    layer: object | None = None,
    store: object | None = None,
) -> frozenset[str]:
    """Return a frozenset of column name strings that are PII-flagged.

    The frozenset contains both bare column names (``"email"``) **and**
    fully-qualified ``table.column`` strings (``"customers.email"``), so the
    SQL guard can match whichever form the LLM wrote in the query.

    Args:
        layer:  A ``SemanticLayer`` instance (may be ``None`` in integrated
                mode when the layer is not loaded from a YAML file).
        store:  A ``LedgerStore`` instance (may be ``None`` in base/heuristic
                mode where there is no ledger on disk).

    Returns:
        An immutable set of lowercase column name strings to block.
    """
    blocked: set[str] = set()

    # ------------------------------------------------------------------
    # Source 1: SemanticLayer field definitions
    # Iterates every entity → every field and picks up any field whose
    # pii_class is LOW or HIGH.
    # ------------------------------------------------------------------
    if layer is not None:
        for entity in getattr(layer, "entities", []):
            for field in getattr(entity, "fields", []):
                if field.pii_class in _BLOCKED_PII_CLASSES:
                    # Add both bare name and qualified "table.column" form
                    blocked.add(field.name.lower())
                    blocked.add(f"{entity.name}.{field.name}".lower())

    # ------------------------------------------------------------------
    # Source 2: LedgerStore claims
    # The ledger may have auto-confirmed PII columns (e.g. email, phone)
    # that were detected during setup but not yet exposed in the semantic
    # layer.  We absorb them here as a defence-in-depth measure.
    # ------------------------------------------------------------------
    if store is not None:
        try:
            for claim in store.all():
                # A claim is PII-flagged if:
                #   a) its .pii_class enum matches, OR
                #   b) its .attributes dict carries a string "pii_class"
                #      (older ledger format stored raw strings).
                pii_class_matches = claim.pii_class in _BLOCKED_PII_CLASSES
                pii_attr_matches = claim.attributes.get("pii_class") in (
                    "low",
                    "high",
                )

                if pii_class_matches or pii_attr_matches:
                    target: str = claim.target  # format: "table.column"
                    if "." in target:
                        _table, col = target.split(".", 1)
                        blocked.add(col.lower())
                        blocked.add(target.lower())
        except Exception:
            # The store may be unavailable or malformed — fail open
            # (i.e. don't crash the pipeline) and rely on the semantic
            # layer source above.
            pass

    return frozenset(blocked)
