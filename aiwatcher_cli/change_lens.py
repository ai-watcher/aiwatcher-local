"""Portable, deterministic change briefs built only from observed evidence.

Maps contain parsed Python imports, not inferred runtime behavior.
No model calls, remote writes, or source-body storage are required.
"""
from __future__ import annotations

import re
from typing import Any


def _md(value: object) -> str:
    # Keep filenames/subjects inert in Markdown, HTML, and fenced exports.
    text = " ".join(str(value or "").split())[:300]
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return re.sub(r"([\\`*_{}\[\]()#!|~])", r"\\\1", text)


def build_change_lens(review: dict[str, Any]) -> dict[str, Any]:
    snapshot = review.get("snapshot") or {}
    event = review.get("event") or {}
    if snapshot.get("evidence_available") is False:
        return {"title": "Change Lens", "status": "Stored checkpoint", "available": False,
                "reason": "The original Git range is unavailable. Stored counts are historical; files, behavior, and test coverage cannot be reviewed here.",
                "nodes": [], "edges": [], "focus": [], "areas": [], "subjects": [],
                "mermaid": "", "markdown": "", "export_available": False}
    code = review.get("code_evidence") or {}
    paths = [str(p) for p in snapshot.get("changed_files", []) if isinstance(p, str)]
    shown = len(paths)
    total = int(snapshot.get("changed_file_count_total") or snapshot.get("changed_file_count") or shown)
    commits = int(snapshot.get("commit_count_total") or len(snapshot.get("commit_shas") or []))
    partial = snapshot.get("files_complete") is False or snapshot.get("commits_complete") is False
    current = review.get("current_state_matches") is True
    status = "Observed delivery" if event.get("status") == "confirmed" else "Local milestone"
    decision = review.get("review_decision") or {}
    if decision.get("status") == "confirmed":
        approval = review.get("approval") or {}
        exact_decision = bool(decision.get("evidence_hash")) and decision.get("evidence_hash") == approval.get("evidence_hash")
        checkpoint = "Checkpoint confirmed" if review.get("approval_valid") and current and exact_decision else "Checkpoint confirmation stale"
    elif decision.get("status") == "declined":
        checkpoint = "Checkpoint declined"
    else:
        checkpoint = "Checkpoint not confirmed"
    if code.get("available"):
        lens = _code_lens(review, code)
        lens["checkpoint_label"] = checkpoint
        return lens
    return {"title": "Change Lens", "status": status, "available": True,
            "export_available": False, "nodes": [], "edges": [], "mermaid": "",
            "markdown": "", "focus": [], "areas": [], "subjects": [],
            "limitation": "Refresh the checkout to inspect current code evidence.",
            "partial": partial, "current": current, "file_count": total,
            "commit_count": commits, "checkpoint_label": checkpoint}


def _code_lens(review, code):
    files = code["files"]
    ids = {row["path"]: f"f{index}" for index, row in enumerate(files)}
    links = code["links"]
    linked = {edge[key] for edge in links for key in ("from", "to")}
    nodes = [{"id": ids[path], "label": re.sub(r"[^A-Za-z0-9/._-]", "", path)} for path in ids if path in linked]
    edges = [[ids[edge["from"]], ids[edge["to"]]] for edge in links]
    mermaid = ("flowchart LR\n" + "\n".join(f'    {n["id"]}["{n["label"]}"]' for n in nodes)
               + "\n" + "\n".join(f"    {a} -->|imports| {b}" for a, b in edges)) if edges else ""
    gap = review.get("finish_check") or {}
    title = (review.get("objective") or {}).get("text") or "Review the changed code"
    focus = [{"title": "Check the intended outcome", "detail": "Compare the changed definitions below with your task. Static code evidence does not establish behavior."},
             {"title": gap.get("title", "Check verification"), "detail": gap.get("detail", "No matching checks recorded.")}]
    lines = ["## Change Lens", "", _md(title), "", f"Scope: {_md(code['scope'])}; base {_md(code['base'][:12])}.",
             "Current checkout matches review: yes", "", "### What changed", ""]
    for row in files:
        names = ", ".join(f"{s['name']} ({s['status']})" for s in row["symbols"])
        lines.append(f"- **{_md(row['path'])}**: {_md(names or row['analysis'])}")
        if row.get("symbols_omitted"):
            lines.append(f"  - {row['symbols_omitted']} additional changed definitions omitted.")
    if code["partial"]:
        lines.append(f"- {code['total'] - len(files)} additional files omitted. Inspect the full diff.")
    if mermaid:
        lines += ["", "### Imports between changed Python modules", "", "```mermaid", mermaid, "```"]
    lines += ["", code["limitation"], "", "### Review focus", ""]
    lines += [f"- **{_md(item['title'])}:** {_md(item['detail'])}" for item in focus]
    lines += ["", "Prepared from local code. Not an approval or proof of task completion."]
    return {"title": title, "status": code["scope"], "available": True, "export_available": True,
            "nodes": nodes, "edges": edges, "mermaid": mermaid, "markdown": "\n".join(lines),
            "files": files, "links": links, "focus": focus, "areas": [], "subjects": [],
            "limitation": code["limitation"], "partial": code["partial"], "current": True,
            "file_count": code["total"], "commit_count": len((review.get("snapshot") or {}).get("commit_shas") or []),
            "checkpoint_label": "Review code and check scope before confirming"}
