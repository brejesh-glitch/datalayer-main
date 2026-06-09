# AGENTS.md — orientation for agents working on `datalayer`

`datalayer` is a **privacy-first, tiered agentic framework** that reconstructs an
understanding of undocumented client data **without exposing raw data to AI
models**. It infers what data *means* from its shape and usage, records every
inference as an evidence-backed claim, routes the risky ones to a human, and
compiles the confirmed result into a semantic layer + BI models.

There are two manuals, for two different agents:

| You are… | Read |
|---|---|
| A **human/user** running it on data | [`docs/USER_GUIDE.md`](docs/USER_GUIDE.md) |
| The next agent **developing** this codebase | [`docs/agents/DEV_HANDOFF.md`](docs/agents/DEV_HANDOFF.md), then [`docs/agents/NEXT_STEPS.md`](docs/agents/NEXT_STEPS.md) |
| A **brain agent operating** the framework on a real engagement | [`docs/agents/RUNTIME_PLAYBOOK.md`](docs/agents/RUNTIME_PLAYBOOK.md) |

Full design rationale: [`docs/plans/2026-05-22-agentic-data-understanding-framework-design.md`](docs/plans/2026-05-22-agentic-data-understanding-framework-design.md).

---

## The golden rules (never break these)

These are invariants, not preferences. Every change and every runtime action must
preserve them.

1. **Raw values never cross the boundary.** `EgressKind.RAW_VALUE` is rejected at
   every tier. Anything leaving the client environment goes through
   `BoundaryGateway.release()` — there is no other sanctioned path out. The gateway
   does not trust the artifact's label alone: `gateway/inspect.py` inspects the
   payload and rejects anything that structurally looks like raw rows/values, and
   aggregates may cross only as an `AggregateResult` that clears the small-cell
   floor. A mislabeled raw payload fails closed.
2. **The brain only ever sees privacy-safe, gateway-released artifacts** —
   metadata, statistical fingerprints, aggregates, sanitized sensor observations.
   Never rows.
3. **No claim without evidence.** Every `Claim` carries a confidence score and the
   `Evidence` behind it. Confidence comes from *independent signals agreeing*
   (`inference/confidence.noisy_or`), never from a single signal. Correlated signals
   (a name hint and a value-pattern for the same type) are combined with
   `inference/confidence.fuse`'s correlation discount so they don't double-count, and
   an LLM's self-reported confidence is capped (`inference/llm.LLM_SINGLE_SIGNAL_CAP`)
   until independent structure corroborates it.
4. **Sign-off is mandatory only where it changes outcomes** — low confidence
   (< 0.7) or high stakes (PII-high or financial). Everything else auto-confirms
   and stays auditable. See `Claim.requires_sign_off()`.
5. **The semantic layer is confidence-gated.** `compile_semantic_layer` admits
   only confirmed claims; PENDING / REJECTED / CONTRADICTED are excluded. Analytics
   never builds on an unverified guess.
6. **The Tier-2 local model is a commanded sensor, not the brain.** It answers
   narrow, structured questions inside the boundary and returns only sanitized
   output. The reasoning stays in the hosted brain.

---

## Current state (2026-05-22)

Phases 0–3 are **done, tested, and on `main`** (45 tests, CI green). The full
`Perceive → Hypothesize → Verify → Persist` loop runs end-to-end at Tier 0 with a
human-in-the-loop and a pluggable LLM brain — no raw data exposed — then compiles a
semantic layer, publishes dbt models, and answers questions over it (the Question
Agent). There is a CLI (`datalayer`) and CSV/SQLite source loaders (`sources.py`).

Not yet built: the **Tier-2 sensor** integration, **Tier-1** artifact collectors,
an **LLM planner** for the Question Agent, and an **interactive sign-off** command.

## Run it

```bash
pip install -e ".[dev]"
python examples/run_demo.py             # full pipeline on synthetic data
datalayer --csv-dir ./data --out ./out  # or --sqlite file.db
pytest -q                               # 45 tests
ruff check src tests examples
```
