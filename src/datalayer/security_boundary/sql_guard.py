"""AST-level guard that a query projects ONLY aggregates and grouped dimensions.

The Question Agent's `qa/compiler` builds constrained aggregate SQL, so the
substring `_AGG_KEYWORDS` check in the agent is just a backstop. The moment a query
is built more freely (e.g. an LLM-driven planner), substring matching is bypassable —
an aggregate in a subquery with raw rows in the outer SELECT, or `SUM(x) + raw_col`.

This validator parses the SQL to an AST (via `sqlglot`, the optional `llm` extra) and
rejects any root projection that exposes a *naked* column (one not inside an aggregate
function and not in GROUP BY), a `SELECT *`, or a PII column. It is defence-in-depth
on top of small-cell suppression, not a replacement for it.

`sqlglot` is optional: when it isn't installed `sqlglot_available()` is False and the
agent falls back to its substring backstop.
"""

from __future__ import annotations

try:
    import sqlglot
    from sqlglot import exp

    _AVAILABLE = True
except ImportError:  # pragma: no cover - exercised only when sqlglot is absent
    _AVAILABLE = False


class SqlLeak(Exception):
    """Raised when a query would project something other than safe aggregates."""


def sqlglot_available() -> bool:
    return _AVAILABLE


def _colkey(column: "exp.Column") -> str:
    return f"{(column.table or '').lower()}.{column.name.lower()}"


def _under_aggregate(node: "exp.Expression") -> bool:
    parent = node.parent
    while parent is not None:
        if isinstance(parent, exp.AggFunc):
            return True
        parent = parent.parent
    return False


def validate_aggregate_only(sql: str, pii_columns: frozenset[str] = frozenset()) -> None:
    """Raise `SqlLeak` unless every root projection is an aggregate or a grouped
    dimension, with no `SELECT *` and no PII column anywhere in a projection.

    `pii_columns` is a set of bare column names (e.g. {"ssn", "email"}) to forbid.
    Requires sqlglot; guard calls with `sqlglot_available()`.
    """
    if not _AVAILABLE:  # pragma: no cover - guarded by callers
        raise RuntimeError("validate_aggregate_only requires sqlglot (the 'llm' extra)")

    try:
        tree = sqlglot.parse_one(sql)
    except Exception as exc:  # noqa: BLE001 - any parse failure is a refusal
        raise SqlLeak(f"unparseable SQL: {exc}") from exc
    if not isinstance(tree, exp.Select):
        raise SqlLeak("top-level query is not a simple SELECT")

    group = tree.args.get("group")
    group_keys = {_colkey(c) for c in group.find_all(exp.Column)} if group else set()
    group_names = {c.name.lower() for c in group.find_all(exp.Column)} if group else set()
    pii = {p.lower() for p in pii_columns}

    for projection in tree.expressions:
        inner = projection.unalias() if isinstance(projection, exp.Alias) else projection

        # No PII column may appear in a projection, even inside an aggregate.
        for col in inner.find_all(exp.Column):
            if col.name.lower() in pii or _colkey(col) in pii:
                raise SqlLeak(f"projection references PII column {col.sql()}")

        # A bare star (but not COUNT(*), whose star sits under an aggregate) leaks rows.
        for star in inner.find_all(exp.Star):
            if not _under_aggregate(star):
                raise SqlLeak("SELECT * is not allowed")

        # Every column NOT inside an aggregate must be a grouped dimension.
        for col in inner.find_all(exp.Column):
            if _under_aggregate(col):
                continue
            if _colkey(col) not in group_keys and col.name.lower() not in group_names:
                raise SqlLeak(f"non-aggregated column {col.sql()} is not in GROUP BY")
