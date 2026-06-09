# Next Steps — handoff backlog

A prioritized, actionable backlog for the next agent. Read [`../../AGENTS.md`](../../AGENTS.md)
(golden rules) and [`DEV_HANDOFF.md`](DEV_HANDOFF.md) (repo map, conventions) first.

**Status at handoff:** Phases 0–3 are done, tested (45 passing), ruff-clean, CI-green,
on `main`. The full loop runs end to end at Tier 0 with no raw-data exposure:
fingerprints → evidence-backed dictionary → human sign-off → semantic layer → dbt
models → Question Agent.

**Audit hardening pass (done — see `tests/test_hardening.py`):** an architecture
audit drove a round of fixes that are already on `main`:
- **Gateway deep payload inspection** (`gateway/inspect.py`) — the gateway no longer
  trusts the egress label; it inspects the payload and rejects raw-row/raw-value
  shapes, and aggregates cross only as a typed `AggregateResult` that clears a
  small-cell (k-anonymity) floor (default k=5), enforced both at the Question Agent
  and re-checked at the gateway.
- **Correlation-aware confidence** (`inference/confidence.fuse`) — a name hint and a
  value-pattern for the same type no longer double-count; the LLM's self-reported
  confidence is a single *capped* signal (`LLM_SINGLE_SIGNAL_CAP`) corroborated by
  independent structure before it can auto-confirm.
- **Anchored numeric patterns** — phone/ZIP regexes no longer false-match bare
  integer ids (was producing phantom PII flags).
- **Ledger keyed by target** — re-runs update a claim instead of leaving a stale
  duplicate when the inferred type changes; `tier` and `created_at` provenance now
  persist.
- **SME correction channel** (`apply_resolution(correction=...)`) — an SME can fix a
  wrong label instead of only approve/reject, so the correction is kept, not dropped.
- **BI publisher masks high-PII** columns (`md5(...)`) in staging models.
- **Read-only SQLite** (`sources.connect_sqlite`, `mode=ro`) — never mutate client data.

The items below are remaining capability/hardening; the audit also surfaced several
that are now first-class backlog entries (items 9–12).

**Definition of done for every item:** new behavior has tests; `pytest -q` and
`ruff check src tests examples` pass; the six golden rules in `AGENTS.md` are intact
(especially: raw values never cross the gateway; no claim without evidence; the
semantic layer stays confidence-gated).

---

## P1 — close these before using on a real client

### 1. Validate the live LLM path
**Why:** `LLMHypothesizer`, `make_anthropic_client`, and the prompt are only tested
with a *fake* client (no API key/network in the build env). The real JSON contract
has never been exercised.
**Where:** `src/datalayer/inference/llm.py`; CLI wiring in `cli.py` (`--brain llm`).

**Parsing-hardening DONE (2026-05-25):** `_extract_json_array` now tolerates real
drift — surrounding prose, ```` ```json ```` fences, a wrapper object
(`{"columns": [...]}`), a single bare object, and trailing commas — via a
string-literal-aware balanced-bracket scan (replaced the greedy `\[.*\]` regex).
`_to_claim`/`hypothesize` skip malformed or targetless items instead of crashing the
whole batch; `_safe_confidence` clamps string/None/NaN confidences. The privacy test
is stronger: the payload may carry ONLY an allowlist of metadata keys (a future
`sample_values`-style field fails the test). `make_anthropic_client` now logs token
`usage` (incl. `cache_read_input_tokens`) so a live run shows whether caching hits.
56 tests, ruff clean. See `tests/test_llm_hypothesizer.py`.

**Still TODO (needs an API key — cannot run in CI):**
- Run `datalayer --csv-dir <data> --brain llm` against the real Anthropic API; confirm
  the model returns JSON the hardened parser accepts and the claims are sane.
- Watch the logged `usage`: `cache_read_input_tokens > 0` on the 2nd+ batch confirms
  the cached system prompt is hitting.
- If the real responses reveal a new drift shape the parser misses, add a fixture for
  it and extend `_extract_json_array`.
**Done when:** a live run produces sane claims and any newly-observed malformed shape
is covered.

### 2. Scalable profiler (sampling / push-down) — DONE (2026-05-25)
**Was:** `ProfilerCollector` read full columns into memory — fine for a sample,
unusable on a large warehouse.
**Done:** `src/datalayer/collectors/profiler.py` now pushes all counts down into SQL
and never materialises values in Python:
- Counts (`COUNT`, `COUNT(DISTINCT)`, null) and length extremes
  (`MIN/MAX(LENGTH(CAST(... AS TEXT)))`) are single exact SQL aggregates per column.
- Pattern-match ratios read a bounded random sample (`ORDER BY RANDOM() LIMIT
  sample_size`) when a column exceeds `sample_size`; ratios become estimates,
  the artifact shape is identical. New `sample_size` / `exact` knobs on the
  constructor (defaults keep `ProfilerCollector(conn)` working).
- Inclusion-dependency **containment is pushed into SQL** (a `COUNT(*)` over
  `SELECT DISTINCT lhs ... WHERE v IN (SELECT rhs ...)`) — no distinct sets in
  Python — so it stays *exact* (FK detection unchanged) while bounded in memory.
  A distinct-count cap (`_INCLUSION_MAX_DISTINCT`) stops wide columns from being
  probed as a dependency LHS.
**This also closes item 9** (the MinHash/HLL follow-up): containment is now exact and
SQL-pushed rather than a Python O(cols²) set intersection, so no sketch is needed for
the SQLite backend. (For a backend where the containment query is too costly, MinHash
remains the fallback — see item 9.) Tests: `tests/test_profiler.py` (61 suite total),
ruff clean, demo + FK detection unchanged.

---

## P2 — high-value capability

### 3. LLM planner for the Question Agent — DONE (2026-05-25)
**Was:** `qa/` shipped only a keyword `HeuristicPlanner`; free-form questions need an LLM.
**Done:** `src/datalayer/qa/llm_planner.py` — `LLMPlanner` behind the existing `Planner`
protocol, mirroring `inference/llm.py`'s injected-client pattern (reuses
`LLMClient` and a new `_extract_json_object` drift-tolerant parser).
`_layer_payload` prompts the model with layer metadata only (entity/field names,
metrics, dimensions, relationships — no data values). The compiler and agent are
unchanged. **Safety property enforced:** the model does not write SQL; it selects
metrics/dimensions/entities *by name*, and if it references anything not in the layer
the planner returns `None` and the agent refuses — so "answer from confirmed
knowledge or not at all" holds. The chosen metric's `kind` defines the aggregation
(the model's word is only used to distinguish count from a measure).
**Done:** `tests/test_qa_llm_planner.py` shows the fake-client planner answering a
multi-table question the `HeuristicPlanner` provably can't (asserted), plus refusals
on unknown metric/dimension, null aggregation, and unparseable replies, and a
metadata-only payload assertion. 69 suite total, ruff clean.
**Pairs with item 12** (AST-validate SQL) — still open, see below: now that a planner
can drive the compiler from free-form input, the substring `_AGG_KEYWORDS` backstop
should become a real AST check.

### 4. Tier-1 collectors (query logs / dbt / BI) — DONE (2026-05-26)
**Was:** usage evidence is the biggest accuracy lever for cryptic schemas, and Tier 1
was declared but empty.
**Done:** `src/datalayer/collectors/artifacts.py` —
- `QueryLogCollector(queries)` parses SQL (via `sqlglot`, the optional `llm`/`dev`
  extra; degrades to empty if absent), resolving table aliases, and emits "join"
  facts (both directions, FK evidence) and "filter" facts (WHERE/GROUP BY → dimension
  evidence), weighted by frequency and capped.
- `DbtManifestCollector(manifest)` emits "described" facts from model column docs.
- `BIDefinitionCollector(defs)` emits "bi_metric"/"bi_dimension" role facts.
All emit only derived `ArtifactFact`s (`EgressKind.ARTIFACT_FACT`) — identifiers,
counts, roles, never raw values — gated to Tier ≥ ARTIFACTS by the gateway.
Corroboration lives in `inference/corroborate.py::apply_usage_evidence`, run by the
orchestrator between hypothesize and verify: a fact that AGREES with a claim is folded
in as independent evidence and the confidence is `noisy_or`-combined (monotonic, rises
only). Because it runs before verify, a corroborated claim can clear sign-off.
It's brain-agnostic (works for heuristic or LLM hypothesizer).
**Done:** `tests/test_tier1_collectors.py` shows the FK confidence/evidence lift
(unit + end-to-end), agreement gating, and Tier-0 fail-closed. `examples/run_demo.py`
prints the lift. 93 suite total, ruff clean.

### 5. Tier-2 sensor (the last un-coded piece of the privacy design) — DONE (2026-05-26)
**Was:** the in-boundary "commanded eyes" for columns fingerprints can't resolve.
**Done:** `src/datalayer/collectors/sensor.py` —
- `SensorRequest(target, hypothesis_type, regex?, sample_size)` is the brain's narrow
  question; `SensorObservation` (in `collectors/types.py`) is the sanitized answer:
  match ratio + REDACTED examples (`_redact` keeps shape, drops content:
  `90210-1234` → `#####-####`) + the regex used — never raw values, never reasoning.
- `Sensor` protocol + `RegexSensor` reference sensor (a deterministic stand-in for a
  local model; derives the pattern from `hypothesis_type` via `inference.patterns`).
- `SensorCollector(conn, requests, sensor)` reads the in-boundary values and hands
  them to the sensor; only the `SensorObservation`s cross (`SENSOR_OBSERVATION`,
  gated to Tier 2).
`apply_usage_evidence` folds a *confirming* observation (matches + same type) into the
claim as independent `SENSOR_OBSERVATION` evidence, raises confidence, and marks
`VerificationState.SENSOR_CONFIRMED`.
**Done:** `tests/test_tier2_sensor.py` covers redaction, ratio/floor, the confidence
lift + state change, agreement gating, a fake-sensor end-to-end through the
orchestrator, and Tier-1 fail-closed.
**Follow-up (not blocking):** the brain currently receives a caller-supplied request
list; an autonomous step that *generates* sensor requests from low-confidence claims
(escalation) would close the loop. Also consider gateway DPI for `SensorObservation`
(verify examples are redacted) under item 13.

---

## P2.5 — audit follow-ups (deeper versions of the hardening pass)

### 9. Scale inclusion-dependency discovery (MinHash / HyperLogLog) — DONE for SQLite (2026-05-25)
**Was:** `_inclusion_dependencies` materialized distinct-value *sets* in Python and
did O(cols²) pairwise intersections (capped at `_INCLUSION_MAX_DISTINCT`).
**Done:** chosen the SQL-push-down option from the original "Do" — containment is now
a `COUNT(*)` over `SELECT DISTINCT lhs ... WHERE v IN (SELECT rhs ...)`, so no sets
reach Python and the result is exact (done as part of item 2). The `InclusionDependency`
shape is unchanged and FK detection on the synthetic DB is identical.
**Still open only for non-SQL/very-wide backends:** if a future backend can't run the
containment query cheaply, swap in **MinHash** (Jaccard/containment estimate) or
**HyperLogLog** sketches behind the same `_containment` seam and add a precision knob.
**Where:** `src/datalayer/collectors/profiler.py` (`_containment`).

### 10. Stronger confidence model for correlated signals
**Why:** `fuse`'s single correlation constant is a pragmatic first cut. Real signal
families (lexical / content / structural / usage) have different, asymmetric
correlations.
**Where:** `src/datalayer/inference/confidence.py` + the hypothesizers.
**Do:** model evidence as families with per-pair correlation (a small Bayesian
belief network or a learned correlation matrix), so e.g. a query-log usage signal
(Tier 1) is treated as nearly independent of structure while name↔pattern stays
discounted. Calibrate against a labeled set once Tier-1 evidence exists.
**Done when:** confidence is calibrated (a 0.9 claim is right ~90% of the time on a
held-out labeled schema) rather than heuristic.

### 11. SME queue: cluster questions for bulk resolution
**Why:** the queue is a flat per-column list; on a cryptic schema it scales linearly
and induces rubber-stamping. (Audit finding: human-in-the-loop fatigue.)
**Where:** `src/datalayer/escalation.py` (+ the future interactive command, item 6).
**Do:** group PENDING claims by semantic cluster (same inferred type / shared name
suffix like `*_zip`, `*_at` / same FK target) and present one question that resolves
the cluster ("15 columns ending `_date` look like ISO dates — confirm all?").
Propagate one answer to the group via `apply_resolution`, and let an approval on
`billing_zip` raise the prior on `shipping_zip`.
**Done when:** approving a cluster confirms every member in one action, with tests.

### 12. AST-validate generated SQL when the LLM planner lands — DONE (2026-05-25)
**Was:** SQL is built by the constrained `qa/compiler`, so the substring
`_AGG_KEYWORDS` check was only a backstop — bypassable once SQL is built more freely.
**Done:** `src/datalayer/qa/sql_guard.py` — `validate_aggregate_only(sql, pii_columns)`
parses the SQL with `sqlglot` and rejects any root projection with a *naked* column
(not under an aggregate function and not in GROUP BY), a `SELECT *`, or a PII column
anywhere in a projection. It scans columns by aggregate-ancestry (not substrings), so
`SUM(x) + raw_col` and raw rows in an outer SELECT over an aggregate subquery are both
caught. `sqlglot` is the optional `llm` extra (also added to `dev` so CI exercises it);
when absent, `sqlglot_available()` is False and the agent keeps the substring backstop.
Wired into `QuestionAgent.ask` after compilation; small-cell suppression still applies
on top. PII columns are derived from the layer (`Field.pii_class` LOW/HIGH).
**Done:** `tests/test_sql_guard.py` rejects the crafted leaks (arithmetic smuggling,
subquery raw rows, grouped-PII, `SELECT *`, unparseable) and accepts the compiler's
real output. 78 suite total, ruff clean, demo unchanged.

### 13. Harden gateway inspection toward a schema registry — DONE (2026-05-26)
**Was:** `gateway/inspect.py` rejected raw-shaped payloads but waved through any
opaque object that merely didn't look raw.
**Done:** `gateway/inspect.py` now has a `register_schema(kind, acceptor)` registry with
`ListOf(T)` / `Instance(T)` acceptors. `inspect_egress` fails closed: a kind must have a
registered schema and the payload must match one acceptor, else `PayloadRejected`.
Schemas are registered from the **collector side** (bottom of `collectors/types.py`),
so the gateway never imports collectors — no cycle. `AggregateResult` stays
gateway-owned (handled before the registry, keeps its small-cell proof).
Registered: METADATA=`SchemaMetadata`, FINGERPRINT=`list[ColumnFingerprint]`,
AGGREGATE=`list[InclusionDependency]`, ARTIFACT_FACT=`list[ArtifactFact]`,
SENSOR_OBSERVATION=`list[SensorObservation]`.
**Behavior change:** the gateway no longer accepts a bare "stat dict" as FINGERPRINT
(no real collector emits one); two tests that used a dict stand-in were updated to the
real type. `tests/test_gateway_registry.py` proves opaque objects, wrong types, and
unknown kinds are all rejected. 107 suite total, ruff clean.

## P3 — ergonomics & reach

### 6. Interactive sign-off command — DONE (2026-05-26)
`datalayer review <ledger-dir>` (in `cli.py`, routed as a subcommand so the flat
`--sqlite/--csv-dir` flags still work) walks `build_question_queue` in priority order
and takes approve / reject / `correct <type>` / skip / quit per claim, calling
`apply_resolution` and re-saving the ledger after each decision. The core
`review_ledger(dir, ask, show)` takes injectable I/O so it's tested without a TTY
(`tests/test_review_cli.py`). USER_GUIDE §6 documents it.

### 7. More backends — Postgres DONE (2026-05-26)
Introduced a `Database` adapter (`collectors/db.py`): `SqliteDatabase` /
`PostgresDatabase` isolate the only dialect-specific bits (execute, `information_schema`
introspection, schema-qualified quoting, sampling). `SchemaCollector`/`ProfilerCollector`
now run against the adapter unchanged (a raw `sqlite3.Connection` is auto-wrapped, so all
existing call sites/tests still pass — the 115-test suite is the proof the abstraction is
behaviour-preserving). `sources.connect_postgres(dsn, schema=, tables=)` opens a
**read-only** psycopg2 session (`postgres` extra). CLI: `--postgres DSN --schema --tables`.
Large-table sampling is dialect-specific and lives in the adapter: Postgres uses
`TABLESAMPLE SYSTEM` instead of `ORDER BY RANDOM()`. A dialect portability bug surfaced
on real data and was fixed generally: `_is_numeric` now recognises Postgres
`numeric/double precision/real/money` (were misclassified as `free_text`).
Validated against a real 65-table / 1.2M-column warehouse: full schema in ~0.5s,
a 700k×20 table profiled in ~17s. `tests/test_postgres_adapter.py`.
**Still open:** Snowflake/BigQuery adapters (same `Database` contract); the exact
`COUNT(DISTINCT)` per column is the remaining per-column scan cost on very wide tables
(approximate-distinct would lift it but makes uniqueness/FK signals estimates); QA-agent
execution + Tier-2 sensor currently assume sqlite3 connections (route through the adapter
to run them on Postgres).

### 8. Ledger ergonomics
Per-claim YAML files for nicer git diffs; richer dictionary + ER-diagram rendering
from `LedgerStore`.

---

## Later (deliberately deferred)

### Phase 4 — Hypothesis Agent
Proactive "here's what you should analyze": mine the semantic layer for candidate
analyses and produce a ranked backlog. The user deferred this until the layer proved
out (it now has). Build on `semantic/` + `qa/`.

---

## Quick orientation for whoever picks this up
```bash
pip install -e ".[dev]"
pytest -q                      # 45 green
python examples/run_demo.py    # see the whole pipeline incl. Q&A
```
The demo (`examples/run_demo.py`) is the fastest way to see every layer working
together; each phase's tests (`tests/test_*.py`) document expected behavior.
