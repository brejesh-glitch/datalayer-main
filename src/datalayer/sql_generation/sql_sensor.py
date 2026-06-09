"""sql_sensor.py — Execute aggregate SQL safely inside the security boundary.

The ``SQLSensor`` is the only component that directly executes SQL against the
database in integrated (LLM) mode.  It acts as a protective wrapper with two
responsibilities:

1. **Execute** the SQL query and collect raw columns and rows.
2. **Release** the result through the ``BoundaryGateway``, which converts it
   into an ``AggregateResult`` and enforces that only aggregate data crosses
   the security boundary.

Why a separate class?
---------------------
By isolating execution in ``SQLSensor`` we can:
* Swap out the database backend without touching the agent.
* Inject a fake ``SQLSensor`` in tests without a real DB connection.
* Enforce that *every* database call in integrated mode passes through the
  gateway — there is no other code path that executes SQL in this mode.
"""

from __future__ import annotations

import logging
import sqlite3

from datalayer.security_boundary.gateway import BoundaryGateway, EgressArtifact
from datalayer.security_boundary.inspect import AggregateResult
from datalayer.security_boundary.policy import EgressKind

_log = logging.getLogger(__name__)


class SQLSensor:
    """Executes aggregate SQL and releases the result through the boundary gateway.

    Args:
        connection: An open ``sqlite3.Connection`` to the data database.
        gateway:    The ``BoundaryGateway`` that controls what data may leave
                    the security boundary.
    """

    def __init__(self, connection: sqlite3.Connection, gateway: BoundaryGateway) -> None:
        self.connection = connection
        self.gateway = gateway

    def execute_aggregate(self, sql: str) -> AggregateResult | None:
        """Execute *sql* and release the result through the gateway.

        The method wraps execution in a try/except so a malformed query causes
        a clean ``None`` return rather than an unhandled exception propagating
        to the agent.

        Args:
            sql: The aggregate SQL string to execute.  Must have been
                 validated by ``validate_aggregate_only`` before this call.

        Returns:
            An ``AggregateResult`` if the gateway approved the result, or
            ``None`` if execution failed or the gateway rejected the artifact.
        """
        # --- Step 1: Execute the query against the database -----------------
        try:
            if hasattr(self.connection, "execute"):
                cursor = self.connection.execute(sql)
                columns = [c[0] for c in cursor.description]   # column names
                rows = [tuple(r) for r in cursor.fetchall()]    # all rows as tuples
            else:
                with self.connection.cursor() as cursor:
                    cursor.execute(sql)
                    columns = [c[0] for c in cursor.description]   # column names
                    rows = [tuple(r) for r in cursor.fetchall()]    # all rows as tuples
        except Exception as exc:
            _log.error("SQL execution error: %s", exc)
            return None

        # --- Step 2: Wrap result in an EgressArtifact and release ----------
        # ``AggregateResult`` is a typed container — the gateway checks the
        # type before releasing.  group_sizes is empty and min_group_size is 0
        # here because the SQLSensor does not enforce cell suppression; the
        # agent layer does that separately.
        artifact = EgressArtifact(
            EgressKind.AGGREGATE,
            "sql_sensor_result",
            AggregateResult(columns, rows, [], 0),
        )
        released = self.gateway.release(artifact)

        if isinstance(released, AggregateResult):
            return released

        # Gateway rejected the artifact (e.g. wrong type or policy violation)
        _log.warning("Gateway rejected the aggregate result.")
        return None
