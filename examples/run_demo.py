"""End-to-end demo: build synthetic data, run the loop, print the dictionary.

    python examples/run_demo.py

No network, no LLM, no real data. Demonstrates the full Phase 1 pipeline and the
Boundary Gateway in the live data path.
"""

from __future__ import annotations

import sqlite3
import sys
import tempfile
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE.parent / "src"))
sys.path.insert(0, str(_HERE.parent))
sys.path.insert(0, str(_HERE))

from datalayer.metadata_setup import (  # noqa: E402
    ProfilerCollector,
    QueryLogCollector,
    SchemaCollector,
)
from datalayer.metadata_setup.escalation import apply_resolution  # noqa: E402
from datalayer.security_boundary import BoundaryGateway, PrivacyTier  # noqa: E402
from datalayer.metadata_setup.ledger.store import LedgerStore  # noqa: E402
from datalayer.metadata_setup.loop.orchestrator import Orchestrator  # noqa: E402
from datalayer.sql_generation import QuestionAgent  # noqa: E402
from datalayer.sql_generation.semantic import BIPublisher, compile_semantic_layer  # noqa: E402
from synthetic_db import build  # noqa: E402


def main() -> None:
    conn = build(sqlite3.connect(":memory:"))
    with tempfile.TemporaryDirectory() as tmp:
        orchestrator = Orchestrator(
            collectors=[SchemaCollector(conn), ProfilerCollector(conn)],
            gateway=BoundaryGateway(PrivacyTier.METADATA_ONLY),
            ledger=LedgerStore(Path(tmp)),
        )
        claims = orchestrator.run_pass()
        print(f"Inferred {len(claims)} claims at Tier 0 (metadata + fingerprints only).\n")
        print(orchestrator.ledger.render_dictionary())

        # --- Tier 1: usage evidence corroborates structure -------------------
        # The same FK, re-derived with a query log present: the join in the logs is
        # an independent usage signal folded into the claim's evidence.
        fk0 = next(c for c in claims if c.target == "orders.cust_ref_id")
        queries = [
            "SELECT o.id, c.status FROM orders o "
            "JOIN customers c ON o.cust_ref_id = c.id WHERE c.status = 'active'",
            "SELECT c.status, COUNT(*) FROM orders o "
            "JOIN customers c ON o.cust_ref_id = c.id GROUP BY c.status",
        ]
        tier1 = Orchestrator(
            collectors=[SchemaCollector(conn), ProfilerCollector(conn),
                        QueryLogCollector(queries)],
            gateway=BoundaryGateway(PrivacyTier.ARTIFACTS),
            ledger=LedgerStore(Path(tmp)),
        ).run_pass()
        fk1 = next(c for c in tier1 if c.target == "orders.cust_ref_id")
        log_signals = sum(1 for e in fk1.evidence if e.source.value == "query_log")
        print(
            f"\n## Tier 1 corroboration (query logs)\n"
            f"orders.cust_ref_id FK: {len(fk0.evidence)} evidence @ {fk0.confidence:.2f} "
            f"-> {len(fk1.evidence)} evidence @ {fk1.confidence:.2f} "
            f"(+{log_signals} independent query-log signal)"
        )

        queue = orchestrator.question_queue(claims)
        print(f"\n## SME question queue ({len(queue)} need sign-off, ranked by value × uncertainty)\n")
        for q in queue:
            print(f"- [{q.priority:.2f}] {q.question}")

        # --- Phase 2: compile + publish, showing confidence gating ------------
        before = compile_semantic_layer(claims)
        print(
            f"\n## Semantic layer (gated)\nBefore sign-off: {len(before.entities)} entities, "
            f"{len(before.metrics)} metrics, {len(before.relationships)} relationships"
        )
        for c in claims:  # simulate the SME approving the queue
            if c.target in {q.target for q in queue}:
                apply_resolution(c, approved=True)
        after = compile_semantic_layer(claims)
        print(
            f"After sign-off:  {len(after.entities)} entities, "
            f"{len(after.metrics)} metrics, {len(after.relationships)} relationships"
        )

        files = BIPublisher().to_dbt(after)
        print(f"\n## BI publish ({len(files)} dbt files)\n")
        print(files["models/semantic/metrics.yml"])

        # --- Phase 3: ask the confirmed semantic layer a question -------------
        agent = QuestionAgent(conn, BoundaryGateway(PrivacyTier.METADATA_ONLY), after)
        print("## Question Agent\n")
        for question in ("total amount by status", "how many orders"):
            ans = agent.ask(question)
            if ans.refused:
                print(f'Q: {question}\n   refused: {ans.reason}\n')
                continue
            print(f"Q: {question}   (conf {ans.confidence:.2f}, via {', '.join(ans.provenance)})")
            print(f"   {ans.columns} -> {ans.rows}\n")


if __name__ == "__main__":
    main()
