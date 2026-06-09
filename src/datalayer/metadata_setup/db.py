"""Database adapter — the thin dialect seam under the collectors.

The collectors' statistical SQL (counts, distinct counts, length extremes, the
inclusion-dependency containment query, random sampling) is standard and runs on any
SQL engine. Only three things are dialect-specific: how you *execute* a query, how you
*introspect* tables/columns, and how you *quote* a (possibly schema-qualified) name.
This module isolates exactly those behind a small `Database` protocol so
`SchemaCollector` and `ProfilerCollector` are written once and work on SQLite today
and Postgres (and, by the same contract, other warehouses) without change.

`SqliteDatabase` is the reference adapter; `PostgresDatabase` adds Postgres via
`information_schema`. A raw `sqlite3.Connection` is auto-wrapped (`as_database`) so the
existing `SchemaCollector(conn)` call sites keep working.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class ColumnMeta:
    name: str
    declared_type: str
    nullable: bool
    primary_key: bool


@runtime_checkable
class Database(Protocol):
    # query execution
    def query(self, sql: str, params: tuple = ()) -> list[tuple]: ...
    # catalog introspection
    def tables(self) -> list[str]: ...
    def columns(self, table: str) -> list[ColumnMeta]: ...
    # dialect-correct identifier references (FROM target / qualified column)
    def table_ref(self, table: str) -> str: ...
    def col_ref(self, table: str, column: str) -> str: ...
    # non-null values for a column; `limit=None` reads all, else samples up to `limit`
    # using the cheapest random sample the engine offers.
    def column_values(
        self, table: str, column: str, *, limit: int | None = None, row_count: int = 0
    ) -> list[object]: ...


class SqliteDatabase:
    def __init__(
        self, connection: sqlite3.Connection, tables: list[str] | None = None
    ) -> None:
        self.connection = connection
        self._only = set(tables) if tables else None

    def query(self, sql: str, params: tuple = ()) -> list[tuple]:
        return self.connection.execute(sql, params).fetchall()

    def tables(self) -> list[str]:
        rows = self.query(
            "SELECT name FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
        names = [r[0] for r in rows]
        return [n for n in names if n in self._only] if self._only else names

    def columns(self, table: str) -> list[ColumnMeta]:
        # PRAGMA table_info: (cid, name, type, notnull, dflt_value, pk)
        return [
            ColumnMeta(row[1], row[2] or "", not bool(row[3]), bool(row[5]))
            for row in self.query(f'PRAGMA table_info("{table}")')
        ]

    def table_ref(self, table: str) -> str:
        return f'"{table}"'

    def col_ref(self, table: str, column: str) -> str:
        return f'"{table}"."{column}"'

    def column_values(
        self, table: str, column: str, *, limit: int | None = None, row_count: int = 0
    ) -> list[object]:
        col, tbl = self.col_ref(table, column), self.table_ref(table)
        sql = f"SELECT {col} FROM {tbl} WHERE {col} IS NOT NULL"
        if limit is not None:  # SQLite's random sample: cheap enough at any size we run
            sql += f" ORDER BY RANDOM() LIMIT {int(limit)}"
        return [r[0] for r in self.query(sql)]


# Oversample factor for TABLESAMPLE: it returns an *approximate* fraction and some
# sampled rows are NULL, so we request a few times the target then LIMIT.
_PG_OVERSAMPLE = 3.0


class PostgresDatabase:
    """Postgres adapter over a psycopg2 connection. Open it read-only (see
    `sources.connect_postgres`) so the framework can never mutate client data."""

    def __init__(
        self, connection: object, schema: str = "public", tables: list[str] | None = None
    ) -> None:
        self.connection = connection
        self.schema = schema
        self._only = set(tables) if tables else None

    def query(self, sql: str, params: tuple = ()) -> list[tuple]:
        with self.connection.cursor() as cur:  # type: ignore[attr-defined]
            cur.execute(sql, params)
            if cur.description is None:  # non-SELECT (shouldn't happen, read-only)
                return []
            return list(cur.fetchall())

    def tables(self) -> list[str]:
        rows = self.query(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = %s AND table_type = 'BASE TABLE' "
            "ORDER BY table_name",
            (self.schema,),
        )
        names = [r[0] for r in rows]
        return [n for n in names if n in self._only] if self._only else names

    def columns(self, table: str) -> list[ColumnMeta]:
        cols = self.query(
            "SELECT column_name, data_type, is_nullable "
            "FROM information_schema.columns "
            "WHERE table_schema = %s AND table_name = %s "
            "ORDER BY ordinal_position",
            (self.schema, table),
        )
        pks = self._primary_keys(table)
        return [
            ColumnMeta(name, dtype or "", nullable == "YES", name in pks)
            for name, dtype, nullable in cols
        ]

    def _primary_keys(self, table: str) -> set[str]:
        rows = self.query(
            "SELECT kcu.column_name "
            "FROM information_schema.table_constraints tc "
            "JOIN information_schema.key_column_usage kcu "
            "  ON tc.constraint_name = kcu.constraint_name "
            "  AND tc.table_schema = kcu.table_schema "
            "WHERE tc.constraint_type = 'PRIMARY KEY' "
            "  AND tc.table_schema = %s AND tc.table_name = %s",
            (self.schema, table),
        )
        return {r[0] for r in rows}

    def table_ref(self, table: str) -> str:
        return f'"{self.schema}"."{table}"'

    def col_ref(self, table: str, column: str) -> str:
        return f'"{table}"."{column}"'

    def column_values(
        self, table: str, column: str, *, limit: int | None = None, row_count: int = 0
    ) -> list[object]:
        col, tbl = self.col_ref(table, column), self.table_ref(table)
        if limit is not None and row_count > limit:
            # TABLESAMPLE SYSTEM reads a fraction of *pages* — far cheaper than an
            # ORDER BY RANDOM() sort of the whole table on a large warehouse.
            frac = min(100.0, 100.0 * limit * _PG_OVERSAMPLE / row_count)
            if frac < 100.0:
                sql = (
                    f"SELECT {col} FROM {tbl} TABLESAMPLE SYSTEM ({frac:.4f}) "
                    f"WHERE {col} IS NOT NULL LIMIT {int(limit)}"
                )
                return [r[0] for r in self.query(sql)]
        sql = f"SELECT {col} FROM {tbl} WHERE {col} IS NOT NULL"
        if limit is not None:
            sql += f" LIMIT {int(limit)}"
        return [r[0] for r in self.query(sql)]


def as_database(source: object) -> Database:
    """Accept a `Database`, or a raw `sqlite3.Connection` (wrapped for back-compat)."""
    if isinstance(source, sqlite3.Connection):
        return SqliteDatabase(source)
    if isinstance(source, Database):
        return source
    raise TypeError(
        f"expected a Database or sqlite3.Connection, got {type(source).__name__}"
    )
