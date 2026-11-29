"""A bounded verification decision, never a claim of requirement completion."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any


def _finished_at(row: dict[str, Any]) -> float | None:
    try:
        stamp = datetime.fromisoformat(str(row.get("finished_at") or "").replace("Z", "+00:00"))
        return (stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)).timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def build_finish_check(review: dict[str, Any]) -> dict[str, Any]:
    checks = [row for row in review.get("verifications", []) if isinstance(row, dict)]
    exact = [row for row in checks if row.get("exact_state")]
    snapshot = review.get("snapshot") or {}
    # Only default-project or named checks can supersede a previous result. Arguments
    # are not stored, so two targeted runs may have tested different things.
    latest: dict[tuple[str, str], dict[str, Any]] = {}
    for index, row in enumerate(sorted(exact, key=lambda r: (_finished_at(r) or 0, r.get("status") == "failed"))):
        key = (str(row.get("runner") or ""), str(row.get("scope") or "unknown"))
        if row.get("scope") not in {"project_default", "named_check"} or _finished_at(row) is None:
            key = (key[0], f"{key[1]}:{index}")
        latest[key] = row
    current = list(latest.values())
    if snapshot.get("evidence_available") is False:
        status, title = "unavailable", "Evidence unavailable"
        detail = "The Git range cannot be read. Restore access and refresh this review."
    elif review.get("current_state_matches") is not True:
        status, title = "changed", "Checkout changed since this review"
        detail = "Review the current checkout before relying on earlier checks."
    elif any(row.get("status") == "failed" for row in current):
        status, title = "failed", "A recorded check failed"
        detail = "A check for this exact code state failed. Review its result before finishing."
    elif any(row.get("status") in {"incomplete", "result unknown"} for row in current):
        status, title = "pending", "Check result unavailable"
        detail = "A recorded check is incomplete or has no known result. Confirm how it ended."
    elif any(row.get("status") == "passed" for row in current):
        status, title = "recorded", "Passing check recorded"
        detail = "A check passed for this code state. Its scope does not prove requirement coverage."
    elif checks:
        status, title = "stale", "No matching check for this code state"
        detail = "Earlier check evidence does not match this Git state. This does not prove that you skipped testing."
    else:
        status, title = "missing", "No check recorded"
        detail = "AIWatcher has no check evidence for this review. Testing may have happened outside its view."
    signature = {"snapshot": snapshot, "checks": checks, "status": status, "current": review.get("finish_state")}
    key = "finish-check:" + hashlib.sha256(json.dumps(signature, sort_keys=True, default=str).encode()).hexdigest()
    request = "\n".join([
        "Review the current checkout before calling this work done.",
        f"Observed gap: {title}. {detail}",
        f"Reviewed commit: {snapshot.get('head_sha') or 'unknown'}.",
        "Confirm the current branch and code state; do not reset or overwrite work.",
        "Inspect the changes, choose relevant checks, and report their scope and results.",
        "Record checks with aiwatcher run -- <check command> if available.",
        "Report anything left untested. A passing command does not prove every requirement.",
    ])
    return {"status": status, "title": title, "detail": detail,
            "needs_attention": status != "recorded", "key": key,
            "request": request, "checks": current,
            "path_note": "Paths below belong to the review range, not a reconstructed diff since the last check."}
