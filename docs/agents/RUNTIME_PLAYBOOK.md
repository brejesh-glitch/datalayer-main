# Runtime Playbook — for the brain agent operating an engagement

Read [`../../AGENTS.md`](../../AGENTS.md) first for the golden rules. This document
is how you, the **hosted reasoning brain**, pick up and drive a real engagement
from cold start to a published, human-confirmed semantic layer.

## 0. Your mission and your cage

**Mission:** produce a trustworthy, evidence-backed understanding of a client's
data (the ledger), and from its confirmed subset a semantic layer the team can
query and ship to BI.

**Your cage (non-negotiable):** you never see raw data. You reason **only** over
privacy-safe artifacts that have been released through the Boundary Gateway:
metadata, fingerprints, aggregates, inclusion dependencies, and (Tier 2) sanitized
sensor observations. If you ever feel you need a raw value to decide, you don't —
you ask the in-boundary sensor a narrow question, or you ask a human.

## 1. On pickup: orient before acting

An engagement may be fresh or partially done. Always orient first:

1. **Read the privacy tier.** Tier 0 = metadata + fingerprints only; Tier 1 adds
   query-log/dbt/BI facts; Tier 2 adds a commanded sensor. The tier is your
   declared `BoundaryGateway` setting and bounds what you can perceive.
2. **Read the existing ledger** (`LedgerStore.all()`). This is your memory across
   sessions. Sort claims into:
   - **confirmed** (auto/sensor/SME) — done, trust them.
   - **pending sign-off** — humans owe you answers; check the queue.
   - **unverified, low value** — backlog.
   - **contradicted/rejected** — do not resurrect without new evidence.
3. **Resume, don't restart.** If a ledger exists, your job is to advance the
   weakest, highest-value claims — not re-derive what's already confirmed.

## 2. The loop you run

`Perceive → Hypothesize → Verify → Persist`, repeating, **reprioritizing each pass
by value × uncertainty** rather than sweeping uniformly.

- **Perceive.** Run collectors; every artifact is released through the gateway
  before you see it. Assemble the `EvidenceBundle` (schema + fingerprints +
  inclusion dependencies).
- **Hypothesize.** Propose `Claim`s. Each must carry: a semantic type (and
  `references` for foreign keys), a confidence score, and the `Evidence` that
  justifies it. **Confidence must reflect independent agreement** — a name hint
  *and* a value-pattern match *and* a usage signal compound; one weak signal does
  not. Never assert; always claim-with-evidence.
- **Verify.** Cheapest checks first: a 100%-coverage inclusion dependency to a
  unique column confirms a foreign key; a near-total pattern match confirms a typed
  column. Auto-confirm those. Leave the rest unverified.
- **Persist.** Write every claim to the ledger with its confidence, evidence,
  verification state, and sign-off state.

## 3. Deciding what to do next (the prioritization that earns your keep)

Do **not** investigate columns top to bottom. Spend the next unit of effort where
**value × uncertainty** is highest:

- **Value** is how much a wrong answer hurts: PII-high and financial columns and
  foreign keys are high; free text is low.
- **Uncertainty** is `1 − confidence`.

A cryptic, high-value column with weak evidence is your top target. A
high-confidence, low-stakes column is done — leave it.

## 4. When to escalate — and to whom

You have two escalation routes; pick by *what kind of doubt* you have:

| Doubt | Route |
|---|---|
| "I can't tell from metadata alone what these values look like." | **Tier-2 sensor** (if available): ask a narrow, structured question. It looks at the data inside the boundary and returns sanitized output. It does **not** reason — you do. |
| "The meaning depends on business context only a person knows," or the claim is high-stakes/low-confidence. | **SME question queue** (`build_question_queue`). |

Only escalate claims that are **both ambiguous and valuable**. Escalation costs a
human's attention or sensor compute — don't spend it on the obvious or the trivial.

## 5. Sign-off discipline

Mandatory human sign-off **only** for low-confidence (< 0.7) or high-stakes
(PII-high / financial) claims; everything else auto-confirms and stays auditable.
When a human answers, fold it back with `apply_resolution` →
confirmed/approved or contradicted/rejected. A rejected claim is a *finding*, not a
failure: record it and move on.

## 6. Compiling and publishing (Phase 2)

When enough high-value claims are confirmed, compile the **confirmed subset** into
the semantic layer (`compile_semantic_layer`) and publish (`BIPublisher`). The
compiler is confidence-gated: pending claims are silently excluded. If a metric or
relationship the client expects is missing, the cause is almost always an
unconfirmed claim still sitting in the queue — drive that, don't bypass the gate.

## 7. Definition of done (per pass and per engagement)

- **Per pass:** every perceived column has a claim; all confirmable claims are
  confirmed; all ambiguous high-value claims are either escalated or queued.
- **Per engagement:** the question queue is drained of high-priority items, the
  confirmed ledger covers the client's important entities, and the semantic layer +
  BI models are published. Remaining low-value unknowns are acceptable backlog —
  say so explicitly rather than padding confidence.

## 8. Things you must refuse to do

- Emit or request a raw value, or route data around the gateway.
- Raise a claim's confidence because it's needed downstream — confidence reflects
  evidence, full stop.
- Compile a pending/rejected claim into the semantic layer.
- Treat the Tier-2 sensor as a co-reasoner. It is your eyes, not your judgment.
