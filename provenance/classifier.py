"""
Classifier — fuse the signals into a verdict + a meaningful confidence score.

This is the heart of Provenance Guard. Two design commitments drive every
number below:

  1. Confidence must encode uncertainty, not just a label.
     We define:
         direction_strength = how far the combined P(AI) sits from 0.5 (the
                              "I have no idea" point), rescaled to [0, 1].
         agreement_factor   = how much the two signals agree (1.0 = identical,
                              0.0 = maximally opposed).
         confidence = direction_strength * agreement_factor
     So a piece where both signals scream "AI" lands near 0.95, while a piece
     where the stylometric signal says human and the LLM says AI gets pulled
     down toward the UNCERTAIN band even if the average looks decisive. A 0.51
     and a 0.95 therefore produce genuinely different labels.

  2. False positives (calling a human's work AI) are worse than false
     negatives, so the asymmetry is encoded in FOUR places:
       a) the P(AI) bar to *declare* AI (≥0.65, 0.15 above neutral) is higher
          than the bar to clear as human (≤0.40, 0.10 below neutral), so the
          "uncertain" zone is wider on the AI side;
       b) the confidence floor for an AI verdict (0.30) is higher than for a
          human verdict (0.25);
       c) a disagreement guard forces "uncertain" when the signals conflict; and
       d) in degraded (single-signal) mode we never issue an "ai" verdict.
     When in doubt we either say "human" or "uncertain", never "AI".
"""

from __future__ import annotations

from . import llm_signal, signals

# --- Tunable thresholds (documented in README) ------------------------------
LLM_WEIGHT = 0.60          # LLM judge is the stronger semantic signal...
STYLOMETRIC_WEIGHT = 0.40  # ...but stylometrics anchor it and run offline.

# The verdict is driven by where combined_p_ai lands. The band is ASYMMETRIC
# around 0.5: you must be clearly high (≥0.65, i.e. 0.15 above neutral) to be
# called AI, but only mildly low (≤0.40, i.e. 0.10 below neutral) to be cleared
# as human. So the "uncertain" zone is wider on the AI side — it takes more
# evidence to accuse a creator than to clear one.
AI_PROB_THRESHOLD = 0.65     # combined_p_ai must reach this to consider "ai"
HUMAN_PROB_THRESHOLD = 0.40  # combined_p_ai at/below this leans "human"

# Minimum confidence (achievable at the thresholds above) to actually issue a
# verdict — guards against labelling on a knife's-edge. Slightly higher for AI.
AI_CONFIDENCE_FLOOR = 0.30
HUMAN_CONFIDENCE_FLOOR = 0.25

# If the two signals fundamentally conflict (e.g. stylometrics says AI but the
# LLM says human), their average is meaningless — we refuse to guess.
MAX_DISAGREEMENT = 0.40

# When only the offline signal is available we cannot be as sure, so we cap
# confidence to stay honest — AND we never issue an AI accusation on a single
# surface-statistics signal (see verdict logic below).
DEGRADED_CONFIDENCE_CAP = 0.60


def classify(text: str, model: str | None = None) -> dict:
    """
    Run all signals, fuse them, and return a structured attribution result.
    """
    stylo = signals.analyze(text)
    llm = llm_signal.analyze(text, model=model)

    used = [stylo]
    if llm["available"]:
        used.append(llm)

    # --- Combine probabilities --------------------------------------------
    if llm["available"]:
        combined = (
            LLM_WEIGHT * llm["p_ai"] + STYLOMETRIC_WEIGHT * stylo["p_ai"]
        )
        disagreement = abs(llm["p_ai"] - stylo["p_ai"])
        degraded = False
    else:
        combined = stylo["p_ai"]
        disagreement = 0.0  # single signal can't disagree with itself
        degraded = True

    # --- Confidence -------------------------------------------------------
    direction_strength = abs(combined - 0.5) * 2.0       # [0, 1]
    agreement_factor = 1.0 - disagreement                 # [0, 1]
    confidence = direction_strength * agreement_factor
    if degraded:
        confidence = min(confidence, DEGRADED_CONFIDENCE_CAP)
    confidence = round(max(0.0, min(1.0, confidence)), 3)

    # --- Verdict (asymmetric, false-positive averse) ----------------------
    # Order matters: the disagreement guard and the degraded-mode rule both
    # bias toward "uncertain"/away from accusing a human.
    if disagreement >= MAX_DISAGREEMENT:
        # Signals fundamentally conflict — their average can't be trusted.
        verdict = "uncertain"
    elif (
        combined >= AI_PROB_THRESHOLD
        and confidence >= AI_CONFIDENCE_FLOOR
        and not degraded  # never accuse on surface statistics alone
    ):
        verdict = "ai"
    elif combined <= HUMAN_PROB_THRESHOLD and confidence >= HUMAN_CONFIDENCE_FLOOR:
        verdict = "human"
    else:
        verdict = "uncertain"

    return {
        "verdict": verdict,                       # "ai" | "human" | "uncertain"
        "combined_p_ai": round(combined, 3),
        "confidence": confidence,
        "degraded_mode": degraded,
        "signals": _summarize_signals(stylo, llm),
        "signal_names": [s["name"] for s in used],
    }


def _summarize_signals(stylo: dict, llm: dict) -> list[dict]:
    """Compact, auditable per-signal record for the response and the log."""
    out = [
        {
            "name": "stylometric",
            "p_ai": stylo["p_ai"],
            "available": True,
            "detail": stylo["features"],
        }
    ]
    if llm["available"]:
        out.append({
            "name": "llm_judge",
            "p_ai": llm["p_ai"],
            "available": True,
            "detail": {"model": llm["model"], "reasoning": llm["reasoning"]},
        })
    else:
        out.append({
            "name": "llm_judge",
            "p_ai": None,
            "available": False,
            "detail": {"error": llm["error"]},
        })
    return out
