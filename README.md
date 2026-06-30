# Provenance Guard

A backend service any creative-sharing platform can plug into to **classify
submitted text as AI-generated or human-written, score its confidence honestly,
surface a plain-language transparency label, and let creators appeal** a
misclassification.

> **Design north star:** falsely accusing a human creator of using AI is the
> worst outcome this system can produce. When evidence is weak or the two
> signals disagree, Provenance Guard says *"uncertain"* — it does not guess.

See [planning.md](planning.md) for the architecture diagram and detailed design.

---

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# Optional but recommended — enables the LLM signal:
echo "GROQ_API_KEY=your_key_here" > .env
# (optional) echo "GROQ_MODEL=llama-3.3-70b-versatile" >> .env

python app.py          # serves on http://127.0.0.1:5000
```

> **macOS note:** port 5000 is often taken by the AirPlay Receiver. If you see
> "Address already in use", run on another port with `PORT=5001 python app.py`
> (and target `localhost:5001` in the curls below), or disable
> *System Settings → General → AirDrop & Handoff → AirPlay Receiver*.

Without a `GROQ_API_KEY` the system still runs in a **degraded mode** using the
stylometric signal alone (confidence is capped at 0.60 to stay honest about it).

Offline calibration check (no API key needed):

```bash
python test_confidence.py
```

---

## API

| Method | Path | Purpose |
|---|---|---|
| POST | `/submit` | Classify content → verdict, confidence, transparency label |
| POST | `/appeal` | Contest a verdict → status `under_review` |
| GET  | `/content/<id>` | Current status of one piece |
| GET  | `/log` | Structured audit log (`?limit=N`) |
| GET  | `/health` | Liveness (rate-limit exempt) |

### `POST /submit`
```bash
curl -X POST http://127.0.0.1:5000/submit \
  -H 'Content-Type: application/json' \
  -H 'X-Creator-Id: creator_lin' \
  -d '{"creator_id":"creator_lin","content":"<the text to analyze>"}'
```
Returns `content_id`, `verdict` (`ai` | `human` | `uncertain`), `confidence`,
`combined_p_ai`, the full per-signal breakdown, and the `label` to display.

### `POST /appeal`
```bash
curl -X POST http://127.0.0.1:5000/appeal \
  -H 'Content-Type: application/json' \
  -d '{"content_id":"9395a86c36fc","reasoning":"This is my original diary entry; I wrote every word."}'
```

---

## Required feature 1 — Content submission endpoint
`POST /submit` accepts text-based content and returns a structured response
containing the attribution result, the confidence score, and the transparency
label text shown to the reader (plus the signal breakdown for transparency).
Inputs shorter than 40 characters are rejected (`422`) — too little signal to
judge fairly.

## Required feature 2 — Multi-signal detection pipeline
Two **distinct** signals (single-signal detection would be unacceptable):

1. **Stylometric** (`provenance/signals.py`, deterministic/offline) — looks at
   *how* the text is written:
   - **Burstiness**: variance in sentence length. Humans are bursty; LLMs are
     uniform. Low variance → more AI-like.
   - **Lexical diversity**: type/token ratio; human writing sits in a
     comfortable middle band.
   - **AI-phrase markers**: words/phrases LLMs over-use ("delve", "tapestry",
     "it's important to note"…).
2. **LLM judge** (`provenance/llm_signal.py`, Groq) — reads the text
   *semantically* and returns P(AI) with a one-line rationale. Catches generic,
   lived-detail-free prose and recognises human idiosyncrasy that statistics miss.

They are complementary (structural vs. semantic). When they **disagree**, that
disagreement lowers confidence — see below. If the LLM is unavailable the system
degrades gracefully to the stylometric signal alone.

## Required feature 3 — Confidence scoring with uncertainty

I decided what the number should *mean* before writing the math:
**~0.0 = "I genuinely can't tell"; high = "both signals agree, decisively."**

```
direction_strength = |combined_p_ai - 0.5| × 2     # distance from "no idea"
agreement_factor   = 1 - |P_llm - P_stylo|         # how much the signals agree
confidence         = direction_strength × agreement_factor
combined_p_ai      = 0.60 · P_llm  +  0.40 · P_stylo
```

A 0.51 and a 0.95 therefore produce genuinely different labels: a piece both
signals call AI lands near high confidence, while a piece where the stylometric
signal says "human" and the LLM says "AI" is dragged toward **uncertain** even
if the average looks decisive.

**The false-positive asymmetry is encoded four ways** in the verdict rule:
```
"uncertain" if disagreement ≥ 0.40                                  # signals conflict → refuse to guess
"ai"        if combined_p_ai ≥ 0.65  AND confidence ≥ 0.30  AND not degraded
"human"     if combined_p_ai ≤ 0.40  AND confidence ≥ 0.25
"uncertain" otherwise
```
1. **Asymmetric band** — `≥ 0.65` (0.15 above neutral) to be called AI vs
   `≤ 0.40` (0.10 below) to be cleared as human; the "uncertain" zone is wider
   on the AI side. 2. The confidence floor is higher for AI (0.30 vs 0.25).
3. A **disagreement guard** forces "uncertain" when the signals conflict.
4. In **degraded mode** (LLM down) we *never* accuse — we won't brand a creator
   on surface statistics alone. It takes more to accuse someone of using AI than
   to clear them.

> Calibration note: the floors are 0.30/0.25, not higher, because confidence is
> capped by `direction_strength = |combined − 0.5|·2` — at `combined = 0.65` the
> most confidence achievable is 0.30. An earlier 0.55 bar made an "ai" verdict
> mathematically impossible; Milestone-4 calibration caught and fixed it.

### How I tested that the scores are meaningful
`test_confidence.py` feeds the classifier three deliberately different passages
and asserts (offline, deterministic):
1. **Ordering** — a formulaic, marker-dense passage scores higher `P(ai)` than
   an idiosyncratic human one.
2. **Spread** — confidence varies meaningfully across cases (the borderline
   passage is *not* reported with the same confidence as a decisive one;
   observed spread ≈ 0.59).
3. **False-positive guard** — borderline text is never auto-labelled `ai`.

Observed live (Groq signal active) on the four Milestone-4 calibration inputs —
reproduce with `python test_confidence.py` (with `GROQ_API_KEY` set):

| Passage | stylometric | llm_judge | `combined_p_ai` | confidence | verdict |
|---|---|---|---|---|---|
| Clearly AI (formulaic) | 0.678 | 0.80 | 0.751 | 0.441 | **ai** |
| Clearly human (casual) | 0.386 | 0.20 | 0.274 | 0.367 | **human** |
| Borderline: formal human | 0.433 | 0.70 | 0.593 | 0.137 | **uncertain** |
| Borderline: edited AI | 0.479 | 0.40 | 0.432 | 0.126 | **uncertain** |

All three categories are reachable and the verdicts match human intuition. Note
the formal-human row: `combined_p_ai` (0.593) sits just under the AI threshold
*and* the signals diverge (stylo 0.43 vs LLM 0.70), so confidence collapses to
0.137 → **uncertain**, never a false "AI" accusation — exactly the intended
behaviour.

### Two example submissions (high vs low confidence)

To show the confidence number actually moves and isn't a constant, here are two
real runs:

**Higher confidence — flagged as AI (60%).** Input: a paragraph stuffed with
phrases like "rich tapestry", "delve", and "it is important to note".
- writing-style signal: **0.80**, LLM signal: **0.80** → combined **0.80**
- Both signals agreed it looked AI, so confidence came out at **0.596** and the
  label said *"Likely AI-generated (moderate confidence — 60%)."*

**Lower confidence — left uncertain (11%).** Input: a plain note about a workshop
schedule.
- writing-style signal: **0.50**, LLM signal: **0.60** → combined **0.56**
- The text sat close to the middle and the two signals didn't fully agree, so
  confidence dropped to **0.108** and the label said *"Origin uncertain (low
  confidence — 11%)."*

Same system, very different numbers — that's the point. If my score were just a
constant or a coin-flip at 0.5, both of these would have looked the same to a
reader.

## Required feature 4 — Transparency label (verbatim text)

Three variants. Each is written for a non-technical reader, never states origin
as fact, always notes it is an automated estimate, and always points to the
appeal path. Confidence is shown as a **plain-language band paired with the
percentage** so the number never reads as falsely exact: `{band}` is one of
*low / limited / moderate / high confidence* (thresholds 0.40 / 0.55 / 0.75) and
`{pct}` is the confidence as a percentage.

**High-confidence AI** (`variant: high_confidence_ai`)
> 🤖 **Likely AI-generated**
>
> "Our analysis suggests this text was most likely produced by an AI system
> ({band} — {pct}%). This is an automated estimate, not a certainty. If you
> are the creator and believe this is wrong, you can appeal and a human will
> review it."

**High-confidence human** (`variant: high_confidence_human`)
> ✍️ **Likely human-written**
>
> "Our analysis found no strong signs that this text was generated by AI
> ({band} — {pct}%). This is an automated estimate and does not by itself
> guarantee originality or authorship."

**Uncertain** (`variant: uncertain`)
> ❓ **Origin uncertain**
>
> "We could not confidently determine whether this text was written by a human
> or generated by AI ({band} in either direction — {pct}%). Rather than
> guess, we are flagging the origin as unverified so you can weigh it yourself."

*Example rendering:* a 0.57-confidence AI verdict shows "…produced by an AI
system (moderate confidence — 57%)."

The exact strings live in [provenance/labels.py](provenance/labels.py).

## Required feature 5 — Appeals workflow
`POST /appeal` (implemented in `app.py` + `provenance/store.py`):
1. **Captures the creator's reasoning** (field `reasoning` or `creator_reasoning`,
   required, min 10 chars).
2. **Logs the appeal alongside the original decision** — an `appeal` audit entry
   is written referencing the same `content_id`, with the original verdict and
   confidence preserved.
3. **Updates the content's status to `under_review`.**

Automated re-classification is intentionally *not* done — a human takes it from
here. Re-running the same model would just repeat the original error.

## Required feature 6 — Rate limiting

Implemented with **Flask-Limiter**, keyed by `X-Creator-Id` header when present,
otherwise the source IP — so limits track the *creator*, not just the network.

| Scope | Limit | Why this number |
|---|---|---|
| `POST /submit` | **10 / minute** | A creator publishing in good faith submits a handful of pieces and maybe re-checks an edit. 10/min absorbs normal editing bursts while making it impossible to script a flood. |
| `POST /submit` | **120 / day** | A prolific human creator rarely posts more than a few dozen distinct works a day; 120 leaves generous headroom yet caps an automated scraper trying to fingerprint our detector. |
| `POST /appeal` | **20 / hour** | Appeals are rare, deliberate acts. 20/hour lets a creator contest several pieces without enabling appeal-spam against the review queue. |
| Global default | **240 / hour** per caller | Backstop across all endpoints so no single caller can hammer the service. |
| `GET /health` | exempt | Monitoring probes must never be throttled. |

**Adversary model:** the realistic abuse here is someone scripting thousands of
submissions to reverse-engineer the detector, or flooding `/submit` to exhaust
the (paid) LLM budget. The per-minute limit stops bursts; the per-day limit
caps sustained probing; keying on creator id prevents trivial IP rotation from
resetting a single creator's budget. A `429` returns a JSON error explaining
that creative submission is not a high-frequency action.

Storage is `memory://` for this single-process project; production would point
`storage_uri` at Redis so limits hold across replicas.

**Verification — 12 rapid submits against the 10/min limit** (first 10 pass,
the rest are rejected):
```
request 1 -> 200
request 2 -> 200
request 3 -> 200
request 4 -> 200
request 5 -> 200
request 6 -> 200
request 7 -> 200
request 8 -> 200
request 9 -> 200
request 10 -> 200
request 11 -> 429
request 12 -> 429
```
The 429 body returned to the client:
```json
{
  "error": "Rate limit exceeded.",
  "detail": "10 per 1 minute",
  "hint": "Creative submission is not a high-frequency action; please slow down."
}
```

## Required feature 7 — Audit log

Every decision and every appeal is captured in an append-only structured log
(`data/audit.jsonl`), readable via `GET /log`. Each decision entry includes the
confidence score, the **signals used with their individual contributions**, the
verdict, the chosen label variant, and a UTC timestamp. Appeal entries reference
the original decision and the creator's reasoning.

### Sample log output (real, from `GET /log` — 4 entries: 3 decisions + 1 appeal)

```json
{
  "entries": [
    {
      "event": "decision",
      "timestamp": "2026-06-30T15:09:46.942978+00:00",
      "content_id": "a03ccc2d1328",
      "creator_id": "creator_amara",
      "verdict": "ai",
      "combined_p_ai": 0.794,
      "confidence": 0.578,
      "degraded_mode": false,
      "label_variant": "high_confidence_ai",
      "signals": [
        {"name": "stylometric", "p_ai": 0.784, "available": true,
         "detail": {"burstiness_score": 0.72, "lexical_diversity_score": 0.584,
                    "marker_score": 1.0, "marker_hits": ["delve","tapestry","realm of",
                    "it is important to note","moreover","furthermore","in conclusion",
                    "a testament to","ever-evolving","underscores","in today's fast-paced",
                    "plays a crucial role","rich tapestry","multifaceted","holistic","fostering"],
                    "sentence_count": 4, "word_count": 59}},
        {"name": "llm_judge", "p_ai": 0.8, "available": true,
         "detail": {"model": "llama-3.3-70b-versatile",
                    "reasoning": "The passage exhibits generic phrasing, uniform rhythm, and hedging, with a lack of specific lived detail, which are characteristic of AI-generated text."}}
      ],
      "excerpt": "In today's fast-paced world, it is important to note that creativity plays a crucial role in our daily lives. Moreover, "
    },
    {
      "event": "decision",
      "timestamp": "2026-06-30T15:09:47.282070+00:00",
      "content_id": "9395a86c36fc",
      "creator_id": "creator_lin",
      "verdict": "human",
      "combined_p_ai": 0.208,
      "confidence": 0.572,
      "degraded_mode": false,
      "label_variant": "high_confidence_human",
      "signals": [
        {"name": "stylometric", "p_ai": 0.22, "available": true,
         "detail": {"burstiness_score": 0.062, "lexical_diversity_score": 0.641,
                    "marker_score": 0.1, "marker_hits": [], "sentence_count": 6, "word_count": 55}},
        {"name": "llm_judge", "p_ai": 0.2, "available": true,
         "detail": {"model": "llama-3.3-70b-versatile",
                    "reasoning": "The passage contains idiosyncratic details and surprising imagery, such as the man in a yellow coat humming off-key, which suggests human authorship."}}
      ],
      "excerpt": "Rain. Again. My grandmother used to say it meant the sky was busy. I never understood that until last Tuesday, when the "
    },
    {
      "event": "decision",
      "timestamp": "2026-06-30T15:09:47.852008+00:00",
      "content_id": "3e5453b9d646",
      "creator_id": "creator_sam",
      "verdict": "uncertain",
      "combined_p_ai": 0.623,
      "confidence": 0.199,
      "degraded_mode": false,
      "label_variant": "uncertain",
      "signals": [
        {"name": "stylometric", "p_ai": 0.508, "available": true,
         "detail": {"burstiness_score": 0.817, "lexical_diversity_score": 0.585,
                    "marker_score": 0.1, "marker_hits": [], "sentence_count": 4, "word_count": 43}},
        {"name": "llm_judge", "p_ai": 0.7, "available": true,
         "detail": {"model": "llama-3.3-70b-versatile",
                    "reasoning": "The passage exhibits generic phrasing and lacks specific lived detail, suggesting potential AI generation."}}
      ],
      "excerpt": "The workshop starts at nine and runs until lunch. We will cover the basics of composition and then practice with a few s"
    },
    {
      "event": "appeal",
      "timestamp": "2026-06-30T15:09:47.885454+00:00",
      "content_id": "9395a86c36fc",
      "creator_id": "creator_lin",
      "original_verdict": "human",
      "original_confidence": 0.572,
      "appeal_reasoning": "This is a personal diary entry I wrote by hand about my grandmother. Every detail is from my own memory.",
      "new_status": "under_review"
    }
  ]
}
```

---

## Project layout
```
app.py                     Flask API: routes, validation, rate limiting
provenance/
  signals.py               Signal 1 — stylometric (offline, deterministic)
  llm_signal.py            Signal 2 — Groq LLM judge (optional, graceful)
  classifier.py            Fuse signals → verdict + confidence
  labels.py                The three transparency-label variants
  store.py                 Audit log + content status + appeals (file-backed)
test_confidence.py         Offline calibration harness (evidence)
planning.md                Architecture diagram + design rationale
data/                      audit.jsonl + content.json (created at runtime)
```

## Why I chose this approach

I picked these two signals because they're good at different things and they
fail in different ways. The writing-style signal (the "stylometric" one above)
is fast, free, and I can
explain exactly why it gave a score — but it only looks at the surface, so it
can't tell the difference between a plain human and an AI. The LLM signal
actually reads the meaning and catches things the style signal misses, but it
can be confidently wrong, it costs money, and it can go down. Using both means
neither one gets to decide on its own, and when they disagree I treat that as a
reason to be *less* sure, not more.

For the confidence score, the most important decision was figuring out what the
number should *mean* before I wrote any math. I decided 0 should mean "I really
can't tell" and a higher number should mean "both signals point the same way."
I also made it harder for the system to call something AI than to call it human,
because labeling a real person's writing as AI is the worst mistake this kind of
system can make.

## Known limitations (honest)

Perfect AI detection isn't possible, so I didn't try to build a perfect
classifier — I tried to build one that's honest about not being sure and gives
creators a way to push back.

The clearest case my system would get wrong is **short, repetitive poetry with
simple words.** My writing-style signal partly works by measuring how much
sentence length varies (people usually jump around, AI tends to be more even)
and how varied the vocabulary is. A poem that repeats a short line on purpose —
something like *"rain, rain, the grey, the grey"* — has almost no variation in
either, so the style signal reads it as AI-ish even though a person wrote it.
The LLM signal can sometimes tell it's a real poetic choice, and when the two
signals disagree the system drops to "uncertain" instead of accusing. But this
is still a weak spot I know about, which is part of why the appeal path matters.

Other things it handles poorly: text that's been edited by both a human and an
AI (it genuinely sits in the middle), and very formal human writing like legal
or technical prose, which is naturally uniform and can look AI-ish to the style
signal.

## If I were really deploying this

A few things I'd change for a real platform:
- The LLM signal isn't calibrated — when it says 0.8 that doesn't really mean
  "80% chance." I'd test it against a big set of known human and AI writing and
  adjust before trusting the number.
- I'd move storage from JSON files to a real database.
- I'd add login so only the actual creator can appeal their own work, instead of
  anyone who has the content id.

## Spec reflection

Writing `planning.md` before coding helped me most in one specific way: I decided
what the confidence number should mean *before* I wrote the formula. That kept me
from just printing whatever number happened to come out and calling it
confidence.

Where my implementation diverged from the spec: my first plan said an "AI"
verdict needed a confidence of at least 0.55. When I actually tested it in
Milestone 4, nothing was ever getting labeled AI — even an obvious ChatGPT
paragraph came out "uncertain." It turned out that, with the way I calculate
confidence, the score literally can't reach 0.55 at the point where text first
counts as AI, so that rule was impossible to satisfy. I lowered the bar to 0.30
and added a couple of other safety checks instead. So the spec had the right
goal but one number was wrong, and testing is what caught it.

## How I used AI on this project

I used an AI assistant while building this. Two specific times:

1. **Confidence scoring.** I asked it to help write the logic that combines the
   two signals into a score and picks a label. The first version looked fine but
   had the bug I described above — clearly-AI text still came out "uncertain." I
   tested it with obvious examples, saw the problem, and traced it to the
   confidence bar being set too high to ever trigger. I had it lower the
   threshold and add a rule that the system never accuses based on the style
   signal alone. So I directed the work, but I'm the one who caught the bug by
   actually testing it.

2. **Label wording.** I had it draft the three labels first. The early versions
   were a little flat and didn't make it clear this is only an estimate. I
   revised them so every label says it's automated, never states the origin as a
   fact, and points the creator to the appeal — because the whole point of my
   project is not falsely accusing a real writer. I also changed the confidence
   from a bare percentage to a word plus a percentage ("moderate confidence —
   60%") so it doesn't read as falsely exact to a normal reader.
