"""Point the framework at real data.

Collectors read from a `sqlite3.Connection`. These helpers produce one from the
two most common starting points: an existing SQLite database file, or a folder of
CSV files (each file becomes a table). For other engines (Postgres, warehouses),
write a `Collector` against that engine — see docs/agents/DEV_HANDOFF.md.

CSV loading is local and in-memory by default: nothing is sent anywhere. Column
types are lightly sniffed (INTEGER / REAL / TEXT) so the profiler and pattern
matching behave sensibly.
"""

from __future__ import annotations

import csv
import re
import sqlite3
from pathlib import Path

from datalayer.metadata_setup.db import PostgresDatabase

_SAFE = re.compile(r"\W+")


def _ident(name: str) -> str:
    cleaned = _SAFE.sub("_", name.strip()).strip("_") or "col"
    if cleaned[0].isdigit():
        cleaned = f"c_{cleaned}"
    return cleaned


def connect_sqlite(path: str | Path) -> sqlite3.Connection:
    """Open an existing SQLite database file **read-only**.

    Enforced at the driver via a URI ``mode=ro`` connection, so the framework can
    never mutate client data even if a collector issued a write by mistake — a
    privacy/safety guarantee that matters when pointed at production databases.
    """
    return sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True)


def connect_postgres(
    dsn: str | None = None,
    *,
    schema: str = "public",
    tables: list[str] | None = None,
    **kwargs: object,
) -> PostgresDatabase:
    """Open a Postgres connection **read-only** and wrap it as a `Database`.

    Pass a libpq DSN/URL (``postgres://user:pass@host:5432/db``) or keyword params
    (``host=..., port=..., dbname=..., user=..., password=...``). The session is set
    read-only + autocommit, so the framework can never mutate client data — the same
    safety guarantee as `connect_sqlite`'s ``mode=ro``. Needs ``psycopg2`` (the
    optional ``postgres`` extra).
    """
    try:
        import psycopg2
    except ImportError as exc:  # pragma: no cover - exercised only without the driver
        raise RuntimeError(
            "Postgres support needs psycopg2: pip install 'datalayer[postgres]'"
        ) from exc

    conn = psycopg2.connect(dsn, **kwargs) if dsn else psycopg2.connect(**kwargs)
    conn.set_session(readonly=True, autocommit=True)
    return PostgresDatabase(conn, schema=schema, tables=tables)


def _looks_int(v: str) -> bool:
    try:
        int(v)
        return True
    except ValueError:
        return False


def _looks_float(v: str) -> bool:
    try:
        float(v)
        return True
    except ValueError:
        return False


def _infer_type(values: list[str]) -> str:
    seen = [v for v in values if v != ""]
    if not seen:
        return "TEXT"
    if all(_looks_int(v) for v in seen):
        return "INTEGER"
    if all(_looks_float(v) for v in seen):
        return "REAL"
    return "TEXT"


def load_csv_dir(
    path: str | Path, conn: sqlite3.Connection | None = None
) -> sqlite3.Connection:
    """Load one CSV or every ``*.csv`` in a directory into an (in-memory) SQLite connection.

    Each file becomes a table named after the file stem; the header row names the
    columns. Returns the connection so collectors can run against it.
    """
    conn = conn or sqlite3.connect(":memory:")
    p = Path(path)
    if p.is_file():
        csv_files = [p]
    else:
        csv_files = sorted(p.glob("*.csv"))

    if not csv_files:
        raise FileNotFoundError(f"no .csv files found in {path}")

    for csv_path in csv_files:
        with open(csv_path, newline="") as f:
            reader = csv.reader(f)
            header = next(reader, [])
            rows = list(reader)
        if not header:
            continue
        table = _ident(csv_path.stem)
        columns = [_ident(h) for h in header]
        col_types = [
            _infer_type([r[i] for r in rows if i < len(r)]) for i in range(len(columns))
        ]
        # normalise short rows; treat empty string as NULL
        norm = [
            [(r[i] if i < len(r) and r[i] != "" else None) for i in range(len(columns))]
            for r in rows
        ]
        pk = _infer_primary_key(table, columns, norm)
        col_defs = ", ".join(
            f'"{c}" {t}{" PRIMARY KEY" if c == pk else ""}'
            for c, t in zip(columns, col_types)
        )
        conn.execute(f'DROP TABLE IF EXISTS "{table}"')
        conn.execute(f'CREATE TABLE "{table}" ({col_defs})')
        placeholders = ", ".join("?" for _ in columns)
        conn.executemany(f'INSERT INTO "{table}" VALUES ({placeholders})', norm)
    conn.commit()
    return conn


def _infer_primary_key(
    table: str, columns: list[str], rows: list[list[object]]
) -> str | None:
    """Reconstruct the obvious primary key CSVs lose: a fully-unique, non-null
    column named ``id`` / ``<table>_id``. Only those names qualify, so a unique
    email is never mistaken for a key."""
    n = len(rows)
    if n == 0:
        return None
    unique = set()
    for i, c in enumerate(columns):
        vals = [r[i] for r in rows if r[i] is not None]
        if len(vals) == n and len(set(vals)) == n:
            unique.add(c.lower())
    singular = table.lower().rstrip("s")
    for candidate in ("id", f"{table.lower()}_id", f"{singular}_id"):
        if candidate in unique:
            return next(c for c in columns if c.lower() == candidate)
    return None
