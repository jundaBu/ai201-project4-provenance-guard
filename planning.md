# Provenance Guard — Planning

A backend service any creative-sharing platform can plug into to classify
submitted text, score confidence honestly, surface a transparency label, and
let creators appeal a misclassification.

The guiding principle behind every design decision below: **falsely accusing a
human creator of using AI is the worst thing this system can do.** When the
evidence is weak or the signals disagree, we say "uncertain" — we do not guess.

**The five spec questions, mapped to sections:**
1. Detection signals → [`## Detection signals`](#detection-signals--what-each-captures-and-why)
2. Uncertainty representation → [`## Confidence model`](#confidence-model-designed-before-it-was-coded)
3. Transparency labels → [`## Transparency labels`](#transparency-labels-three-variants)
4. Appeals workflow → [`## Appeals workflow`](#appeals-workflow)
5. Edge cases → [`## Anticipated edge cases`](#anticipated-edge-cases)

---

## Architecture

```
                          ┌──────────────────────────────────────────┐
   creator / platform     │              Flask API (app.py)           │
   ─────────────────────► │                                           │
        POST /submit      │  Rate limiter (Flask-Limiter)             │
        POST /appeal      │  key = X-Creator-Id  →  fallback to IP     │
        GET  /content/<id>│  10/min · 120/day  (submit)                │
        GET  /log         │  20/hour           (appeal)                │
                          └───────────────┬───────────────────────────┘
                                          │
                       ┌──────────────────▼─────────────────────┐
                       │      Detection pipeline (classifier)    │
                       │                                         │
        ┌──────────────┴───────────────┐      ┌─────────────────┴───────────────┐
        │  Signal 1: STYLOMETRIC        │      │  Signal 2: LLM JUDGE (Groq)      │
        │  signals.py  (offline)        │      │  llm_signal.py                   │
        │   • burstiness                │      │   • semantic read of the text    │
        │   • lexical diversity         │      │   • returns P(ai) + reasoning    │
        │   • AI-phrase markers         │      │   • OPTIONAL — degrades to       │
        │   → P(ai)                     │      │     stylometric-only if down     │
        └──────────────┬───────────────┘      └─────────────────┬───────────────┘
                       │                P(ai), P(ai)             │
                       └──────────────────┬──────────────────────┘
                                          │
                       ┌──────────────────▼─────────────────────┐
                       │   FUSION  (classifier.classify)         │
                       │   combined_p_ai = 0.6·LLM + 0.4·stylo   │
                       │   confidence    = direction_strength    │
                       │                   × agreement_factor    │
                       │   verdict        = asymmetric thresholds │
                       │                   (AI bar > human bar)   │
                       └──────────────────┬─────────────────────┘
                                          │ verdict + confidence
                       ┌──────────────────▼─────────────────────┐
                       │   LABEL  (labels.build_label)           │
                       │   ai → 🤖   human → ✍️   uncertain → ❓ │
                       └──────────────────┬─────────────────────┘
                                          │
                       ┌──────────────────▼─────────────────────┐
                       │   STORE  (store.py)  ── data/*.json      │
                       │   • audit.jsonl   append-only trail      │
                       │   • content.json  status per piece       │
                       │   appeal → status "under_review" + log   │
                       └─────────────────────────────────────────┘
```

### Request flow (POST /submit)
1. Rate limiter checks the caller key (creator id, else IP).
2. `classifier.classify(text)` runs **both** signals.
3. Signals are fused into `combined_p_ai`, a `confidence` score, and a `verdict`.
4. `labels.build_label(...)` turns the verdict + confidence into reader-facing text.
5. `store.record_decision(...)` writes a content record **and** an audit entry.
6. The response returns verdict, confidence, every signal's contribution, and the label.

### Request flow (POST /appeal)
1. Look up the `content_id`.
2. Append the creator's reasoning + flip status to `under_review`.
3. Write an `appeal` audit entry next to the original decision. (No automated
   re-classification — a human takes it from here, by design.)

---

## Component responsibilities

| Module | Responsibility |
|---|---|
| `app.py` | HTTP surface, validation, rate limiting, error handling |
| `provenance/signals.py` | Signal 1 — deterministic stylometric analysis |
| `provenance/llm_signal.py` | Signal 2 — Groq LLM judge (optional, graceful) |
| `provenance/classifier.py` | Fuse signals → verdict + confidence |
| `provenance/labels.py` | The three transparency-label variants |
| `provenance/store.py` | Audit log, content status, appeals (file-backed) |

---

## Detection signals — what each captures and why

**Signal 1 — Stylometric (deterministic, offline).** Looks at *how* the text is
written, not what it means. Three sub-features, each a known fingerprint of
machine text:
- **Burstiness** — variance in sentence length. Humans swing between very short
  and very long sentences; LLMs produce uniform, medium-length ones. Low
  variance → more AI-like.
- **Lexical diversity** — type/token ratio. Genuine human writing sits in a
  comfortable middle band; values far outside it (very repetitive, or
  thesaurus-flat) read as more AI-like.
- **AI-phrase markers** — a curated list of words/phrases modern chat models
  over-use ("delve", "tapestry", "it's important to note"…). Each hit nudges
  the score up.

Chosen because it is fast, free, fully explainable, and works even when the LLM
API is unavailable — it anchors the system to something deterministic.

*Blind spot:* it cannot read meaning. A human who writes plainly and uniformly
looks "AI-like," while an AI explicitly told to vary sentence length and avoid
clichés defeats it. Short passages give too few sentences to measure burstiness,
so it stays neutral on them.

**Signal 2 — LLM judge (Groq).** A capable model reads the passage and estimates
P(AI) with a one-line rationale. Chosen because surface statistics miss
*meaning*: it catches generic, lived-detail-free prose that is stylistically
varied, and it recognises genuine human idiosyncrasy that stats alone can't.

*Blind spot:* it is not calibrated and can be confidently wrong — flagging a
plain factual human paragraph as AI, or missing AI text padded with fabricated
specific detail. It is also non-deterministic, costs money, and can be
unavailable — which is precisely why Signal 1 must be able to stand alone.

The two signals are **complementary**: one is cheap/deterministic/structural,
the other is semantic, and they **fail in different directions**. Disagreement
between them is itself information — it drives the confidence score toward
"uncertain" (see below) rather than forcing a coin-flip verdict.

### Signal output shape
Both signals output a **float `p_ai` in [0, 1]** (probability the text is AI),
never a binary flag — so the fusion layer can preserve uncertainty.
- Signal 1: `{name, p_ai, available: true, features: {burstiness_score,
  lexical_diversity_score, marker_score, marker_hits[], ...}}`
- Signal 2: `{name, p_ai, available: true, model, reasoning}` — or
  `{name, p_ai: null, available: false, error}` when the API is unavailable.

**Combination:** `combined_p_ai = 0.60·P_llm + 0.40·P_stylo` (LLM weighted
higher as the stronger semantic signal; stylometric anchors it and runs
offline). If the LLM is unavailable, `combined_p_ai = P_stylo` and the system
enters degraded mode (confidence capped — see below).

---

## Confidence model (designed before it was coded)

We decided what the number should *mean* first:
- **~0.0** = "we genuinely cannot tell" (the honest 50/50 point).
- **high** = "both signals point the same way, decisively."

```
direction_strength = |combined_p_ai - 0.5| × 2     # how far from "no idea"
agreement_factor   = 1 - |P_llm - P_stylo|         # how much signals agree
confidence         = direction_strength × agreement_factor
```

So two signals that *agree decisively* yield high confidence; signals that
disagree get pulled toward 0 even if their average looks confident. (Degraded
single-signal mode caps confidence at 0.60 — we can't be very sure with one eye.)

### What a confidence number *means* (interpretation scale)
Confidence is "how sure we are of the direction we're claiming," **separate from
the verdict** (the verdict comes from where `combined_p_ai` lands — see below).
The number is surfaced to the reader as a plain-language **band**:

| Confidence | Band word | Meaning |
|---|---|---|
| **0.00 – 0.40** | low | barely any signal, or the signals disagree |
| **0.40 – 0.55** | limited | a real but modest lean |
| **0.55 – 0.75** | moderate | solid agreement in one direction |
| **0.75 – 1.00** | high | both signals strongly and jointly decisive |

So a **0.6** means: "Both signals point the same way with moderate strength —
sure enough to state a verdict, but explicitly *not* certain." It is deliberately
**not** a binary flip at 0.5: a 0.51 and a 0.95 land in different bands and read
very differently to the user.

### Verdict thresholds — the false-positive asymmetry
The verdict is driven by where `combined_p_ai` lands, with three guards that all
bias *away from* accusing a human:
```
if   disagreement ≥ 0.40:                      verdict = "uncertain"   # signals conflict → don't trust the average
elif combined_p_ai ≥ 0.65 and confidence ≥ 0.30 and NOT degraded:
                                               verdict = "ai"
elif combined_p_ai ≤ 0.40 and confidence ≥ 0.25:
                                               verdict = "human"
else:                                          verdict = "uncertain"
```
The false-positive asymmetry is encoded in **four** places:
1. **Asymmetric band** — you must reach `≥ 0.65` (0.15 above neutral) to be
   called AI, but only `≤ 0.40` (0.10 below neutral) to be cleared as human, so
   the "uncertain" zone is wider on the AI side.
2. **Confidence floor** is slightly higher for AI (0.30) than human (0.25).
3. **Disagreement guard** — if the two signals fundamentally conflict, we refuse
   to guess and return "uncertain" rather than accuse.
4. **Degraded-mode rule** — with only the offline stylometric signal, we *never*
   issue an "ai" verdict; we won't accuse a creator on surface statistics alone.

> Why floors of 0.30/0.25 and not higher? Confidence is bounded by
> `direction_strength = |combined − 0.5|·2`, so at `combined = 0.65` the maximum
> achievable confidence is 0.30. A higher bar would make an "ai" verdict
> mathematically unreachable — an early bug we caught in Milestone 4 calibration.

### The false-positive scenario, traced end to end
The worst thing this system can do is brand a human's work as AI. We designed
against a concrete case:

> Lin writes a sincere but **plain** diary entry. It is 100% human, but
> unadorned — low burstiness, no surprising imagery.

1. The stylometric signal leans mildly AI (plain, uniform). The LLM may also
   hedge AI ("lacks specific lived detail"). Say they land at
   `combined_p_ai ≈ 0.62`.
2. A naive system would call that "AI-generated" — the catastrophic error.
3. Our guardrails fire: `0.62 < 0.65`, so it never reaches the `ai` threshold →
   the verdict is **`uncertain`**, never `ai`. (And had the two signals
   disagreed to get there, the disagreement guard would force "uncertain" too.)
4. Lin sees the non-accusatory **"❓ Origin uncertain"** label, which explicitly
   invites an appeal.
5. Lin appeals with her reasoning → status → `under_review` → a human decides.
   The machine's mistaken lean never stands unchallenged.

This scenario is the reason the asymmetry exists and the reason `uncertain` is
the safe default whenever the signals don't strongly agree.

---

## Transparency labels (three variants)

The reader-facing label is chosen purely by `verdict`. Confidence is shown as a
**plain-language band + percentage** so the number isn't falsely precise:
`{band}` ∈ {low, limited, moderate, high} confidence (thresholds 0.40 / 0.55 /
0.75) and `{pct}` is `confidence` as a percentage. Every variant (a) never
states origin as fact, (b) names itself an automated estimate, and (c) points to
the appeal path. Exact strings live in `provenance/labels.py`.

**High-confidence AI** — `verdict == "ai"` (needs `combined_p_ai ≥ 0.65`,
`confidence ≥ 0.30`, signals not in conflict, and not degraded mode):
> 🤖 **Likely AI-generated** — "Our analysis suggests this text was most likely
> produced by an AI system ({band} — {pct}%). This is an automated estimate,
> not a certainty. If you are the creator and believe this is wrong, you can
> appeal and a human will review it."

**High-confidence human** — `verdict == "human"` (needs `combined_p_ai ≤ 0.40`
and `confidence ≥ 0.25`):
> ✍️ **Likely human-written** — "Our analysis found no strong signs that this
> text was generated by AI ({band} — {pct}%). This is an automated estimate
> and does not by itself guarantee originality or authorship."

**Uncertain** — anything else:
> ❓ **Origin uncertain** — "We could not confidently determine whether this text
> was written by a human or generated by AI ({band} in either direction —
> {pct}%). Rather than guess, we are flagging the origin as unverified so you
> can weigh it yourself."

---

## Appeals workflow

**Who can appeal:** the creator of the content (identified by `creator_id` /
`X-Creator-Id`). In production this endpoint would sit behind the platform's
auth so only the owning creator can contest their own piece; for this project we
accept the `content_id` + reasoning directly.

**What they provide:** `{content_id, reasoning}`. `reasoning` is required
(min 10 chars) — we want the creator's own account of why the verdict is wrong,
which is the core evidence a human reviewer needs.

**What the system does on receipt:**
1. Looks up the `content_id` (404 if unknown).
2. Flips the content record's `status` from `classified` → `under_review`.
3. Appends `{reasoning, submitted_at}` to the record's `appeals[]`.
4. Writes an `appeal` audit entry referencing the same `content_id`, preserving
   the `original_verdict` and `original_confidence`.
5. Returns confirmation + the original verdict/confidence. **No automated
   re-classification** — a human decides.

**What a human reviewer sees in the queue:** querying for `status ==
"under_review"` (via `GET /content/<id>`, or a future `GET /appeals` queue view)
surfaces, per item: the excerpt, the original verdict + confidence, the full
per-signal breakdown (so the reviewer sees *why* the machine decided as it did,
including the LLM's one-line reasoning and which stylometric markers fired), and
the creator's appeal reasoning. That side-by-side — machine rationale vs. human
rebuttal — is exactly what's needed to make a fair call.

---

## Anticipated edge cases

Specific content this system will handle poorly, and how we mitigate:

1. **Minimalist / repetitive poetry.** A poem built on deliberate repetition and
   simple vocabulary ("rain, rain, rain / the grey, the grey") has low lexical
   diversity and uniform short lines — stylometric burstiness + diversity both
   push it toward "AI." *Mitigation:* the LLM signal can recognise intentional
   poetic device, and the disagreement between the two signals drops confidence
   into the **uncertain** band rather than a false "AI" accusation. Still a known
   weak spot — flagged honestly in the README limitations.

2. **Heavily AI-edited human work (and vice-versa).** A human draft polished by
   Grammarly/an LLM, or AI text a human hand-edited to vary rhythm and strip
   clichés, sits genuinely between the two classes. *Mitigation:* this is a true
   "uncertain" — we don't pretend otherwise. The label says so and the appeal
   path exists precisely for it.

3. **Very short submissions.** Under ~2 sentences there's not enough text for
   burstiness or diversity to mean anything. *Mitigation:* inputs < 40 chars are
   rejected (`422`), and the stylometric sub-features return neutral (0.5) when
   there are too few sentences/words, so we don't manufacture false confidence.

4. **Technical / formulaic non-fiction.** Documentation, recipes, or legal prose
   are legitimately uniform and generic-sounding, so they read "AI-like" to the
   stylometric signal. *Mitigation:* same uncertainty routing; and because the
   AI bar is high, formulaic *human* writing tends to land in "uncertain," not
   "AI."

---

## API surface

| Method | Path | Purpose |
|---|---|---|
| POST | `/submit` | Classify content → verdict, confidence, label |
| POST | `/appeal` | Contest a verdict → status `under_review` |
| GET  | `/content/<id>` | Current status of one piece |
| GET  | `/log` | Structured audit log (`?limit=N`) |
| GET  | `/health` | Liveness (rate-limit exempt) |

---

## Data model

**Content record** (`data/content.json`): `content_id`, `creator_id`, `status`
(`classified` → `under_review`), `verdict`, `confidence`, `label_variant`,
`excerpt`, timestamps, `appeals[]`.

**Audit entry** (`data/audit.jsonl`, append-only): every `decision` and every
`appeal`, each with full signal breakdown / appeal reasoning and a UTC timestamp.

---

## AI Tool Plan

How each implementation milestone uses this spec to prompt an AI coding tool,
and how the output gets verified before it's trusted.

### M3 — Submission endpoint + first signal
- **Spec sections provided:** `## Architecture` (diagram), `## Detection
  signals` (Signal 1 + output shape), `## API surface`.
- **Ask the tool to generate:** a Flask app skeleton with `POST /submit` (+
  validation) and the stylometric signal function `signals.analyze(text) ->
  {p_ai, features}`.
- **How to verify:** call `signals.analyze` directly on a few hand-picked inputs
  (a marker-dense paragraph, an idiosyncratic human paragraph) and confirm the
  `p_ai` values move in the expected direction **before** wiring it into the
  endpoint. Then curl `/submit` and check the JSON shape.

### M4 — Second signal + confidence scoring
- **Spec sections provided:** `## Detection signals` (Signal 2 + combination),
  `## Confidence model` (formula, interpretation scale, thresholds), diagram.
- **Ask the tool to generate:** the Groq signal `llm_signal.analyze(text)` (with
  graceful failure) and `classifier.classify` implementing the fusion +
  confidence + asymmetric verdict logic.
- **How to verify:** run `test_confidence.py` — assert clearly-AI scores higher
  `p_ai` than clearly-human, that confidence varies meaningfully (not a 0.5
  flip), and that borderline text never returns `ai`. Confirm degraded mode
  works with no API key.

### M5 — Production layer (labels + appeals + safety)
- **Spec sections provided:** `## Transparency labels` (three variants),
  `## Appeals workflow`, rate-limit + audit-log notes, diagram.
- **Ask the tool to generate:** `labels.build_label(verdict, confidence)`, the
  `POST /appeal` endpoint, `store.py` (audit log + status), and Flask-Limiter
  config.
- **How to verify:** drive `/submit` with three inputs that reach all three
  label variants; submit an `/appeal` and confirm status flips to `under_review`
  and both a `decision` and an `appeal` entry appear in `GET /log`; exceed the
  rate limit and confirm a `429`.

---

## Trade-offs & future work
- **File-backed store**, not a DB — keeps the project self-contained; `store.py`
  is the seam where Postgres would slot in.
- **In-memory rate-limit storage** — fine for one process; production would use
  Redis (`storage_uri`) so limits hold across replicas.
- **No automated re-classification on appeal** — intentional; the spec wants a
  human in the loop, and re-running the same model would just repeat the error.
- **Detection is not "solved"** — perfect AI detection is impossible. The
  engineering goal here is *honest uncertainty + a fair appeal path*, not a
  perfect classifier.
