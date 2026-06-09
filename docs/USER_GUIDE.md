# User Guide

How to test `datalayer`, point it at your own data, run the local collectors, and
configure the brain. For the design and the agent-facing docs see
[`../AGENTS.md`](../AGENTS.md).

---

## 1. Install

```bash
git clone git@github-dzruptiv:sathya-dzruptiv/datalayer.git
cd datalayer
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"           # add ,llm  ->  ".[dev,llm]"  for the LLM brain
```

Requires Python 3.11+. The core has **zero runtime dependencies**; `dev` adds
pytest/ruff, `llm` adds the Google GenAI SDK.

## 2. Test that it works

```bash
pytest -q                 # 45 tests
python examples/run_demo.py   # full pipeline on a synthetic DB, end to end
ruff check src tests examples
```

`run_demo.py` builds a fake database in memory, runs the whole loop, and prints a
data dictionary, the ranked SME question queue, and a published metric catalog —
all offline, no API key, no real data. If that runs clean, your install is good.

## 3. Point it at your data

The CLI is the quickest path. It runs the collectors, infers a dictionary, prints
the SME queue, and (with `--out`) writes the ledger, the Markdown dictionary, and
optionally dbt files.

### A SQLite database file
```bash
datalayer --sqlite path/to/your.db --out ./out
```

### A folder of CSV files
Each `*.csv` becomes a table (file stem = table name, header row = columns). Types
are sniffed (INTEGER/REAL/TEXT) and the obvious primary key (`id` / `<table>_id`)
is reconstructed. Loading is **local and in-memory — nothing is sent anywhere.**
```bash
datalayer --csv-dir path/to/folder --out ./out --publish
```

### A Postgres database
```bash
pip install -e ".[postgres]"
datalayer --postgres "postgresql://user:pass@host:5432/db" --schema public --out ./out
# large warehouse? scope it, and the profiler samples big tables with TABLESAMPLE:
datalayer --postgres "$PG_DSN" --schema public --tables orders,customers --out ./out
```
The connection is opened **read-only** (`SET SESSION READ ONLY`), so the framework
can never mutate your data. It reads catalog metadata and computes fingerprints
**inside your environment** — at Tier 0 nothing leaves the machine. Pass the DSN via
an environment variable rather than inline to keep credentials out of shell history.

### Another database (Snowflake, BigQuery, …)
Not built in yet, but the seam exists: implement the small `Database` protocol in
`metadata_setup/db.py` (execute / `information_schema` introspection / quoting / sampling)
for that engine — the collectors and inference are dialect-agnostic. See
[`agents/DEV_HANDOFF.md`](agents/DEV_HANDOFF.md).

## 4. The local agents (collectors)

Two collectors run **inside your boundary**, against the connection above:

- **`SchemaCollector`** — reads table/column names, types, nullability, keys.
- **`ProfilerCollector`** — computes statistical fingerprints (cardinality, null
  rates, length stats, value-pattern *match fractions*, inclusion dependencies).
  It reads values locally to compute these but emits **only the summaries**.

What leaves the boundary is controlled by `--tier`:

| `--tier` | Name | What may be emitted |
|---|---|---|
| `0` (default) | metadata-only | schema + fingerprints + aggregates |
| `1` | artifacts | + facts derived from query logs / dbt / BI *(collectors TBD)* |
| `2` | sensor | + sanitized observations from an in-boundary sensor model *(TBD)* |

`RAW_VALUE` is rejected at every tier — there is no flag that lets raw rows out.

> The reference profiler reads full columns into memory: great for a few-GB
> database or CSV sample, not for a billion-row warehouse. For scale, implement a
> sampling/push-down profiler (DEV_HANDOFF § open frontiers). The output shape is
> unchanged, so nothing downstream needs to change.

## 5. Configure the brain

The "brain" is the hypothesizer that turns fingerprints into claims. Pick with
`--brain`:

### Heuristic (default — recommended to start)
```bash
datalayer --csv-dir ./data            # --brain heuristic is the default
```
No setup, no network, no API key, **no data leaves your machine at all**. It uses
name tokens + value-pattern signatures + structure. Surprisingly strong, and the
right baseline for every engagement.

### LLM (for the cryptic columns heuristics can't crack)
```bash
pip install -e ".[llm]"
export GEMINI_API_KEY=AIzaSy...
datalayer --csv-dir ./data --brain llm --model gemini-2.5-flash
```
The `[llm]` extra also installs `sqlglot`, which turns on AST-level validation of
every Question Agent query (it must project only aggregates and grouped dimensions,
never raw or PII columns). Without it, the agent falls back to a coarser substring
check; the small-cell suppression at the gateway applies either way.
The LLM is fed **only the privacy-safe fingerprints** (names, types, ratios,
dependencies) — never raw values. The system prompt is sent with prompt caching.

To wire a different provider, inject your own client — any callable
`(system, user) -> str`:
```python
from datalayer.metadata_setup.inference.llm import LLMHypothesizer
hypothesizer = LLMHypothesizer(my_client)   # my_client(system, user) -> str
```

## 6. Outputs and the sign-off step

With `--out DIR` you get:
- `DIR/ledger.json` — every claim with confidence, evidence, and status (versioned;
  commit it to git for drift tracking).
- `DIR/dictionary.md` — the human-readable data dictionary.
- `DIR/dbt/…` (with `--publish`) — staging models, `schema.yml` tests, `metrics.yml`.

**Sign-off:** claims that are low-confidence or high-stakes (PII/financial) come out
as `pending` and appear in the printed SME queue. Publishing is **confidence-gated**
— pending claims are excluded from the semantic layer until approved.

Walk the queue interactively against a saved ledger:

```bash
datalayer review ./out          # ./out contains ledger.json
```
It presents each pending claim, highest value × uncertainty first, and takes:
`a`pprove · `r`eject · `correct <type>` (rewrite the semantic type and confirm) ·
`s`kip · `q`uit. Each decision is written straight back to `ledger.json`.

Or do it programmatically:

```python
from datalayer.metadata_setup.escalation import apply_resolution
apply_resolution(claim, approved=True, note="confirmed by data owner")
# or approved=False to reject, or correction={"semantic_type": "postal_code"}
```

## 7. Programmatic use (the full loop in ~10 lines)

```python
from datalayer.metadata_setup.sources import load_csv_dir
from datalayer.metadata_setup import SchemaCollector, ProfilerCollector
from datalayer.security_boundary import BoundaryGateway, PrivacyTier
from datalayer.metadata_setup.ledger.store import LedgerStore
from datalayer.metadata_setup.loop.orchestrator import Orchestrator
from datalayer.sql_generation.semantic import compile_semantic_layer, BIPublisher

conn = load_csv_dir("./data")                       # or connect_sqlite("x.db")
orch = Orchestrator(
    collectors=[SchemaCollector(conn), ProfilerCollector(conn)],
    gateway=BoundaryGateway(PrivacyTier.METADATA_ONLY),
    ledger=LedgerStore("./out"),
)
claims = orch.run_pass()
print(orch.ledger.render_dictionary())
for q in orch.question_queue(claims):
    print(q.priority, q.question)

layer = compile_semantic_layer(claims)              # confirmed subset only
BIPublisher().write(layer, "./out/dbt")
```

## 8. Ask questions (the Question Agent)

Once you have a confirmed semantic layer, you can ask it aggregate questions. The
agent plans against the layer, runs the query **in-boundary**, and returns **only
the aggregate result** — and it refuses anything the layer hasn't confirmed.

```python
from datalayer.sql_generation import QuestionAgent
from datalayer.security_boundary import BoundaryGateway, PrivacyTier

agent = QuestionAgent(conn, BoundaryGateway(PrivacyTier.METADATA_ONLY), layer)

ans = agent.ask("total amount by status")
if ans.refused:
    print("refused:", ans.reason)
else:
    print(ans.columns, ans.rows)      # e.g. ['status','sum_amount'] -> [('active', 1145.0), ...]
    print("confidence", ans.confidence, "via", ans.provenance)
```

It understands totals/averages of measures and counts of entities, grouped `by` a
dimension, and resolves joins from the **inferred** foreign keys. The default
planner is keyword-based (no LLM); a free-form `LLMPlanner` can be injected the same
way the LLM brain is. The agent only ever emits aggregate queries — never raw rows
or PII columns.

## 9. Troubleshooting

- **A column you expected is missing from the semantic layer / dbt output.** It's
  almost certainly a `pending` claim — confidence-gated out until sign-off. Check
  the SME queue and approve it.
- **`datalayer: command not found`.** Use `python -m datalayer …`, or reinstall
  with `pip install -e .`.
- **`--brain llm` errors about the SDK.** `pip install -e ".[llm]"` and set
  `ANTHROPIC_API_KEY`.
- **Everything is low confidence.** Cryptic names with no usage signal — this is
  exactly where `--brain llm`, or Tier-1 artifact collectors, earn their keep.
