# Agentic Data-Understanding Framework — Design

*Working title. Date: 2026-05-22. Status: design agreed in principle, pending iteration.*

## The problem

Every new client engagement burns weeks reconstructing what the client's data
actually means: no data dictionary, no single source of truth, stale or absent
docs — and often the client themselves don't understand their own data. Hard
constraint: **raw data usually cannot be exposed to AI models.** What *can* be
exposed varies per client, from "DDL only" up to "we ship select data into our
own environment."

## Design principles

1. **Reason from shape and usage, not contents.** Infer meaning from structure,
   statistics, and how data is used — which is more robust than trusting docs anyway.
2. **The privacy boundary is the central design axis**, not an afterthought.
3. **No claim without evidence.** Every inferred fact carries a confidence score
   and a citation. Confidence comes from *independent sources agreeing*.
4. **Spend human and compute attention where value × uncertainty is highest.**
5. **Degrade gracefully.** The framework runs on the worst-case client (DDL-ish
   only) and gets stronger as more inputs become available.

## Architecture

Three planes separated by the one boundary that matters:

```
   CLIENT BOUNDARY (data lives here, never leaves)
  ┌─────────────────────────────────────────────┐
  │  Collectors (run in-boundary)                │
  │   • Schema collector   → DDL, constraints    │
  │   • Profiler           → fingerprints/aggs   │
  │   • Artifact collector → query logs, dbt, BI │   (when available)
  │   • Sensor (Tier 2)    → small local model   │   (when approved)
  └───────────────────┬─────────────────────────┘
                      │  ← BOUNDARY GATEWAY (policy filter)
                      │     enforces privacy tier; redacts/blocks raw
  ┌───────────────────▼─────────────────────────┐
  │  Orchestrator — hosted frontier "brain"      │
  │   plans, hypothesizes, decides what's next   │
  └───────────────────┬─────────────────────────┘
                      ▼
  ┌─────────────────────────────────────────────┐
  │  Evidence Ledger (versioned, your env)       │
  │   = the living data dictionary               │
  └─────────────────────────────────────────────┘
```

**Boundary Gateway** — a single, auditable choke point every outbound artifact
passes through, enforcing the engagement's privacy tier. It is the trust anchor
for client security reviews: one inspectable component answers "what leaves our
network?" Logged and policy-driven.

### Privacy tiers (apply within "Perceive")

- **Tier 0 — always on.** Metadata + statistical fingerprints only. Guaranteed baseline.
- **Tier 1 — when artifacts exist.** Add query logs, dbt/ETL, BI definitions →
  usage-based evidence that resolves Tier 0 ambiguity.
- **Tier 2 — when compute/data approved.** A small local model acts as a
  **commanded sensor**, not the agent brain (see below).

### The local model is a sensor, not the agent

Small models (7–8B) are unreliable at multi-step planning; they are fine at
narrow classification/extraction. So:

- **The brain stays hosted (frontier) and never sees data** — it plans and
  reasons over privacy-safe fingerprints only.
- **The local small model is a data-facing tool the brain commands** — it looks
  at real/synthetic rows inside the boundary and answers narrow, structured
  questions (e.g. "do these look like postal codes? yes/no + redacted examples +
  regex"), emitting only sanitized structured output.

Model size becomes a deployment knob: laptop → tiny sensor; VPC+GPU → richer
sensor running real SQL; data shipped to your env → may need no local model.

## The loop (identical at every tier)

**Perceive → Hypothesize → Verify → Persist**, run continuously, reprioritizing each pass.

- **Perceive** — collectors emit privacy-safe *evidence bundles*: fingerprints,
  inclusion/functional dependencies, artifact-derived facts, sensor observations.
- **Hypothesize** — the brain proposes *claims* (semantic type, description, PII
  class, FK targets, enum meanings, table purpose), each born with confidence + citations.
- **Verify** — cross-check, cheapest first (does the inclusion dependency confirm
  the FK? does the pattern hold across the full column?). Only ambiguous *and*
  valuable claims escalate — to the Tier 2 sensor or a human SME question.
- **Persist** — write to the ledger with confidence, evidence trail, verification
  and sign-off state. Loop then targets highest value × uncertainty next.

The agentic core is that handoff: the brain decides *what to investigate next*
and *which question is worth a human's time*, instead of profiling uniformly.

## Evidence ledger (the deliverable)

One entry per claim:

```yaml
target: orders.cust_ref_id
claim:
  semantic_type: foreign_key
  references: customers.id
  description: "Customer who placed the order"
  pii_class: none
confidence: 0.91
evidence:
  - source: inclusion_dependency
    detail: "100% of cust_ref_id values ⊆ customers.id"
  - source: name_similarity
    detail: "'cust_ref_id' ≈ customers + id"
  - source: query_log            # Tier 1 only
    detail: "joined to customers.id in 38 queries"
verification_state: auto_confirmed   # sensor_confirmed / sme_confirmed / contradicted
sign_off: pending                    # approved_by / rejected_by
provenance: { tier: 1, run: 2026-05-22T... }
```

- **Confidence = independent agreement.** Multiple weak signals that concur → high;
  a cryptic name with one weak signal → low, self-routes to verification. Antidote
  to confident-but-wrong LLM labels.
- **Sign-off policy:** mandatory only on **low-confidence claims and high-stakes
  claims** (PII-flagged, or feeding a financial metric). High-confidence/low-stakes
  claims auto-confirm and stay auditable. Humans spend attention only where it changes outcomes.
- **Versioned (git):** re-runs produce diffs → drift detection and "what changed"
  reporting for free.
- **Renders two ways:** human data dictionary + ER diagram for the client;
  machine-readable contract for downstream tooling.

## The analytics layer (built on the verified ledger)

The verified ledger is the *grounding* that makes a Q&A agent trustworthy. Raw
text-to-SQL hallucinates joins; grounded in a verified semantic layer it does not.

```
        Verified Ledger ──► SEMANTIC LAYER (entities, relationships, metrics;
                                            confidence-gated)
                                  │
        ┌─────────────────────────┼──────────────────────────┐
        ▼                         ▼                            ▼
  Question Agent          Hypothesis Agent              BI Publisher
  (reactive, Phase 3)     (proactive, Phase 4)          (Phase 2)
        │                         │                            │
        └──── query executes IN-BOUNDARY via the Gateway ──────┘
              only sanctioned aggregates/results return up
```

- **Semantic Layer** — approved subset of the ledger compiled into a real model
  (cube/dbt/LookML-style). **Confidence-gated:** agents answer only off
  high-confidence / sme_confirmed claims, refusing rather than answering wrong.
- **Question Agent (reactive)** — NL question → plan against semantic layer →
  generate query → run **inside the boundary via the Gateway** → only aggregates
  return → answer composed with provenance + confidence. **Positioned as an
  internal delivery tool** (operator is an expert consultant), so low UX bar and
  can run in your environment.
- **BI Publisher** — validated queries + semantic model materialize as dbt
  models / views / BI datasets and push to the client's BI layer, so the
  understanding work becomes living infrastructure, not a one-off PDF.
- **Hypothesis Agent (proactive, deferred)** — mines the semantic layer to
  propose a ranked analysis backlog ("these tables let you compute repeat-purchase
  rate"). Feels like a senior analyst. **Deferred to after the semantic layer proves out**;
  does not constrain earlier design.

The whole upper layer reuses the **same Boundary Gateway and confidence/sign-off
discipline** — one trust conversation with the client, extended, not a new one.

## Phased roadmap

- **Phase 0 — Plumbing.** Collectors + Boundary Gateway (the privacy contract).
- **Phase 1 — The dictionary.** The loop + evidence ledger. Tiers 0→2 within Perceive.
- **Phase 2 — Semantic layer + BI Publisher.** Compile approved ledger; publish to BI.
- **Phase 3 — Question Agent.** Reactive Q&A as your delivery tool.
- **Phase 4 — Hypothesis Agent (later).** Proactive analysis backlog.

## Competitive honesty (where ownership is real)

At the **component level, little is novel** — be candid in sales:
- Auto-doc from query logs: Select Star, Secoda, Castor/Coalesce, Atlan, Stemma/Amundsen.
- Catalog + auto PII classification: Collibra, Alation, Informatica, Dataplex, Purview, Glue+Macie.
- FK / inclusion / functional dependency discovery: decades of data-profiling research, in many tools.
- Synthetic / format-preserving data: Gretel, Tonic, Mostly AI, YData.

**What is defensible:**
1. **Privacy-tiered orchestration** where the reasoning model never touches data
   and commands an in-boundary sensor through an audited gateway, degrading from
   DDL-only to synthetic-sandbox. Not a productized category I'm aware of —
   catalog vendors assume they can ingest metadata into their cloud.
2. **The consultancy accelerator** — engagement playbook, value×uncertainty
   prioritization, evidence-ledger-as-deliverable. Process IP; not patentable, but
   a repeatable weeks→days methodology is real services advantage. Moat =
   execution + domain scars + the integrated analytics layer, *not* a novel algorithm.

Honest claim: *"a privacy-first, tiered agentic framework for reconstructing data
understanding where the data can't leave."* Not: *"I invented AI data dictionaries."*

## Open questions / next steps

> **Note (post-implementation):** this is the original design. Phases 0–3 plus an
> audit-hardening pass are now built and on `main`. Several questions below are
> answered in code; the *live* backlog (with what's done vs. open) is
> [`../agents/NEXT_STEPS.md`](../agents/NEXT_STEPS.md). Status per item is annotated
> inline below.

- Fingerprint spec: exact set of privacy-safe statistics + dependency-mining methods.
  *(Partial: `collectors/types.ColumnFingerprint` + `inference/patterns`; richer
  numeric stats/quantiles and scalable dependency mining are NEXT_STEPS items 2 & 9.)*
- Gateway policy language: how a tier is declared and enforced per engagement.
  *(Enforcement built — `gateway/policy` tiers + `gateway/inspect` payload DPI;
  a declarative per-engagement policy file is still open.)*
- Confidence math: how independent-source agreement combines into a score.
  *(Answered: `inference/confidence.noisy_or` + correlation-discounted `fuse`; a
  calibrated per-family model is NEXT_STEPS item 10.)*
- Ledger storage + rendering tooling (git layout, dictionary/ER generation).
  *(Built: `ledger/store` JSON + Markdown dictionary, keyed by target with
  provenance; per-claim YAML + ER diagrams are NEXT_STEPS item 8.)*
- Sensor protocol: the structured question/answer contract between brain and local
  model. *(Still open — Tier-2 sensor is NEXT_STEPS item 5.)*
