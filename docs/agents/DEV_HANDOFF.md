# Development Handoff — for the next agent building `datalayer`

Read [`../../AGENTS.md`](../../AGENTS.md) first for the golden rules. This document
is how you continue *building* the framework without breaking its design.

## 1. Mental model

The framework is a loop with a hard privacy boundary running through it:

```
in-boundary                          | gateway |        hosted brain side
─────────────────────────────────────┼─────────┼──────────────────────────
Collectors (read data, emit          │ release │  Hypothesizer (claims)
privacy-safe artifacts)              │  (tier  │  Verifier (auto-confirm + route)
                                      │ policy) │  Escalation (SME queue)
                                      │         │  Ledger (versioned claims)
                                      │         │  Semantic layer → BI publish
```

Data flows left→right **only as privacy-safe artifacts**, each released through
the gateway. The orchestrator (`loop/orchestrator.py`) wires the stages.

## 2. Repo map (what lives where)

| Path | Responsibility | Key symbols |
|---|---|---|
| `src/datalayer/security_boundary/policy.py` | Privacy tiers + what each permits to leave | `PrivacyTier`, `EgressKind`, `ALLOWED_EGRESS` |
| `src/datalayer/security_boundary/gateway.py` | The single egress choke point | `BoundaryGateway`, `EgressArtifact`, `EgressViolation` |
| `src/datalayer/security_boundary/inspect.py` | Deep payload inspection + small-cell suppression | `inspect_egress`, `AggregateResult`, `PayloadRejected` |
| `src/datalayer/metadata_setup/base.py` | The collector contract | `Collector` (Protocol) |
| `src/datalayer/metadata_setup/schema.py` | DDL/catalog → metadata | `SchemaCollector` |
| `src/datalayer/metadata_setup/profiler.py` | Fingerprints + inclusion deps | `ProfilerCollector` |
| `src/datalayer/metadata_setup/types.py` | Structural types | `SchemaMetadata`, `ColumnFingerprint`, `InclusionDependency`, `EvidenceBundle` |
| `src/datalayer/metadata_setup/inference/patterns.py` | **The fingerprint spec**: value patterns + name hints | `VALUE_PATTERNS`, `NAME_HINTS`, `name_hint` |
| `src/datalayer/metadata_setup/inference/confidence.py` | Independent-agreement combiner (+ correlation discount) | `noisy_or`, `fuse` |
| `src/datalayer/metadata_setup/inference/hypothesizer.py` | Tier-0 heuristic brain | `Hypothesizer` (Protocol), `HeuristicHypothesizer` |
| `src/datalayer/metadata_setup/inference/llm.py` | Pluggable LLM brain | `LLMHypothesizer`, `LLMClient` (Protocol) |
| `src/datalayer/metadata_setup/inference/verifier.py` | Auto-confirm + sign-off routing | `Verifier` |
| `src/datalayer/metadata_setup/escalation.py` | SME question queue + resolution | `build_question_queue`, `apply_resolution`, `priority` |
| `src/datalayer/metadata_setup/ledger/models.py` | The claim contract | `Claim`, `Evidence`, `*State`, `*Class` |
| `src/datalayer/metadata_setup/ledger/store.py` | Versioned store + dictionary render | `LedgerStore` |
| `src/datalayer/sql_generation/semantic/compiler.py` | Confirmed ledger → semantic layer | `compile_semantic_layer`, `is_usable` |
| `src/datalayer/sql_generation/semantic/publisher.py` | Semantic layer → dbt files | `BIPublisher` |
| `src/datalayer/sql_generation/planner.py` | Question → query plan | `Planner` (Protocol), `HeuristicPlanner` |
| `src/datalayer/sql_generation/compiler.py` | Plan → aggregate SQL (joins via relationships) | `compile_sql`, `CannotCompile` |
| `src/datalayer/sql_generation/agent.py` | Reactive Q&A; only aggregates cross the gateway | `QuestionAgent` |
| `src/datalayer/metadata_setup/loop/orchestrator.py` | Wires the loop | `Orchestrator` |
| `src/datalayer/metadata_setup/sources.py` | Build a connection from SQLite/CSV | `connect_sqlite`, `load_csv_dir` |
| `src/datalayer/cli.py` / `src/datalayer/__main__.py` | `datalayer` command | `main`, `_build_brain` |
| `examples/` | Synthetic DB + runnable demo | `synthetic_db.build`, `run_demo` |

## 3. Conventions

- **Python 3.11+**, `from __future__ import annotations`, dataclasses for data,
  `typing.Protocol` for anything pluggable.
- **Zero runtime dependencies.** Keep it that way; dev-only tools (pytest, ruff,
  mypy) go in `[project.optional-dependencies].dev`. If you wire an LLM provider,
  it's injected by the caller — do not add the SDK as a hard dependency.
- **Lint/format:** `ruff` (default rule set). **Tests:** `pytest` (paths `src` +
  `examples` are on `pythonpath` via `pyproject.toml`).
- Every behavioral change ships with a test. CI (`.github/workflows/ci.yml`) runs
  ruff + pytest on 3.11 and 3.12.

## 4. Extension recipes

**Add a collector** (e.g. query-log/Tier-1, or a Postgres backend):
implement the `Collector` protocol (`name`, `collect() -> list[EgressArtifact]`).
Emit only privacy-safe `EgressKind`s and label each artifact honestly — the gateway
enforces the tier *and* inspects the payload (`src/datalayer/security_boundary/inspect.py`), so a payload
that structurally looks like raw rows is rejected regardless of its label. Mirror
`SchemaCollector`/`ProfilerCollector`.

**Swap/extend the brain:** implement `Hypothesizer.hypothesize(bundle) -> list[Claim]`
and pass it to `Orchestrator(..., hypothesizer=...)`. `LLMHypothesizer` is the
reference for an LLM brain; it takes an injected `LLMClient`. You can also *chain*
hypothesizers (heuristic first, LLM only for low-confidence/unknown columns).

**Improve inference quality:** add patterns/name tokens in `src/datalayer/metadata_setup/inference/patterns.py`;
tune weights in `HeuristicHypothesizer`; adjust combination in `confidence.py`.
For `noisy_or` to be meaningful each new signal should be *independent*; when two
signals are correlated (e.g. name + value-pattern for the same type) combine them
with `fuse(..., correlation=...)` instead so they don't double-count.

**Change verification policy:** `Verifier` decides auto-confirm thresholds and
sign-off routing. Keep rule 4 intact.

## 5. What to build next

The prioritized backlog — with files, approach, and acceptance criteria per item —
lives in **[`NEXT_STEPS.md`](NEXT_STEPS.md)**. In short: P1 is validating the live
LLM path and a scalable profiler (do before any real client); P2 is the LLM planner,
Tier-1 collectors, and the Tier-2 sensor; P3 is ergonomics (interactive sign-off,
more backends); Phase 4 (proactive Hypothesis Agent) is deliberately deferred.

## 6. Gotchas

- The profiler reads full columns into memory — only suitable for small/demo data.
  Don't ship it at a client without the sampling/pushdown work (#4 above).
- `is_usable()` in the compiler is the gate; if a downstream feature seems to be
  "missing" columns, check whether those claims are still PENDING.
- Confidence is rounded (4 dp) in `noisy_or`; tests assume that.
