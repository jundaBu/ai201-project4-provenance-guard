"""
Signal 1 — Stylometric analysis (deterministic, offline, explainable).

This signal looks at *how* the text is written rather than *what* it means.
It combines three independent sub-features, each of which captures a known
statistical fingerprint of machine-generated prose:

  1. Burstiness        — humans vary sentence length a lot (a 3-word line next
                         to a 40-word line); LLMs tend to produce uniform,
                         medium-length sentences. Low variance -> more AI-like.
  2. Lexical diversity — the type/token ratio. Very low diversity (lots of
                         repeated words) reads as templated/AI; extremely high
                         diversity is also slightly AI-like (thesaurus effect),
                         so genuine human writing sits in a comfortable middle.
  3. AI-phrase markers — a curated list of words/phrases that modern chat models
                         over-use ("delve", "tapestry", "it's important to
                         note", "navigating the", ...). Each hit nudges the
                         score up.

Each sub-feature returns a value in [0, 1] expressing "how AI-like" it looks.
We then average them into a single P(AI) for this signal, and return the
sub-scores so the result is fully auditable.
"""

from __future__ import annotations

import math
import re
from statistics import pstdev

# Phrases / words disproportionately common in LLM output. Lower-cased; matched
# as substrings (word-boundary for single words) so morphology is forgiving.
AI_MARKER_PHRASES = [
    "delve", "tapestry", "navigating the", "in the realm of", "realm of",
    "it's important to note", "it is important to note", "moreover",
    "furthermore", "in conclusion", "a testament to", "ever-evolving",
    "ever-changing", "underscores", "underscore the", "leverage",
    "in today's world", "in today's fast-paced", "plays a crucial role",
    "plays a vital role", "rich tapestry", "multifaceted", "holistic",
    "at the end of the day", "when it comes to", "a myriad of",
    "it's worth noting", "seamless", "robust", "elevate", "embark",
    "foster a", "fostering", "paradigm", "synergy",
]

_SENTENCE_SPLIT = re.compile(r"[.!?]+(?:\s+|$)")
_WORD = re.compile(r"[A-Za-z']+")


def _logistic(x: float, midpoint: float, steepness: float) -> float:
    """Squash a raw metric into [0, 1] with a smooth S-curve."""
    return 1.0 / (1.0 + math.exp(-steepness * (x - midpoint)))


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_SPLIT.split(text) if s.strip()]


def _words(text: str) -> list[str]:
    return _WORD.findall(text.lower())


def _burstiness_score(sentences: list[str]) -> float:
    """
    Standard deviation of sentence length (in words). Humans are 'bursty'
    (high stdev); LLMs are uniform (low stdev). We invert it: low variance
    -> high AI-likeness.
    """
    if len(sentences) < 2:
        return 0.5  # not enough signal -> stay neutral
    lengths = [len(_words(s)) for s in sentences]
    spread = pstdev(lengths)
    # spread ~0-3 words is very uniform (AI-like); ~8+ is very human.
    # Map a *low* spread to a high AI score, so invert around midpoint 6.
    return 1.0 - _logistic(spread, midpoint=6.0, steepness=0.45)


def _lexical_diversity_score(words: list[str]) -> float:
    """
    Type/token ratio. Human writing tends to sit ~0.45-0.65 for short pieces.
    We treat distance from a comfortable human band as AI-likeness, with a
    floor so we never punish ordinary variety. Returns [0, 1].
    """
    if len(words) < 15:
        return 0.5  # too short to judge -> neutral
    ttr = len(set(words)) / len(words)
    # Comfortable human range: 0.45 - 0.70. Outside that, more AI-like.
    if 0.45 <= ttr <= 0.70:
        return 0.30
    # Distance outside the band, scaled.
    dist = min(abs(ttr - 0.45), abs(ttr - 0.70))
    return min(1.0, 0.30 + dist * 2.5)


def _marker_score(text: str) -> tuple[float, list[str]]:
    """Fraction of marker phrases present, squashed. Returns (score, hits)."""
    lowered = text.lower()
    hits = []
    for phrase in AI_MARKER_PHRASES:
        if " " in phrase:
            if phrase in lowered:
                hits.append(phrase)
        else:
            if re.search(rf"\b{re.escape(phrase)}\b", lowered):
                hits.append(phrase)
    # 0 hits -> 0.15, each hit adds, saturating. 3+ distinct markers is strong.
    score = _logistic(len(hits), midpoint=2.0, steepness=1.1)
    return score, hits


def analyze(text: str) -> dict:
    """
    Run the stylometric signal.

    Returns a dict with:
      p_ai      float in [0,1]  — this signal's probability the text is AI
      available bool            — always True (no external dependency)
      features  dict            — sub-scores + raw stats for the audit log
    """
    sentences = _sentences(text)
    words = _words(text)

    burst = _burstiness_score(sentences)
    diversity = _lexical_diversity_score(words)
    marker, marker_hits = _marker_score(text)

    # Weighted blend of the three sub-signals.
    p_ai = 0.40 * burst + 0.25 * diversity + 0.35 * marker

    return {
        "name": "stylometric",
        "p_ai": round(p_ai, 3),
        "available": True,
        "features": {
            "sentence_count": len(sentences),
            "word_count": len(words),
            "burstiness_score": round(burst, 3),
            "lexical_diversity_score": round(diversity, 3),
            "marker_score": round(marker, 3),
            "marker_hits": marker_hits,
        },
    }
