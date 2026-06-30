"""
Provenance Guard — Flask API.

Endpoints
  POST /submit   classify a piece of content; returns verdict, confidence,
                 transparency label, and the new content_id.
  POST /appeal   contest a classification; logs the appeal and flips the
                 content to "under_review".
  GET  /content/<id>   inspect the current status of one piece.
  GET  /log      structured audit log (newest last).
  GET  /health   liveness probe (not rate-limited).

Rate limiting is provided by Flask-Limiter. See README for the chosen limits
and the reasoning behind each number.
"""

from __future__ import annotations

import os

from dotenv import load_dotenv
from flask import Flask, jsonify, request
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address

from provenance import classifier, labels, store

load_dotenv()

app = Flask(__name__)

# Identify a caller by API creator id if supplied, else by source IP. This
# means rate limits track the *creator*, not just the network address.
def _rate_key() -> str:
    return request.headers.get("X-Creator-Id") or get_remote_address()


limiter = Limiter(
    key_func=_rate_key,
    app=app,
    default_limits=["240 per hour"],  # global backstop across all endpoints
    storage_uri="memory://",
)


@app.post("/submit")
@limiter.limit("10 per minute;120 per day")
def submit():
    data = request.get_json(silent=True) or {}
    # Accept either "content" or "text" as the body field name.
    text = (data.get("content") or data.get("text") or "").strip()
    creator_id = data.get("creator_id") or _rate_key()

    if not text:
        return jsonify({"error": "Field 'content' (or 'text') is required and must be non-empty."}), 400
    if len(text) < 40:
        return jsonify({
            "error": "Content too short to analyze reliably. Provide at least 40 characters."
        }), 422

    result = classifier.classify(text)
    label = labels.build_label(result["verdict"], result["confidence"])
    content_id = store.record_decision(text, result, label, creator_id)

    return jsonify({
        "content_id": content_id,
        "verdict": result["verdict"],
        "confidence": result["confidence"],
        "combined_p_ai": result["combined_p_ai"],
        "degraded_mode": result["degraded_mode"],
        "signals": result["signals"],
        "label": label,
        "status": "classified",
        "appeal_hint": f"Disagree? POST /appeal with content_id={content_id} and your reasoning.",
    }), 200


@app.post("/appeal")
@limiter.limit("20 per hour")
def appeal():
    data = request.get_json(silent=True) or {}
    content_id = (data.get("content_id") or "").strip()
    # Accept either "reasoning" or "creator_reasoning" as the field name.
    reasoning = (data.get("reasoning") or data.get("creator_reasoning") or "").strip()

    if not content_id:
        return jsonify({"error": "Field 'content_id' is required."}), 400
    if len(reasoning) < 10:
        return jsonify({
            "error": "Field 'reasoning' (or 'creator_reasoning') is required (tell us why you believe the verdict is wrong)."
        }), 422

    record = store.record_appeal(content_id, reasoning)
    if record is None:
        return jsonify({"error": f"No content found with id '{content_id}'."}), 404

    return jsonify({
        "content_id": content_id,
        "status": record["status"],
        "message": "Your appeal was logged. This content is now under human review.",
        "original_verdict": record["verdict"],
        "original_confidence": record["confidence"],
    }), 200


@app.get("/content/<content_id>")
def content(content_id: str):
    record = store.get_content(content_id)
    if record is None:
        return jsonify({"error": f"No content found with id '{content_id}'."}), 404
    return jsonify(record), 200


@app.get("/log")
def log():
    limit = request.args.get("limit", type=int)
    return jsonify({"entries": store.read_audit_log(limit=limit)}), 200


@app.get("/health")
@limiter.exempt
def health():
    return jsonify({"status": "ok"}), 200


@app.errorhandler(429)
def ratelimit_handler(e):
    return jsonify({
        "error": "Rate limit exceeded.",
        "detail": str(e.description),
        "hint": "Creative submission is not a high-frequency action; please slow down.",
    }), 429


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="127.0.0.1", port=port, debug=True)
