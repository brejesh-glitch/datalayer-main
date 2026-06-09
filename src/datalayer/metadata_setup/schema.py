"""Schema collector — the always-available Tier 0 input.

Reads catalog metadata (tables, columns, types, nullability, primary keys) through
the `Database` adapter and emits a single METADATA artifact, so it works on SQLite,
Postgres, or any engine implementing the adapter. A raw `sqlite3.Connection` is
accepted and auto-wrapped for backward compatibility.
"""

from __future__ import annotations

from datalayer.metadata_setup.db import Database, as_database
from datalayer.metadata_setup.types import SchemaColumn, SchemaMetadata, SchemaTable
from datalayer.security_boundary.gateway import EgressArtifact
from datalayer.security_boundary.policy import EgressKind


class SchemaCollector:
    name = "schema"

    def __init__(self, connection: Database | object) -> None:
        self.db = as_database(connection)
        self.exclude_tables: set[str] = set()

    def collect(self) -> list[EgressArtifact]:
        tables: list[SchemaTable] = []
        for table in self.db.tables():
            if table in self.exclude_tables:
                continue
            cols = [
                SchemaColumn(
                    name=c.name,
                    declared_type=c.declared_type,
                    nullable=c.nullable,
                    primary_key=c.primary_key,
                )
                for c in self.db.columns(table)
            ]
            tables.append(SchemaTable(name=table, columns=cols))
        return [
            EgressArtifact(
                kind=EgressKind.METADATA,
                description="schema metadata (tables/columns/types/keys)",
                payload=SchemaMetadata(tables=tables),
            )
        ]
