"""Profiler collector — computes statistical fingerprints inside the boundary.

Emits FINGERPRINT (per-column summaries) and AGGREGATE (inclusion dependencies)
artifacts only. Raw values are read locally to compute the summaries but never
leave: only counts, ratios, and pattern *match fractions* are emitted.

Scalability: counts, null counts, distinct counts, length extremes, and
inclusion-dependency containment are all pushed *down into SQL* — they are never
materialised in Python — so they stay exact and bounded on a large warehouse. The
one thing that can't be expressed in SQLite (Python-regex pattern matching) reads a
bounded random *sample* of each column; `sample_size`/`exact` tune that. The emitted
artifact shape (`ColumnFingerprint`, `InclusionDependency`) is unchanged.
"""

from __future__ import annotations

from datalayer.metadata_setup.db import Database, as_database
from datalayer.metadata_setup.types import ColumnFingerprint, InclusionDependency, TableFingerprint
from datalayer.security_boundary.gateway import EgressArtifact
from datalayer.security_boundary.policy import EgressKind
from datalayer.metadata_setup.inference.patterns import VALUE_PATTERNS

# Default cap on the rows read per column for *pattern-match* sampling. Counts and
# containment are exact (computed in SQL); only the regex match-ratios are estimated
# from this sample when a column has more non-null values than this.
DEFAULT_SAMPLE_SIZE = 50_000

# Don't probe inclusion dependencies *from* a column with more distinct values than
# this — the per-candidate containment query is bounded, but a column with millions
# of distinct values is not a plausible foreign key and isn't worth O(cols) probes.
_INCLUSION_MAX_DISTINCT = 100_000

# Minimum containment for an inclusion dependency to be worth emitting as evidence.
_INCLUSION_COVERAGE_FLOOR = 0.5


def _type_group(declared_type: str) -> str:
    t = declared_type.upper()
    if "INT" in t:
        return "int"
    if any(k in t for k in ("CHAR", "TEXT", "CLOB")):
        return "text"
    if any(k in t for k in ("REAL", "FLOA", "DOUB", "NUM", "DEC")):
        return "real"
    return "other"


class ProfilerCollector:
    name = "profiler"

    def __init__(
        self,
        connection: Database | object,
        *,
        sample_size: int = DEFAULT_SAMPLE_SIZE,
        exact: bool = False,
    ) -> None:
        """`exact=True` reads every value for pattern matching (no sampling);
        otherwise columns with more than `sample_size` non-null values are sampled."""
        self.db = as_database(connection)
        self.sample_size = sample_size
        self.exact = exact
        self.exclude_tables: set[str] = set()
        self.previous_fingerprints: list[ColumnFingerprint] = []

    def collect(self) -> list[EgressArtifact]:
        fingerprints: list[ColumnFingerprint] = []
        table_fingerprints: list[TableFingerprint] = []
        type_groups: dict[str, str] = {}

        for table in self.db.tables():
            if table in self.exclude_tables:
                continue
            row_count = self.db.query(f"SELECT COUNT(*) FROM {self.db.table_ref(table)}")[0][0]
            cols = self.db.columns(table)
            col_count = len(cols)
            pks = [c.name for c in cols if c.primary_key]

            total_non_null = 0
            for col in cols:
                fp = self._fingerprint_column(
                    table, col.name, col.declared_type, col.primary_key, row_count
                )
                fingerprints.append(fp)
                type_groups[fp.target] = _type_group(col.declared_type)
                total_non_null += fp.non_null_count

            total_cells = row_count * col_count
            density = total_non_null / total_cells if total_cells > 0 else 1.0
            table_fingerprints.append(
                TableFingerprint(
                    table=table,
                    row_count=row_count,
                    column_count=col_count,
                    primary_keys=pks,
                    density=round(density, 4),
                )
            )

        for fp in self.previous_fingerprints:
            if fp.table in self.exclude_tables:
                type_groups[fp.target] = _type_group(fp.declared_type)

        all_fingerprints = fingerprints + [
            fp for fp in self.previous_fingerprints
            if fp.table in self.exclude_tables
        ]
        inclusion = self._inclusion_dependencies(fingerprints, all_fingerprints, type_groups)
        return [
            EgressArtifact(EgressKind.FINGERPRINT, "column fingerprints", fingerprints),
            EgressArtifact(EgressKind.TABLE_FINGERPRINT, "table fingerprints", table_fingerprints),
            EgressArtifact(EgressKind.AGGREGATE, "inclusion dependencies", inclusion),
        ]

    def _fingerprint_column(
        self, table: str, name: str, decl_type: str, pk: bool, row_count: int
    ) -> ColumnFingerprint:
        # Counts and length extremes are exact and pushed into SQL — no values in
        # Python. MIN/MAX(LENGTH(...)) ignore NULLs, so no WHERE filter is needed.
        col = self.db.col_ref(table, name)
        non_null, distinct, min_len, max_len = self.db.query(
            f"SELECT COUNT({col}), COUNT(DISTINCT {col}), "
            f"MIN(LENGTH(CAST({col} AS TEXT))), MAX(LENGTH(CAST({col} AS TEXT))) "
            f"FROM {self.db.table_ref(table)}"
        )[0]

        return ColumnFingerprint(
            table=table,
            name=name,
            declared_type=decl_type,
            row_count=row_count,
            null_count=row_count - non_null,
            distinct_count=distinct,
            primary_key=pk,
            min_length=min_len,
            max_length=max_len,
            pattern_matches=self._pattern_matches(table, name, non_null, row_count),
        )

    def _pattern_matches(
        self, table: str, name: str, non_null: int, row_count: int
    ) -> dict[str, float]:
        """Fraction of (sampled) non-null values fully matching each known pattern.

        Reads at most `sample_size` rows unless `exact` is set or the column is
        already smaller than the sample. The ratio is exact when the whole column is
        read, an estimate otherwise — the artifact shape is identical either way. The
        sampling strategy itself is the adapter's job (e.g. Postgres TABLESAMPLE)."""
        if non_null == 0:
            return {}
        limit = None if (self.exact or non_null <= self.sample_size) else self.sample_size
        values = self.db.column_values(table, name, limit=limit, row_count=row_count)
        str_values = [str(v) for v in values]
        if not str_values:
            return {}
        pattern_matches: dict[str, float] = {}
        for pname, (rx, _sig) in VALUE_PATTERNS.items():
            hits = sum(1 for s in str_values if rx.fullmatch(s))
            if hits:
                pattern_matches[pname] = round(hits / len(str_values), 4)
        return pattern_matches

    def _inclusion_dependencies(
        self,
        new_fingerprints: list[ColumnFingerprint],
        all_fingerprints: list[ColumnFingerprint],
        type_groups: dict[str, str],
    ) -> list[InclusionDependency]:
        by_target = {fp.target: fp for fp in all_fingerprints}
        deps: list[InclusionDependency] = []
        for a in new_fingerprints:
            # LHS of a FK-shaped dependency: not itself a key, has real variety, and
            # bounded distinct count so the per-candidate probe stays cheap.
            if a.primary_key or a.distinct_count <= 1:
                continue
            if a.distinct_count > _INCLUSION_MAX_DISTINCT:
                continue
            for b in all_fingerprints:
                if b.target == a.target or not b.is_unique:
                    continue
                if type_groups.get(a.target) != type_groups.get(b.target):
                    continue
                coverage = self._containment(a, b)
                if coverage >= _INCLUSION_COVERAGE_FLOOR:
                    deps.append(
                        InclusionDependency(
                            lhs=a.target,
                            rhs=b.target,
                            coverage=round(coverage, 4),
                            rhs_unique=by_target[b.target].is_unique,
                        )
                    )
        return deps

    def _containment(self, a: ColumnFingerprint, b: ColumnFingerprint) -> float:
        """Fraction of A's distinct non-null values that also appear in B, computed
        entirely in SQL (no distinct sets materialised in Python)."""
        if a.distinct_count == 0:
            return 0.0
        a_col, a_tbl = self.db.col_ref(a.table, a.name), self.db.table_ref(a.table)
        b_col, b_tbl = self.db.col_ref(b.table, b.name), self.db.table_ref(b.table)
        matched = self.db.query(
            f"SELECT COUNT(*) FROM "
            f"(SELECT DISTINCT {a_col} AS v FROM {a_tbl} "
            f"WHERE {a_col} IS NOT NULL) lhs "
            f"WHERE lhs.v IN (SELECT {b_col} FROM {b_tbl} "
            f"WHERE {b_col} IS NOT NULL)"
        )[0][0]
        return matched / a.distinct_count
