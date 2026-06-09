"""Postgres adapter tests using a fake psycopg2 cursor (no live server needed).

The statistical SQL is shared with SQLite and covered there; here we exercise the
Postgres-specific bits: information_schema introspection, schema-qualified quoting,
read-only connection setup, and that SchemaCollector drives it correctly.
"""

import sys
import types

from datalayer.metadata_setup import SchemaCollector
from datalayer.metadata_setup.db import ColumnMeta, PostgresDatabase
from datalayer.metadata_setup.sources import connect_postgres


class _FakeCursor:
    def __init__(self, responder, calls):
        self._responder = responder
        self._calls = calls
        self.description = [("c",)]
        self._rows: list = []

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=()):
        self._calls.append((sql, params))
        self._rows = self._responder(sql, params)

    def fetchall(self):
        return self._rows


class _FakeConn:
    def __init__(self, responder):
        self._responder = responder
        self.calls: list = []
        self.session: dict = {}

    def cursor(self):
        return _FakeCursor(self._responder, self.calls)

    def set_session(self, **kw):
        self.session.update(kw)


def _catalog(sql, params):
    if "information_schema.tables" in sql:
        return [("customers",), ("orders",)]
    if "information_schema.columns" in sql:
        return [("id", "integer", "NO"), ("email", "character varying", "YES")]
    if "PRIMARY KEY" in sql:
        return [("id",)]
    return []


def test_tables_uses_schema_param():
    conn = _FakeConn(_catalog)
    db = PostgresDatabase(conn, schema="analytics")
    assert db.tables() == ["customers", "orders"]
    sql, params = conn.calls[-1]
    assert "information_schema.tables" in sql and params == ("analytics",)


def test_columns_maps_nullability_and_primary_key():
    db = PostgresDatabase(_FakeConn(_catalog), schema="public")
    cols = db.columns("customers")
    assert cols == [
        ColumnMeta("id", "integer", False, True),       # NOT NULL, PK
        ColumnMeta("email", "character varying", True, False),
    ]


def test_schema_qualified_quoting():
    db = PostgresDatabase(_FakeConn(_catalog), schema="analytics")
    assert db.table_ref("orders") == '"analytics"."orders"'
    assert db.col_ref("orders", "id") == '"orders"."id"'


def test_schema_collector_runs_through_postgres_adapter():
    db = PostgresDatabase(_FakeConn(_catalog), schema="public")
    meta = SchemaCollector(db).collect()[0].payload
    assert [t.name for t in meta.tables] == ["customers", "orders"]
    customers = meta.tables[0]
    assert customers.columns[0].name == "id" and customers.columns[0].primary_key
    assert customers.columns[1].name == "email" and customers.columns[1].nullable


def test_column_values_uses_tablesample_for_large_tables():
    conn = _FakeConn(lambda sql, params: [("x",)])
    db = PostgresDatabase(conn, schema="public")
    # large table, small limit -> TABLESAMPLE (cheap page sample), no full-table sort
    db.column_values("big", "c", limit=1000, row_count=10_000_000)
    sql = conn.calls[-1][0]
    assert "TABLESAMPLE SYSTEM" in sql and "ORDER BY RANDOM" not in sql
    assert "LIMIT 1000" in sql


def test_column_values_reads_all_when_no_limit():
    conn = _FakeConn(lambda sql, params: [("x",)])
    db = PostgresDatabase(conn, schema="public")
    db.column_values("t", "c", limit=None)
    sql = conn.calls[-1][0]
    assert "TABLESAMPLE" not in sql and "LIMIT" not in sql and "IS NOT NULL" in sql


def test_column_values_small_table_skips_tablesample():
    conn = _FakeConn(lambda sql, params: [("x",)])
    db = PostgresDatabase(conn, schema="public")
    # limit >= row_count -> no sampling needed, plain bounded read
    db.column_values("t", "c", limit=500, row_count=100)
    sql = conn.calls[-1][0]
    assert "TABLESAMPLE" not in sql


def test_connect_postgres_opens_read_only(monkeypatch):
    captured = {}

    def fake_connect(dsn=None, **kw):
        captured["dsn"] = dsn
        return _FakeConn(_catalog)

    monkeypatch.setitem(sys.modules, "psycopg2", types.SimpleNamespace(connect=fake_connect))
    db = connect_postgres("postgres://u:p@h:5432/db", schema="analytics")

    assert isinstance(db, PostgresDatabase)
    assert db.schema == "analytics"
    assert captured["dsn"] == "postgres://u:p@h:5432/db"
    assert db.connection.session == {"readonly": True, "autocommit": True}
