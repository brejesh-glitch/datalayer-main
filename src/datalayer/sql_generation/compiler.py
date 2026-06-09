"""compiler.py — Compile a QueryPlan into a safe, aggregate-only SQL query.

Responsibilities
----------------
* Translate a ``QueryPlan`` (a structured semantic intent) into a SQL string.
* Join entities using only *confirmed* relationships from the ``SemanticLayer``.
* Always emit an aggregate query (COUNT / SUM / AVG + GROUP BY) — raw rows
  are architecturally impossible to produce from this module.
* Inject a hidden ``GROUP_GUARD`` column (``_group_n``) for SUM/AVG plans so
  the agent can enforce small-cell suppression *before* any result crosses the
  security boundary.

What it does NOT do
-------------------
* It does not validate the SQL for PII leaks — that is the job of
  ``security_boundary.sql_guard.validate_aggregate_only``.
* It does not execute the SQL — that is the job of ``SQLSensor`` (integrated
  mode) or ``sqlite3.Connection`` (base mode).
* It does not invent joins — if entities cannot be connected via confirmed
  relationships, ``CannotCompile`` is raised and the agent refuses the query.
"""

from __future__ import annotations

from datalayer.sql_generation.models import QueryPlan
from datalayer.sql_generation.semantic.models import SemanticLayer

# Map from QueryPlan aggregation kind to SQL function name.
# "count" is handled separately because it emits COUNT(*) rather than
# COUNT(column) and does not need a GROUP_GUARD column.
_AGG_SQL = {"sum": "SUM", "avg": "AVG"}

# Name of the hidden per-group row-count column.  The compiler injects this
# for SUM/AVG plans so the agent can drop groups with fewer than
# ``min_group_size`` records.  It is stripped from the final answer before
# release through the boundary gateway.
GROUP_GUARD = "_group_n"


class CannotCompile(Exception):
    """Raised when a QueryPlan cannot be compiled into valid SQL.

    Common causes:
    * No confirmed relationship connects the required entities.
    * A SUM/AVG plan has no measure defined.
    """


def _q(*parts: str) -> str:
    """Double-quote each part and join with dots to form a safe SQL identifier.

    Example:
        ``_q("sales", "sale_price")`` → ``'"sales"."sale_price"'``

    This prevents SQL injection and handles reserved-word column names.
    """
    return ".".join(f'"{p}"' for p in parts)


def compile_sql(plan: QueryPlan, layer: SemanticLayer) -> str:
    """Compile *plan* into an aggregate SQL string against *layer*.

    The generated SQL always has the form::

        SELECT <dimensions>, <AGG(measure)> [, COUNT(*) AS "_group_n"]
        FROM <root_entity>
        [JOIN <entity> ON ...]
        GROUP BY <dimensions>

    Args:
        plan:   The semantic query plan produced by a ``Planner``.
        layer:  The confirmed ``SemanticLayer`` providing entity relationships.

    Returns:
        A SQL string ready for execution against the database.

    Raises:
        CannotCompile: If required entities cannot be connected or an
                       aggregation other than count/sum/avg is requested.
    """
    # Determine which entities are needed and resolve the JOIN chain.
    needed = {plan.root_entity} | {d.entity for d in plan.dimensions}
    joins = _resolve_joins(plan.root_entity, needed, layer)

    # Build the SELECT clause.
    select: list[str] = [
        # Each dimension becomes: "entity"."field" AS "dimension_name"
        f'{_q(d.entity, d.field)} AS {_q(d.name)}' for d in plan.dimensions
    ]

    if plan.aggregation == "count":
        # COUNT plans count every row — no measure column needed.
        select.append('COUNT(*) AS "count"')
    else:
        # SUM/AVG plans require a measure field.
        if plan.measure is None:
            raise CannotCompile("sum/avg requires a measure")
        fn = _AGG_SQL[plan.aggregation]
        select.append(
            f'{fn}({_q(plan.measure.entity, plan.measure.field)}) '
            f'AS {_q(plan.measure.name)}'
        )
        # Inject the guard column so the agent can drop small groups.
        select.append(f'COUNT(*) AS {_q(GROUP_GUARD)}')

    # Assemble the full SQL statement.
    sql = f'SELECT {", ".join(select)}\nFROM {_q(plan.root_entity)}'
    for join in joins:
        sql += f"\n{join}"
    if plan.dimensions:
        group = ", ".join(_q(d.entity, d.field) for d in plan.dimensions)
        sql += f"\nGROUP BY {group}"

    return sql


def _resolve_joins(root: str, needed: set[str], layer: SemanticLayer) -> list[str]:
    """Find the shortest JOIN chain connecting *root* to every entity in *needed*.

    Uses a greedy breadth-first expansion over the layer's confirmed
    relationships.  Stops as soon as all needed entities are reachable.

    Args:
        root:   The starting (FROM) entity.
        needed: All entities that must appear in the query (including root).
        layer:  Provides the confirmed relationships to traverse.

    Returns:
        An ordered list of ``JOIN ... ON ...`` clause strings.

    Raises:
        CannotCompile: If any required entity cannot be connected to *root*
                       through the confirmed relationships.
    """
    included = {root}
    joins: list[str] = []
    remaining = set(needed) - included

    progress = True
    while remaining and progress:
        progress = False
        for r in layer.relationships:
            # Check if this relationship bridges a known entity to an unknown one
            if r.from_entity in included and r.to_entity in remaining:
                new_entity, rel = r.to_entity, r
            elif r.to_entity in included and r.from_entity in remaining:
                new_entity, rel = r.from_entity, r
            else:
                continue

            joins.append(
                f"JOIN {_q(new_entity)} ON "
                f"{_q(rel.from_entity, rel.from_field)} = {_q(rel.to_entity, rel.to_field)}"
            )
            included.add(new_entity)
            remaining.discard(new_entity)
            progress = True  # We made progress; keep iterating

    if remaining:
        raise CannotCompile(
            f"no confirmed relationship connects {sorted(remaining)} to {root}"
        )
    return joins
