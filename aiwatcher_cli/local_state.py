"""Private local state for AIWatcher interventions and outcomes."""

from __future__ import annotations

import contextlib
import hashlib
import secrets
import json
import os
import re
import sys
import tempfile
import threading
import time
import uuid
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .processes import pid_is_running

if os.name == "nt":
    import msvcrt
else:
    import fcntl


STATE_VERSION = 4
VALID_OUTCOMES = {"useful", "rework", "abandoned"}

AI_ASSIST_MODES = {"off", "local", "cloud"}
AI_ASSIST_PROVIDERS = {
    "none",
    "auto",
    "ollama",
    "lmstudio",
    "llama_cpp",
    "openai_compatible",
    "openai",
    "anthropic",
}
AI_ASSIST_SOURCE_ACCESS = {"metadata_only", "prompt_opt_in", "source_opt_in"}
AI_ASSIST_WORKFLOWS = {
    "fresh_start",
    "prompt_plan",
    "optimize_cleanup",
    "ask_aiwatcher",
    "session_summary",
    "receipt_explanation",
}
AI_ASSIST_KEY_PROVIDERS = {"openai", "anthropic", "openai_compatible"}
AI_ASSIST_PROVIDER_CHECK_STATUSES = {"untested", "verified", "failed"}
DEFAULT_AI_ASSIST_WORKFLOWS = ["fresh_start", "prompt_plan", "optimize_cleanup", "ask_aiwatcher"]
LEGACY_DEFAULT_AI_ASSIST_WORKFLOWS = ["fresh_start", "prompt_plan", "optimize_cleanup"]

FINISHED_SESSION_NOTICE_MODES = {"badge_only", "expanded"}
COMPANION_MOTION_MODES = {"quiet", "standard", "expressive"}


def default_delivery_tracking_settings() -> dict[str, Any]:
    return {
        "enabled": False,
        "enabled_at": None,
    }


def _normalize_delivery_tracking_settings(value: Any) -> dict[str, Any]:
    settings = default_delivery_tracking_settings()
    if not isinstance(value, dict):
        return settings
    settings["enabled"] = _safe_bool(value.get("enabled"), False)
    enabled_at = value.get("enabled_at")
    settings["enabled_at"] = str(enabled_at)[:80] if enabled_at else None
    return settings


def default_companion_preferences() -> dict[str, Any]:
    return {
        "blocked_sessions": True,
        "fresh_start_context": True,
        "finished_sessions": "badge_only",
        "batch_finished_sessions": True,
        "motion_mode": "standard",
    }


def _safe_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return default
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "on"}:
            return True
        if normalized in {"0", "false", "no", "off"}:
            return False
        return default
    return bool(value)


def _normalize_companion_preferences(value: Any) -> dict[str, Any]:
    prefs = default_companion_preferences()
    if not isinstance(value, dict):
        return prefs
    if "blocked_sessions" in value:
        prefs["blocked_sessions"] = _safe_bool(value.get("blocked_sessions"), prefs["blocked_sessions"])
    if "fresh_start_context" in value:
        prefs["fresh_start_context"] = _safe_bool(value.get("fresh_start_context"), prefs["fresh_start_context"])
    mode = str(value.get("finished_sessions") or prefs["finished_sessions"]).strip().lower()
    prefs["finished_sessions"] = mode if mode in FINISHED_SESSION_NOTICE_MODES else "badge_only"
    if "batch_finished_sessions" in value:
        prefs["batch_finished_sessions"] = _safe_bool(value.get("batch_finished_sessions"), prefs["batch_finished_sessions"])
    motion_mode = str(value.get("motion_mode") or prefs["motion_mode"]).strip().lower()
    prefs["motion_mode"] = motion_mode if motion_mode in COMPANION_MOTION_MODES else "standard"
    return prefs


def default_ai_assist_config() -> dict[str, Any]:
    return {
        "mode": "off",
        "provider": "none",
        "model": None,
        "base_url": None,
        "max_daily_usd": 0.25,
        "source_access": "metadata_only",
        "require_confirmation": True,
        "auto_compose_fresh_start": False,
        "enabled_workflows": list(DEFAULT_AI_ASSIST_WORKFLOWS),
        "api_keys": {},
        "provider_checks": {},
    }


def _safe_float(value: Any, default: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    # json.loads accepts a bare NaN, which passes "< 0", survives min(), and
    # then breaks the browser's JSON.parse of every summary that carries it.
    if not math.isfinite(number) or number < 0:
        return default
    return round(min(number, 100.0), 4)


def _normalize_ai_assist_config(value: Any) -> dict[str, Any]:
    config = default_ai_assist_config()
    if not isinstance(value, dict):
        return config
    mode = str(value.get("mode") or config["mode"]).strip().lower()
    provider = str(value.get("provider") or config["provider"]).strip().lower()
    source_access = str(value.get("source_access") or config["source_access"]).strip().lower()
    config["mode"] = mode if mode in AI_ASSIST_MODES else "off"
    config["provider"] = provider if provider in AI_ASSIST_PROVIDERS else "none"
    if config["mode"] == "off":
        config["provider"] = "none"
    if config["mode"] == "local" and config["provider"] in {"openai", "anthropic"}:
        config["provider"] = "auto"
    if config["mode"] == "cloud" and config["provider"] in {"ollama", "lmstudio", "llama_cpp"}:
        config["provider"] = "auto"
    model = value.get("model")
    config["model"] = str(model).strip()[:120] if isinstance(model, str) and model.strip() else None
    base_url = value.get("base_url")
    config["base_url"] = str(base_url).strip()[:500] if isinstance(base_url, str) and base_url.strip() else None
    api_keys = value.get("api_keys")
    if isinstance(api_keys, dict):
        clean_keys: dict[str, str] = {}
        for key_provider, secret in api_keys.items():
            provider_name = str(key_provider).strip().lower()
            if provider_name not in AI_ASSIST_KEY_PROVIDERS:
                continue
            secret_value = str(secret).strip() if isinstance(secret, str) else ""
            if secret_value:
                clean_keys[provider_name] = secret_value[:5000]
        config["api_keys"] = clean_keys
    provider_checks = value.get("provider_checks")
    if isinstance(provider_checks, dict):
        clean_checks: dict[str, dict[str, str]] = {}
        for check_provider, check in provider_checks.items():
            provider_name = str(check_provider).strip().lower()
            if provider_name not in AI_ASSIST_KEY_PROVIDERS or not isinstance(check, dict):
                continue
            status = str(check.get("status") or "").strip().lower()
            if status not in AI_ASSIST_PROVIDER_CHECK_STATUSES:
                continue
            clean_checks[provider_name] = {
                "status": status,
                "checked_at": str(check.get("checked_at") or "").strip()[:80],
                "message": str(check.get("message") or "").strip()[:240],
                "code": str(check.get("code") or "").strip()[:40],
            }
        config["provider_checks"] = clean_checks
    config["max_daily_usd"] = _safe_float(value.get("max_daily_usd"), float(config["max_daily_usd"]))
    config["source_access"] = source_access if source_access in AI_ASSIST_SOURCE_ACCESS else "metadata_only"
    config["require_confirmation"] = bool(value.get("require_confirmation", True))
    config["auto_compose_fresh_start"] = bool(value.get("auto_compose_fresh_start", False))
    workflows = value.get("enabled_workflows")
    if isinstance(workflows, list):
        normalized = [str(item).strip().lower() for item in workflows]
        valid_workflows = [item for item in normalized if item in AI_ASSIST_WORKFLOWS]
        if valid_workflows == LEGACY_DEFAULT_AI_ASSIST_WORKFLOWS:
            valid_workflows = list(DEFAULT_AI_ASSIST_WORKFLOWS)
        config["enabled_workflows"] = valid_workflows
    return config

# How long an issued brief/capsule token remains redeemable. Short enough to
# limit the window a leaked local-state.json could be replayed in, long
# enough to cover copy-paste into a fresh session.
BRIEF_TOKEN_TTL_SECONDS = 900

# Private: guards this process's own threads only. Every hook invocation is
# a separate OS process though, so this alone does not prevent two
# concurrent processes from racing a read-modify-write on local-state.json
# and silently dropping one side's update. Deliberately not exported/reused
# directly by any record_*/recent_*/get_* function -- _locked_state() below
# is the only supported way to guard a read-modify-write of local state.
# Leading underscore is load-bearing: nothing outside this module (and
# nothing else in this module) should reach for this lock on its own.
_STATE_LOCK = threading.RLock()
_AI_ASSIST_CLOUD_LOCK = threading.Lock()
LOCK_TIMEOUT_SECONDS = 10
LOCK_POLL_SECONDS = 0.05


class StateLockTimeout(OSError):
    """Another AIWatcher process held the local-state lock too long.

    Deliberately a subclass of OSError, for the same reason as
    StateReadError above: hook write paths in cli.py already catch OSError
    around record_*() calls so a slow/stuck lock skips recording instead of
    blocking or crashing the user's prompt, with no cli.py changes needed.
    """


class StateReadError(OSError):
    """local-state.json exists but could not be read (not a corrupt-JSON case).

    Deliberately a subclass of OSError: callers up the stack (especially
    hook write paths in cli.py) already catch OSError around record_*()
    calls to avoid blocking the user's AI flow, so this propagates through
    those existing handlers without each one needing a new except clause.
    Distinct from corrupt/malformed JSON, which _load() recovers from by
    quarantining the bad file and starting fresh -- a real read failure
    (permissions, I/O error) must NOT be treated the same way, since doing
    so would let a subsequent _save() silently overwrite a ledger that was
    never actually read.
    """


def _lock_path() -> Path:
    return state_path().parent / ".local-state.lock"


def _ai_assist_cloud_lock_path() -> Path:
    return state_path().parent / ".ai-assist-cloud-call.lock"


def _acquire_file_lock(handle) -> None:
    # Both branches poll a non-blocking lock attempt against a deadline.
    # fcntl.flock's blocking mode (LOCK_EX with no LOCK_NB) has no timeout
    # at all, so a stuck holder would wedge every other AIWatcher process --
    # including a prompt-gate hook -- forever instead of failing safe.
    if os.name == "nt":
        deadline = time.monotonic() + LOCK_TIMEOUT_SECONDS
        while True:
            try:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except OSError:
                if time.monotonic() >= deadline:
                    raise StateLockTimeout(
                        "Timed out waiting for another AIWatcher process to release local-state.json."
                    )
                time.sleep(LOCK_POLL_SECONDS)
    else:
        deadline = time.monotonic() + LOCK_TIMEOUT_SECONDS
        while True:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise StateLockTimeout(
                        "Timed out waiting for another AIWatcher process to release local-state.json."
                    )
                time.sleep(LOCK_POLL_SECONDS)


def _release_file_lock(handle) -> None:
    if os.name == "nt":
        try:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
    else:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def acquire_ai_assist_cloud_call_lock():
    """Claim the one cloud-call slot shared by threads and UI processes.

    Returns an opaque file handle when acquired and None when another call is
    active. Lock-file existence alone is harmless; the OS releases the lock if
    a process exits.
    """
    if not _AI_ASSIST_CLOUD_LOCK.acquire(blocking=False):
        return None
    handle = None
    try:
        lock_path = _ai_assist_cloud_lock_path()
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(lock_path, "a+b")
        if handle.seek(0, os.SEEK_END) == 0:
            handle.write(b"\0")
            handle.flush()
        try:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (BlockingIOError, OSError):
            handle.close()
            _AI_ASSIST_CLOUD_LOCK.release()
            return None
        return handle
    except Exception:
        if handle is not None:
            handle.close()
        _AI_ASSIST_CLOUD_LOCK.release()
        raise


def release_ai_assist_cloud_call_lock(handle) -> None:
    if handle is None:
        return
    try:
        _release_file_lock(handle)
    finally:
        handle.close()
        _AI_ASSIST_CLOUD_LOCK.release()


@contextlib.contextmanager
def _cross_process_lock():
    lock_path = _lock_path()
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+b") as handle:
        if handle.seek(0, os.SEEK_END) == 0:
            handle.write(b"\0")
            handle.flush()
        _acquire_file_lock(handle)
        try:
            yield
        finally:
            _release_file_lock(handle)


@contextlib.contextmanager
def _locked_state():
    """Hold both the in-process thread lock and a cross-process file lock.

    Every AIWatcher command (hook invocations especially) runs as its own
    fresh OS process, so guarding local-state.json with only a
    threading.Lock lets two concurrent processes interleave a
    read-modify-write and silently clobber each other's append. This
    combined lock makes read-modify-write of local-state.json atomic across
    processes, not just threads.
    """
    with _STATE_LOCK, _cross_process_lock():
        yield


def state_path() -> Path:
    override = os.environ.get("AIWATCHER_STATE_FILE")
    if override:
        return Path(override).expanduser()
    home = Path(os.environ.get("AIWATCHER_HOME", Path.home() / ".aiwatcher")).expanduser()
    return home / "local-state.json"


def _ui_server_path() -> Path:
    path = state_path()
    name = "ui-server.json" if path.name == "local-state.json" else f"{path.stem}-ui-server.json"
    return path.with_name(name)


def _write_ui_server(server: dict[str, Any]) -> None:
    path = _ui_server_path()
    parent_existed = path.parent.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = ""
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=path.parent,
            prefix=".ui-server-",
            suffix=".tmp",
            delete=False,
        ) as handle:
            json.dump(server, handle)
            handle.write("\n")
            temp_path = handle.name
        os.replace(temp_path, path)
        if os.name != "nt":
            if not parent_existed:
                os.chmod(path.parent, 0o700)
            os.chmod(path, 0o600)
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.unlink(temp_path)
            except OSError:
                pass


def _empty_state() -> dict[str, Any]:
    return {
        "version": STATE_VERSION,
        # Installation-local key for opaque repository/worktree identifiers.
        # It never leaves this private 0600 state file.
        "identity_secret": None,
        "interventions": [],
        "outcomes": [],
        "hook_events": [],
        "evidence_snapshots": [],
        "commit_receipts": [],
        "verification_receipts": [],
        "delivery_events": [],
        "work_receipts": [],
        "decisions": [],
        "baselines": {},
        "survival_summary": {},
        "command_decisions": [],
        "command_gate_allowlist": [],
        "brief_tokens": [],
        "watch_notifications": [],
        "handoff_decisions": [],
        "optimize_decisions": [],
        "improve_decisions": [],
        # Commits the user has checked on the "work not in main" card. Keyed by
        # sha, which never changes, so a resolution is permanent by construction.
        "unlanded_resolutions": [],
        "companion_skips": [],
        "compact_nudges": [],
        # What each compaction did to the requests after it
        # (compaction_outcomes). Token counts only, no text or paths.
        "compaction_outcomes": [],
        "ambient_interventions": [],
        "sent_notification_keys": [],
        "active_prompt_gate": None,
        "active_command_gate": None,
        "active_command_gates": [],
        # Second Opinion spends the user's own money on their own key, so
        # consent is per project and the spend ledger is what the monthly cap
        # is enforced against.
        "analyst_consent": {},
        # Whether the analyst may open files in this project. Off unless asked
        # for, and separate from consent: agreeing to pay for a second opinion
        # is not agreeing to let it read your source.
        "analyst_contents": {},
        "analyst_runs": [],
        # When the first-run screen was dismissed. One timestamp, not a flag:
        # "never seen" and "seen on install day" are different facts, and a
        # bare boolean cannot tell a fresh machine from a long-dismissed one.
        "first_run_dismissed_at": None,
        "ui_server": None,
        "watcher_heartbeat": None,
        # One record per session, latest wins: {session_id: {at, tool, kind}}.
        # A dict rather than a log because only the most recent signal can
        # still be true, and a per-session log would grow without ever being
        # read past its head.
        "session_waiting": {},
        "delivery_tracking": default_delivery_tracking_settings(),
        "companion_preferences": default_companion_preferences(),
        "ai_assist": default_ai_assist_config(),
        "ai_assist_runs": [],
        "ai_assist_cache": {},
    }


def _quarantine_corrupt_state(path: Path) -> None:
    """Move an unparseable state file aside instead of discarding it.

    Called only for malformed JSON / wrong top-level type, never for a
    real read failure -- see StateReadError.
    """
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    backup_path = path.with_name(f"local-state.corrupt-{timestamp}.json")
    try:
        path.replace(backup_path)
    except OSError as exc:
        print(
            f"Warning: AIWatcher could not back up corrupt state file {path}: {exc}",
            file=sys.stderr,
        )
        return
    print(
        f"Warning: AIWatcher local state at {path} was unreadable and has been "
        f"backed up to {backup_path}. Starting from a fresh, empty state.",
        file=sys.stderr,
    )


def _load() -> dict[str, Any]:
    path = state_path()
    try:
        with path.open("r", encoding="utf-8") as handle:
            text = handle.read()
    except FileNotFoundError:
        return _empty_state()
    except OSError as exc:
        # A real read failure (permissions, I/O error, etc). Never silently
        # return empty state here: doing so would let a later _save() call
        # overwrite a ledger this process never actually managed to read.
        raise StateReadError(f"Could not read AIWatcher state at {path}: {exc}") from exc

    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        _quarantine_corrupt_state(path)
        return _empty_state()

    if not isinstance(data, dict):
        _quarantine_corrupt_state(path)
        return _empty_state()

    data.setdefault("version", STATE_VERSION)
    data.setdefault("identity_secret", None)
    data.setdefault("interventions", [])
    data.setdefault("outcomes", [])
    data.setdefault("hook_events", [])
    data.setdefault("evidence_snapshots", [])
    data.setdefault("commit_receipts", [])
    data.setdefault("verification_receipts", [])
    data.setdefault("delivery_events", [])
    data.setdefault("work_receipts", [])
    data.setdefault("decisions", [])
    data.setdefault("baselines", {})
    data.setdefault("survival_summary", {})
    data.setdefault("command_decisions", [])
    data.setdefault("command_gate_allowlist", [])
    data.setdefault("brief_tokens", [])
    data.setdefault("watch_notifications", [])
    data.setdefault("handoff_decisions", [])
    data.setdefault("optimize_decisions", [])
    data.setdefault("improve_decisions", [])
    data.setdefault("unlanded_resolutions", [])
    data.setdefault("companion_skips", [])
    data.setdefault("compact_nudges", [])
    data.setdefault("compaction_outcomes", [])
    data.setdefault("ambient_interventions", [])
    data.setdefault("sent_notification_keys", [])
    data.setdefault("active_prompt_gate", None)
    data.setdefault("active_command_gate", None)
    data.setdefault("active_command_gates", [])
    data.setdefault("ui_server", None)
    data.setdefault("watcher_heartbeat", None)
    data.setdefault("session_waiting", {})
    data["delivery_tracking"] = _normalize_delivery_tracking_settings(data.get("delivery_tracking"))
    data["companion_preferences"] = _normalize_companion_preferences(data.get("companion_preferences"))
    data["ai_assist"] = _normalize_ai_assist_config(data.get("ai_assist"))
    data.setdefault("ai_assist_runs", [])
    data.setdefault("ai_assist_cache", {})
    data.setdefault("first_run_dismissed_at", None)
    return data


def _save(data: dict[str, Any]) -> None:
    path = state_path()
    parent_existed = path.parent.exists()
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = ""
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            dir=path.parent,
            prefix=".local-state-",
            suffix=".tmp",
            delete=False,
        ) as handle:
            json.dump(data, handle, indent=2)
            handle.write("\n")
            temp_path = handle.name
        os.replace(temp_path, path)
        if os.name != "nt":
            if not parent_existed:
                os.chmod(path.parent, 0o700)
            os.chmod(path, 0o600)
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.unlink(temp_path)
            except OSError:
                pass


def get_or_create_identity_secret() -> bytes:
    """Return the installation-local key used to obscure filesystem identity."""
    with _locked_state():
        data = _load()
        value = data.get("identity_secret")
        try:
            secret = bytes.fromhex(value) if isinstance(value, str) else b""
        except ValueError:
            secret = b""
        if len(secret) != 32:
            value = secrets.token_hex(32)
            secret = bytes.fromhex(value)
            data["identity_secret"] = value
            data["version"] = STATE_VERSION
            _save(data)
    return secret


def hash_prompt(prompt: str) -> str:
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()


def _safe_impact(impact: dict[str, Any] | None) -> dict[str, Any] | None:
    if not impact:
        return None
    safe: dict[str, Any] = {}
    for key in ("available", "confidence", "basis", "sample_count", "history_span_days"):
        value = impact.get(key)
        if isinstance(value, (str, int, float, bool)) or value is None:
            safe[key] = value
    for key in ("original", "safer", "savings"):
        value = impact.get(key)
        if isinstance(value, dict):
            safe[key] = {
                metric: numbers
                for metric, numbers in value.items()
                if metric in {"tokens", "model_calls", "tool_calls", "api_value_usd"}
                and isinstance(numbers, list)
                and all(isinstance(number, (int, float)) for number in numbers)
            }
    return safe


PROMPT_MODIFIED_DECISIONS = frozenset({"brief_accepted", "brief_edited", "auto_brief_headless", "context_added"})
# The decisions where what actually ran differs from the raw original prompt --
# an explicit safer brief (brief_accepted/brief_edited), an automatic one when
# no interactive gate was available (auto_brief_headless), or S-03's silent
# medium-risk guardrail context (context_added). Excludes allowed_original
# (nothing changed), cancelled (nothing ran), and blocked/auto_block_headless
# (stopped entirely, not modified).


def record_intervention(
    *,
    tool: str,
    cwd: str,
    risk: str,
    score: int,
    findings: list[str],
    original_prompt: str,
    suggested_prompt: str,
    decision: str,
    selected_prompt: str | None,
    estimated_impact: dict[str, Any] | None = None,
    selected_risk: str | None = None,
    selected_score: int | None = None,
    session_id: str | None = None,
) -> str:
    from .git_identity import resolve_git_identity

    identity = resolve_git_identity(cwd)
    with _locked_state():
        data = _load()
        intervention_id = str(uuid.uuid4())
        data["interventions"].append({
            "id": intervention_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "phase": "plan",
            "intervention_type": "prompt_preflight",
            "tool": tool,
            "cwd": cwd,
            "repository_id": identity.repository_id if identity else None,
            "checkout_id": identity.checkout_id if identity else None,
            "identity_source": identity.identity_source if identity else None,
            "risk": risk,
            "score": score,
            "selected_risk": selected_risk,
            "selected_score": selected_score,
            "risk_points_reduced": max(0, score - selected_score) if selected_score is not None else None,
            "findings": list(findings),
            "original_prompt_hash": hash_prompt(original_prompt),
            "suggested_prompt_hash": hash_prompt(suggested_prompt),
            "selected_prompt_hash": hash_prompt(selected_prompt) if selected_prompt else None,
            "decision": decision,
            "predicted_impact": _safe_impact(estimated_impact),
            # A hook-provided session_id (see _extract_session_meta in cli.py) is
            # ground truth from the tool itself. Anything left None here still
            # gets a best-effort retroactive match from
            # correlate.link_recent_interventions_to_sessions() -- see its
            # `if intervention.get("session_id"): continue` guard, which skips
            # interventions that already have a real id instead of overwriting them.
            "session_id": session_id,
        })
        _save(data)
    return intervention_id


def record_hook_event(
    *,
    tool: str,
    cwd: str,
    event: str,
    prompt_found: bool,
    risk: str | None = None,
    score: int | None = None,
    error: str | None = None,
    session_id: str | None = None,
    surface: str | None = None,
) -> None:
    with _locked_state():
        data = _load()
        data["hook_events"].append({
            "created_at": datetime.now(timezone.utc).isoformat(),
            "tool": tool,
            "cwd": cwd,
            "event": event,
            "prompt_found": prompt_found,
            "risk": risk,
            "score": score,
            "error": error,
            "session_id": session_id,
            "surface": surface,
        })
        data["hook_events"] = data["hook_events"][-50:]
        _save(data)


# A signal older than this is not evidence of anything: the session was closed,
# the machine slept, or the reader was never running. Pruned on write so the
# store cannot grow on a machine where nothing reads it.
WAITING_SIGNAL_TTL_SECONDS = 24 * 3600
MAX_WAITING_SIGNALS = 200


def record_session_waiting(
    *,
    session_id: str,
    tool: str,
    kind: str,
    cwd: str | None = None,
    wants: str | None = None,
) -> None:
    """Note that a session asked for the developer's attention.

    Called from a hook the tool runs when it needs permission or has been left
    waiting for input. Deliberately stores no message text: what a session is
    asking for can quote a file path, a command, or a prompt, and this product's
    claim is that prompt content is analyzed locally and not persisted. `kind` is
    a classification of that message, not the message.
    """
    now = datetime.now(timezone.utc)
    with _locked_state():
        data = _load()
        waiting = data.get("session_waiting")
        if not isinstance(waiting, dict):
            waiting = {}
        fresh: dict[str, Any] = {}
        for key, value in waiting.items():
            if not isinstance(value, dict):
                continue
            stamp = _parse_waiting_stamp(value.get("at"))
            if stamp and (now - stamp).total_seconds() <= WAITING_SIGNAL_TTL_SECONDS:
                fresh[key] = value
        fresh[session_id] = {
            "at": now.isoformat(),
            "tool": tool,
            "kind": kind,
            "cwd": cwd,
            # A closed-vocabulary phrase from the hook's classifier ("run
            # Bash", "edit files", ...), never message text -- the same
            # privacy contract as `kind`.
            "wants": wants or "",
        }
        if len(fresh) > MAX_WAITING_SIGNALS:
            fresh = dict(
                sorted(
                    fresh.items(),
                    key=lambda item: str(item[1].get("at") or ""),
                    reverse=True,
                )[:MAX_WAITING_SIGNALS]
            )
        data["session_waiting"] = fresh
        _save(data)


def _parse_waiting_stamp(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def session_waiting_signals() -> dict[str, dict[str, Any]]:
    """Latest attention signal per session, newest value only.

    Returns an empty mapping rather than raising when the store cannot be read:
    a reader that cannot see the signals should report nothing waiting, never
    take down the surface that was going to display them.
    """
    try:
        data = _load()
    except (StateReadError, OSError):
        return {}
    waiting = data.get("session_waiting")
    if not isinstance(waiting, dict):
        return {}
    return {
        str(key): value
        for key, value in waiting.items()
        if isinstance(value, dict) and value.get("at")
    }


def record_active_prompt_gate(
    *,
    gate_id: str,
    tool: str,
    cwd: str,
    risk: str,
    score: int,
    url: str,
    expires_at: datetime,
    session_id: str | None = None,
    workflow_mode: str | None = None,
    workflow_label: str | None = None,
    workflow_reward: str | None = None,
) -> None:
    with _locked_state():
        data = _load()
        data["active_prompt_gate"] = {
            "id": gate_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "expires_at": expires_at.astimezone(timezone.utc).isoformat(),
            "tool": tool,
            "cwd": cwd,
            "risk": risk,
            "score": score,
            "url": url,
            "session_id": session_id,
            "workflow_mode": workflow_mode,
            "workflow_label": workflow_label,
            "workflow_reward": workflow_reward,
            "companion_seen_at": None,
        }
        _save(data)


def clear_active_prompt_gate(gate_id: str | None = None) -> None:
    with _locked_state():
        data = _load()
        gate = data.get("active_prompt_gate")
        if not isinstance(gate, dict):
            data["active_prompt_gate"] = None
            _save(data)
            return
        if gate_id is not None and gate.get("id") != gate_id:
            return
        data["active_prompt_gate"] = None
        _save(data)


def active_prompt_gate() -> dict[str, Any] | None:
    with _locked_state():
        data = _load()
        gate = data.get("active_prompt_gate")
        if not isinstance(gate, dict):
            return None
        try:
            expires_at = datetime.fromisoformat(str(gate.get("expires_at")))
        except ValueError:
            expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at.astimezone(timezone.utc) < datetime.now(timezone.utc):
            data["active_prompt_gate"] = None
            _save(data)
            return None
        return dict(gate)


def mark_active_prompt_gate_seen(gate_id: str) -> None:
    with _locked_state():
        data = _load()
        gate = data.get("active_prompt_gate")
        if not isinstance(gate, dict) or gate.get("id") != gate_id:
            return
        if gate.get("companion_seen_at"):
            return
        gate["companion_seen_at"] = datetime.now(timezone.utc).isoformat()
        data["active_prompt_gate"] = gate
        _save(data)


def active_prompt_gate_seen(gate_id: str) -> bool:
    gate = active_prompt_gate()
    return bool(isinstance(gate, dict) and gate.get("id") == gate_id and gate.get("companion_seen_at"))


def _active_gate_expires_at(gate: dict[str, Any]) -> datetime | None:
    try:
        expires_at = datetime.fromisoformat(str(gate.get("expires_at")))
    except (TypeError, ValueError):
        return None
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return expires_at.astimezone(timezone.utc)


def _fresh_command_gates(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Return unexpired command gates, including the legacy single-slot field."""
    now = datetime.now(timezone.utc)
    by_id: dict[str, dict[str, Any]] = {}
    raw_gates = data.get("active_command_gates")
    if isinstance(raw_gates, list):
        for item in raw_gates:
            if isinstance(item, dict):
                gate = dict(item)
                gate_id = str(gate.get("id") or "")
                expires_at = _active_gate_expires_at(gate)
                if gate_id and expires_at and expires_at >= now:
                    by_id[gate_id] = gate
    legacy = data.get("active_command_gate")
    if isinstance(legacy, dict):
        gate = dict(legacy)
        gate_id = str(gate.get("id") or "")
        expires_at = _active_gate_expires_at(gate)
        if gate_id and expires_at and expires_at >= now:
            by_id.setdefault(gate_id, gate)
    gates = list(by_id.values())
    gates.sort(key=lambda gate: str(gate.get("created_at") or gate.get("expires_at") or ""))
    return gates


def _sync_command_gates(data: dict[str, Any], gates: list[dict[str, Any]]) -> None:
    data["active_command_gates"] = gates
    data["active_command_gate"] = gates[0] if gates else None


def record_active_command_gate(
    *,
    gate_id: str,
    tool: str,
    command_preview: str,
    pattern_id: str,
    reason: str,
    url: str,
    expires_at: datetime,
) -> None:
    with _locked_state():
        data = _load()
        gates = [
            gate for gate in _fresh_command_gates(data)
            if str(gate.get("id") or "") != gate_id
        ]
        gates.append({
            "id": gate_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "expires_at": expires_at.astimezone(timezone.utc).isoformat(),
            "tool": tool,
            "command_preview": command_preview.strip()[:500],
            "pattern_id": pattern_id.strip()[:120],
            "reason": reason.strip()[:500],
            "url": url,
            "companion_seen_at": None,
        })
        gates.sort(key=lambda gate: str(gate.get("created_at") or gate.get("expires_at") or ""))
        _sync_command_gates(data, gates[:20])
        _save(data)


def clear_active_command_gate(gate_id: str | None = None) -> None:
    with _locked_state():
        data = _load()
        gates = _fresh_command_gates(data)
        if gate_id is None:
            if not gates and not data.get("active_command_gate") and not data.get("active_command_gates"):
                return
            _sync_command_gates(data, [])
            _save(data)
            return
        kept = [gate for gate in gates if str(gate.get("id") or "") != gate_id]
        if len(kept) == len(gates):
            _sync_command_gates(data, gates)
            return
        _sync_command_gates(data, kept)
        _save(data)


def active_command_gate() -> dict[str, Any] | None:
    with _locked_state():
        data = _load()
        gates = _fresh_command_gates(data)
        if not gates:
            if data.get("active_command_gate") is not None or data.get("active_command_gates"):
                _sync_command_gates(data, [])
                _save(data)
            return None
        if data.get("active_command_gate") != gates[0] or data.get("active_command_gates") != gates:
            _sync_command_gates(data, gates)
            _save(data)
        return dict(gates[0])


def mark_active_command_gate_seen(gate_id: str) -> None:
    with _locked_state():
        data = _load()
        gates = _fresh_command_gates(data)
        changed = False
        for gate in gates:
            if str(gate.get("id") or "") != gate_id:
                continue
            if gate.get("companion_seen_at"):
                _sync_command_gates(data, gates)
                return
            gate["companion_seen_at"] = datetime.now(timezone.utc).isoformat()
            changed = True
            break
        if not changed:
            return
        _sync_command_gates(data, gates)
        _save(data)


def active_command_gate_seen(gate_id: str) -> bool:
    with _locked_state():
        data = _load()
        gates = _fresh_command_gates(data)
        _sync_command_gates(data, gates)
        return any(
            str(gate.get("id") or "") == gate_id and bool(gate.get("companion_seen_at"))
            for gate in gates
        )


def _prune_companion_skips(data: dict[str, Any]) -> None:
    now = datetime.now(timezone.utc)
    kept: list[dict[str, Any]] = []
    for row in data.get("companion_skips", []):
        if not isinstance(row, dict):
            continue
        try:
            expires_at = datetime.fromisoformat(str(row.get("expires_at")))
        except ValueError:
            continue
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at.astimezone(timezone.utc) > now:
            kept.append(row)
    data["companion_skips"] = kept[-50:]


def record_companion_skip(
    *,
    key: str,
    reason: str = "",
    minutes: int = 60,
) -> dict[str, Any]:
    """Quiet a non-blocking Companion attention state without deleting evidence."""
    key = key.strip()[:160]
    if not key:
        raise ValueError("key is required")
    now = datetime.now(timezone.utc)
    record = {
        "id": str(uuid.uuid4()),
        "created_at": now.isoformat(),
        "expires_at": (now + timedelta(minutes=max(1, minutes))).isoformat(),
        "key": key,
        "reason": reason.strip()[:500],
    }
    with _locked_state():
        data = _load()
        _prune_companion_skips(data)
        data["companion_skips"].append(record)
        data["companion_skips"] = data["companion_skips"][-50:]
        _save(data)
    return record


def companion_skip_active(key: str) -> bool:
    key = key.strip()[:160]
    if not key:
        return False
    try:
        with _locked_state():
            data = _load()
            _prune_companion_skips(data)
            active = any(row.get("key") == key for row in data.get("companion_skips", []) if isinstance(row, dict))
            if active:
                _save(data)
            return active
    except OSError:
        return False


MAX_COMPACT_NUDGES_STORED = 100


def record_compact_nudge(
    *,
    session_id: str,
    sha: str,
    dead_tokens: int,
    latest_turn_tokens: int,
    after_estimate: int,
    project_path: str | None = None,
) -> dict[str, Any]:
    """The receipt for a compact-at-boundary nudge, opened when it is first shown.

    Closed later by `update_compact_nudge` with what happened: the user's
    decision (copied, later) and, once the session's context sheds, the
    per-turn figure it actually landed at -- which is the estimate's report
    card. Metadata only: no prompt or source text.
    """
    session_id = session_id.strip()
    sha = sha.strip()
    if not session_id or not sha:
        raise ValueError("session_id and sha are required")
    record = {
        "id": str(uuid.uuid4()),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "session_id": session_id,
        "sha": sha,
        "project_path": project_path.strip()[:1000] if isinstance(project_path, str) else None,
        "dead_tokens": int(dead_tokens),
        "latest_turn_tokens": int(latest_turn_tokens),
        "after_estimate": int(after_estimate),
        "decision": None,
        "decided_at": None,
        "action_channel": None,
        # The compaction's own trail in the session log, in the order it is
        # written: the /compact typed, the boundary the tool wrote, then the
        # reply that shows the new size. The click is a note; these are the
        # facts, and they belong to whichever session's log carries them.
        "command_seen_at": None,
        "boundary_seen_at": None,
        "reset_seen_at": None,
        "after_actual": None,
    }
    with _locked_state():
        data = _load()
        # One receipt per session and commit, decided under the lock: the
        # dashboard page and the Companion both poll, and on 2026-09-09 two
        # polls a millisecond apart each found no receipt and each wrote
        # one, leaving an open twin that never closed.
        for row in reversed(data["compact_nudges"]):
            if isinstance(row, dict) and row.get("session_id") == session_id and row.get("sha") == sha:
                return dict(row)
        data["compact_nudges"].append(record)
        data["compact_nudges"] = data["compact_nudges"][-MAX_COMPACT_NUDGES_STORED:]
        _save(data)
    return record


def compact_nudge(session_id: str, sha: str | None = None) -> dict[str, Any] | None:
    """The nudge record for this session and commit; the session's newest when sha is None."""
    try:
        with _locked_state():
            data = _load()
    except OSError:
        return None
    for row in reversed(data.get("compact_nudges", [])):
        if not isinstance(row, dict) or row.get("session_id") != session_id:
            continue
        if sha is None or row.get("sha") == sha:
            return row
    return None


def update_compact_nudge(
    session_id: str,
    sha: str | None = None,
    *,
    decision: str | None = None,
    action_channel: str | None = None,
    after_actual: int | None = None,
    command_seen_at: str | None = None,
    boundary_seen_at: str | None = None,
) -> dict[str, Any] | None:
    with _locked_state():
        data = _load()
        target = None
        for row in reversed(data.get("compact_nudges", [])):
            if isinstance(row, dict) and row.get("session_id") == session_id and (sha is None or row.get("sha") == sha):
                target = row
                break
        if target is None:
            return None
        now = datetime.now(timezone.utc).isoformat()
        if decision is not None:
            target["decision"] = decision
            target["decided_at"] = now
            target["action_channel"] = (action_channel or "dashboard").strip()[:80]
        if command_seen_at is not None:
            target["command_seen_at"] = command_seen_at
        if boundary_seen_at is not None:
            target["boundary_seen_at"] = boundary_seen_at
        if after_actual is not None:
            target["after_actual"] = int(after_actual)
            target["reset_seen_at"] = now
        _save(data)
    return dict(target)


def recent_compact_nudges(limit: int = 20) -> list[dict[str, Any]]:
    try:
        with _locked_state():
            data = _load()
    except OSError:
        return []
    rows = [row for row in data.get("compact_nudges", []) if isinstance(row, dict)]
    return list(reversed(rows[-max(1, limit):]))


MAX_COMPACTION_OUTCOMES_STORED = 500


def upsert_compaction_outcomes(records: list[dict[str, Any]]) -> int:
    """Keep one row per compaction, by id, oldest first.

    A stored row is replaced only when something measured changed, so a poll
    that re-reads a transcript that has not moved writes nothing. Returns the
    number of rows added or replaced.
    """
    changed = 0
    with _locked_state():
        data = _load()
        rows = [row for row in data.get("compaction_outcomes", []) if isinstance(row, dict)]
        index = {row.get("id"): position for position, row in enumerate(rows)}
        for record in records:
            record_id = record.get("id")
            if not isinstance(record_id, str) or not record_id:
                continue
            position = index.get(record_id)
            if position is None:
                index[record_id] = len(rows)
                rows.append(dict(record))
            elif _without_measured_at(rows[position]) != _without_measured_at(record):
                rows[position] = dict(record)
            else:
                continue
            changed += 1
        if changed:
            rows.sort(key=lambda row: str(row.get("boundary_at") or ""))
            data["compaction_outcomes"] = rows[-MAX_COMPACTION_OUTCOMES_STORED:]
            _save(data)
    return changed


def _without_measured_at(row: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in row.items() if key != "measured_at"}


def compaction_outcomes() -> list[dict[str, Any]]:
    try:
        with _locked_state():
            data = _load()
    except OSError:
        return []
    return [row for row in data.get("compaction_outcomes", []) if isinstance(row, dict)]


def _prune_brief_tokens(data: dict[str, Any]) -> None:
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=BRIEF_TOKEN_TTL_SECONDS)
    kept = []
    for row in data.get("brief_tokens", []):
        issued_at = row.get("issued_at") if isinstance(row, dict) else None
        try:
            issued = datetime.fromisoformat(issued_at) if issued_at else None
        except ValueError:
            issued = None
        if issued is not None and issued >= cutoff:
            kept.append(row)
    data["brief_tokens"] = kept


def issue_brief_token(kind: str) -> str:
    """Issue a random, single-use token proving AIWatcher itself generated a brief/capsule.

    Recognizing our own generated text by a static phrase is spoofable by anyone
    who reads this open-source repo. A per-instance token recorded here and
    required by consume_brief_token() cannot be guessed from the source alone.
    """
    token = uuid.uuid4().hex
    try:
        with _locked_state():
            data = _load()
            _prune_brief_tokens(data)
            data["brief_tokens"].append({
                "token": token,
                "kind": kind,
                "issued_at": datetime.now(timezone.utc).isoformat(),
            })
            data["brief_tokens"] = data["brief_tokens"][-200:]
            _save(data)
    except OSError:
        return f"unverified-{token}"
    return token


def consume_brief_token(token: str | None, kind: str) -> bool:
    """Validate and single-use-consume a brief/capsule token.

    Returns False for an unknown, wrong-kind, expired, or already-consumed
    token -- callers must treat that as "not proven to be AIWatcher-generated",
    not as a soft warning.
    """
    if not token:
        return False
    with _locked_state():
        data = _load()
        _prune_brief_tokens(data)
        for index, row in enumerate(data["brief_tokens"]):
            if isinstance(row, dict) and row.get("token") == token and row.get("kind") == kind:
                data["brief_tokens"].pop(index)
                _save(data)
                return True
        _save(data)
    return False


def recent_hook_events(limit: int = 10) -> list[dict[str, Any]]:
    with _locked_state():
        data = _load()
    rows = [row for row in data["hook_events"] if isinstance(row, dict)]
    return list(reversed(rows[-max(1, limit):]))


def record_watch_notification(
    *,
    session_id: str,
    tool: str,
    action: str,
    reason: str,
    sent: bool,
    detail: str,
    url: str | None = None,
) -> None:
    """Record an ambient `watch --notify` firing so it survives the watch process exiting.

    Issue #31 (S-32, Ambient Watch delivery) requires notification/intervention
    metadata to be recorded locally, not just deduped in the watch loop's
    in-memory state.
    """
    with _locked_state():
        data = _load()
        data["watch_notifications"].append({
            "created_at": datetime.now(timezone.utc).isoformat(),
            "session_id": session_id,
            "tool": tool,
            "action": action,
            "reason": reason,
            "sent": sent,
            "detail": detail,
            "url": url,
        })
        data["watch_notifications"] = data["watch_notifications"][-50:]
        _save(data)


def record_ui_server(
    host: str,
    port: int,
    *,
    install_kind: str | None = None,
    source_root: str | None = None,
    version: str | None = None,
    pid: int | None = None,
    cwd: str | None = None,
) -> None:
    """Remember where the local dashboard last actually bound.

    `aiwatcher ui` falls back to the next free port when its default is
    taken, so a notification built in a separate `watch` process can't just
    assume the default port -- it has to look this up instead. The optional
    identity fields let `aiwatcher start` avoid reusing an older dashboard
    launched from a different install path.
    """
    server = {
        "host": host,
        "port": port,
        "started_at": datetime.now(timezone.utc).isoformat(),
    }
    if install_kind:
        server["install_kind"] = install_kind
    if source_root:
        server["source_root"] = source_root
    if version:
        server["version"] = version
    if isinstance(pid, int) and pid > 0:
        server["pid"] = pid
    if cwd:
        server["cwd"] = cwd
    try:
        _write_ui_server(server)
    except OSError:
        pass


def get_ui_server() -> dict[str, Any] | None:
    try:
        server = json.loads(_ui_server_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        server = None
    if isinstance(server, dict) and server.get("port"):
        return server

    try:
        with _locked_state():
            data = _load()
    except OSError:
        return None
    server = data.get("ui_server")
    if not isinstance(server, dict) or not server.get("port"):
        return None
    try:
        _write_ui_server(server)
    except OSError:
        pass
    return server


def record_watcher_heartbeat(
    *,
    pid: int,
    mode: str,
    interval_seconds: int,
    notify: bool,
    overlay: bool,
    install_kind: str | None = None,
    source_root: str | None = None,
) -> None:
    """Record that `aiwatcher watch` is alive.

    This is intentionally just a heartbeat, not a daemon supervisor. The UI can
    use it to show whether ambient Watch is running without starting processes
    behind the user's back.
    """
    try:
        with _locked_state():
            data = _load()
            heartbeat = {
                "pid": int(pid),
                "mode": mode,
                "interval_seconds": int(interval_seconds),
                "notify": bool(notify),
                "overlay": bool(overlay),
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
            if install_kind:
                heartbeat["install_kind"] = str(install_kind)
            if source_root:
                heartbeat["source_root"] = str(source_root)
            data["watcher_heartbeat"] = heartbeat
            _save(data)
    except OSError:
        pass


def get_watcher_status(max_age_seconds: int = 120) -> dict[str, Any]:
    """Return a quiet, honest status for the ambient watch loop."""
    try:
        with _locked_state():
            data = _load()
    except OSError:
        return {
            "running": False,
            "status": "unknown",
            "label": "Watcher status unavailable",
            "detail": "AIWatcher could not read local state.",
        }
    heartbeat = data.get("watcher_heartbeat")
    command = "aiwatcher companion start"
    if not isinstance(heartbeat, dict):
        return {
            "running": False,
            "status": "stopped",
            "label": "Companion stopped",
            "detail": "Start the local companion to surface handoff and outcome nudges while you work.",
            "command": command,
        }
    updated_at = heartbeat.get("updated_at")
    try:
        updated = datetime.fromisoformat(str(updated_at)).astimezone(timezone.utc)
    except (TypeError, ValueError):
        updated = None
    age_seconds = (datetime.now(timezone.utc) - updated).total_seconds() if updated else None
    try:
        interval_seconds = max(2, int(heartbeat.get("interval_seconds") or 0))
    except (TypeError, ValueError):
        interval_seconds = 0
    freshness_seconds = min(
        15 * 60,
        max(max(1, int(max_age_seconds)), max(30, interval_seconds * 2)),
    )
    try:
        pid = int(heartbeat.get("pid") or 0)
    except (TypeError, ValueError):
        pid = 0
    process_alive = pid_is_running(pid)
    fresh = age_seconds is not None and age_seconds <= freshness_seconds
    running = fresh and process_alive
    mode = str(heartbeat.get("mode") or "watch")
    process_label = "Companion" if mode == "companion" else "Watcher"
    status = "running" if running else "stale" if process_alive else "stopped"
    return {
        "running": running,
        "status": status,
        "label": (
            f"{process_label} running"
            if running else f"{process_label} not recently seen"
            if status == "stale" else f"{process_label} stopped"
        ),
        "detail": (
            f"{process_label} is checking local sessions for context pressure and handoff opportunities."
            if running
            else f"The last {process_label.lower()} heartbeat is stale. Restart it to catch new session pressure."
            if status == "stale"
            else f"The recorded {process_label.lower()} process is no longer running. Start it to catch new session pressure."
        ),
        "command": command,
        "updated_at": updated.isoformat() if updated else None,
        "age_seconds": round(age_seconds, 1) if age_seconds is not None else None,
        "pid": pid or None,
        "mode": mode,
        "notify": bool(heartbeat.get("notify")),
        "overlay": bool(heartbeat.get("overlay")),
        "install_kind": str(heartbeat.get("install_kind") or "") or None,
        "source_root": str(heartbeat.get("source_root") or "") or None,
        "interval_seconds": interval_seconds or None,
        "freshness_seconds": freshness_seconds,
    }


def clear_watcher_heartbeat(*, pid: int | None = None) -> None:
    """Clear the watcher heartbeat, optionally only for the matching process."""
    try:
        with _locked_state():
            data = _load()
            heartbeat = data.get("watcher_heartbeat")
            if pid is not None and isinstance(heartbeat, dict) and heartbeat.get("pid") != pid:
                return
            data.pop("watcher_heartbeat", None)
            _save(data)
    except OSError:
        pass


def recent_watch_notifications(limit: int = 10) -> list[dict[str, Any]]:
    try:
        with _locked_state():
            data = _load()
    except OSError:
        return []
    rows = [row for row in data["watch_notifications"] if isinstance(row, dict)]
    return list(reversed(rows[-max(1, limit):]))


VALID_HANDOFF_DECISIONS = {"new_chat", "continue_here", "copy_handoff", "dismissed"}
MAX_HANDOFF_DECISIONS_STORED = 200
MAX_OPTIMIZE_DECISIONS_STORED = 200
MAX_AI_ASSIST_RUNS_STORED = 200
MAX_AI_ASSIST_CACHE_STORED = 100
MAX_AI_ASSIST_CACHE_TEXT_CHARS = 32_000


def record_handoff_decision(
    *,
    session_id: str,
    decision: str,
    reason: str,
    expected_saved_context_tokens: int | None = None,
    action_channel: str | None = None,
    source_project_path: str | None = None,
    source_raw_cwd: str | None = None,
) -> dict[str, Any]:
    """Record a local, privacy-safe Fresh Start companion decision.

    The Fresh Start companion is a Control-phase intervention: AIWatcher suggests
    continuing in a fresh session when context pressure is likely to waste
    turns. Store only metadata and the user's choice, not prompt/source text.
    """
    if decision not in VALID_HANDOFF_DECISIONS:
        raise ValueError(f"decision must be one of: {', '.join(sorted(VALID_HANDOFF_DECISIONS))}")
    if not session_id.strip():
        raise ValueError("session_id is required")
    from .git_identity import identity_for_session

    source_identity = identity_for_session(source_project_path, source_raw_cwd)
    source_conflict = bool(
        source_identity is not None and source_identity.identity_source == "identity_conflict"
    )
    with _locked_state():
        data = _load()
        actionable_fresh_start = decision in {"new_chat", "copy_handoff"}
        record = {
            "id": str(uuid.uuid4()),
            "created_at": datetime.now(timezone.utc).isoformat(),
            "phase": "control",
            "intervention_type": "handoff_bubble",
            "receipt_kind": "fresh_start" if actionable_fresh_start else "handoff_decision",
            "session_id": session_id,
            "source_session_id": session_id,
            "decision": decision,
            "reason": reason.strip()[:500],
            "action_channel": (action_channel or "dashboard").strip()[:80],
            "source_project_path": source_project_path.strip()[:1000] if isinstance(source_project_path, str) else None,
            "source_repository_id": (
                source_identity.repository_id if source_identity and not source_conflict else None
            ),
            "source_checkout_id": (
                source_identity.checkout_id if source_identity and not source_conflict else None
            ),
            "source_identity_source": source_identity.identity_source if source_identity else None,
            "expected_saved_context_tokens": (
                int(expected_saved_context_tokens)
                if isinstance(expected_saved_context_tokens, int) and expected_saved_context_tokens > 0
                else None
            ),
        }
        if actionable_fresh_start:
            record.update({
                "next_session_id": None,
                "next_session_linked_at": None,
                "next_session_correlation": {
                    "status": "waiting",
                    "method": "first_following_local_session",
                    "window_hours": 24,
                    "confidence": None,
                    "reason": "Waiting for a later local session in the same project.",
                },
            })
        data["handoff_decisions"].append(record)
        data["handoff_decisions"] = data["handoff_decisions"][-MAX_HANDOFF_DECISIONS_STORED:]
        _save(data)
    return record


def recent_handoff_decisions(limit: int = 10) -> list[dict[str, Any]]:
    try:
        with _locked_state():
            data = _load()
    except OSError:
        return []
    rows = [row for row in data["handoff_decisions"] if isinstance(row, dict)]
    return list(reversed(rows[-max(1, limit):]))


def handoff_decision_count() -> int:
    """How many Fresh Start receipts are stored, not how many a view shows.

    recent_handoff_decisions() takes a limit and applies no date filter, so a
    surface rendering its rows cannot tell from them whether older receipts
    exist. Returns 0 when local state cannot be read; a caller that already
    holds rows should prefer counting those over trusting a 0 here.
    """
    try:
        with _locked_state():
            data = _load()
    except OSError:
        return 0
    return sum(1 for row in data["handoff_decisions"] if isinstance(row, dict))


def record_optimize_decision(
    *,
    decision: str,
    reason: str,
    project_path: str | None = None,
    evidence: dict[str, Any] | None = None,
    action_channel: str | None = None,
) -> dict[str, Any]:
    """Record a local Optimize Workspace decision without deleting anything.

    Optimize is a Control-phase action for stale forks, completed Fresh Starts,
    old AI worktrees, and orphaned runtimes. The receipt is intentionally
    metadata-only: evidence labels, counts, and paths, never prompt/source text.
    """
    allowed = {"marked_done", "checklist_copied", "skipped", "reviewed"}
    if decision not in allowed:
        raise ValueError(f"decision must be one of: {', '.join(sorted(allowed))}")
    payload = evidence if isinstance(evidence, dict) else {}
    record = {
        "id": str(uuid.uuid4()),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "phase": "control",
        "intervention_type": "optimize_workspace",
        "receipt_kind": "optimize_workspace",
        "decision": decision,
        "reason": reason.strip()[:500],
        "project_path": project_path.strip()[:1000] if isinstance(project_path, str) else None,
        "action_channel": (action_channel or "dashboard").strip()[:80],
        "evidence": payload,
    }
    with _locked_state():
        data = _load()
        data["optimize_decisions"].append(record)
        data["optimize_decisions"] = data["optimize_decisions"][-MAX_OPTIMIZE_DECISIONS_STORED:]
        _save(data)
    return record


def recent_optimize_decisions(limit: int = 10) -> list[dict[str, Any]]:
    try:
        with _locked_state():
            data = _load()
    except OSError:
        return []
    rows = [row for row in data["optimize_decisions"] if isinstance(row, dict)]
    return list(reversed(rows[-max(1, limit):]))


MAX_UNLANDED_RESOLUTIONS_STORED = 500
UNLANDED_RESOLUTIONS = {"resolved", "relanded"}


def record_unlanded_resolution(
    *,
    sha: str,
    decision: str,
    branch: str | None = None,
    reason: str = "",
) -> dict[str, Any]:
    """Record that a commit the "work not in main" card raised has been settled.

    Keyed by commit sha, which is why this one can be permanent where the
    Optimize card's 24-hour receipt could not. That receipt matches on an
    evidence hash built partly from a relative time label and the project's last
    activity, so it stops matching as soon as the clock ticks or anyone works in
    the project. A sha never changes. "I looked at this commit and it is fine"
    stays true, and new work on the same branch arrives as a different sha and
    is raised on its own.
    """
    if decision not in UNLANDED_RESOLUTIONS:
        raise ValueError(f"decision must be one of: {', '.join(sorted(UNLANDED_RESOLUTIONS))}")
    key = str(sha).strip().lower()
    if not (7 <= len(key) <= 40) or any(c not in "0123456789abcdef" for c in key):
        raise ValueError("sha must be 7-40 hex characters")
    record = {
        "sha": key,
        "decision": decision,
        "branch": branch.strip()[:200] if isinstance(branch, str) else None,
        "reason": reason.strip()[:500],
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    with _locked_state():
        data = _load()
        rows = [row for row in data["unlanded_resolutions"]
                if isinstance(row, dict) and row.get("sha") != key]
        rows.append(record)
        data["unlanded_resolutions"] = rows[-MAX_UNLANDED_RESOLUTIONS_STORED:]
        _save(data)
    return record


def unlanded_resolutions() -> dict[str, dict[str, Any]]:
    """Settled commits, keyed by sha."""
    try:
        with _locked_state():
            data = _load()
    except OSError:
        return {}
    return {
        str(row["sha"]): row
        for row in data.get("unlanded_resolutions", [])
        if isinstance(row, dict) and row.get("sha")
    }


def clear_unlanded_resolution(sha: str) -> bool:
    """Undo one resolution, so the commit can be raised again."""
    key = str(sha).strip().lower()
    with _locked_state():
        data = _load()
        rows = [row for row in data["unlanded_resolutions"]
                if isinstance(row, dict) and row.get("sha") != key]
        removed = len(rows) != len(data["unlanded_resolutions"])
        data["unlanded_resolutions"] = rows
        _save(data)
    return removed


def record_improve_decision(key: str, decision: str) -> dict[str, Any]:
    """Store bounded local feedback, never evidence text or provider output."""
    if decision not in {"reviewed", "later", "expected", "helpful", "not_helpful"}:
        raise ValueError("Unsupported Improve decision")
    if len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
        raise ValueError("Invalid Improve evidence key")
    record = {"key": key, "decision": decision,
              "created_at": datetime.now(timezone.utc).isoformat()}
    with _locked_state():
        data = _load()
        data["improve_decisions"].append(record)
        data["improve_decisions"] = data["improve_decisions"][-500:]
        _save(data)
    return record


def recent_improve_decisions() -> list[dict[str, Any]]:
    with _locked_state():
        return list(reversed(_load()["improve_decisions"][-500:]))


def improve_snapshot() -> dict[str, Any]:
    """One state-file read per dashboard poll, with no notes or secret config."""
    with _locked_state():
        data = _load()
    return {
        "decisions": list(reversed(data["improve_decisions"][-500:])),
        "outcomes": {row["session_id"]: {"outcome": row.get("outcome"), "recorded_at": row.get("recorded_at")}
                     for row in data["outcomes"] if row.get("session_id")},
        "compactions": data["compaction_outcomes"][-20:],
        "handoffs": list(reversed(data["handoff_decisions"][-20:])),
        "compact_nudges": list(reversed(data["compact_nudges"][-20:])),
    }


def companion_preferences() -> dict[str, Any]:
    """Return local Companion notification preferences."""
    try:
        with _locked_state():
            data = _load()
    except OSError:
        return default_companion_preferences()
    return _normalize_companion_preferences(data.get("companion_preferences"))


def delivery_tracking_settings() -> dict[str, Any]:
    """Return the one-time automatic delivery-tracking preference."""
    try:
        with _locked_state():
            data = _load()
    except OSError:
        return default_delivery_tracking_settings()
    return _normalize_delivery_tracking_settings(data.get("delivery_tracking"))


def record_delivery_tracking_settings(settings: dict[str, Any]) -> dict[str, Any]:
    """Enable or stop future automatic hook management."""
    if not isinstance(settings, dict):
        raise ValueError("settings must be an object")
    with _locked_state():
        data = _load()
        existing = _normalize_delivery_tracking_settings(data.get("delivery_tracking"))
        enabled = _safe_bool(settings.get("enabled"), existing["enabled"])
        enabled_at = existing.get("enabled_at")
        if enabled and not existing.get("enabled"):
            enabled_at = datetime.now(timezone.utc).isoformat()
        config = _normalize_delivery_tracking_settings({
            "enabled": enabled,
            "enabled_at": enabled_at,
        })
        data["delivery_tracking"] = config
        _save(data)
    return config


def record_companion_preferences(settings: dict[str, Any]) -> dict[str, Any]:
    """Persist local Companion notification preferences."""
    if not isinstance(settings, dict):
        raise ValueError("settings must be an object")
    with _locked_state():
        data = _load()
        existing = _normalize_companion_preferences(data.get("companion_preferences"))
        config = _normalize_companion_preferences({**existing, **settings})
        data["companion_preferences"] = config
        _save(data)
    return config


def _redact_ai_assist_config(config: dict[str, Any]) -> dict[str, Any]:
    """The config with raw keys replaced by per-provider booleans.

    This is what every reader gets unless it asks for secrets, so a config
    dict that reaches a JSON response, a log line, or a capsule field carries
    nothing worth leaking.
    """
    public = dict(config)
    keys = public.pop("api_keys", None)
    keys = keys if isinstance(keys, dict) else {}
    public["stored_keys"] = {provider: bool(keys.get(provider)) for provider in sorted(AI_ASSIST_KEY_PROVIDERS)}
    return public


def ai_assist_config(*, with_secrets: bool = False) -> dict[str, Any]:
    """Return the optional AI Assist settings.

    Off by default. This config is intentionally separate from Second Opinion:
    Second Opinion asks the user's own CLI for a narrow prompt analysis, while
    AI Assist is the future provider switch for improving AIWatcher workflows
    such as Fresh Start and Plan.

    Raw provider keys are returned only when with_secrets=True, which the
    transport layer in ai_assist.py needs and nothing else does.
    """
    try:
        with _locked_state():
            data = _load()
    except OSError:
        config = default_ai_assist_config()
    else:
        config = _normalize_ai_assist_config(data.get("ai_assist"))
    return config if with_secrets else _redact_ai_assist_config(config)


def record_ai_assist_config(settings: dict[str, Any]) -> dict[str, Any]:
    """Persist optional AI Assist settings.

    Provider keys are optional and local-only. They are stored in the same local
    state file as the rest of AIWatcher config, but redacted before the dashboard
    receives settings back through the HTTP API.
    """
    if not isinstance(settings, dict):
        raise ValueError("settings must be an object")
    with _locked_state():
        data = _load()
        existing = _normalize_ai_assist_config(data.get("ai_assist"))
        merged = {**existing, **settings}
        merged["api_keys"] = dict(existing.get("api_keys") or {})
        provider = str(settings.get("provider") or existing.get("provider") or "").strip().lower()
        key_changed = False
        if provider in AI_ASSIST_KEY_PROVIDERS:
            if settings.get("clear_api_key"):
                key_changed = provider in merged["api_keys"]
                merged["api_keys"].pop(provider, None)
                merged.setdefault("provider_checks", {}).pop(provider, None)
            else:
                new_key = settings.get("api_key")
                if isinstance(new_key, str) and new_key.strip():
                    key_changed = True
                    merged["api_keys"][provider] = new_key.strip()
                    merged.setdefault("provider_checks", {})[provider] = {
                        "status": "untested",
                        "checked_at": datetime.now(timezone.utc).isoformat(),
                        "message": "Saved locally; not tested yet.",
                        "code": "",
                    }
        config = _normalize_ai_assist_config(merged)
        # Cached AI output belongs to the provider that produced it. When the
        # provider, model, endpoint, or key changes, a later compose must call
        # the new provider rather than replay the old one's text as a hit.
        if key_changed or any(
            config.get(field) != existing.get(field)
            for field in ("mode", "provider", "model", "base_url")
        ):
            data["ai_assist_cache"] = {}
        data["ai_assist"] = config
        _save(data)
    return _redact_ai_assist_config(config)


def dashboard_settings() -> dict[str, Any]:
    """Every config block Settings shows, from one read of the state file.

    The summary marker used to read the file once per block on every poll;
    the values are the same file, so they come from the same load.
    """
    try:
        with _locked_state():
            data = _load()
    except OSError:
        data = {}
    update_block = data.get("update_auto_check")
    return {
        "ai_assist": _redact_ai_assist_config(_normalize_ai_assist_config(data.get("ai_assist"))),
        "update_auto_check": bool(isinstance(update_block, dict) and update_block.get("enabled")),
        "companion_preferences": _normalize_companion_preferences(data.get("companion_preferences")),
        "delivery_tracking": _normalize_delivery_tracking_settings(data.get("delivery_tracking")),
    }


def record_ai_assist_provider_check(
    provider: str,
    status: str,
    *,
    message: str | None = None,
    code: str | None = None,
) -> dict[str, str]:
    """Persist a privacy-safe provider validation result."""
    provider_value = str(provider or "").strip().lower()
    if provider_value not in AI_ASSIST_KEY_PROVIDERS:
        raise ValueError("provider must be a cloud key provider")
    status_value = str(status or "").strip().lower()
    if status_value not in AI_ASSIST_PROVIDER_CHECK_STATUSES:
        raise ValueError("status must be untested, verified, or failed")
    record = {
        "status": status_value,
        "checked_at": datetime.now(timezone.utc).isoformat(),
        "message": str(message or "").strip()[:240],
        "code": str(code or "").strip()[:40],
    }
    with _locked_state():
        data = _load()
        config = _normalize_ai_assist_config(data.get("ai_assist"))
        checks = dict(config.get("provider_checks") or {})
        checks[provider_value] = record
        config["provider_checks"] = checks
        data["ai_assist"] = _normalize_ai_assist_config(config)
        _save(data)
    return record


def _ai_assist_cache_key(workflow: str, evidence_hash: str) -> str:
    return f"{workflow.strip().lower()}:{evidence_hash.strip().lower()}"


def ai_assist_cache_get(workflow: str, evidence_hash: str) -> dict[str, Any] | None:
    """Return a cached AI Assist artifact for the same local evidence hash."""
    workflow_value = workflow.strip().lower()
    evidence_value = evidence_hash.strip().lower()
    if workflow_value not in AI_ASSIST_WORKFLOWS or not evidence_value:
        return None
    try:
        with _locked_state():
            data = _load()
    except OSError:
        return None
    cache = data.get("ai_assist_cache")
    if not isinstance(cache, dict):
        return None
    record = cache.get(_ai_assist_cache_key(workflow_value, evidence_value))
    if not isinstance(record, dict):
        return None
    text = str(record.get("text") or "")
    # Older Optimize entries may have lost their final confirmation/guardrails
    # at the former 12k storage limit. Never replay an unverified partial prompt.
    if workflow_value == "optimize_cleanup" and text and record.get("text_sha256") != hashlib.sha256(text.encode()).hexdigest():
        return None
    return dict(record)


def record_ai_assist_cache(
    *,
    workflow: str,
    evidence_hash: str,
    text: str,
    provider: str | None = None,
    model: str | None = None,
    mode: str | None = None,
    source_access: str | None = None,
    structured: dict[str, Any] | None = None,
    usage: dict[str, Any] | None = None,
    rejected: bool = False,
) -> dict[str, Any]:
    """Cache a bounded, local-only AI Assist output by deterministic evidence hash.

    `rejected` records that the answer for this evidence was discarded, so an
    automatic rerun on unchanged evidence can skip instead of paying again.
    """
    workflow_value = workflow.strip().lower()
    if workflow_value not in AI_ASSIST_WORKFLOWS:
        raise ValueError(f"workflow must be one of: {', '.join(sorted(AI_ASSIST_WORKFLOWS))}")
    evidence_value = evidence_hash.strip().lower()
    if not evidence_value:
        raise ValueError("evidence_hash is required")
    complete_text = str(text or "").strip()
    if len(complete_text) > MAX_AI_ASSIST_CACHE_TEXT_CHARS:
        raise ValueError("AI Assist cache output exceeds the limit; refusing to truncate instructions")
    safe_usage: dict[str, Any] = {}
    if isinstance(usage, dict):
        for key in ("prompt_tokens", "completion_tokens", "total_tokens", "input_tokens", "output_tokens"):
            value = usage.get(key)
            if isinstance(value, int) and value >= 0:
                safe_usage[key] = value
    record = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "workflow": workflow_value,
        "evidence_hash": evidence_value[:128],
        "text": complete_text,
        "text_sha256": hashlib.sha256(complete_text.encode()).hexdigest(),
        "provider": provider.strip()[:80] if isinstance(provider, str) and provider.strip() else None,
        "model": model.strip()[:120] if isinstance(model, str) and model.strip() else None,
        "mode": mode.strip()[:40] if isinstance(mode, str) and mode.strip() else None,
        "source_access": source_access if source_access in AI_ASSIST_SOURCE_ACCESS else "metadata_only",
        "structured": structured if isinstance(structured, dict) else {},
        "usage": safe_usage,
        "rejected": bool(rejected),
    }
    with _locked_state():
        data = _load()
        cache = data["ai_assist_cache"] if isinstance(data.get("ai_assist_cache"), dict) else {}
        cache[_ai_assist_cache_key(workflow_value, evidence_value)] = record
        if len(cache) > MAX_AI_ASSIST_CACHE_STORED:
            ordered = sorted(
                ((value.get("created_at", ""), key) for key, value in cache.items() if isinstance(value, dict)),
                key=lambda pair: pair[0],
            )
            for _, key in ordered[:len(cache) - MAX_AI_ASSIST_CACHE_STORED]:
                cache.pop(key, None)
        data["ai_assist_cache"] = cache
        _save(data)
    return record


def record_ai_assist_run(
    *,
    workflow: str,
    status: str,
    provider: str | None = None,
    model: str | None = None,
    mode: str | None = None,
    session_id: str | None = None,
    input_chars: int | None = None,
    output_chars: int | None = None,
    source_access: str | None = None,
    reason: str | None = None,
    usage: dict[str, Any] | None = None,
    evidence_hash: str | None = None,
    cache_hit: bool | None = None,
) -> dict[str, Any]:
    """Record a privacy-safe receipt for an optional AI Assist workflow."""
    workflow_value = workflow.strip().lower()
    if workflow_value not in AI_ASSIST_WORKFLOWS:
        raise ValueError(f"workflow must be one of: {', '.join(sorted(AI_ASSIST_WORKFLOWS))}")
    status_value = status.strip().lower()
    # "rejected": the provider answered and billed, AIWatcher discarded the answer.
    if status_value not in {"used", "skipped", "failed", "rejected"}:
        raise ValueError("status must be used, skipped, failed, or rejected")
    safe_usage: dict[str, Any] = {}
    if isinstance(usage, dict):
        for key in ("prompt_tokens", "completion_tokens", "total_tokens", "input_tokens", "output_tokens"):
            value = usage.get(key)
            if isinstance(value, int) and value >= 0:
                safe_usage[key] = value
    cost_usd, priced = _ai_assist_run_cost(
        model,
        safe_usage,
        billable=(status_value in {"used", "rejected"} and not cache_hit and (mode or "").strip().lower() == "cloud"),
    )
    record = {
        "id": str(uuid.uuid4()),
        "created_at": datetime.now(timezone.utc).isoformat(),
        "phase": "control",
        "workflow": workflow_value,
        "status": status_value,
        # Estimated from the provider's token usage at list price. None means
        # a cloud call was made to a model the pricing table does not know, so
        # the daily ledger cannot count it; the receipt says so rather than
        # pretending it was free.
        "cost_usd": cost_usd,
        "priced": priced,
        "provider": provider.strip()[:80] if isinstance(provider, str) and provider.strip() else None,
        "model": model.strip()[:120] if isinstance(model, str) and model.strip() else None,
        "mode": mode.strip()[:40] if isinstance(mode, str) and mode.strip() else None,
        "session_id": session_id.strip()[:120] if isinstance(session_id, str) and session_id.strip() else None,
        "input_chars": int(input_chars) if isinstance(input_chars, int) and input_chars >= 0 else None,
        "output_chars": int(output_chars) if isinstance(output_chars, int) and output_chars >= 0 else None,
        "source_access": source_access if source_access in AI_ASSIST_SOURCE_ACCESS else "metadata_only",
        "reason": reason.strip()[:500] if isinstance(reason, str) and reason.strip() else None,
        "usage": safe_usage,
        "evidence_hash": evidence_hash.strip()[:128] if isinstance(evidence_hash, str) and evidence_hash.strip() else None,
        "cache_hit": bool(cache_hit) if cache_hit is not None else False,
    }
    with _locked_state():
        data = _load()
        data["ai_assist_runs"].append(record)
        data["ai_assist_runs"] = data["ai_assist_runs"][-MAX_AI_ASSIST_RUNS_STORED:]
        _save(data)
    return record


def _ai_assist_run_cost(model: str | None, usage: dict[str, Any], *, billable: bool) -> tuple[float | None, bool]:
    """(cost_usd, priced) for one run.

    Not billable (local model, cache hit, skipped, failed) is a known $0.
    Billable with a model the pricing table knows is priced from usage.
    Billable with an unknown model is None: unknown, not zero.
    """
    if not billable:
        return 0.0, True
    from .pricing import lookup, estimate_cost  # local import: pricing has no state dependency

    if not model or lookup(model) is None:
        return None, False
    tokens_in = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    tokens_out = int(usage.get("completion_tokens") or usage.get("output_tokens") or 0)
    return round(estimate_cost(model, tokens_in, tokens_out), 6), True


def ai_assist_day_spend(now: datetime | None = None) -> dict[str, Any]:
    """Today's cloud AI Assist spend, UTC calendar day, from run receipts.

    The daily spend threshold in Settings is checked against this before every model
    call. Runs whose model has no known price cannot be summed, so they are
    counted separately and the caller can say so.
    """
    moment = now or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    start = moment.astimezone(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    try:
        with _locked_state():
            runs = list(_load().get("ai_assist_runs") or [])
    except OSError:
        runs = []
    spent = 0.0
    count = 0
    unpriced = 0
    for run in runs:
        if not isinstance(run, dict):
            continue
        if run.get("status") not in {"used", "rejected"} or run.get("cache_hit") or run.get("mode") != "cloud":
            continue
        try:
            ran_at = datetime.fromisoformat(str(run.get("created_at")))
        except (TypeError, ValueError):
            continue
        if ran_at.tzinfo is None:
            ran_at = ran_at.replace(tzinfo=timezone.utc)
        if ran_at < start:
            continue
        count += 1
        cost = run.get("cost_usd")
        if isinstance(cost, (int, float)) and math.isfinite(float(cost)):
            spent += float(cost)
        else:
            unpriced += 1
    return {
        "day": start.date().isoformat(),
        "runs": count,
        "spent_usd": round(spent, 6),
        "unpriced_runs": unpriced,
    }


def recent_ai_assist_runs(limit: int = 10) -> list[dict[str, Any]]:
    try:
        with _locked_state():
            data = _load()
    except OSError:
        return []
    rows = [row for row in data["ai_assist_runs"] if isinstance(row, dict)]
    return list(reversed(rows[-max(1, limit):]))


def mark_recent_handoff_receipts_viewed(limit: int = 20) -> int:
    """Mark recent Fresh Start receipts as reviewed by the user.

    A reviewed receipt can still be proof-pending; this only means the Companion
    should stop blinking for that already-seen receipt while Evidence keeps the
    pending proof visible.
    """
    now = datetime.now(timezone.utc).isoformat()
    updated = 0
    with _locked_state():
        data = _load()
        for row in reversed(data["handoff_decisions"]):
            if updated >= max(1, limit):
                break
            if not isinstance(row, dict):
                continue
            if row.get("receipt_kind") != "fresh_start":
                continue
            if row.get("receipt_viewed_at"):
                continue
            row["receipt_viewed_at"] = now
            updated += 1
        if updated:
            _save(data)
    return updated


def link_handoff_decision_next_session(
    decision_id: str,
    *,
    next_session_id: str | None = None,
    correlation: dict[str, Any] | None = None,
) -> bool:
    """Attach Fresh Start proof metadata to an existing handoff decision."""
    if not decision_id.strip():
        return False
    with _locked_state():
        data = _load()
        for row in reversed(data["handoff_decisions"]):
            if not isinstance(row, dict) or row.get("id") != decision_id:
                continue
            if next_session_id:
                row["next_session_id"] = next_session_id
                row["next_session_linked_at"] = datetime.now(timezone.utc).isoformat()
            if correlation is not None:
                row["next_session_correlation"] = correlation
            _save(data)
            return True
    return False


EXPLICIT_FRESH_START_LINK_METHODS = frozenset({"explicit_receipt", "manual_link", "user_confirmed"})
DEFAULT_FRESH_START_FOLLOWUP_WINDOW_HOURS = 24
# Only a receipt the correlator is still waiting on can run out of time. A
# linked, candidate or ambiguous correlation already has its answer, and a
# receipt with no stored correlation was never evaluated, so no window of its
# own is known to have closed.
EXPIRABLE_FRESH_START_CORRELATION_STATUSES = frozenset({"waiting"})


def fresh_start_window_hours(correlation: dict[str, Any] | None) -> int:
    """The matching window this receipt was recorded under, in hours."""
    try:
        hours = int((correlation or {}).get("window_hours"))
    except (TypeError, ValueError):
        return DEFAULT_FRESH_START_FOLLOWUP_WINDOW_HOURS
    return hours if hours > 0 else DEFAULT_FRESH_START_FOLLOWUP_WINDOW_HOURS


def _fresh_start_window_close(record: dict[str, Any], correlation: dict[str, Any]) -> datetime | None:
    """When this receipt's follow-up matching window closed, if it is knowable."""
    created_at = _parse_waiting_stamp(record.get("created_at"))
    if created_at is None:
        return None
    return created_at + timedelta(hours=fresh_start_window_hours(correlation))


def _is_fresh_start_receipt(record: dict[str, Any]) -> bool:
    return (
        record.get("receipt_kind") == "fresh_start"
        or record.get("decision") in {"new_chat", "copy_handoff"}
    )


def fresh_start_followup_evidence(
    record: dict[str, Any],
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Classify a Fresh Start follow-up without promoting proximity to proof.

    Older AIWatcher versions stored the first later same-project session in
    ``next_session_id``.  That is useful discovery evidence, but project and
    timing alone cannot prove that the handoff was pasted or used.

    ``expired`` is the terminal state for a receipt whose matching window has
    closed with nothing observed: the correlator only looks for a follow-up
    inside that window, so after it closes the answer can no longer change.
    It is neither success nor failure -- the brief was copied and whether it
    was used was never confirmed -- and it is derived from the stored
    timestamp here rather than written into the record, so it needs no
    migration and does not depend on the correlator having run again.
    """
    correlation = (
        record.get("next_session_correlation")
        if isinstance(record.get("next_session_correlation"), dict)
        else {}
    )
    method = str(correlation.get("method") or "")
    status = str(correlation.get("status") or "")
    next_session_id = record.get("next_session_id")
    candidate_session_id = correlation.get("candidate_session_id")

    explicit_link = method in EXPLICIT_FRESH_START_LINK_METHODS
    confirmed = bool(next_session_id) and status in {"", "linked", "confirmed"} and explicit_link
    if confirmed:
        state = "confirmed"
    elif candidate_session_id or next_session_id:
        state = "possible"
        candidate_session_id = candidate_session_id or next_session_id
    else:
        state = "pending"

    window_closed_at = _fresh_start_window_close(record, correlation)
    if (
        state == "pending"
        and _is_fresh_start_receipt(record)
        and status in EXPIRABLE_FRESH_START_CORRELATION_STATUSES
        and window_closed_at is not None
        and window_closed_at <= (now or datetime.now(timezone.utc))
    ):
        state = "expired"

    return {
        "state": state,
        "next_session_id": next_session_id if confirmed else None,
        "candidate_session_id": candidate_session_id if state == "possible" else None,
        "confidence": correlation.get("confidence"),
        "reason": correlation.get("reason"),
        "method": method or None,
        "window_hours": fresh_start_window_hours(correlation),
        "window_closed_at": window_closed_at.isoformat() if window_closed_at else None,
    }


VALID_AMBIENT_INTERVENTION_STATES = {
    "detected",
    "delivered",
    "displayed",
    "acted",
    "snoozed",
    "dismissed",
    "failed",
}
TERMINAL_AMBIENT_INTERVENTION_STATES = {"acted", "snoozed", "dismissed"}
AMBIENT_SEVERITY_RANK = {"info": 0, "warning": 1, "critical": 2}
MAX_AMBIENT_INTERVENTIONS_STORED = 500
MAX_AMBIENT_INTERVENTION_EVENTS = 25


def ambient_intervention_fingerprint(*, session_id: str, signal_kind: str, action: str) -> str:
    """Return the stable identity shared by every presentation channel.

    Session activity and severity intentionally are not part of the fingerprint:
    those values change as one underlying intervention evolves. Delivery policy
    compares them with the last presentation to decide whether a re-alert is
    warranted.
    """
    identity = {
        "session_id": session_id.strip(),
        "signal_kind": signal_kind.strip().lower(),
        "action": action.strip().lower(),
    }
    if not all(identity.values()):
        raise ValueError("session_id, signal_kind, and action are required")
    encoded = json.dumps(identity, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _ambient_severity_rank(severity: str | None) -> int:
    return AMBIENT_SEVERITY_RANK.get(str(severity or "").strip().lower(), -1)


def _safe_ambient_urls(urls: dict[str, str] | None) -> dict[str, str]:
    if not isinstance(urls, dict):
        return {}
    return {
        str(key).strip()[:80]: value.strip()[:2000]
        for key, value in urls.items()
        if str(key).strip() and isinstance(value, str) and value.strip()
    }


def _safe_expected_savings(savings: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(savings, dict):
        return None
    allowed = {
        "context_tokens",
        "tokens",
        "model_calls",
        "tool_calls",
        "api_value_usd",
        "confidence",
        "basis",
    }
    safe: dict[str, Any] = {}
    for key, value in savings.items():
        if key not in allowed:
            continue
        if isinstance(value, (int, float, bool)) or value is None:
            safe[key] = value
        elif isinstance(value, str):
            safe[key] = value[:500]
        elif isinstance(value, list) and all(isinstance(item, (int, float)) for item in value):
            safe[key] = value[:2]
    return safe or None


def _ambient_event(state: str, *, channel: str | None = None, detail: str | None = None) -> dict[str, Any]:
    event = {
        "state": state,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    if channel:
        event["channel"] = channel.strip()[:80]
    if detail and detail.strip():
        event["detail"] = detail.strip()[:500]
    return event


def upsert_ambient_intervention(
    *,
    session_id: str,
    signal_kind: str,
    action: str,
    severity: str,
    session_stamp: str,
    reason: str,
    urls: dict[str, str] | None = None,
    expected_savings: dict[str, Any] | None = None,
    required_observations: int = 1,
) -> dict[str, Any] | None:
    """Create or refresh the durable record shared by notification and overlay.

    Prompt or source content does not belong here. The record contains only the
    signal, recommended action, delivery metadata, and optional local URLs and
    planning estimates.
    """
    normalized_severity = severity.strip().lower()
    if normalized_severity not in AMBIENT_SEVERITY_RANK:
        raise ValueError("severity must be one of: info, warning, critical")
    fingerprint = ambient_intervention_fingerprint(
        session_id=session_id,
        signal_kind=signal_kind,
        action=action,
    )
    now = datetime.now(timezone.utc).isoformat()
    try:
        with _locked_state():
            data = _load()
            rows = data.setdefault("ambient_interventions", [])
            record = next(
                (row for row in reversed(rows) if isinstance(row, dict) and row.get("fingerprint") == fingerprint),
                None,
            )
            if record is None:
                record = {
                    "id": str(uuid.uuid4()),
                    "fingerprint": fingerprint,
                    "created_at": now,
                    "state": "detected",
                    "events": [_ambient_event("detected")],
                    "channels": {},
                    "observation_count": 1,
                }
                rows.append(record)
            else:
                record["observation_count"] = max(1, int(record.get("observation_count") or 1)) + 1
                prior_stamp = record.get("session_stamp")
                prior_severity = record.get("severity")
                if prior_stamp != session_stamp or prior_severity != normalized_severity:
                    events = record.setdefault("events", [])
                    events.append(_ambient_event("detected", detail="Signal activity changed."))
                    record["events"] = events[-MAX_AMBIENT_INTERVENTION_EVENTS:]

            record.update({
                "updated_at": now,
                "session_id": session_id.strip(),
                "signal_kind": signal_kind.strip().lower(),
                "action": action.strip(),
                "severity": normalized_severity,
                "session_stamp": str(session_stamp).strip()[:200],
                "reason": reason.strip()[:500],
                "urls": _safe_ambient_urls(urls),
                "expected_savings": _safe_expected_savings(expected_savings),
                "required_observations": max(1, int(required_observations)),
            })
            data["ambient_interventions"] = rows[-MAX_AMBIENT_INTERVENTIONS_STORED:]
            _save(data)
            return dict(record)
    except OSError:
        return None


def get_ambient_intervention(fingerprint: str) -> dict[str, Any] | None:
    try:
        with _locked_state():
            rows = list(_load().get("ambient_interventions", []))
    except OSError:
        return None
    return next(
        (dict(row) for row in reversed(rows) if isinstance(row, dict) and row.get("fingerprint") == fingerprint),
        None,
    )


def recent_ambient_interventions(limit: int = 20) -> list[dict[str, Any]]:
    try:
        with _locked_state():
            rows = list(_load().get("ambient_interventions", []))
    except OSError:
        return []
    valid = [dict(row) for row in rows if isinstance(row, dict)]
    return list(reversed(valid[-max(1, limit):]))


def ambient_intervention_delivery_allowed(fingerprint: str, *, channel: str) -> bool:
    """Return whether this channel may present the intervention now.

    A user choice applies across notification and overlay. Delivery is calm by
    default: new log activity alone does not reopen the same warning every poll.
    Re-alert only after a snooze expires or the signal severity worsens.
    """
    record = get_ambient_intervention(fingerprint)
    if not record:
        return False
    if int(record.get("observation_count") or 0) < int(record.get("required_observations") or 1):
        return False
    current_severity = record.get("severity")

    decision_severity = record.get("decision_severity")
    worsened_since_decision = (
        decision_severity is not None
        and _ambient_severity_rank(current_severity) > _ambient_severity_rank(str(decision_severity))
    )
    if record.get("state") in {"acted", "dismissed", "snoozed"}:
        if not worsened_since_decision:
            if record.get("state") != "snoozed":
                return False
            snoozed_until = record.get("snoozed_until")
            try:
                if snoozed_until and datetime.fromisoformat(str(snoozed_until)) > datetime.now(timezone.utc):
                    return False
                # Snooze is deliberately temporary. Once it expires, allow
                # exactly one new presentation even if the session stamp has
                # not changed; the subsequent channel receipt will dedupe it.
                return True
            except (TypeError, ValueError):
                return False

    channels = record.get("channels", {})
    if not isinstance(channels, dict):
        channels = {}
    for other_channel, other_state in channels.items():
        if other_channel == channel or not isinstance(other_state, dict):
            continue
        if other_state.get("state") not in {"delivered", "displayed"}:
            continue
        if _ambient_severity_rank(current_severity) <= _ambient_severity_rank(other_state.get("severity")):
            return False

    channel_state = channels.get(channel, {})
    if not isinstance(channel_state, dict) or not channel_state:
        return True
    if channel_state.get("state") == "failed":
        updated_at = channel_state.get("updated_at")
        try:
            failed_at = datetime.fromisoformat(str(updated_at))
            if failed_at.tzinfo is None:
                failed_at = failed_at.replace(tzinfo=timezone.utc)
            return (datetime.now(timezone.utc) - failed_at.astimezone(timezone.utc)).total_seconds() >= 5 * 60
        except (TypeError, ValueError):
            return True
    return _ambient_severity_rank(current_severity) > _ambient_severity_rank(channel_state.get("severity"))


def record_ambient_intervention_action(
    fingerprint: str,
    *,
    state: str,
    channel: str | None = None,
    snoozed_until: str | None = None,
    detail: str | None = None,
) -> dict[str, Any] | None:
    """Advance an ambient intervention and append an auditable lifecycle event."""
    if state not in VALID_AMBIENT_INTERVENTION_STATES:
        raise ValueError(
            f"state must be one of: {', '.join(sorted(VALID_AMBIENT_INTERVENTION_STATES))}"
        )
    if state == "snoozed":
        try:
            parsed_snooze = datetime.fromisoformat(str(snoozed_until))
            if parsed_snooze.tzinfo is None:
                parsed_snooze = parsed_snooze.replace(tzinfo=timezone.utc)
            snoozed_until = parsed_snooze.astimezone(timezone.utc).isoformat()
        except (TypeError, ValueError) as exc:
            raise ValueError("snoozed_until must be an ISO-8601 timestamp") from exc

    try:
        with _locked_state():
            data = _load()
            record = next(
                (
                    row for row in reversed(data.get("ambient_interventions", []))
                    if isinstance(row, dict) and row.get("fingerprint") == fingerprint
                ),
                None,
            )
            if record is None:
                return None
            now = datetime.now(timezone.utc).isoformat()
            prior_state = str(record.get("state") or "")
            incoming_terminal = state in TERMINAL_AMBIENT_INTERVENTION_STATES
            sticky_terminal = prior_state in TERMINAL_AMBIENT_INTERVENTION_STATES and not incoming_terminal
            if not sticky_terminal:
                record["state"] = state
            record["updated_at"] = now
            if state in {"delivered", "displayed", "failed"} and channel:
                record.setdefault("channels", {})[channel] = {
                    "state": state,
                    "updated_at": now,
                    "session_stamp": record.get("session_stamp"),
                    "severity": record.get("severity"),
                }
            if state in {"acted", "snoozed", "dismissed"}:
                record["decision_session_stamp"] = record.get("session_stamp")
                record["decision_severity"] = record.get("severity")
            if state == "snoozed":
                record["snoozed_until"] = snoozed_until
            elif state in {"acted", "dismissed"}:
                record.pop("snoozed_until", None)
            events = record.setdefault("events", [])
            events.append(_ambient_event(state, channel=channel, detail=detail))
            record["events"] = events[-MAX_AMBIENT_INTERVENTION_EVENTS:]
            _save(data)
            return dict(record)
    except OSError:
        return None


MAX_NOTIFICATION_KEYS_SENT = 500


def has_sent_notification(signal_key: str) -> bool:
    """Has a local notification already fired for `signal_key`?

    Persistent, unlike command_watch's in-memory notification_seen/
    critical_capsule_seen dicts (which only dedupe within one process run).
    Shared by two notification families that both need "don't repeat this
    until something actually changes" to survive a `watch` restart or a
    one-shot `--once` invocation:
      - issue #32's outcome-review signals (survival/churn, same-file
        re-prompt, cost-per-surviving-change), keyed `{session_id}:{signal}`
        -- each fires at most once, ever, since the signal itself doesn't
        change once resolved.
      - the watch-status recommendation (issue #31's "narrow scope"/"create
        handoff capsule now"/etc.), keyed `{session_id}:{action}:{stamp}`
        where `stamp` is the session's last-updated timestamp -- so a new
        stamp (new activity) is treated as a fresh state worth re-notifying,
        while an unchanged stamp across repeated `--once` runs is not.
    """
    try:
        with _locked_state():
            data = _load()
    except OSError:
        return False
    return signal_key in data.get("sent_notification_keys", [])


def record_notification_sent(signal_key: str) -> None:
    with _locked_state():
        data = _load()
        sent = data.setdefault("sent_notification_keys", [])
        if signal_key not in sent:
            sent.append(signal_key)
        data["sent_notification_keys"] = sent[-MAX_NOTIFICATION_KEYS_SENT:]
        _save(data)


def link_intervention_session(intervention_id: str, session_id: str) -> bool:
    with _locked_state():
        data = _load()
        for row in reversed(data["interventions"]):
            if row.get("id") == intervention_id:
                row["session_id"] = session_id
                _save(data)
                return True
    return False


def record_outcome(session_id: str, outcome: str, note: str | None = None) -> dict[str, Any]:
    if outcome not in VALID_OUTCOMES:
        raise ValueError(f"Outcome must be one of: {', '.join(sorted(VALID_OUTCOMES))}")
    with _locked_state():
        data = _load()
        record = {
            "session_id": session_id,
            "outcome": outcome,
            "note": note.strip() if note else None,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
        }
        data["outcomes"] = [row for row in data["outcomes"] if row.get("session_id") != session_id]
        data["outcomes"].append(record)
        _save(data)
    return record


def record_evidence_snapshot(session_id: str, evidence: dict[str, Any]) -> dict[str, Any]:
    """Store a privacy-safe evidence snapshot for a session.

    This keeps enough local history to support later survival/outcome analysis
    without storing prompt text, source diffs, commit subjects, or file content.

    `recorded_at` and `survival` (S-22's day-bucket churn history) are
    preserved across re-snapshots of the same session -- re-opening a session
    in the dashboard days later must not reset the clock survival tracking
    measures from, or erase churn checks already recorded.
    """
    commits = evidence.get("commits") if isinstance(evidence.get("commits"), list) else []
    changed_files = evidence.get("changed_files") if isinstance(evidence.get("changed_files"), list) else []
    tests = evidence.get("tests") if isinstance(evidence.get("tests"), list) else []
    repo_root = evidence.get("repo_root") if isinstance(evidence.get("repo_root"), str) else None
    with _locked_state():
        data = _load()
        existing = next(
            (row for row in data["evidence_snapshots"] if row.get("session_id") == session_id),
            None,
        )
        existing_survival = existing.get("survival") if existing and isinstance(existing.get("survival"), dict) else {}
        record = {
            "session_id": session_id,
            "recorded_at": (existing.get("recorded_at") if existing and existing.get("recorded_at") else None)
                or datetime.now(timezone.utc).isoformat(),
            "repo_root_hash": hash_prompt(repo_root)[:16] if repo_root else None,
            "commit_shas": [
                str(item.get("sha"))[:12]
                for item in commits
                if isinstance(item, dict) and item.get("sha")
            ][:20],
            "changed_file_hashes": [
                hash_prompt(str(path))[:16]
                for path in changed_files
                if isinstance(path, str)
            ][:100],
            "test_artifact_hashes": [
                hash_prompt(str(item.get("artifact")))[:16]
                for item in tests
                if isinstance(item, dict) and item.get("artifact")
            ][:30],
            "inferred_outcome": evidence.get("inferred_outcome") if isinstance(evidence.get("inferred_outcome"), str) else None,
            "confidence": evidence.get("confidence") if isinstance(evidence.get("confidence"), str) else None,
            "survival": existing_survival,
        }
        data["evidence_snapshots"] = [
            row for row in data["evidence_snapshots"]
            if row.get("session_id") != session_id
        ]
        data["evidence_snapshots"].append(record)
        data["evidence_snapshots"] = data["evidence_snapshots"][-500:]
        _save(data)
    return record


MAX_COMMIT_RECEIPTS_STORED = 500


def record_commit_receipt(receipt: dict[str, Any]) -> dict[str, Any]:
    """Persist the small Git facts printed by the post-commit receipt.

    Commit subjects and paths are already local Git metadata. No prompt text,
    source content, diff, terminal output, or environment value is stored.
    """
    sha = str(receipt.get("sha") or "").strip()[:40]
    checkout = str(receipt.get("checkout_path") or receipt.get("repo") or "").strip()[:1000]
    if not sha or not checkout:
        raise ValueError("sha and checkout_path are required")
    incoming = {
        "sha": sha,
        "subject": str(receipt.get("subject") or "").strip()[:500] if "subject" in receipt else None,
        "recorded_at": datetime.now(timezone.utc).isoformat(),
        "repository_id": str(receipt.get("repository_id") or "").strip()[:160] or None,
        "repository_lineage_id": str(receipt.get("repository_lineage_id") or "").strip()[:160] or None,
        "checkout_id": str(receipt.get("checkout_id") or "").strip()[:160] or None,
        "checkout_path": checkout,
        "branch": str(receipt.get("branch") or "").strip()[:300] or None,
        "upstream": str(receipt.get("upstream") or "").strip()[:300] or None,
        "head": str(receipt.get("head") or "").strip()[:40] or None,
        "committed_at": str(receipt.get("committed_at") or "").strip()[:80] or None,
        "session_id": str(receipt.get("session_id") or "").strip()[:120] or None,
        "session_source": str(receipt.get("session_source") or "").strip()[:80] or None,
        "session_tool": str(receipt.get("session_tool") or "").strip()[:80] or None,
        "source_id": str(receipt.get("source_id") or "").strip()[:160] or None,
        "receipt_available": bool(receipt.get("available")) if "available" in receipt else None,
        "cost_usd": _safe_float(receipt.get("cost_usd"), 0.0) if "cost_usd" in receipt else None,
        "files_changed": max(0, int(receipt.get("files_changed") or 0)) if "files_changed" in receipt else None,
    }
    with _locked_state():
        data = _load()
        checkout_id = incoming["checkout_id"]
        existing = next((
            row for row in reversed(data["commit_receipts"])
            if isinstance(row, dict)
            and row.get("sha") == sha
            and (
                (checkout_id and row.get("checkout_id") == checkout_id)
                or row.get("checkout_path") == checkout
            )
        ), None)
        record = dict(existing or {})
        for key, value in incoming.items():
            if key in {"session_id", "session_source", "session_tool", "source_id"} and existing and existing.get(key):
                continue
            if value is not None:
                record[key] = value
        if existing and existing.get("recorded_at"):
            record["recorded_at"] = existing["recorded_at"]
        data["commit_receipts"] = [
            row for row in data["commit_receipts"]
            if not (
                isinstance(row, dict)
                and row.get("sha") == sha
                and (
                    (checkout_id and row.get("checkout_id") == checkout_id)
                    or row.get("checkout_path") == checkout
                )
            )
        ]
        data["commit_receipts"].append(record)
        data["commit_receipts"] = data["commit_receipts"][-MAX_COMMIT_RECEIPTS_STORED:]
        _save(data)
    return record


def _receipt_matches_checkout(
    row: dict[str, Any],
    *,
    repository_id: str | None,
    checkout_id: str | None,
    checkout_path: str | None,
    include_legacy: bool,
    allow_migrated_repository_id: bool = False,
) -> bool:
    if checkout_id:
        row_checkout_id = row.get("checkout_id")
        if isinstance(row_checkout_id, str) and row_checkout_id:
            return row_checkout_id == checkout_id
        if not include_legacy or not checkout_path:
            return False
        row_repository_id = row.get("repository_id")
        if row_repository_id and repository_id and row_repository_id != repository_id:
            migrated_id = (
                allow_migrated_repository_id
                and isinstance(row_repository_id, str)
                and re.fullmatch(r"[0-9a-f]{16}", row_repository_id) is not None
                and repository_id.startswith("repository-v1-")
            )
            if not migrated_id:
                return False
        try:
            return os.path.normcase(os.path.realpath(str(row.get("checkout_path") or ""))) == (
                os.path.normcase(os.path.realpath(checkout_path))
            )
        except (OSError, ValueError):
            return False
    return not repository_id or row.get("repository_id") == repository_id


def recent_commit_receipts(
    *,
    repository_id: str | None = None,
    checkout_id: str | None = None,
    checkout_path: str | None = None,
    include_legacy: bool = False,
    session_id: str | None = None,
    include_unbound: bool = True,
    limit: int = 50,
) -> list[dict[str, Any]]:
    try:
        with _locked_state():
            rows = list(_load().get("commit_receipts", []))
    except OSError:
        return []
    filtered = [
        dict(row) for row in rows if isinstance(row, dict)
        and _receipt_matches_checkout(
            row,
            repository_id=repository_id,
            checkout_id=checkout_id,
            checkout_path=checkout_path,
            include_legacy=include_legacy,
        )
        and (
            session_id is None
            or row.get("session_id") == session_id
            or (include_unbound and not row.get("session_id"))
        )
    ]
    return list(reversed(filtered[-max(0, limit):]))


MAX_VERIFICATION_RECEIPTS_STORED = 500


def record_verification_receipt(
    *,
    runner: str,
    checkout_path: str,
    exit_code: int | None,
    started_at: str,
    finished_at: str,
    repository_id: str | None = None,
    repository_lineage_id: str | None = None,
    started_checkout_id: str | None = None,
    started_head: str | None = None,
    started_dirty_fingerprint: str | None = None,
    checkout_id: str | None = None,
    head: str | None = None,
    dirty_fingerprint: str | None = None,
    session_id: str | None = None,
    session_source: str | None = None,
    source_id: str | None = None,
    completion_state: str = "completed",
    state_binding: str = "git_state",
    verification_scope: str = "unknown",
    truncated: bool = False,
) -> dict[str, Any]:
    """Store a bounded test/check result without command output or arguments."""
    numeric_exit = int(exit_code) if isinstance(exit_code, int) else None
    status = (
        "incomplete" if completion_state in {"pending", "background", "interrupted", "denied"}
        else "result unknown" if completion_state != "completed"
        else "passed" if numeric_exit == 0
        else "failed" if numeric_exit is not None
        else "result unknown"
    )
    record = {
        "id": str(uuid.uuid4()),
        "runner": runner.strip()[:160],
        "checkout_path": checkout_path.strip()[:1000],
        "repository_id": repository_id.strip()[:160] if repository_id else None,
        "repository_lineage_id": repository_lineage_id.strip()[:160] if repository_lineage_id else None,
        "started_checkout_id": started_checkout_id.strip()[:160] if started_checkout_id else None,
        "started_head": started_head.strip()[:40] if started_head else None,
        "started_dirty_fingerprint": started_dirty_fingerprint.strip()[:80] if started_dirty_fingerprint else None,
        "checkout_id": checkout_id.strip()[:160] if checkout_id else None,
        "head": head.strip()[:40] if head else None,
        "dirty_fingerprint": dirty_fingerprint.strip()[:80] if dirty_fingerprint else None,
        "started_at": started_at,
        "finished_at": finished_at,
        "exit_code": numeric_exit,
        "status": status,
        "session_id": session_id.strip()[:120] if isinstance(session_id, str) and session_id.strip() else None,
        "session_source": session_source.strip()[:80] if isinstance(session_source, str) and session_source.strip() else None,
        "source_id": source_id.strip()[:160] if isinstance(source_id, str) and source_id.strip() else None,
        "completion_state": completion_state.strip()[:40],
        "state_binding": state_binding if state_binding in {"git_state", "git_state_changed", "historical"} else "historical",
        "verification_scope": (
            verification_scope
            if verification_scope in {"project_default", "named_check", "targeted", "unknown"}
            else "unknown"
        ),
        "truncated": bool(truncated),
    }
    if not record["runner"] or not record["checkout_path"]:
        raise ValueError("runner and checkout_path are required")
    with _locked_state():
        data = _load()
        if record["source_id"]:
            data["verification_receipts"] = [
                row for row in data["verification_receipts"]
                if not (isinstance(row, dict) and row.get("source_id") == record["source_id"])
            ]
        data["verification_receipts"].append(record)
        data["verification_receipts"] = data["verification_receipts"][-MAX_VERIFICATION_RECEIPTS_STORED:]
        _save(data)
    return record


def recent_verification_receipts(
    *,
    repository_id: str | None = None,
    checkout_id: str | None = None,
    checkout_path: str | None = None,
    include_legacy: bool = False,
    session_id: str | None = None,
    include_unbound: bool = True,
    limit: int = 50,
) -> list[dict[str, Any]]:
    try:
        with _locked_state():
            rows = list(_load().get("verification_receipts", []))
    except OSError:
        return []
    filtered = [
        dict(row) for row in rows if isinstance(row, dict)
        and _receipt_matches_checkout(
            row,
            repository_id=repository_id,
            checkout_id=checkout_id,
            checkout_path=checkout_path,
            include_legacy=include_legacy,
            allow_migrated_repository_id=True,
        )
        and (
            session_id is None
            or row.get("session_id") == session_id
            or (include_unbound and not row.get("session_id"))
        )
    ]
    return list(reversed(filtered[-max(0, limit):]))


MAX_DELIVERY_EVENTS_STORED = 500
MAX_WORK_RECEIPTS_STORED = 300


def _delivery_value(value: Any, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    clean = " ".join(value.strip().split())
    return clean[:limit] or None


def record_delivery_event(event: dict[str, Any]) -> dict[str, Any]:
    """Persist one bounded observation that may justify a delivery review.

    Command text and output are intentionally absent. ``source_id`` is the
    durable link back to the structured tool result that established the fact.
    """
    record = {
        "event_id": _delivery_value(event.get("event_id"), 160),
        "kind": _delivery_value(event.get("kind"), 40),
        "status": _delivery_value(event.get("status"), 40),
        "observed_at": _delivery_value(event.get("observed_at"), 80),
        "repository_id": _delivery_value(event.get("repository_id"), 160),
        "repository_lineage_id": _delivery_value(event.get("repository_lineage_id"), 160),
        "checkout_id": _delivery_value(event.get("checkout_id"), 160),
        "checkout_path": _delivery_value(event.get("checkout_path"), 1_000),
        "head_sha": _delivery_value(event.get("head_sha"), 64),
        "base_sha": _delivery_value(event.get("base_sha"), 64),
        "source": _delivery_value(event.get("source"), 80),
        "source_id": _delivery_value(event.get("source_id"), 160),
        "session_id": _delivery_value(event.get("session_id"), 120),
        "remote": _delivery_value(event.get("remote"), 160),
        "remote_ref": _delivery_value(event.get("remote_ref"), 300),
        "pull_request_url": _delivery_value(event.get("pull_request_url"), 1_000),
        "recorded_at": datetime.now(timezone.utc).isoformat(),
    }
    if not all(record.get(key) for key in (
        "event_id", "kind", "status", "observed_at", "repository_id",
        "checkout_id", "checkout_path", "head_sha", "source",
    )):
        raise ValueError("delivery event is missing required evidence identity")
    with _locked_state():
        data = _load()
        existing = next((
            row for row in reversed(data["delivery_events"])
            if isinstance(row, dict) and row.get("event_id") == record["event_id"]
        ), None)
        if existing and existing.get("recorded_at"):
            record["recorded_at"] = existing["recorded_at"]
        data["delivery_events"] = [
            row for row in data["delivery_events"]
            if not (isinstance(row, dict) and row.get("event_id") == record["event_id"])
        ]
        data["delivery_events"].append(record)
        data["delivery_events"] = data["delivery_events"][-MAX_DELIVERY_EVENTS_STORED:]
        _save(data)
    return record


def recent_delivery_events(
    *,
    repository_id: str | None = None,
    checkout_id: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    try:
        with _locked_state():
            rows = list(_load().get("delivery_events", []))
    except OSError:
        return []
    filtered = [
        dict(row) for row in rows
        if isinstance(row, dict)
        and (not repository_id or row.get("repository_id") == repository_id)
        and (not checkout_id or row.get("checkout_id") == checkout_id)
    ]
    return list(reversed(filtered[-max(0, limit):]))


def _privacy_safe_work_receipt(receipt: dict[str, Any]) -> dict[str, Any]:
    """Rebuild the persisted receipt from an allowlist, never caller trust."""
    event = receipt.get("event") if isinstance(receipt.get("event"), dict) else {}
    snapshot = receipt.get("snapshot") if isinstance(receipt.get("snapshot"), dict) else {}
    objective = receipt.get("objective") if isinstance(receipt.get("objective"), dict) else {}
    verifications = receipt.get("verifications") if isinstance(receipt.get("verifications"), list) else []
    contributions = receipt.get("contributions") if isinstance(receipt.get("contributions"), list) else []
    workflow = receipt.get("workflow") if isinstance(receipt.get("workflow"), dict) else {}
    return {
        "schema_version": max(1, int(receipt.get("schema_version") or 1)),
        "receipt_id": _delivery_value(receipt.get("receipt_id"), 160),
        "created_at": _delivery_value(receipt.get("created_at"), 80),
        "event": {
            key: event.get(key)
            for key in (
                "event_id", "kind", "status", "observed_at", "repository_id",
                "checkout_id", "head_sha", "source", "session_id", "source_id",
                "remote", "remote_ref", "pull_request_url",
            )
        },
        "snapshot": {
            "repository_id": snapshot.get("repository_id"),
            "checkout_id": snapshot.get("checkout_id"),
            "branch": snapshot.get("branch"),
            "base_sha": snapshot.get("base_sha"),
            "head_sha": snapshot.get("head_sha"),
            "upstream": snapshot.get("upstream"),
            "upstream_sha": snapshot.get("upstream_sha"),
            "clean": snapshot.get("clean") if isinstance(snapshot.get("clean"), bool) else None,
            "dirty_fingerprint": str(snapshot.get("dirty_fingerprint") or "")[:128] or None,
            "commit_shas": [str(value)[:64] for value in snapshot.get("commit_shas", []) if isinstance(value, str)][:200],
            "commit_count_total": max(0, int(snapshot.get("commit_count_total") or len(snapshot.get("commit_shas", [])))),
            "commit_count_shown": max(0, int(snapshot.get("commit_count_shown") or len(snapshot.get("commit_shas", [])))),
            "commits_complete": bool(snapshot.get("commits_complete", True)),
            "commit_limit": max(1, int(snapshot.get("commit_limit") or 200)),
            "changed_files": [],
            "changed_file_hashes": [],
            "changed_file_count": max(0, int(snapshot.get("changed_file_count") or 0)),
            "changed_file_count_total": max(0, int(snapshot.get("changed_file_count_total") or snapshot.get("changed_file_count") or 0)),
            "changed_file_count_shown": max(0, int(snapshot.get("changed_file_count_shown") or len(snapshot.get("changed_files", [])))),
            "files_complete": bool(snapshot.get("files_complete", True)),
            "file_limit": max(1, int(snapshot.get("file_limit") or 500)),
            "lines_added": max(0, int(snapshot.get("lines_added") or 0)) if snapshot.get("lines_added") is not None else None,
            "lines_removed": max(0, int(snapshot.get("lines_removed") or 0)) if snapshot.get("lines_removed") is not None else None,
        },
        "objective": {
            "provenance": objective.get("provenance"),
            "confidence": objective.get("confidence"),
            "text": None,
            "source_hash": _delivery_value(objective.get("source_hash"), 128),
            "confirmed_at": _delivery_value(objective.get("confirmed_at"), 80),
        },
        "verifications": [
            {
                key: item.get(key)
                for key in ("runner", "status", "scope", "provenance", "exact_state", "finished_at", "source_id")
            }
            for item in verifications[:100] if isinstance(item, dict)
        ],
        "contributions": [
            {
                "session_id": item.get("session_id"),
                "commit_shas": [str(value)[:64] for value in item.get("commit_shas", []) if isinstance(value, str)][:200],
                "strength": item.get("strength"),
                "provenance": item.get("provenance"),
                "source_id": item.get("source_id"),
                "session_source": _delivery_value(item.get("session_source"), 80),
                "session_tool": _delivery_value(item.get("session_tool"), 80),
            }
            for item in contributions[:200] if isinstance(item, dict)
        ],
        "workflow": {
            "session_count": max(0, int(workflow.get("session_count") or 0)),
            "user_turns": max(0, int(workflow.get("user_turns") or 0)),
            "model_calls": max(0, int(workflow.get("model_calls") or 0)),
            "tool_calls": max(0, int(workflow.get("tool_calls") or 0)),
            "observed_request_seconds": workflow.get("observed_request_seconds")
            if isinstance(workflow.get("observed_request_seconds"), (int, float)) else None,
            "longest_observed_request_seconds": workflow.get("longest_observed_request_seconds")
            if isinstance(workflow.get("longest_observed_request_seconds"), (int, float)) else None,
            "observed_idle_gap_seconds": workflow.get("observed_idle_gap_seconds")
            if isinstance(workflow.get("observed_idle_gap_seconds"), (int, float)) else None,
            "coverage": _delivery_value(workflow.get("coverage"), 160) or "unavailable",
        },
        "attention": [
            str(value).strip()[:500]
            for value in receipt.get("attention", []) if isinstance(value, str) and value.strip()
        ][:20],
    }


def record_work_receipt(receipt: dict[str, Any]) -> dict[str, Any]:
    record = _privacy_safe_work_receipt(receipt)
    receipt_id = record.get("receipt_id")
    event_id = (record.get("event") or {}).get("event_id")
    if not receipt_id or not record.get("created_at") or not event_id:
        raise ValueError("work receipt requires receipt, event, and timestamp identity")
    with _locked_state():
        data = _load()
        existing = next((
            row for row in reversed(data["work_receipts"])
            if isinstance(row, dict) and row.get("receipt_id") == receipt_id
        ), None)
        if existing:
            for key in (
                "viewed_at", "superseded_by", "superseded_at", "approval",
                "review_decision",
            ):
                if existing.get(key):
                    record[key] = existing[key]
        new_event = record.get("event") if isinstance(record.get("event"), dict) else {}
        new_snapshot = record.get("snapshot") if isinstance(record.get("snapshot"), dict) else {}
        new_order = (
            str(new_event.get("observed_at") or record.get("created_at") or ""),
            str(record.get("created_at") or ""),
            str(receipt_id),
        )
        for row in data["work_receipts"]:
            if not isinstance(row, dict) or row.get("receipt_id") == receipt_id:
                continue
            old_event = row.get("event") if isinstance(row.get("event"), dict) else {}
            old_snapshot = row.get("snapshot") if isinstance(row.get("snapshot"), dict) else {}
            same_destination = (
                bool(new_event.get("pull_request_url"))
                and new_event.get("pull_request_url") == old_event.get("pull_request_url")
            ) or (
                new_event.get("remote") == old_event.get("remote")
                and new_event.get("remote_ref") == old_event.get("remote_ref")
                and bool(new_event.get("remote_ref"))
            )
            if not same_destination or new_snapshot.get("checkout_id") != old_snapshot.get("checkout_id"):
                continue
            old_order = (
                str(old_event.get("observed_at") or row.get("created_at") or ""),
                str(row.get("created_at") or ""),
                str(row.get("receipt_id") or ""),
            )
            if record.get("superseded_by"):
                continue
            if not row.get("superseded_by") and old_order <= new_order:
                row["superseded_by"] = receipt_id
                row["superseded_at"] = datetime.now(timezone.utc).isoformat()
            elif old_order > new_order:
                record["superseded_by"] = row.get("receipt_id")
                record["superseded_at"] = datetime.now(timezone.utc).isoformat()
        data["work_receipts"] = [
            row for row in data["work_receipts"]
            if not (
                isinstance(row, dict)
                and (row.get("receipt_id") == receipt_id or (row.get("event") or {}).get("event_id") == event_id)
            )
        ]
        data["work_receipts"].append(record)
        data["work_receipts"] = data["work_receipts"][-MAX_WORK_RECEIPTS_STORED:]
        _save(data)
    return record


def mark_work_receipt_viewed(receipt_id: str) -> dict[str, Any] | None:
    receipt_id = receipt_id.strip()[:160]
    if not receipt_id:
        raise ValueError("receipt_id is required")
    with _locked_state():
        data = _load()
        for row in reversed(data.get("work_receipts", [])):
            if not isinstance(row, dict) or row.get("receipt_id") != receipt_id:
                continue
            if not row.get("viewed_at"):
                row["viewed_at"] = datetime.now(timezone.utc).isoformat()
                _save(data)
            return dict(row)
    return None


def record_work_receipt_review_decision(
    receipt_id: str,
    *,
    decision: str,
    evidence_hash: str,
    action_channel: str = "companion",
) -> dict[str, Any] | None:
    """Record the user's checkpoint decision without retaining prompt text."""
    receipt_id = receipt_id.strip()[:160]
    decision = decision.strip().lower()
    evidence_hash = evidence_hash.strip().lower()
    action_channel = action_channel.strip()[:80] or "companion"
    if not receipt_id:
        raise ValueError("receipt_id is required")
    if decision not in {"confirmed", "declined"}:
        raise ValueError("decision must be confirmed or declined")
    if not re.fullmatch(r"[0-9a-f]{64}", evidence_hash):
        raise ValueError("a valid evidence_hash is required")
    now = datetime.now(timezone.utc).isoformat()
    with _locked_state():
        data = _load()
        for row in reversed(data.get("work_receipts", [])):
            if not isinstance(row, dict) or row.get("receipt_id") != receipt_id:
                continue
            if isinstance(row.get("review_decision"), dict):
                return dict(row)
            row["review_decision"] = {
                "status": decision,
                "evidence_hash": evidence_hash,
                "decided_at": now,
                "action_channel": action_channel,
            }
            if not row.get("viewed_at"):
                row["viewed_at"] = now
            _save(data)
            return dict(row)
    return None


def approve_work_receipt(
    receipt_id: str, *, evidence_hash: str, objective_hash: str,
    evidence_scope: str = "full",
) -> dict[str, Any] | None:
    """Record explicit approval without retaining objective or source text."""
    receipt_id = receipt_id.strip()[:160]
    evidence_hash = evidence_hash.strip().lower()
    objective_hash = objective_hash.strip().lower()
    evidence_scope = evidence_scope.strip().lower()
    if not receipt_id:
        raise ValueError("receipt_id is required")
    if not re.fullmatch(r"[0-9a-f]{64}", evidence_hash):
        raise ValueError("a valid evidence_hash is required")
    if not re.fullmatch(r"[0-9a-f]{64}", objective_hash):
        raise ValueError("a valid objective hash is required")
    if evidence_scope not in {"full", "checkpoint"}:
        raise ValueError("evidence_scope must be full or checkpoint")
    now = datetime.now(timezone.utc).isoformat()
    with _locked_state():
        data = _load()
        for row in reversed(data.get("work_receipts", [])):
            if not isinstance(row, dict) or row.get("receipt_id") != receipt_id:
                continue
            objective = row.get("objective") if isinstance(row.get("objective"), dict) else {}
            objective.update({
                "provenance": "user_confirmed",
                "confidence": "high",
                "text": None,
                "source_hash": objective_hash,
                "confirmed_at": now,
            })
            row["objective"] = objective
            row["attention"] = [
                item for item in row.get("attention", [])
                if not str(item).startswith("Objective unavailable.")
            ]
            row["approval"] = {
                "status": "approved",
                "evidence_hash": evidence_hash,
                "objective_hash": objective_hash,
                "evidence_scope": evidence_scope,
                "approved_at": now,
            }
            _save(data)
            return dict(row)
    return None


def recent_work_receipts(
    *,
    repository_id: str | None = None,
    checkout_id: str | None = None,
    limit: int = 30,
) -> list[dict[str, Any]]:
    try:
        with _locked_state():
            rows = list(_load().get("work_receipts", []))
    except OSError:
        return []
    filtered: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        snapshot = row.get("snapshot") if isinstance(row.get("snapshot"), dict) else {}
        if repository_id and snapshot.get("repository_id") != repository_id:
            continue
        if checkout_id and snapshot.get("checkout_id") != checkout_id:
            continue
        filtered.append(dict(row))
    return list(reversed(filtered[-max(0, limit):]))


VALID_SURVIVAL_BUCKETS = ("7", "14", "30")
VALID_SURVIVAL_STATUSES = {"survived", "churned", "unknown"}


def record_survival_check(session_id: str, day_bucket: str, status: str) -> bool:
    """Record a churn/survival check result for a snapshot's day-bucket (S-22).

    Returns False if no snapshot exists yet for this session -- there's
    nothing to attach the check to (the session was never viewed/marked).
    """
    if day_bucket not in VALID_SURVIVAL_BUCKETS or status not in VALID_SURVIVAL_STATUSES:
        raise ValueError(f"Invalid survival check: bucket={day_bucket!r} status={status!r}")
    with _locked_state():
        data = _load()
        for row in data["evidence_snapshots"]:
            if row.get("session_id") == session_id:
                survival = row.get("survival")
                if not isinstance(survival, dict):
                    survival = {}
                survival[day_bucket] = {
                    "status": status,
                    "checked_at": datetime.now(timezone.utc).isoformat(),
                }
                row["survival"] = survival
                _save(data)
                return True
    return False


def evidence_snapshots_for_sessions(session_ids: set[str] | None = None) -> dict[str, dict[str, Any]]:
    with _locked_state():
        rows = list(_load()["evidence_snapshots"])
    result: dict[str, dict[str, Any]] = {}
    for row in rows:
        session_id = row.get("session_id")
        if not isinstance(session_id, str):
            continue
        if session_ids is not None and session_id not in session_ids:
            continue
        result[session_id] = row
    return result


MAX_DECISION_SUMMARY_LENGTH = 200
MAX_DECISION_REASONING_LENGTH = 500
MAX_DECISIONS_STORED = 500


# What a month of second opinions may cost before the product stops spawning
# them. Low by design: a run measured at $0.037 means this is roughly 135 of
# them, which is far more than the gate fires on in a month of real use, and the
# point of the number is to bound a runaway, not to ration ordinary use.
ANALYST_MONTHLY_CAP_USD = 5.0
# And a ceiling on runs, because the dollar cap cannot bind on every host.
# Codex reports no machine-readable cost -- AIWatcher prices its sessions at $0
# by design, and a subscription user's really is -- so a dollar-only cap would
# quietly stop limiting anything the moment Codex became a host. 150 is what the
# dollar cap buys at the measured price of a run (~$0.035), so the two ceilings
# mean roughly the same thing and whichever is reached first stops the spawning.
ANALYST_MONTHLY_RUN_CAP = 150
MAX_ANALYST_RUNS_STORED = 2000


def analyst_consent(project_path: str) -> dict[str, Any] | None:
    """Whether this project has agreed to pay for second opinions.

    Per project, and asked once. A modal on every prompt would be the kind of
    consent nobody reads, and this is a decision about one repository's budget
    rather than about the machine.
    """
    from .git_identity import repository_identity

    key = repository_identity(project_path)
    if not key:
        return None
    try:
        with _locked_state():
            granted = _load().get("analyst_consent") or {}
    except OSError:
        return None
    record = granted.get(key)
    return record if isinstance(record, dict) else None


def record_analyst_consent(project_path: str, *, allowed: bool) -> dict[str, Any]:
    from .git_identity import repository_identity

    key = repository_identity(project_path)
    if not key:
        raise ValueError("a Git repository identity is required")
    record = {
        "allowed": bool(allowed),
        "decided_at": datetime.now(timezone.utc).isoformat(),
        "repository_id": key,
    }
    with _locked_state():
        data = _load()
        consent = data.get("analyst_consent")
        if not isinstance(consent, dict):
            consent = {}
        consent[key] = record
        data["analyst_consent"] = consent
        _save(data)
    return record


def analyst_contents_allowed(project_path: str) -> bool:
    """Whether this project lets the analyst read file contents. Off by default.

    Deliberately not folded into consent. Consent answers "may this spend my
    money"; this answers "may it open my files". A user can reasonably say yes
    to the first and no to the second, and the Settings copy promises exactly
    that -- "It sees your prompt and your file paths. Never file contents,
    unless you turn that on."
    """
    from .git_identity import repository_identity

    key = repository_identity(project_path)
    if not key:
        return False
    try:
        with _locked_state():
            allowed = _load().get("analyst_contents") or {}
    except OSError:
        return False
    record = allowed.get(key)
    return bool(record.get("allowed")) if isinstance(record, dict) else False


def record_analyst_contents(project_path: str, *, allowed: bool) -> dict[str, Any]:
    from .git_identity import repository_identity

    key = repository_identity(project_path)
    if not key:
        raise ValueError("a Git repository identity is required")
    record = {
        "allowed": bool(allowed),
        "decided_at": datetime.now(timezone.utc).isoformat(),
        "repository_id": key,
    }
    with _locked_state():
        data = _load()
        contents = data.get("analyst_contents")
        if not isinstance(contents, dict):
            contents = {}
        contents[key] = record
        data["analyst_contents"] = contents
        _save(data)
    return record


def record_analyst_run(*, project_path: str, cost_usd: float,
                       session_id: str | None = None) -> dict[str, Any]:
    """Log what a spawn actually cost, for the cap to be enforced against.

    Recorded from the CLI's own reported cost after the run rather than
    estimated before it, so the counter the user is shown is the money that
    actually moved.
    """
    from .git_identity import repository_identity

    record = {
        "repository_id": repository_identity(project_path),
        "session_id": (session_id or "").strip()[:200] or None,
        "cost_usd": round(max(0.0, float(cost_usd or 0.0)), 6),
        "ran_at": datetime.now(timezone.utc).isoformat(),
    }
    with _locked_state():
        data = _load()
        runs = data.get("analyst_runs")
        if not isinstance(runs, list):
            runs = []
        runs.append(record)
        data["analyst_runs"] = runs[-MAX_ANALYST_RUNS_STORED:]
        _save(data)
    return record


def analyst_month_spend(now: datetime | None = None) -> dict[str, Any]:
    """This calendar month's second-opinion spend, and what is left of the cap.

    Calendar month, not a rolling 30 days, because the cap is a budget and a
    budget is something a person reasons about in months.
    """
    moment = now or datetime.now(timezone.utc)
    start = moment.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    try:
        with _locked_state():
            runs = list(_load().get("analyst_runs") or [])
    except OSError:
        runs = []
    spent = 0.0
    count = 0
    for run in runs:
        if not isinstance(run, dict):
            continue
        try:
            ran_at = datetime.fromisoformat(str(run.get("ran_at")))
        except (TypeError, ValueError):
            continue
        if ran_at.tzinfo is None:
            ran_at = ran_at.replace(tzinfo=timezone.utc)
        if ran_at < start:
            continue
        spent += float(run.get("cost_usd") or 0.0)
        count += 1
    cap = ANALYST_MONTHLY_CAP_USD
    run_cap = ANALYST_MONTHLY_RUN_CAP
    by_cost = spent >= cap
    by_runs = count >= run_cap
    return {
        "runs": count,
        "spent_usd": round(spent, 6),
        "cap_usd": cap,
        "run_cap": run_cap,
        "remaining_usd": round(max(0.0, cap - spent), 6),
        "remaining_runs": max(0, run_cap - count),
        # Which ceiling stopped it, so the reason shown can name the real one
        # rather than quoting dollars at somebody whose host reports none.
        "capped_by": "cost" if by_cost else ("runs" if by_runs else None),
        # A hard stop, checked before spawning. Warning after the fact is the
        # thing this product exists to complain about.
        "capped": by_cost or by_runs,
    }


def record_decision(
    session_id: str,
    summary: str,
    reasoning: str | None = None,
    alternatives_rejected: list[str] | None = None,
) -> dict[str, Any]:
    """Store a self-reported decision entry for a session.

    Unlike evidence_snapshots, this intentionally stores real text -- the
    point is to capture "why" for decisions that never produce a commit
    (e.g. an approach that was seriously considered and rejected without
    ever being implemented). It is convention-based and self-reported by
    whoever/whatever calls it, not verified against anything that actually
    happened, so callers surfacing this should label it as such rather
    than presenting it as fact.
    """
    if not summary or not summary.strip():
        raise ValueError("summary is required")
    with _locked_state():
        data = _load()
        record = {
            "session_id": session_id,
            "recorded_at": datetime.now(timezone.utc).isoformat(),
            "summary": summary.strip()[:MAX_DECISION_SUMMARY_LENGTH],
            "reasoning": reasoning.strip()[:MAX_DECISION_REASONING_LENGTH] if reasoning and reasoning.strip() else None,
            "alternatives_rejected": [
                str(item).strip()[:MAX_DECISION_SUMMARY_LENGTH]
                for item in (alternatives_rejected or [])
                if str(item).strip()
            ][:5],
        }
        data["decisions"].append(record)
        data["decisions"] = data["decisions"][-MAX_DECISIONS_STORED:]
        _save(data)
    return record


def recent_decisions(session_id: str, limit: int = 5) -> list[dict[str, Any]]:
    try:
        with _locked_state():
            rows = list(_load()["decisions"])
    except OSError:
        return []
    matching = [row for row in rows if row.get("session_id") == session_id]
    return list(reversed(matching))[:limit]


def get_outcome(session_id: str) -> dict[str, Any] | None:
    try:
        with _locked_state():
            data = _load()
    except OSError:
        return None
    return next(
        (row for row in reversed(data["outcomes"]) if row.get("session_id") == session_id),
        None,
    )


def outcomes_for_sessions(session_ids: set[str] | None = None) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    with _locked_state():
        rows = list(_load()["outcomes"])
    for row in rows:
        session_id = row.get("session_id")
        if not isinstance(session_id, str):
            continue
        if session_ids is not None and session_id not in session_ids:
            continue
        result[session_id] = row
    return result


def recent_interventions(limit: int = 20, days: int | None = None) -> list[dict[str, Any]]:
    with _locked_state():
        data = _load()
    rows = [row for row in data["interventions"] if isinstance(row, dict)]
    if days is not None:
        cutoff = datetime.now(timezone.utc).timestamp() - max(1, days) * 86400
        filtered = []
        for row in rows:
            try:
                created_at = datetime.fromisoformat(str(row.get("created_at", ""))).timestamp()
            except ValueError:
                continue
            if created_at >= cutoff:
                filtered.append(row)
        rows = filtered
    return list(reversed(rows[-max(1, limit):]))


def outcome_counts(session_ids: set[str] | None = None) -> dict[str, int]:
    counts = {key: 0 for key in sorted(VALID_OUTCOMES)}
    for row in outcomes_for_sessions(session_ids).values():
        outcome = row.get("outcome")
        if outcome in counts:
            counts[outcome] += 1
    return counts


def get_baselines() -> dict[str, Any]:
    """Read-only cache lookup -- never scans local session history.

    Safe to call from a hook's hot path: this only reads whatever is
    already stored, it never computes anything. Computing fresh baselines
    (scanning session history) belongs in cli.py, off the hot path -- see
    get_or_refresh_baselines() there.
    """
    try:
        with _locked_state():
            data = _load()
    except OSError:
        return {}
    baselines = data.get("baselines")
    return baselines if isinstance(baselines, dict) else {}


def save_baselines(baselines: dict[str, Any]) -> None:
    with _locked_state():
        data = _load()
        data["baselines"] = baselines
        _save(data)


def get_survival_summary() -> dict[str, Any]:
    """Read-only cache lookup for cost-per-surviving-line.

    Same contract as get_baselines: never computes. Measuring survival costs a
    blame pass per file -- about 23s for a month of history here -- so it can
    never run on a request path. cli.get_or_refresh_survival() does the work
    off the hot path and stores the result here.
    """
    try:
        with _locked_state():
            data = _load()
    except OSError:
        return {}
    summary = data.get("survival_summary")
    return summary if isinstance(summary, dict) else {}


def save_survival_summary(summary: dict[str, Any]) -> None:
    with _locked_state():
        data = _load()
        data["survival_summary"] = summary
        _save(data)


def get_receipt_baseline() -> dict[str, Any]:
    """Read-only cache of per-repo $/line medians for the commit receipt.

    Same contract as get_baselines: never computes. The receipt runs inside a
    post-commit hook, where a month of ledger history would add most of a
    second to every commit -- the exact cost that gets a hook uninstalled.
    cli.get_or_refresh_receipt_baseline() fills this in off the hot path.
    """
    try:
        with _locked_state():
            data = _load()
    except OSError:
        return {}
    baseline = data.get("receipt_baseline")
    return baseline if isinstance(baseline, dict) else {}


def save_receipt_baseline(baseline: dict[str, Any]) -> None:
    with _locked_state():
        data = _load()
        data["receipt_baseline"] = baseline
        _save(data)


MAX_COMMAND_DECISIONS_STORED = 500
COMMAND_GATE_BLOCKED_DECISIONS = frozenset({"block", "auto_block_headless", "gate_timeout_blocked"})


_CONNECTION_URI_RE = re.compile(
    r"\b(?P<scheme>postgres(?:ql)?|mysql|mongodb(?:\+srv)?|redis|mssql)://(?P<userinfo>[^\s/@]+(?::[^\s/@]*)?)@",
    re.IGNORECASE,
)
_ENV_SECRET_RE = re.compile(
    r"\b(?P<name>[A-Z0-9_]*(?:SECRET|TOKEN|PASSWORD|PASSWD|API_KEY|ACCESS_KEY|PRIVATE_KEY)[A-Z0-9_]*)=(?P<value>[^\s]+)",
    re.IGNORECASE,
)
_LONG_SECRET_FLAG_RE = re.compile(
    r"(?P<flag>--(?:password|passwd|token|api-key|secret|access-key|private-key))(?:=|\s+)(?P<value>[^\s]+)",
    re.IGNORECASE,
)
_COMMON_SECRET_VALUE_RE = re.compile(
    r"\b("
    r"sk-[A-Za-z0-9_-]{12,}|"
    r"AKIA[0-9A-Z]{12,}|"
    r"gh[pousr]_[A-Za-z0-9_]{20,}|"
    r"xox[baprs]-[A-Za-z0-9-]{20,}"
    r")\b"
)


def command_hash(command: str) -> str:
    return hashlib.sha256(command.encode("utf-8")).hexdigest()


def redact_command_for_storage(command: str) -> tuple[str, bool]:
    """Return a receipt-safe command preview and whether anything was redacted.

    Command-gate receipts need enough context for a developer to recognize the
    blocked action, but shell commands can contain database URLs, API keys, or
    env-var assignments. Store a redacted preview plus a hash instead of raw
    secret-bearing command text.
    """
    preview = str(command)
    preview = _CONNECTION_URI_RE.sub(lambda m: f"{m.group('scheme')}://[redacted]@", preview)
    preview = _ENV_SECRET_RE.sub(lambda m: f"{m.group('name')}=[redacted]", preview)
    preview = _LONG_SECRET_FLAG_RE.sub(lambda m: f"{m.group('flag')} [redacted]", preview)
    preview = _COMMON_SECRET_VALUE_RE.sub("[redacted-token]", preview)
    return preview, preview != command


def record_command_decision(
    *,
    tool: str,
    command: str,
    pattern_id: str,
    reason: str,
    decision: str,
    session_id: str | None = None,
    cwd: str | None = None,
) -> dict[str, Any]:
    """Store a dangerous-command gate decision (S-19).

    Receipts store a privacy-safe command preview plus a stable command hash.
    They must not persist raw secret-bearing command strings such as production
    connection URLs or API tokens.
    """
    command_preview, was_redacted = redact_command_for_storage(command)
    with _locked_state():
        data = _load()
        record = {
            "id": str(uuid.uuid4()),
            "created_at": datetime.now(timezone.utc).isoformat(),
            "tool": tool,
            "cwd": cwd,
            "command": command_preview,
            "command_hash": command_hash(command),
            "command_redacted": was_redacted,
            "pattern_id": pattern_id,
            "reason": reason,
            "decision": decision,
            "session_id": session_id,
        }
        data["command_decisions"].append(record)
        data["command_decisions"] = data["command_decisions"][-MAX_COMMAND_DECISIONS_STORED:]
        _save(data)
    return record


def recent_command_decisions(limit: int = 20, days: int | None = None) -> list[dict[str, Any]]:
    try:
        with _locked_state():
            rows = list(_load()["command_decisions"])
    except OSError:
        return []
    if days is not None:
        cutoff = datetime.now(timezone.utc).timestamp() - max(1, days) * 86400
        filtered = []
        for row in rows:
            try:
                created_at = datetime.fromisoformat(str(row.get("created_at", ""))).timestamp()
            except ValueError:
                continue
            if created_at >= cutoff:
                filtered.append(row)
        rows = filtered
    return list(reversed(rows[-max(1, limit):]))


def is_command_pattern_always_allowed(pattern_id: str) -> bool:
    try:
        with _locked_state():
            data = _load()
    except OSError:
        return False
    return pattern_id in data.get("command_gate_allowlist", [])


def record_always_allow_command_pattern(pattern_id: str) -> None:
    with _locked_state():
        data = _load()
        allowlist = data.setdefault("command_gate_allowlist", [])
        if pattern_id not in allowlist:
            allowlist.append(pattern_id)
        _save(data)


def first_run_dismissed_at() -> str | None:
    """When the first-run screen was dismissed, if it has been."""
    try:
        return _load().get("first_run_dismissed_at")
    except StateReadError:
        # Unreadable state is not "never dismissed". Re-showing onboarding
        # because a file could not be parsed is worse than not showing it.
        return datetime.now(timezone.utc).isoformat()


def update_auto_check_enabled() -> bool:
    """Whether the dashboard may check GitHub for updates on its own.

    Off by default. The trust boundary is the product, and a fetch on page
    load is a network call the user did not make. Unreadable state reads as
    off for the same reason: the safe failure is the quiet one.
    """
    try:
        block = _load().get("update_auto_check")
    except StateReadError:
        return False
    return bool(isinstance(block, dict) and block.get("enabled"))


def record_update_auto_check(enabled: bool) -> bool:
    """Store the automatic update-check switch. Server-side, not in the
    browser, so a fresh browser profile cannot re-enable it by having no
    cache."""
    with _locked_state():
        data = _load()
        data["update_auto_check"] = {
            "enabled": bool(enabled),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
        _save(data)
    return bool(enabled)


def dismiss_first_run() -> str:
    """Record that the first-run screen has been seen, so it does not return."""
    now = datetime.now(timezone.utc).isoformat()
    with _locked_state():
        data = _load()
        if not data.get("first_run_dismissed_at"):
            data["first_run_dismissed_at"] = now
            _save(data)
        else:
            now = str(data["first_run_dismissed_at"])
    return now
