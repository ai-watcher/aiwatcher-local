"""Transient, local code evidence. Never persists source or calls a model.

Python relationships come from parsed imports, not filename guesses. Other
languages receive a file outline until a parser is available. No runtime-flow
or task-completion claim is made from a static import.
"""
from __future__ import annotations

import ast
from pathlib import Path
import re

from .delivery_review import _run_git
from .outcome_evidence import verification_git_fingerprint

MAX_FILES = 40
MAX_BYTES = 1_000_000


def _git(repo, args):
    result = _run_git(repo, args)
    if result is None or result.returncode:
        raise ValueError("Git evidence could not be read")
    return result.stdout


def _python(text):
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return {}, [], False
    symbols = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            symbols[node.name] = ast.dump(node, include_attributes=False)
    imports = [node for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))]
    return symbols, imports, True


def build_code_evidence(repo, review):
    snapshot = review.get("snapshot") or {}
    if review.get("current_state_matches") is not True:
        return {"available": False, "reason": "Refresh this review to inspect current code."}
    before_state = verification_git_fingerprint(repo)
    head = snapshot.get("head_sha")
    if before_state.get("head") != head or before_state.get("dirty_fingerprint") != snapshot.get("dirty_fingerprint"):
        return {"available": False, "reason": "Code changed. Refresh this review."}
    local = (review.get("event") or {}).get("kind") == "explicit_review"
    base = snapshot.get("base_sha") or head
    try:
        # Local review combines branch changes, staged edits, and unstaged edits.
        args = ["diff", "--no-ext-diff", "--name-only", "-z", base]
        if not local:
            args.append(head)
        paths = _git(repo, args).split("\0")
        if local:
            paths += _git(repo, ["ls-files", "--others", "--exclude-standard", "-z"]).split("\0")
        paths = sorted(set(filter(None, paths)))
        rows, parsed = [], {}
        root = Path(repo).resolve()
        for path in paths[:MAX_FILES]:
            row = {"path": path, "symbols": [], "status": "changed", "analysis": "File outline only"}
            rows.append(row)
            # Do not inspect secrets, symlinks, binary files, or arbitrary untracked data.
            target = root / path
            if target.is_symlink() or root not in target.resolve().parents:
                row["analysis"] = "Link omitted"
                continue
            if target.suffix != ".py" or re.search(r"(^|/)(\.?env|secrets?|credentials?)([./_-]|$)", path, re.I):
                continue
            sizes = [_run_git(repo, ["cat-file", "-s", f"{base}:{path}"])]
            if not local:
                sizes.append(_run_git(repo, ["cat-file", "-s", f"{head}:{path}"]))
            if any(size and size.returncode == 0 and int(size.stdout.strip()) > MAX_BYTES for size in sizes):
                row["analysis"] = "Large file omitted"
                continue
            old_result = _run_git(repo, ["show", f"{base}:{path}"])
            old = old_result.stdout if old_result and old_result.returncode == 0 else ""
            if len(old.encode("utf-8", "surrogateescape")) > MAX_BYTES:
                row["analysis"] = "Large file omitted"
                continue
            if local:
                if target.exists() and target.stat().st_size > MAX_BYTES:
                    row["analysis"] = "Large file omitted"
                    continue
                new = target.read_text(encoding="utf-8") if target.exists() else ""
            else:
                new_result = _run_git(repo, ["show", f"{head}:{path}"])
                new = new_result.stdout if new_result and new_result.returncode == 0 else ""
            if len(new.encode("utf-8")) > MAX_BYTES:
                row["analysis"] = "Large file omitted"
                continue
            old_symbols, _, old_ok = _python(old)
            new_symbols, imports, new_ok = _python(new)
            if not old_ok or not new_ok:
                row["analysis"] = "Python parse unavailable"
                continue
            row["status"] = "added" if not old else "removed" if not new else "changed"
            row["analysis"] = "Parsed Python definitions"
            row["symbols"] = [{"name": name, "status": "added" if name not in old_symbols else "removed" if name not in new_symbols else "changed"}
                              for name in sorted(old_symbols.keys() | new_symbols.keys())
                              if old_symbols.get(name) != new_symbols.get(name)]
            row["symbols_omitted"] = max(0, len(row["symbols"]) - 16)
            row["symbols"] = row["symbols"][:16]
            parsed[path] = imports
        modules = {p.removesuffix(".py").replace("/", ".").removesuffix(".__init__"): p for p in parsed}
        links = set()
        for path, imports in parsed.items():
            if re.search(r"(^|/)(tests?|__tests__)/|(^|/)test_", path):
                continue
            package = path.split("/")[:-1]
            for node in imports:
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                else:
                    prefix = package[:len(package) - node.level + 1] if node.level else []
                    module = ".".join(prefix + ([node.module] if node.module else []))
                    names = [module] + [f"{module}.{alias.name}" for alias in node.names]
                for name in names:
                    if name in modules and modules[name] != path and not re.search(r"(^|/)tests?/", modules[name]):
                        links.add((path, modules[name]))
        if before_state != verification_git_fingerprint(repo):
            return {"available": False, "reason": "Code changed during analysis. Refresh this review."}
        return {"available": True, "scope": "Branch + working edits" if local else "Committed range",
                "base": base, "files": rows, "total": len(paths), "partial": len(paths) > MAX_FILES,
                "links": [{"from": a, "to": b} for a, b in sorted(links)],
                "limitation": "Python imports and changed definitions only. Imports are not runtime flow. Other languages show file outlines. Task intent still needs author review."}
    except (OSError, ValueError, UnicodeError):
        return {"available": False, "reason": "Code evidence could not be read. Refresh or check checkout access."}
