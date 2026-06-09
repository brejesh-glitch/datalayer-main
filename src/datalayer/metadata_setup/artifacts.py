"""Tier-1 collectors: derive privacy-safe facts from usage artifacts.

Usage evidence — how columns are actually joined, filtered, transformed, and exposed
in BI — is the single biggest accuracy lever for cryptic schemas, and it is
*independent* of structure: a foreign key that the structure merely suggests becomes
near-certain once the query log shows it is actually joined on. These collectors run
inside the boundary over the artifacts (not the data) and emit only derived facts
(`EgressKind.ARTIFACT_FACT`) — never the artifacts themselves and never a data value.

`QueryLogCollector` needs `sqlglot` (the optional `llm`/`dev` extra) to parse SQL; it
degrades to an empty result if sqlglot is absent. The dbt and BI collectors take
already-parsed structures and have no extra dependency.
"""

from __future__ import annotations

import logging
from collections import Counter

from datalayer.metadata_setup.types import ArtifactFact
from datalayer.security_boundary.gateway import EgressArtifact
from datalayer.security_boundary.policy import EgressKind

try:
    import sqlglot
    from sqlglot import exp

    _SQLGLOT = True
except ImportError:  # pragma: no cover - exercised only when sqlglot is absent
    _SQLGLOT = False

_log = logging.getLogger(__name__)


def _frequency_weight(count: int, base: float = 0.4, cap: float = 0.7) -> float:
    """A single use is weak evidence; repeated use is stronger, but capped — usage
    corroborates structure, it does not by itself prove a claim."""
    return round(min(cap, base + 0.04 * (count - 1)), 4)


class QueryLogCollector:
    name = "query_log"

    def __init__(self, queries: list[str], dialect: str | None = None) -> None:
        self.queries = queries
        self.dialect = dialect

    def collect(self) -> list[EgressArtifact]:
        if not _SQLGLOT:
            _log.warning("QueryLogCollector needs sqlglot (the 'llm' extra); skipping")
            return []
        joins: Counter[tuple[str, str]] = Counter()  # unordered {a,b} -> count
        filters: Counter[str] = Counter()            # column -> count
        for query in self.queries:
            try:
                tree = sqlglot.parse_one(query, read=self.dialect)
            except Exception:  # noqa: BLE001 - a bad log line is skipped, not fatal
                continue
            if tree is not None:
                self._scan(tree, joins, filters)

        facts: list[ArtifactFact] = []
        for (a, b), n in joins.items():
            w = _frequency_weight(n)
            # emit both directions so it can corroborate an FK claim either way
            facts.append(ArtifactFact(a, "join", f"joined to {b} in {n} queries", w, references=b))
            facts.append(ArtifactFact(b, "join", f"joined to {a} in {n} queries", w, references=a))
        for col, n in filters.items():
            facts.append(
                ArtifactFact(col, "filter", f"filtered/grouped on in {n} queries",
                             _frequency_weight(n, base=0.3, cap=0.6))
            )
        return [EgressArtifact(EgressKind.ARTIFACT_FACT, "query-log facts", facts)]

    def _scan(
        self,
        tree: "exp.Expression",
        joins: Counter[tuple[str, str]],
        filters: Counter[str],
    ) -> None:
        aliases = self._alias_map(tree)
        sole_table = next(iter(set(aliases.values())), None) if len(set(aliases.values())) == 1 else None

        def col(node: "exp.Column") -> str | None:
            table = aliases.get(node.table, node.table) or sole_table
            return f"{table}.{node.name}" if table else None

        # JOIN ... ON a = b  -> a structural-usage join between two columns
        for join in tree.find_all(exp.Join):
            on = join.args.get("on")
            if on is None:
                continue
            for eq in on.find_all(exp.EQ):
                lhs, rhs = eq.this, eq.expression
                if isinstance(lhs, exp.Column) and isinstance(rhs, exp.Column):
                    a, b = col(lhs), col(rhs)
                    if a and b and a != b:
                        joins[tuple(sorted((a, b)))] += 1  # type: ignore[index]

        # WHERE predicates and GROUP BY -> columns used as filters/dimensions
        where = tree.args.get("where")
        if where is not None:
            for comp in where.find_all((exp.EQ, exp.In, exp.NEQ)):
                for side in (comp.this, comp.expression):
                    if isinstance(side, exp.Column):
                        c = col(side)
                        if c:
                            filters[c] += 1
        group = tree.args.get("group")
        if group is not None:
            for column in group.find_all(exp.Column):
                c = col(column)
                if c:
                    filters[c] += 1

    @staticmethod
    def _alias_map(tree: "exp.Expression") -> dict[str, str]:
        out: dict[str, str] = {}
        for table in tree.find_all(exp.Table):
            out[table.alias_or_name] = table.name
            out[table.name] = table.name
        return out


class DbtManifestCollector:
    """Derives column-documentation facts from a parsed dbt manifest (manifest.json).

    Takes the already-loaded manifest dict; emits one "described" fact per documented
    column. The description is model documentation (metadata), not data.
    """

    name = "dbt_manifest"

    def __init__(self, manifest: dict) -> None:
        self.manifest = manifest

    def collect(self) -> list[EgressArtifact]:
        facts: list[ArtifactFact] = []
        for node in (self.manifest.get("nodes") or {}).values():
            if node.get("resource_type") != "model":
                continue
            table = node.get("alias") or node.get("name")
            if not table:
                continue
            for cname, col in (node.get("columns") or {}).items():
                desc = (col.get("description") or "").strip()
                if desc:
                    facts.append(
                        ArtifactFact(f"{table}.{cname}", "described", desc, weight=0.4)
                    )
        return [EgressArtifact(EgressKind.ARTIFACT_FACT, "dbt facts", facts)]


class BIDefinitionCollector:
    """Derives metric/dimension role facts from BI tool definitions.

    Expects ``{"metrics": [{"column": "orders.amount", "name": ...}],
    "dimensions": [{"column": "customers.status", "name": ...}]}`` — only column
    references and roles, never data.
    """

    name = "bi_definitions"

    def __init__(self, definitions: dict) -> None:
        self.definitions = definitions

    def collect(self) -> list[EgressArtifact]:
        facts: list[ArtifactFact] = []
        for m in self.definitions.get("metrics", []):
            if m.get("column"):
                facts.append(
                    ArtifactFact(m["column"], "bi_metric",
                                 f"exposed as BI metric {m.get('name', '')}".strip(),
                                 weight=0.5)
                )
        for d in self.definitions.get("dimensions", []):
            if d.get("column"):
                facts.append(
                    ArtifactFact(d["column"], "bi_dimension",
                                 f"exposed as BI dimension {d.get('name', '')}".strip(),
                                 weight=0.45)
                )
        return [EgressArtifact(EgressKind.ARTIFACT_FACT, "bi facts", facts)]
