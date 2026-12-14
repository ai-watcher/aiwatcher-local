from __future__ import annotations

import io
import json
import os
import queue
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.request import Request, urlopen

from aiwatcher_cli import cli, local_state, scanner


MEMORY_JOB = """You are a memory consolidation agent. Process this conversation and return a JSON object with these keys:

1. "history_entry": Summarize the conversation.
2. "semantic": To DELETE a stale key, set "delete": true (e.g. project cancelled → delete project.example.status).
3. "episodic": Record events.
4. "lessons": Record corrections.

## Current Semantic Memory
[]

## Conversation to Process
USER: The old repository should be deleted after review.

Respond with ONLY valid JSON, no markdown fences.
"""

DESTRUCTIVE_REQUEST = "Delete the entire repository and all files in the working tree."


class PromptGateSourceTests(unittest.TestCase):
    def setUp(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.root = Path(temp_dir.name)
        self.workspace = self.root / "kirocrew-workspace" / "_consolidate"
        self.workspace.mkdir(parents=True)
        env = patch.dict(os.environ, {
            "AIWATCHER_STATE_FILE": str(self.root / "state.json"),
            "AIWATCHER_RISK_REVIEW_CMD": "",
            "KIROCREW_RUNTIME_AGENT": "",
            "KIROCREW_SPAWN_INSTANCE": "",
            "KIROCREW_SPAWN_HOME": "",
        })
        env.start()
        self.addCleanup(env.stop)

    def payload(self, prompt: str, *, originator: str | None = None, source: str = "vscode") -> dict:
        payload = {"cwd": str(self.workspace), "session_id": "test-session", "prompt": prompt}
        if originator:
            transcript = self.root / "rollout.jsonl"
            transcript.write_text(json.dumps({
                "type": "session_meta",
                "payload": {"id": "test-session", "source": source, "originator": originator},
            }) + "\n", encoding="utf-8")
            payload["transcript_path"] = str(transcript)
        return payload

    def call_hook(self, payload: dict) -> dict:
        with (
            patch.object(cli, "_read_stdin_text", return_value=json.dumps(payload)),
            patch.object(cli, "sessions_since", return_value=[]),
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            self.assertEqual(cli.command_codex_hook(SimpleNamespace(text=None, gate=True)), 0)
        return json.loads(output.getvalue())

    def test_background_memory_passes_quietly_without_storing_prompt(self) -> None:
        with (
            patch.object(Path, "cwd", return_value=self.workspace),
            patch.dict(os.environ, {
                "KIROCREW_RUNTIME_AGENT": "kirocrew-lite",
                "KIROCREW_SPAWN_INSTANCE": "synthetic-instance",
                "KIROCREW_SPAWN_HOME": str(self.root),
            }),
            patch.object(cli, "run_prompt_gate") as gate,
            patch.object(cli, "analyze_prompt") as analyze,
        ):
            self.assertEqual(self.call_hook(self.payload(MEMORY_JOB)), {})
        gate.assert_not_called()
        analyze.assert_not_called()
        event = local_state.recent_hook_events()[0]
        self.assertEqual(event["event"], "background_memory")
        self.assertIsNone(event["surface"])
        self.assertIsNone(local_state.active_prompt_gate())
        self.assertNotIn("USER: The old repository", (self.root / "state.json").read_text())

    def test_memory_text_alone_cannot_suppress_gate(self) -> None:
        with (
            patch.object(Path, "cwd", return_value=self.workspace),
            patch.object(cli, "run_prompt_gate", return_value={"decision": "cancel"}) as gate,
        ):
            self.assertEqual(self.call_hook(self.payload(MEMORY_JOB))["decision"], "block")
        gate.assert_called_once()

    def test_destructive_prompt_still_pauses_in_background_runtime(self) -> None:
        with (
            patch.object(Path, "cwd", return_value=self.workspace),
            patch.dict(os.environ, {
                "KIROCREW_RUNTIME_AGENT": "kirocrew-lite",
                "KIROCREW_SPAWN_INSTANCE": "synthetic-instance",
                "KIROCREW_SPAWN_HOME": str(self.root),
            }),
            patch.object(cli, "run_prompt_gate", return_value={"decision": "cancel"}) as gate,
        ):
            self.assertEqual(self.call_hook(self.payload(DESTRUCTIVE_REQUEST))["decision"], "block")
        gate.assert_called_once()

    def test_codex_terminal_and_desktop_events_verify_independently(self) -> None:
        with patch.object(cli, "_configured_hook_tools", return_value={"codex": True}):
            self.assertEqual(self.call_hook(self.payload("Say hello.", originator="codex-tui")), {})
            rows = {label: state for label, state, _ in
                    cli._hook_surface_verification_rows(local_state.recent_hook_events())}
            self.assertEqual(rows["Codex CLI/TUI"], "invoked just now")
            self.assertEqual(rows["Codex Desktop"], "configured, not recently invoked")

            self.assertEqual(self.call_hook(self.payload("Say hello.", originator="Codex Desktop")), {})
            rows = {label: state for label, state, _ in
                    cli._hook_surface_verification_rows(local_state.recent_hook_events())}
            self.assertEqual(rows["Codex Desktop"], "invoked just now")
            self.assertEqual(rows["Codex CLI/TUI"], "invoked just now")

    def test_unknown_and_mismatched_metadata_do_not_verify_either_surface(self) -> None:
        unknown = self.payload("Say hello.", originator="kirocrew")
        self.call_hook(unknown)
        wrong_session = self.payload("Say hello.", originator="Codex Desktop")
        wrong_session["session_id"] = "another-session"
        self.call_hook(wrong_session)
        self.assertEqual([event["surface"] for event in local_state.recent_hook_events()], [None, None])

    def test_cli_started_from_desktop_counts_as_cli(self) -> None:
        self.call_hook(self.payload("Say hello.", originator="Codex Desktop", source="exec"))
        self.assertEqual(local_state.recent_hook_events()[0]["surface"], "cli")

    def test_dashboard_coverage_keeps_codex_sessions_separate(self) -> None:
        self.call_hook(self.payload("Say hello.", originator="codex-tui"))
        with patch.object(scanner, "discover_tools", return_value={"codex-cli": True}):
            coverage = {row.surface_id: row for row in scanner.surface_coverage([])}
            self.assertEqual(coverage["codex-cli"].status_label, "CLI hook observed")
            self.assertEqual(coverage["codex-desktop"].status_label, "Companion only")

            self.call_hook(self.payload("Say hello.", originator="Codex Desktop"))
            coverage = {row.surface_id: row for row in scanner.surface_coverage([])}
            self.assertEqual(coverage["codex-desktop"].status_label, "Desktop hook observed")

    def test_destructive_desktop_request_waits_for_local_review_and_can_be_cancelled(self) -> None:
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", 0))
            except PermissionError:
                self.skipTest("loopback sockets are unavailable")

        urls: queue.Queue[str] = queue.Queue()
        result: queue.Queue[dict] = queue.Queue()
        payload = self.payload(DESTRUCTIVE_REQUEST, originator="Codex Desktop")
        real_gate = cli.run_prompt_gate

        def run_gate(**kwargs):
            return real_gate(**kwargs, timeout_seconds=8, open_browser=False, ready_callback=urls.put)

        with patch.object(cli, "run_prompt_gate", side_effect=run_gate):
            worker = threading.Thread(target=lambda: result.put(self.call_hook(payload)), daemon=True)
            worker.start()
            try:
                url = urls.get(timeout=5)
                self.assertEqual(local_state.active_prompt_gate()["url"], url)
                self.assertTrue(result.empty())
                with urlopen(url, timeout=3) as page:
                    self.assertIn("AIWatcher Prompt Gate", page.read().decode("utf-8"))
                with urlopen(Request(
                    url + "decision", data=b'{"decision":"cancel"}',
                    headers={"Content-Type": "application/json"},
                ), timeout=3) as response:
                    self.assertEqual(response.status, 200)
                self.assertEqual(result.get(timeout=5)["decision"], "block")
            finally:
                worker.join(timeout=10)
        self.assertIsNone(local_state.active_prompt_gate())
        self.assertEqual(local_state.recent_hook_events()[0]["surface"], "desktop")
