"""Tests for the AST aggregate-only SQL guard (sqlglot, the 'llm' extra)."""

import pytest

from datalayer.security_boundary.sql_guard import (
    SqlLeak,
    sqlglot_available,
    validate_aggregate_only,
)

# Every test here needs the optional parser; skip the whole module without it.
pytestmark = pytest.mark.skipif(
    not sqlglot_available(), reason="sqlglot (the 'llm' extra) not installed"
)

# What the qa/compiler actually emits — must be accepted.
_LEGIT_GROUPED = (
    'SELECT "customers"."status" AS "status", '
    'SUM("orders"."amount") AS "sum_amount", COUNT(*) AS "_group_n" '
    'FROM "orders" JOIN "customers" '
    'ON "orders"."cust_ref_id" = "customers"."id" '
    'GROUP BY "customers"."status"'
)
_LEGIT_COUNT = 'SELECT COUNT(*) AS "count" FROM "orders"'


def test_accepts_legit_grouped_aggregate():
    validate_aggregate_only(_LEGIT_GROUPED, frozenset({"ssn", "email"}))


def test_accepts_legit_count():
    validate_aggregate_only(_LEGIT_COUNT)


def test_rejects_raw_column_not_grouped():
    sql = 'SELECT "customers"."id" AS id, SUM("orders"."amount") AS amt FROM "orders" GROUP BY "customers"."status"'
    with pytest.raises(SqlLeak, match="not in GROUP BY"):
        validate_aggregate_only(sql)


def test_rejects_select_star():
    with pytest.raises(SqlLeak, match="SELECT \\* is not allowed"):
        validate_aggregate_only('SELECT * FROM "orders"')


def test_rejects_pii_column_even_when_grouped():
    """A token aggregate alongside a grouped PII column must still be rejected."""
    sql = (
        'SELECT "customers"."ssn" AS ssn, COUNT(*) AS n '
        'FROM "customers" GROUP BY "customers"."ssn"'
    )
    with pytest.raises(SqlLeak, match="PII column"):
        validate_aggregate_only(sql, frozenset({"ssn"}))


def test_rejects_raw_column_smuggled_through_arithmetic():
    """The crafted leak: a token aggregate plus a raw column in one expression. A
    substring 'SUM(' check passes this; the AST guard must not."""
    sql = (
        'SELECT SUM("orders"."amount") + "orders"."id" AS sneaky '
        'FROM "orders"'
    )
    with pytest.raises(SqlLeak, match="not in GROUP BY"):
        validate_aggregate_only(sql)


def test_rejects_raw_rows_in_outer_select_over_aggregate_subquery():
    """Aggregate hidden in a subquery, raw rows projected by the outer SELECT."""
    sql = (
        'SELECT "orders"."id", x.total FROM "orders", '
        '(SELECT SUM("amount") AS total FROM "orders") x'
    )
    with pytest.raises(SqlLeak, match="not in GROUP BY"):
        validate_aggregate_only(sql)


def test_rejects_pii_inside_scalar_subquery_projection():
    sql = 'SELECT (SELECT "email" FROM "customers" LIMIT 1) AS leaked FROM "orders"'
    with pytest.raises(SqlLeak, match="PII column"):
        validate_aggregate_only(sql, frozenset({"email"}))


def test_rejects_unparseable_sql():
    with pytest.raises(SqlLeak, match="unparseable"):
        validate_aggregate_only("SELECT FROM WHERE )(")
