"""Command-line entry point: point datalayer at data and run the loop.

    datalayer --sqlite path/to/db.sqlite
    datalayer --csv-dir path/to/folder --out ./out --publish
    datalayer --csv-dir ./data --brain llm        # needs google-genai + GEMINI_API_KEY
    datalayer review ./out                         # walk the sign-off queue interactively

Prints the inferred data dictionary and the SME question queue. With --out, writes
the ledger, the Markdown dictionary, and (with --publish) dbt-style files.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

from datalayer.metadata_setup import ProfilerCollector, SchemaCollector
from datalayer.security_boundary import BoundaryGateway, PrivacyTier
from datalayer.metadata_setup.inference.hypothesizer import HeuristicHypothesizer, Hypothesizer
from datalayer.metadata_setup.ledger.store import LedgerStore
from datalayer.metadata_setup.loop.orchestrator import Orchestrator
from datalayer.sql_generation.reviewer import review_ledger
from datalayer.sql_generation.semantic import BIPublisher, compile_semantic_layer
from datalayer.metadata_setup.sources import connect_postgres, connect_sqlite, load_csv_dir


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="datalayer", description=__doc__)
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--sqlite", metavar="PATH", help="existing SQLite database file")
    src.add_argument("--csv-dir", metavar="DIR", help="folder of CSV files (one table each)")
    src.add_argument("--postgres", metavar="DSN",
                     help="Postgres DSN/URL (postgres://user:pass@host:5432/db); read-only")
    p.add_argument("--schema", default="public", help="Postgres schema to profile (default: public)")
    p.add_argument("--tables", metavar="A,B,C",
                   help="comma-separated subset of tables to profile (default: all)")
    p.add_argument("--tier", type=int, choices=[0, 1, 2], default=0,
                   help="privacy tier (default 0: metadata + fingerprints only)")
    p.add_argument("--brain", choices=["heuristic", "llm", "hybrid"], default="heuristic",
                   help="hypothesizer: offline heuristic (default), LLM, or hybrid (heuristic + LLM fallback)")
    p.add_argument("--model", default="gemini-2.5-flash", help="model id for --brain llm")
    p.add_argument("--out", metavar="DIR", help="write ledger + dictionary (+ dbt with --publish)")
    p.add_argument("--publish", action="store_true", help="compile semantic layer and emit dbt files")
    return p


def _build_brain(args: argparse.Namespace) -> Hypothesizer:
    if args.brain == "llm":
        from datalayer.metadata_setup.inference.llm import LLMHypothesizer, make_gemini_client
        return LLMHypothesizer(make_gemini_client(args.model))
    elif args.brain == "hybrid":
        from datalayer.metadata_setup.inference.llm import LLMHypothesizer, make_gemini_client
        from datalayer.metadata_setup.inference.hybrid_hypothesizer import HybridHypothesizer
        llm = LLMHypothesizer(make_gemini_client(args.model))
        return HybridHypothesizer(llm_hypothesizer=llm)
    return HeuristicHypothesizer()



def _review_cli(argv: list[str]) -> int:
    p = argparse.ArgumentParser(
        prog="datalayer review",
        description="Interactively sign off the pending claims in a ledger.",
    )
    p.add_argument("ledger_dir", help="directory containing ledger.json")
    args = p.parse_args(argv)
    return review_ledger(args.ledger_dir)


def _load_env() -> None:
    import os
    candidates = [Path(".env")]
    try:
        current = Path(__file__).resolve().parent
        for _ in range(5):
            candidates.append(current / ".env")
            if current.parent == current:
                break
            current = current.parent
    except Exception:
        pass

    for p in candidates:
        if p.is_file():
            try:
                for line in p.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    if "=" in line:
                        k, v = line.split("=", 1)
                        v = v.strip().strip('"').strip("'")
                        os.environ.setdefault(k.strip(), v)
                break
            except Exception:
                pass


def main(argv: list[str] | None = None) -> int:
    _load_env()
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "review":  # subcommand; keeps the flat flags working
        return _review_cli(argv[1:])

    args = _build_parser().parse_args(argv)
    if args.postgres:
        tables = [t.strip() for t in args.tables.split(",")] if args.tables else None
        conn = connect_postgres(args.postgres, schema=args.schema, tables=tables)
    elif args.sqlite:
        conn = connect_sqlite(args.sqlite)
    else:
        conn = load_csv_dir(args.csv_dir)

    out_dir = Path(args.out) if args.out else Path(tempfile.mkdtemp())
    orch = Orchestrator(
        collectors=[SchemaCollector(conn), ProfilerCollector(conn)],
        gateway=BoundaryGateway(PrivacyTier(args.tier)),
        ledger=LedgerStore(out_dir),
        hypothesizer=_build_brain(args),
    )
    claims = orch.run_pass()

    print(orch.ledger.render_dictionary())
    queue = orch.question_queue(claims)
    print(f"\n## SME question queue ({len(queue)} need sign-off)\n")
    for q in queue:
        print(f"- [{q.priority:.2f}] {q.question}")

    if args.out:
        dict_path = out_dir / "dictionary.md"
        dict_path.write_text(orch.ledger.render_dictionary())
        print(f"\nWrote ledger -> {out_dir / 'ledger.json'}")
        print(f"Wrote dictionary -> {dict_path}")
        if args.publish:
            layer = compile_semantic_layer(claims)
            written = BIPublisher().write(layer, out_dir / "dbt")
            print(f"Published {len(written)} dbt files -> {out_dir / 'dbt'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
