"""
Calibration harness — evidence that the confidence score is meaningful.

Two parts:

  A) OFFLINE (always runs, deterministic) — stylometric signal only. Because the
     LLM is absent this is "degraded mode", which lets us assert the safety rule
     that the system NEVER accuses a creator of using AI on surface statistics
     alone.  Run:  python test_confidence.py

  B) LIVE (runs only if GROQ_API_KEY is set) — the four deliberately-chosen
     Milestone-4 inputs (clearly AI / clearly human / two borderline) through
     the full two-signal pipeline, printing each signal's score so you can see
     where the two signals agree and disagree.

These are calibration claims about our own scoring behaviour, not accuracy
claims about real-world detection (perfect AI detection is unsolved).
"""

import os

from dotenv import load_dotenv

from provenance import classifier, labels

# --- Part A fixtures (offline, deterministic) -------------------------------
AI_LIKE = (
    "In today's fast-paced world, it is important to note that creativity plays "
    "a crucial role in our lives. Moreover, art is a rich tapestry that "
    "underscores the human experience. Furthermore, as we delve into the realm "
    "of expression, we must navigate the ever-evolving landscape. In conclusion, "
    "fostering a holistic and robust approach is a testament to our progress."
)
HUMAN_LIKE = (
    "Rain. Again. My grandmother used to say it meant the sky was busy. I never "
    "understood that until last Tuesday, when the bus was late and a man in a "
    "yellow coat hummed something off-key, and somehow the whole grey street "
    "felt like it was holding its breath. I bought two oranges. One was bad."
)
BORDERLINE = (
    "The workshop starts at nine and runs until lunch. We will cover the basics "
    "of composition and then practice with a few short exercises. Bring a "
    "notebook and something to write with. Coffee will be available in the hall."
)

# --- Part B fixtures (live, the Milestone-4 inputs) -------------------------
LIVE_CASES = [
    ("Clearly AI", "ai",
     "Artificial intelligence represents a transformative paradigm shift in "
     "modern society. It is important to note that while the benefits of AI are "
     "numerous, it is equally essential to consider the ethical implications. "
     "Furthermore, stakeholders across various sectors must collaborate to "
     "ensure responsible deployment."),
    ("Clearly human", "human",
     "ok so i finally tried that new ramen place downtown and honestly? "
     "underwhelming. the broth was fine but they put WAY too much sodium in it "
     "and i was thirsty for like three hours after. my friend got the spicy "
     "version and said it was better. probably won't go back unless someone "
     "drags me there"),
    ("Borderline: formal human", "uncertain",
     "The relationship between monetary policy and asset price inflation has "
     "been extensively studied in the literature. Central banks face a "
     "fundamental tension between their mandate for price stability and the "
     "unintended consequences of prolonged low interest rates on equity and "
     "real estate valuations."),
    ("Borderline: lightly-edited AI", "uncertain",
     "I've been thinking a lot about remote work lately. There are genuine "
     "tradeoffs — flexibility and no commute on one side, isolation and blurred "
     "work-life boundaries on the other. Studies show productivity varies "
     "widely by individual and role type."),
]


def show(name: str, text: str) -> dict:
    r = classifier.classify(text)
    lab = labels.build_label(r["verdict"], r["confidence"])
    sig = {s["name"]: s["p_ai"] for s in r["signals"]}
    print(f"\n=== {name} ===")
    print(f"  stylometric p_ai : {sig['stylometric']}")
    print(f"  llm_judge   p_ai : {sig['llm_judge']}")
    print(f"  combined_p_ai    : {r['combined_p_ai']}")
    print(f"  verdict          : {r['verdict']}")
    print(f"  confidence       : {r['confidence']}")
    print(f"  label            : {lab['title']}")
    return r


def offline_calibration() -> None:
    print("########## PART A — offline (degraded, stylometric only) ##########")
    ai = show("AI-like (formulaic)", AI_LIKE)
    human = show("Human-like (idiosyncratic)", HUMAN_LIKE)
    border = show("Borderline (plain)", BORDERLINE)

    print("\n--- calibration assertions ---")
    assert ai["combined_p_ai"] > human["combined_p_ai"], "ordering failed"
    print("OK  AI-like scores higher P(AI) than human-like")

    confs = [ai["confidence"], human["confidence"], border["confidence"]]
    spread = max(confs) - min(confs)
    assert spread > 0.2, f"confidence spread too narrow ({spread})"
    print(f"OK  confidence varies meaningfully across cases (spread={spread:.2f})")

    assert border["verdict"] != "ai", "false-positive guard failed"
    print("OK  borderline text is never auto-labelled 'ai'")

    # Safety rule: with no LLM, we are in degraded mode and must never accuse.
    assert ai["degraded_mode"] and ai["verdict"] != "ai", \
        "degraded mode must never issue an 'ai' verdict"
    print("OK  degraded mode never accuses on surface statistics alone")
    print("\nPart A checks passed.")


def live_calibration() -> None:
    print("\n########## PART B — live two-signal pipeline (Milestone-4 inputs) ##########")
    results = []
    for name, expected, text in LIVE_CASES:
        r = show(f"{name} (expect: {expected})", text)
        results.append((expected, r))

    print("\n--- ordering assertion ---")
    by_expected = {e: r["combined_p_ai"] for e, r in results}
    assert by_expected["ai"] > by_expected["human"], "AI should outscore human"
    print("OK  clearly-AI combined_p_ai > clearly-human combined_p_ai")
    print("(verdicts above are produced live and may shift slightly run-to-run;)"
          "\n(the design target is ai / human / uncertain / uncertain.)")


def main() -> None:
    offline_calibration()
    load_dotenv(os.path.join(os.getcwd(), ".env"))
    if os.environ.get("GROQ_API_KEY"):
        live_calibration()
    else:
        print("\n(Skipping Part B — set GROQ_API_KEY to run the live 4-input calibration.)")


if __name__ == "__main__":
    main()
