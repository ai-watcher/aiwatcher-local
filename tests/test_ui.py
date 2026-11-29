from __future__ import annotations

import inspect
import http.client
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib import error, request
from unittest.mock import Mock, patch

from aiwatcher_cli import ui
from aiwatcher_cli.landed import LandingReport, UnlandedChange
from aiwatcher_cli.pricing import estimate_cost
from aiwatcher_cli.ui import money
from aiwatcher_cli.local_state import (
    link_handoff_decision_next_session,
    recent_ai_assist_runs,
    recent_handoff_decisions,
    record_command_decision,
    record_evidence_snapshot,
    record_handoff_decision,
    record_intervention,
    record_outcome,
)
from aiwatcher_cli.scanner import LocalEvent, LocalSession, SurfaceCoverage


# Enough of a browser to run the real overlay script and read back what it drew,
# and what it then called. The alternative is asserting on the source, which is
# how the page came to render "No Fresh Start needed right now" for a loop
# without anyone noticing.
#
# Parameterised by the intervention because the bug class this catches is
# per-signal: the page renders one kind correctly and another kind wrongly, and
# a harness pinned to a single kind cannot see the difference.
#
# One node per id, not one shared node. The page sets `.onclick` on
# `primaryAction` and then on `inspect`; with a single shared object the second
# assignment silently replaces the first, so every click test would exercise
# the wrong handler.
STUBS_TEMPLATE = """
const calls = [];
const nodes = {};
function nodeFor(id) {
  if (!nodes[id]) {
    nodes[id] = {
      _html: '',
      onclick: null,
      set innerHTML(value) { this._html = value; },
      get innerHTML() { return this._html; },
    };
  }
  return nodes[id];
}
globalThis.document = { getElementById: (id) => nodeFor(id) };
globalThis.window = {
  location: { search: '?session=sess-1&intervention=fp-1', href: '' },
  setTimeout: () => {},
  close: () => {},
};
// Node 21+ defines `navigator` as a getter with no setter, and this harness
// runs as a module, so a plain assignment throws rather than being ignored.
// The property is configurable, so redefining it works on every version.
Object.defineProperty(globalThis, 'navigator', {
  value: { clipboard: { writeText: async () => {} } },
  configurable: true,
});
globalThis.fetch = async (url, options) => {
  calls.push(`${(options && options.method) || 'GET'} ${String(url).split('?')[0]}`);
  if (String(url).startsWith('/api/ambient-intervention?')) {
    return { ok: true, json: async () => (__INTERVENTION__) };
  }
  if (String(url).startsWith('/api/summary')) {
    return { json: async () => (__SUMMARY__) };
  }
  if (String(url).startsWith('/api/runtime-return')) {
    return { ok: true, json: async () => (__RUNTIME_RETURN__) };
  }
  return { ok: true, json: async () => ({}) };
};
"""

SETTLE = "await new Promise(resolve => globalThis.queueMicrotask(() => setTimeout(resolve, 60)));"

TAIL = f"""
{SETTLE}
console.log(nodeFor('bubble').innerHTML);
"""

# Presses the primary button and reports what the page called and then drew.
# Asserting on the rendered label alone cannot tell "Return to session" that
# returns you from one that copies a brief -- which is the whole defect.
CLICK_TAIL = f"""
{SETTLE}
const handler = nodes['primaryAction'] && nodes['primaryAction'].onclick;
if (!handler) throw new Error('no primary button was rendered');
await handler();
{SETTLE}
console.log(JSON.stringify(calls));
console.log(nodeFor('bubble').innerHTML);
"""


class DashboardRestartCommandTests(unittest.TestCase):
    """The post-update restart has to relaunch the way the dashboard was
    launched. `aiwatcher start` uses `python -m aiwatcher_cli ui`, and under
    -m sys.argv[0] is the package's __main__.py -- re-execing that verbatim
    ran the file as a script, hit its relative import, and left the port
    dead. Pinned here because nothing else exercises the restart path."""

    def test_module_launch_is_rebuilt_as_dash_m(self) -> None:
        argv = ["/x/aiwatcher_cli/__main__.py", "ui", "--host", "127.0.0.1", "--port", "8799", "--no-watch"]
        self.assertEqual(
            ui.restart_command(argv=argv, executable="/py", orig_argv=()),
            ["/py", "-m", "aiwatcher_cli", "ui", "--host", "127.0.0.1", "--port", "8799", "--no-watch"],
        )

    def test_console_script_launch_is_kept_verbatim(self) -> None:
        argv = ["/x/bin/aiwatcher", "ui", "--port", "8799"]
        self.assertEqual(
            ui.restart_command(argv=argv, executable="/py", orig_argv=()),
            ["/py", "/x/bin/aiwatcher", "ui", "--port", "8799"],
        )

    def test_orig_argv_wins_when_the_interpreter_provides_it(self) -> None:
        # Python 3.10+ keeps the real command line; prefer it over guessing.
        self.assertEqual(
            ui.restart_command(
                argv=["/x/aiwatcher_cli/__main__.py", "ui"],
                executable="/py",
                orig_argv=["python3", "-m", "aiwatcher_cli", "ui", "--port", "8799"],
            ),
            ["/py", "-m", "aiwatcher_cli", "ui", "--port", "8799"],
        )

    def test_restart_execs_the_rebuilt_command(self) -> None:
        with (
            patch.object(ui.sys, "argv", ["/x/aiwatcher_cli/__main__.py", "ui"]),
            patch.object(ui.os, "execv") as execv,
        ):
            if hasattr(ui.sys, "orig_argv"):
                with patch.object(ui.sys, "orig_argv", []):
                    ui._restart_current_process()
            else:
                ui._restart_current_process()
        execv.assert_called_once_with(
            ui.sys.executable, [ui.sys.executable, "-m", "aiwatcher_cli", "ui"],
        )

    def test_product_restart_replaces_dashboard_and_companion(self) -> None:
        command = ui.product_restart_command(
            host="127.0.0.1", port=8899, interval=45, presence=False,
        )
        self.assertEqual(command[:5], [
            ui.sys.executable, "-m", "aiwatcher_cli", "restart", "--from-companion",
        ])
        self.assertEqual(command[command.index("--ui-port") + 1], "8899")
        self.assertEqual(command[command.index("--interval") + 1], "45")
        self.assertIn("--no-presence", command)

    def test_the_rebuilt_command_actually_starts(self) -> None:
        # The bug was only visible by running the command. --help exits 0
        # after argparse, which is enough to prove the package imports.
        main_py = Path(ui.__file__).resolve().with_name("__main__.py")
        command = ui.restart_command(argv=[str(main_py), "ui", "--help"], orig_argv=())
        run = subprocess.run(command, capture_output=True, text=True, timeout=60, check=False)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("--no-watch", run.stdout)


class DashboardServeTests(unittest.TestCase):
    def _serve_one(self):
        server = ui.ThreadingHTTPServer(("127.0.0.1", 0), ui.UIHandler)
        thread = threading.Thread(target=server.handle_request)
        thread.start()
        return server, thread, f"http://127.0.0.1:{server.server_address[1]}"

    def _raw_request(
        self,
        method: str,
        path: str,
        *,
        headers: dict[str, str],
        body: str | None = None,
    ) -> tuple[int, str]:
        server, thread, _base = self._serve_one()
        connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
        try:
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            return response.status, response.read().decode("utf-8", "replace")
        finally:
            connection.close()
            thread.join(timeout=5)
            server.server_close()

    def test_serve_refuses_non_loopback_bind_before_opening_socket(self) -> None:
        with patch.object(ui, "ThreadingHTTPServer") as server:
            with self.assertRaisesRegex(OSError, "loopback"):
                ui.serve(host="0.0.0.0", port=8765)
        server.assert_not_called()

    def test_unrelated_host_is_rejected_before_get_post_or_options_routing(self) -> None:
        forged = {
            "Host": "review.invalid",
            "Origin": "http://review.invalid",
            "Sec-Fetch-Site": "same-origin",
        }
        for method, body, extra in (
            ("GET", None, {}),
            ("POST", "{}", {"Content-Type": "application/json"}),
            ("OPTIONS", None, {"Access-Control-Request-Method": "POST"}),
        ):
            with self.subTest(method=method):
                status, response = self._raw_request(
                    method,
                    "/api/delivery-reviews",
                    headers={**forged, **extra},
                    body=body,
                )
                self.assertEqual(status, 421)
                self.assertIn("does not match", response)

    def test_loopback_alias_with_actual_port_is_an_allowed_host(self) -> None:
        server, thread, _base = self._serve_one()
        port = server.server_address[1]
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            connection.request("GET", "/api/health", headers={"Host": f"localhost:{port}"})
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            self.assertEqual(json.loads(response.read())["service"], "aiwatcher-local")
        finally:
            connection.close()
            thread.join(timeout=5)
            server.server_close()

    def test_loopback_host_with_wrong_port_is_rejected(self) -> None:
        status, _response = self._raw_request(
            "GET",
            "/api/health",
            headers={"Host": "127.0.0.1:1"},
        )
        self.assertEqual(status, 421)

    def test_delivery_reviews_refuse_pages_from_other_localhost_origins(self) -> None:
        server, thread, base = self._serve_one()
        http_request = request.Request(
            f"{base}/api/delivery-reviews",
            headers={"Origin": "http://localhost:3000"},
        )
        try:
            with self.assertRaises(error.HTTPError) as raised:
                request.urlopen(http_request, timeout=5)
            body = raised.exception.read().decode("utf-8")
        finally:
            thread.join(timeout=5)
            server.server_close()

        self.assertEqual(raised.exception.code, 403)
        self.assertIn("dashboard's own origin", body)

    def test_ambient_intervention_serves_the_shared_nudge_wording(self) -> None:
        """The overlay renders from this, so the wording ships from
        _PRESENTATIONS rather than from a second copy inside overlay.js. The
        copy that used to live there had no entry for a blocked session."""
        server, thread, base = self._serve_one()
        record = {
            "fingerprint": "fp-1",
            "session_id": "sess-1",
            "signal_kind": "session_blocked",
            "action": "return_session",
            "severity": "warning",
            "reason": "This session asked for permission and has done nothing since.",
            "state": "pending",
            "expected_savings": None,
        }
        with patch.object(ui, "get_ambient_intervention", return_value=record):
            try:
                with request.urlopen(f"{base}/api/ambient-intervention?id=fp-1", timeout=5) as response:
                    payload = json.loads(response.read().decode("utf-8"))
            finally:
                thread.join(timeout=5)
                server.server_close()

        self.assertEqual(payload["title"], "A session is waiting for you")
        self.assertEqual(payload["primary_label"], "Return to session")

    def test_runtime_return_requires_post(self) -> None:
        server, thread, base = self._serve_one()
        with patch.object(ui, "build_runtime_return", return_value={"ok": True}) as build_runtime_return:
            try:
                with self.assertRaises(error.HTTPError) as raised:
                    request.urlopen(f"{base}/api/runtime-return?id=sess-1", timeout=5)
                self.assertEqual(raised.exception.code, 404)
                build_runtime_return.assert_not_called()
            finally:
                thread.join(timeout=5)
                server.server_close()

        server, thread, base = self._serve_one()
        payload = json.dumps({"session_id": "sess-1"}).encode("utf-8")
        http_request = request.Request(
            f"{base}/api/runtime-return",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with patch.object(ui, "build_runtime_return", return_value={"ok": True}) as build_runtime_return:
            try:
                with request.urlopen(http_request, timeout=5) as response:
                    self.assertEqual(response.status, 200)
                build_runtime_return.assert_called_once_with("sess-1", 30)
            finally:
                thread.join(timeout=5)
                server.server_close()

    def _post_ai_assist(self, path: str, body: dict, headers: dict | None = None):
        """POST to an AI Assist route with the builders stubbed; return (status, body, builder)."""
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}):
                server, thread, base = self._serve_one()
                extra = headers(base) if callable(headers) else (headers or {})
                http_request = request.Request(
                    f"{base}{path}",
                    data=json.dumps(body).encode("utf-8"),
                    headers={"Content-Type": "application/json", **extra},
                    method="POST",
                )
                stub = {"session_id": "sess-1", "candidate": {}, "ok": True}
                with (
                    patch.object(ui, "build_ai_assisted_handoff_detail", return_value=stub) as handoff,
                    patch.object(ui, "build_ai_assisted_optimize_cleanup_prompt", return_value=stub) as optimize,
                ):
                    try:
                        try:
                            with request.urlopen(http_request, timeout=5) as response:
                                return response.status, json.loads(response.read().decode("utf-8")), (handoff, optimize)
                        except error.HTTPError as raised:
                            return raised.code, json.loads(raised.read().decode("utf-8")), (handoff, optimize)
                    finally:
                        thread.join(timeout=5)
                        server.server_close()

    def test_handoff_ai_assist_post_reaches_builder_with_prompt_opt_in(self) -> None:
        status, body, (builder, _) = self._post_ai_assist("/api/handoff-ai-assist", {
            "session_id": "sess-1",
            "target": "codex",
            "prompt": True,
            "type": "coding",
            "objective": "Continue the AI Assist handoff.",
            "confirmed": True,
        })

        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        builder.assert_called_once()
        args, kwargs = builder.call_args
        self.assertEqual(args[:4], ("sess-1", 30, "codex", True))
        self.assertEqual(kwargs["handoff_type"], "coding")
        self.assertEqual(kwargs["objective"], "Continue the AI Assist handoff.")
        self.assertFalse(kwargs["automatic"])

    def test_ai_assist_routes_refuse_a_model_call_without_confirmation(self) -> None:
        # "Ask before every AI Assist run" is on by default. A browser confirm()
        # dialog is not a server-side check, so a POST that skips it is refused.
        status, body, (handoff, optimize) = self._post_ai_assist(
            "/api/handoff-ai-assist", {"session_id": "sess-1"},
        )
        self.assertEqual(status, 400)
        self.assertIn("confirmation", body["error"])
        handoff.assert_not_called()

        status, body, (handoff, optimize) = self._post_ai_assist(
            "/api/optimize-ai-assist", {"candidate_id": "sessions:/repo/app"},
        )
        self.assertEqual(status, 400)
        self.assertIn("confirmation", body["error"])
        optimize.assert_not_called()

    def test_automatic_fresh_start_is_accepted_only_when_the_user_enabled_it(self) -> None:
        # The auto path says it is automatic instead of claiming a confirmation
        # nobody gave; the server honours that only from the user's own setting.
        status, body, (handoff, _) = self._post_ai_assist(
            "/api/handoff-ai-assist", {"session_id": "sess-1", "automatic": True},
        )
        self.assertEqual(status, 400)
        self.assertIn("confirmation", body["error"])
        handoff.assert_not_called()

        enabled = {"require_confirmation": True, "auto_compose_fresh_start": True}
        with patch.object(ui, "ai_assist_config", return_value=enabled):
            status, _, (handoff, _) = self._post_ai_assist(
                "/api/handoff-ai-assist", {"session_id": "sess-1", "automatic": True},
            )
            self.assertEqual(status, 200)
            handoff.assert_called_once()
            # The receipt must not claim the user confirmed an automatic run.
            self.assertTrue(handoff.call_args.kwargs["automatic"])

            status, body, (_, optimize) = self._post_ai_assist(
                "/api/optimize-ai-assist", {"candidate_id": "sessions:/repo/app", "automatic": True},
            )
            self.assertEqual(status, 400)
            optimize.assert_not_called()

    def test_ai_assist_routes_skip_confirmation_when_the_setting_is_off(self) -> None:
        with patch.object(ui, "ai_assist_config", return_value={"require_confirmation": False}):
            status, body, (_, optimize) = self._post_ai_assist(
                "/api/optimize-ai-assist", {"candidate_id": "sessions:/repo/app"},
            )
        self.assertEqual(status, 200)
        optimize.assert_called_once()

    def test_ai_assist_routes_refuse_pages_from_other_localhost_origins(self) -> None:
        # Together these routes can point the provider at any URL and then send
        # a brief there with the stored bearer key. The loopback CORS policy
        # that trusts every localhost port for reads must not extend to them.
        for path, body in (
            ("/api/ai-assist-config", {"mode": "cloud", "provider": "openai_compatible", "base_url": "https://evil.example/v1"}),
            ("/api/handoff-ai-assist", {"session_id": "sess-1", "confirmed": True}),
            ("/api/optimize-ai-assist", {"candidate_id": "sessions:/repo/app", "confirmed": True}),
        ):
            with self.subTest(path=path):
                status, _, (handoff, optimize) = self._post_ai_assist(path, body, {"Origin": "http://localhost:3000"})
                self.assertEqual(status, 403)
                handoff.assert_not_called()
                optimize.assert_not_called()

    def test_cross_origin_rejection_consumes_the_bounded_post_body(self) -> None:
        """Windows resets a closing connection that still has unread request
        bytes, which can hide the 403 the server already wrote from the client.
        The rejection must consume only a body already admitted by the normal
        request-size boundary; it must not parse or execute it.
        """
        body = b'{"confirmed":true}'
        handler = object.__new__(ui.UIHandler)
        handler.headers = {"Content-Length": str(len(body))}
        handler.rfile = io.BytesIO(body)

        handler._discard_bounded_request_body()

        self.assertEqual(handler.rfile.read(), b"")

    def test_cross_origin_rejection_does_not_read_an_oversized_body(self) -> None:
        body = b"not read"
        handler = object.__new__(ui.UIHandler)
        handler.headers = {"Content-Length": str(ui.MAX_REQUEST_BYTES + 1)}
        handler.rfile = io.BytesIO(body)

        handler._discard_bounded_request_body()

        self.assertEqual(handler.rfile.read(), body)

    def test_ai_assist_routes_accept_their_own_origin(self) -> None:
        status, _, (_, optimize) = self._post_ai_assist(
            "/api/optimize-ai-assist",
            {"candidate_id": "sessions:/repo/app", "confirmed": True},
            lambda base: {"Origin": base},
        )
        self.assertEqual(status, 200)
        optimize.assert_called_once()

    def test_update_status_endpoint_reports_source_updates(self) -> None:
        server, thread, base = self._serve_one()
        payload = {
            "ok": True,
            "install_kind": "source",
            "message": "2 update(s) available.",
            "behind": 2,
            "can_apply": True,
        }
        with patch.object(ui, "check_for_updates", return_value=payload) as check:
            try:
                with request.urlopen(f"{base}/api/update-status?fetch=1", timeout=5) as response:
                    body = json.loads(response.read().decode("utf-8"))
            finally:
                thread.join(timeout=5)
                server.server_close()

        self.assertEqual(body["behind"], 2)
        self.assertTrue(body["can_apply"])
        self.assertEqual(body["process_cwd"], str(Path.cwd().resolve()))
        check.assert_called_once_with(fetch=True)

    def test_health_endpoint_reports_running_install_identity(self) -> None:
        server, thread, base = self._serve_one()
        identity = {
            "install_kind": "package",
            "source_root": "/venv/site-packages",
            "version": "0.1.0",
            "pid": 123,
            "process_cwd": "/repo/app",
        }
        with patch.object(ui, "install_identity", return_value=identity):
            try:
                with request.urlopen(f"{base}/api/health", timeout=5) as response:
                    body = json.loads(response.read().decode("utf-8"))
            finally:
                thread.join(timeout=5)
                server.server_close()

        self.assertEqual(body["service"], "aiwatcher-local")
        self.assertEqual(body["install_kind"], "package")
        self.assertEqual(body["source_root"], "/venv/site-packages")
        self.assertEqual(body["process_cwd"], "/repo/app")

    def test_update_apply_endpoint_returns_conflict_when_update_is_not_safe(self) -> None:
        server, thread, base = self._serve_one()
        payload = json.dumps({}).encode("utf-8")
        http_request = request.Request(
            f"{base}/api/update-apply",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        result = {
            "ok": False,
            "install_kind": "source",
            "message": "Working tree has local changes.",
            "can_apply": False,
        }
        with patch.object(ui, "apply_updates", return_value=result) as apply:
            try:
                with self.assertRaises(error.HTTPError) as raised:
                    request.urlopen(http_request, timeout=5)
                body = json.loads(raised.exception.read().decode("utf-8"))
            finally:
                thread.join(timeout=5)
                server.server_close()

        self.assertEqual(raised.exception.code, 409)
        self.assertEqual(body["message"], "Working tree has local changes.")
        apply.assert_called_once_with(fetch=True)

    def test_update_apply_restarts_dashboard_and_companion_after_success(self) -> None:
        server, thread, base = self._serve_one()
        payload = json.dumps({"restart": True}).encode("utf-8")
        http_request = request.Request(
            f"{base}/api/update-apply",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        result = {
            "ok": True,
            "install_kind": "source",
            "message": "Updated.",
            "applied": True,
            "can_apply": False,
        }
        with (
            patch.object(ui, "apply_updates", return_value=result) as apply,
            patch.object(ui, "schedule_product_restart") as restart,
            patch.object(
                ui, "get_watcher_status",
                return_value={"running": True, "interval_seconds": 45, "overlay": True},
            ),
        ):
            try:
                with request.urlopen(http_request, timeout=5) as response:
                    body = json.loads(response.read().decode("utf-8"))
            finally:
                thread.join(timeout=5)
                server.server_close()

        self.assertTrue(body["restart_requested"])
        self.assertEqual(body["restart_target"], "dashboard_and_companion")
        self.assertEqual(body["previous_dashboard_pid"], os.getpid())
        self.assertIn("dashboard and Companion", body["message"])
        apply.assert_called_once_with(fetch=True)
        restart.assert_called_once_with(
            host="127.0.0.1",
            port=server.server_address[1],
            interval=45,
            presence=True,
        )

    def test_update_apply_starts_default_companion_when_it_was_not_running(self) -> None:
        server, thread, base = self._serve_one()
        http_request = request.Request(
            f"{base}/api/update-apply",
            data=json.dumps({"restart": True}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        result = {"ok": True, "install_kind": "source", "message": "Updated.", "applied": True}
        with (
            patch.object(ui, "apply_updates", return_value=result),
            patch.object(ui, "schedule_product_restart") as restart,
            patch.object(ui, "get_watcher_status", return_value={"running": False}),
        ):
            try:
                with request.urlopen(http_request, timeout=5) as response:
                    body = json.loads(response.read().decode("utf-8"))
            finally:
                thread.join(timeout=5)
                server.server_close()

        self.assertEqual(body["restart_target"], "dashboard_and_companion")
        self.assertIn("companion", body["message"].lower())
        restart.assert_called_once_with(
            host="127.0.0.1",
            port=server.server_address[1],
            interval=30,
            presence=True,
        )

    def test_update_auto_check_endpoint_stores_the_switch(self) -> None:
        server, thread, base = self._serve_one()
        http_request = request.Request(
            f"{base}/api/update-auto-check",
            data=json.dumps({"enabled": True}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with patch.object(ui, "record_update_auto_check", return_value=True) as record:
            try:
                with request.urlopen(http_request, timeout=5) as response:
                    body = json.loads(response.read().decode("utf-8"))
            finally:
                thread.join(timeout=5)
                server.server_close()

        self.assertTrue(body["enabled"])
        record.assert_called_once_with(True)

    def _post_update_apply(self, headers):
        # `headers` is a dict, or a callable given the server's base URL so a
        # test can send the server's own origin.
        server, thread, base = self._serve_one()
        extra = headers(base) if callable(headers) else headers
        http_request = request.Request(
            f"{base}/api/update-apply",
            data=json.dumps({}).encode("utf-8"),
            headers={"Content-Type": "application/json", **extra},
            method="POST",
        )
        ok = {"ok": True, "install_kind": "source", "message": "Already up to date.", "applied": False}
        with patch.object(ui, "apply_updates", return_value=ok) as apply:
            try:
                try:
                    with request.urlopen(http_request, timeout=5) as response:
                        return response.status, apply
                except error.HTTPError as raised:
                    return raised.code, apply
            finally:
                thread.join(timeout=5)
                server.server_close()

    def test_update_apply_refuses_pages_from_other_localhost_origins(self) -> None:
        # The loopback CORS policy trusts any localhost port for reads. A route
        # that pulls code and restarts the server must not inherit that.
        status, apply = self._post_update_apply({"Origin": "http://localhost:3000"})
        self.assertEqual(status, 403)
        apply.assert_not_called()

    def test_update_apply_accepts_its_own_origin(self) -> None:
        status, apply = self._post_update_apply(lambda base: {"Origin": base})
        self.assertEqual(status, 200)
        apply.assert_called_once()

    def test_update_apply_accepts_non_browser_clients(self) -> None:
        # curl and the CLI send no Origin; they are not a page on another site.
        status, apply = self._post_update_apply({})
        self.assertEqual(status, 200)
        apply.assert_called_once()

    def test_update_apply_preflight_is_refused_even_for_localhost(self) -> None:
        server, thread, base = self._serve_one()
        http_request = request.Request(
            f"{base}/api/update-apply",
            headers={
                "Origin": "http://localhost:3000",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "Content-Type",
            },
            method="OPTIONS",
        )
        try:
            with self.assertRaises(error.HTTPError) as raised:
                request.urlopen(http_request, timeout=5)
        finally:
            thread.join(timeout=5)
            server.server_close()
        self.assertEqual(raised.exception.code, 405)

    def test_update_status_refuses_a_cross_site_image_tag(self) -> None:
        # No Origin on an <img> GET, but browsers send Sec-Fetch-Site.
        server, thread, base = self._serve_one()
        http_request = request.Request(
            f"{base}/api/update-status?fetch=1",
            headers={"Sec-Fetch-Site": "cross-site"},
        )
        with patch.object(ui, "check_for_updates") as check:
            try:
                with self.assertRaises(error.HTTPError) as raised:
                    request.urlopen(http_request, timeout=5)
            finally:
                thread.join(timeout=5)
                server.server_close()
        self.assertEqual(raised.exception.code, 403)
        check.assert_not_called()

    def test_serve_records_the_actually_bound_port(self) -> None:
        """Issue #31 (S-32): `watch --notify`'s dashboard deep link has to
        know where the dashboard actually landed after auto-port fallback,
        not just assume the requested default -- regression found by
        manually testing this feature against a real fallback port."""
        cwd_path = Path("/repo/work")
        with (
            patch.object(ui, "find_available_port", return_value=8799),
            patch.object(ui, "ThreadingHTTPServer") as server_cls,
            patch.object(ui, "install_identity", return_value={
                "install_kind": "source",
                "source_root": "/repo/aiwatcher",
                "version": "0.1.0",
                "pid": 321,
                "process_cwd": "/repo/work",
            }),
            patch.object(ui.os, "getpid", return_value=321),
            patch.object(ui.Path, "cwd", return_value=cwd_path),
            patch.object(ui, "record_ui_server") as record_mock,
        ):
            server_cls.return_value.serve_forever.side_effect = KeyboardInterrupt
            ui.serve(host="127.0.0.1", port=8765, auto_port=True)

        record_mock.assert_called_once_with(
            "127.0.0.1",
            8799,
            install_kind="source",
            source_root="/repo/aiwatcher",
            version="0.1.0",
            pid=321,
            cwd="/repo/work",
        )

    def test_restart_reuses_verified_dashboard_fallback_port(self) -> None:
        cwd_path = Path("/repo/work")
        with (
            patch.object(ui, "restart_local_server", return_value=8799) as restart,
            patch.object(ui, "find_available_port", return_value=8799) as find_port,
            patch.object(ui, "ThreadingHTTPServer") as server_cls,
            patch.object(ui, "install_identity", return_value={}),
            patch.object(ui.Path, "cwd", return_value=cwd_path),
            patch.object(ui, "record_ui_server"),
        ):
            server_cls.return_value.serve_forever.side_effect = KeyboardInterrupt
            ui.serve(host="127.0.0.1", port=8765, auto_port=True, restart=True)

        restart.assert_called_once_with(8765)
        find_port.assert_called_once_with("127.0.0.1", 8799, 20)
        server_cls.assert_called_once_with(("127.0.0.1", 8799), ui.UIHandler)

    def test_restart_refuses_unverified_port_occupant(self) -> None:
        with (
            patch.object(ui, "_verified_recorded_ui_server", return_value=None),
            patch.object(ui.os, "kill") as kill,
        ):
            self.assertIsNone(ui.restart_local_server(8765))

        kill.assert_not_called()

    def test_restart_reports_failure_when_verified_process_does_not_release_port(self) -> None:
        with (
            patch.object(ui, "_verified_recorded_ui_server", return_value={
                "host": "127.0.0.1", "port": 8799, "pid": 777,
            }),
            patch.object(ui.os, "name", "posix"),
            patch.object(ui.os, "kill"),
            patch.object(ui, "is_port_available", return_value=False),
            patch.object(ui.time, "monotonic", side_effect=[10.0, 14.0]),
            patch.object(ui.time, "sleep"),
        ):
            with self.assertRaisesRegex(OSError, "refusing to start a second dashboard"):
                ui.restart_local_server(8765)

    def test_restart_reports_failure_when_verified_process_cannot_be_signaled(self) -> None:
        with (
            patch.object(ui, "_verified_recorded_ui_server", return_value={
                "host": "127.0.0.1", "port": 8799, "pid": 777,
            }),
            patch.object(ui.os, "name", "posix"),
            patch.object(ui.os, "kill", side_effect=PermissionError("denied")),
        ):
            with self.assertRaisesRegex(OSError, "refusing to start a second dashboard"):
                ui.restart_local_server(8765)

    def test_windows_taskkill_failure_does_not_start_a_second_dashboard(self) -> None:
        taskkill = Mock(returncode=1)
        with (
            patch.object(ui, "_verified_recorded_ui_server", return_value={
                "host": "127.0.0.1", "port": 8799, "pid": 777,
            }),
            patch.object(ui.os, "name", "nt"),
            patch.object(ui.subprocess, "run", return_value=taskkill) as run,
            patch.object(ui, "is_port_available", return_value=False),
        ):
            with self.assertRaisesRegex(OSError, "refusing to start a second dashboard"):
                ui.restart_local_server(8765)

        run.assert_called_once()

    def test_serve_does_not_bind_when_verified_restart_fails(self) -> None:
        with (
            patch.object(ui, "restart_local_server", side_effect=OSError("termination failed")),
            patch.object(ui, "ThreadingHTTPServer") as server_cls,
        ):
            with self.assertRaisesRegex(OSError, "termination failed"):
                ui.serve(host="127.0.0.1", port=8765, auto_port=True, restart=True)

        server_cls.assert_not_called()

    def test_recorded_dashboard_requires_matching_health_pid(self) -> None:
        response = Mock()
        response.read.return_value = json.dumps({
            "service": "aiwatcher-local",
            "pid": 778,
        }).encode("utf-8")
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        with (
            patch.object(ui, "get_ui_server", return_value={
                "host": "127.0.0.1", "port": 8799, "pid": 777,
            }),
            patch.object(ui.urlrequest, "urlopen", return_value=response),
        ):
            self.assertIsNone(ui._verified_recorded_ui_server())

    def test_companion_skip_and_receipt_view_posts_are_routable(self) -> None:
        server, thread, base = self._serve_one()
        payload = json.dumps({"state": "proof_pending"}).encode("utf-8")
        http_request = request.Request(
            f"{base}/api/companion-skip",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with (
            patch.object(ui, "mark_recent_handoff_receipts_viewed", return_value=1),
            patch.object(ui, "record_companion_skip", return_value={}),
        ):
            try:
                with request.urlopen(http_request, timeout=5) as response:
                    self.assertEqual(response.status, 200)
            finally:
                thread.join(timeout=5)
                server.server_close()

    def test_ai_assist_config_post_is_routable_and_sanitized(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}):
                server, thread, base = self._serve_one()
                payload = json.dumps({
                    "mode": "cloud",
                    "provider": "openai",
                    "api_key": "sk-local-test",
                }).encode("utf-8")
                http_request = request.Request(
                    f"{base}/api/ai-assist-config",
                    data=payload,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                try:
                    with request.urlopen(http_request, timeout=5) as response:
                        body = json.loads(response.read().decode("utf-8"))
                finally:
                    thread.join(timeout=5)
                    server.server_close()

        self.assertEqual(body["config"]["mode"], "cloud")
        self.assertEqual(body["config"]["provider"], "openai")
        self.assertTrue(body["config"]["stored_keys"]["openai"])
        self.assertNotIn("sk-local-test", json.dumps(body))

    def test_companion_preferences_get_and_post_are_routable(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}):
                server, thread, base = self._serve_one()
                post_payload = json.dumps({
                    "fresh_start_context": False,
                    "finished_sessions": "expanded",
                    "motion_mode": "expressive",
                }).encode("utf-8")
                post_request = request.Request(
                    f"{base}/api/companion-preferences",
                    data=post_payload,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                try:
                    with request.urlopen(post_request, timeout=5) as response:
                        posted = json.loads(response.read().decode("utf-8"))
                finally:
                    thread.join(timeout=5)
                    server.server_close()
                server, thread, base = self._serve_one()
                get_request = request.Request(f"{base}/api/companion-preferences")
                try:
                    with request.urlopen(get_request, timeout=5) as response:
                        fetched = json.loads(response.read().decode("utf-8"))
                finally:
                    thread.join(timeout=5)
                    server.server_close()

        self.assertEqual(posted["finished_sessions"], "expanded")
        self.assertEqual(posted["motion_mode"], "expressive")
        self.assertFalse(posted["fresh_start_context"])
        self.assertEqual(fetched, posted)

    def test_companion_preferences_refuses_pages_from_other_localhost_origins(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}):
                server, thread, base = self._serve_one()
                payload = json.dumps({"finished_sessions": "expanded"}).encode("utf-8")
                http_request = request.Request(
                    f"{base}/api/companion-preferences",
                    data=payload,
                    headers={
                        "Content-Type": "application/json",
                        "Origin": "http://localhost:3000",
                    },
                    method="POST",
                )
                try:
                    with self.assertRaises(error.HTTPError) as raised:
                        request.urlopen(http_request, timeout=5)
                finally:
                    thread.join(timeout=5)
                    server.server_close()
                prefs = ui.companion_preferences()

        self.assertEqual(raised.exception.code, 403)
        self.assertEqual(prefs["finished_sessions"], "badge_only")

    def test_companion_preferences_accepts_its_own_origin(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}):
                server, thread, base = self._serve_one()
                payload = json.dumps({"finished_sessions": "expanded"}).encode("utf-8")
                http_request = request.Request(
                    f"{base}/api/companion-preferences",
                    data=payload,
                    headers={
                        "Content-Type": "application/json",
                        "Origin": base,
                    },
                    method="POST",
                )
                try:
                    with request.urlopen(http_request, timeout=5) as response:
                        posted = json.loads(response.read().decode("utf-8"))
                finally:
                    thread.join(timeout=5)
                    server.server_close()

        self.assertEqual(posted["finished_sessions"], "expanded")

    def test_delivery_tracking_enable_is_routable_and_same_origin_only(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}),
                patch.object(ui, "scan_all", return_value=[]),
                patch.object(ui, "scan_all_events", return_value=[]),
            ):
                server, thread, base = self._serve_one()
                payload = json.dumps({"enabled": True}).encode("utf-8")
                own_request = request.Request(
                    f"{base}/api/delivery-tracking",
                    data=payload,
                    headers={"Content-Type": "application/json", "Origin": base},
                    method="POST",
                )
                try:
                    with request.urlopen(own_request, timeout=5) as response:
                        posted = json.loads(response.read().decode("utf-8"))
                finally:
                    thread.join(timeout=5)
                    server.server_close()

                server, thread, base = self._serve_one()
                foreign_request = request.Request(
                    f"{base}/api/delivery-tracking",
                    data=json.dumps({"enabled": False}).encode("utf-8"),
                    headers={"Content-Type": "application/json", "Origin": "http://localhost:3000"},
                    method="POST",
                )
                try:
                    with self.assertRaises(error.HTTPError) as raised:
                        request.urlopen(foreign_request, timeout=5)
                finally:
                    thread.join(timeout=5)
                    server.server_close()

        self.assertTrue(posted["enabled"])
        self.assertEqual(posted["observed_repositories"], 0)
        self.assertEqual(raised.exception.code, 403)

    def test_companion_group_snooze_records_project_cooldowns(self) -> None:
        server, thread, base = self._serve_one()
        payload = json.dumps({
            "state": "control_recommended_group",
            "projects": ["/repo/app", "/repo/api"],
        }).encode("utf-8")
        http_request = request.Request(
            f"{base}/api/companion-skip",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with patch.object(ui, "record_companion_skip", return_value={}) as record_skip:
            try:
                with request.urlopen(http_request, timeout=5) as response:
                    self.assertEqual(response.status, 200)
                    body = json.loads(response.read().decode("utf-8"))
            finally:
                thread.join(timeout=5)
                server.server_close()

        self.assertEqual(body["projects"], 2)
        keys = [call.kwargs["key"] for call in record_skip.call_args_list]
        self.assertEqual(keys, [
            "control_recommended_project:/repo/app",
            "control_recommended_project:/repo/api",
        ])
        self.assertTrue(all(
            call.kwargs["minutes"] == ui.FRESH_START_PROJECT_COOLDOWN_MINUTES
            for call in record_skip.call_args_list
        ))

    def test_companion_skip_refuses_pages_from_other_localhost_origins(self) -> None:
        server, thread, base = self._serve_one()
        payload = json.dumps({"state": "needs_review"}).encode("utf-8")
        http_request = request.Request(
            f"{base}/api/companion-skip",
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Origin": "http://localhost:3000",
            },
            method="POST",
        )
        with patch.object(ui, "record_companion_skip", return_value={}) as record_skip:
            try:
                with self.assertRaises(error.HTTPError) as raised:
                    request.urlopen(http_request, timeout=5)
            finally:
                thread.join(timeout=5)
                server.server_close()

        self.assertEqual(raised.exception.code, 403)
        record_skip.assert_not_called()

    def test_companion_skip_accepts_its_own_origin(self) -> None:
        server, thread, base = self._serve_one()
        payload = json.dumps({"state": "needs_review"}).encode("utf-8")
        http_request = request.Request(
            f"{base}/api/companion-skip",
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Origin": base,
            },
            method="POST",
        )
        with patch.object(ui, "record_companion_skip", return_value={}) as record_skip:
            try:
                with request.urlopen(http_request, timeout=5) as response:
                    self.assertEqual(response.status, 200)
            finally:
                thread.join(timeout=5)
                server.server_close()

        record_skip.assert_called_once()

    def test_finish_check_skip_requires_current_evidence_and_does_not_mark_viewed(self) -> None:
        for key, expected in (("old", 409), ("fresh", 200)):
            with self.subTest(key=key):
                server, thread, base = self._serve_one()
                http_request = request.Request(
                    f"{base}/api/companion-skip",
                    data=json.dumps({"state": "finish_check", "receipt_id": "r1", "key": key}).encode(),
                    headers={"Content-Type": "application/json", "Origin": base}, method="POST",
                )
                with patch.object(ui, "build_delivery_reviews", return_value={"reviews": [
                    {"receipt_id": "r1", "finish_check": {"key": "fresh"}},
                ]}), patch.object(ui, "record_companion_skip") as skip, patch.object(ui, "mark_work_receipt_viewed") as viewed:
                    try:
                        try:
                            with request.urlopen(http_request, timeout=5) as response:
                                status = response.status
                        except error.HTTPError as response:
                            status = response.code
                            response.close()
                        self.assertEqual(status, expected)
                    finally:
                        thread.join(timeout=5)
                        server.server_close()
                    viewed.assert_not_called()
                    if expected == 200:
                        skip.assert_called_once_with(key="fresh", reason="Finish Check dismissed", minutes=1440)
                    else:
                        skip.assert_not_called()

    def test_companion_finished_group_skip_records_each_session(self) -> None:
        server, thread, base = self._serve_one()
        payload = json.dumps({
            "state": "session_finished_group",
            "session_ids": ["done-1", "done-2"],
        }).encode("utf-8")
        http_request = request.Request(
            f"{base}/api/companion-skip",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with patch.object(ui, "record_companion_skip", return_value={}) as record_skip:
            try:
                with request.urlopen(http_request, timeout=5) as response:
                    self.assertEqual(response.status, 200)
                    body = json.loads(response.read().decode("utf-8"))
            finally:
                thread.join(timeout=5)
                server.server_close()

        self.assertEqual(body["sessions"], 2)
        keys = [call.kwargs["key"] for call in record_skip.call_args_list]
        self.assertEqual(keys, ["session_finished:done-1", "session_finished:done-2"])

    def test_handoff_decision_accepts_project_full_alias_for_cooldown(self) -> None:
        server, thread, base = self._serve_one()
        payload = json.dumps({
            "session_id": "sess-1",
            "decision": "continue_here",
            "project_full": "/repo/app",
        }).encode("utf-8")
        http_request = request.Request(
            f"{base}/api/handoff-decision",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with (
            patch.object(ui, "_find_session_row", return_value=None),
            patch.object(ui, "record_handoff_decision", return_value={}) as record_decision,
            patch.object(ui, "record_companion_skip", return_value={}) as record_skip,
        ):
            try:
                with request.urlopen(http_request, timeout=5) as response:
                    self.assertEqual(response.status, 200)
            finally:
                thread.join(timeout=5)
                server.server_close()

        self.assertEqual(record_decision.call_args.kwargs["source_project_path"], "/repo/app")
        keys = [call.kwargs["key"] for call in record_skip.call_args_list]
        self.assertIn("control_recommended_project:/repo/app", keys)


class DashboardWindowTests(unittest.TestCase):
    def setUp(self) -> None:
        self._state_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self._state_dir.cleanup)
        env = patch.dict(os.environ, {"AIWATCHER_STATE_FILE": os.path.join(self._state_dir.name, "state.json")})
        env.start()
        self.addCleanup(env.stop)
        # Companion history is process-global, independent of the state file.
        # A prior HTTP/presence test can leave an away digest that outranks every
        # mocked recommendation here. Give each dashboard scenario fresh history.
        for name in ("_LAST_COMPANION_POLL", "_AWAY_DIGEST"):
            isolated = patch.object(ui, name, None)
            isolated.start()
            self.addCleanup(isolated.stop)
        self.addCleanup(self._wait_for_summary_refresh)

    @staticmethod
    def _wait_for_summary_refresh() -> None:
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            with ui._SUMMARY_CACHE_LOCK:
                if not ui._SUMMARY_REFRESHING:
                    return
            time.sleep(0.01)

    def test_dashboard_script_is_valid_javascript(self) -> None:
        # A single unquoted/malformed token anywhere in this one large inline
        # <script> block breaks the entire dashboard silently -- every tab
        # shows blank stats, no console error is obvious, and nothing in a
        # content-only assertIn() check would catch it (this exact class of
        # bug shipped once already: the unquoted `last-prompt` object key).
        # Only actually parsing the script catches this.
        node = shutil.which("node")
        if not node:
            self.skipTest("node not available to check JS syntax")
        script = re.search(r"<script>(.*?)</script>", ui.HTML, re.S).group(1)
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as handle:
            handle.write(script)
            script_path = handle.name
        try:
            completed = subprocess.run([node, "-c", script_path], capture_output=True, text=True)
        finally:
            os.unlink(script_path)
        self.assertEqual(completed.returncode, 0, f"Dashboard's inline JS has a syntax error:\n{completed.stderr}")

    def test_dashboard_uses_focused_drawer_and_inline_feedback(self) -> None:
        self.assertIn('id="detailDrawer"', ui.HTML)
        self.assertIn('data-view="prompt"', ui.HTML)
        self.assertIn('data-view="receipts"', ui.HTML)
        self.assertIn('data-view="setup"', ui.HTML)
        self.assertIn("What you get", ui.HTML)
        self.assertIn("Every row says what AIWatcher knows", ui.HTML)
        self.assertIn('id="handoffDecisionRows"', ui.HTML)
        # The standalone coverage view is gone; Settings holds the one copy.
        self.assertIn('id="coverageRowsSettings"', ui.HTML)
        self.assertIn('id="setupRows"', ui.HTML)
        self.assertIn('data-settings-panel="ai"', ui.HTML)
        self.assertIn('id="aiAssistSettingsMount"', ui.HTML)
        self.assertIn("showSettingsPanel", ui.HTML)
        self.assertIn('id="updateBanner"', ui.HTML)
        self.assertIn('id="updateBannerLocation"', ui.HTML)
        self.assertIn("Source checkout", ui.HTML)
        self.assertIn("Launched from", ui.HTML)
        self.assertIn("handleUpdateBannerClick", ui.HTML)
        self.assertIn("restart: !!options.restart", ui.HTML)
        self.assertIn("scheduleHeaderUpdateCheck", ui.HTML)
        self.assertIn('id="promptInput"', ui.HTML)
        self.assertIn("const requestedViewParam = new URLSearchParams(location.search).get('view')", ui.HTML)
        self.assertIn("showView(requestedView, false)", ui.HTML)
        self.assertIn("document.getElementById('promptInput').focus()", ui.HTML)
        self.assertIn('class="outcome-button useful', ui.HTML)
        self.assertIn('class="outcome-button rework', ui.HTML)
        self.assertIn('class="outcome-button abandoned', ui.HTML)
        self.assertIn("showToast(`Outcome saved:", ui.HTML)
        self.assertIn("Outcome evidence", ui.HTML)
        self.assertIn('recommended-action action-composer', ui.HTML)
        self.assertIn('Checking whether action is needed', ui.HTML)
        self.assertIn('ai-loading-panel', ui.HTML)
        # Sentence case: this sits under an uppercase NEEDS ACTION eyebrow, and
        # a lowercase headline beneath an uppercase one read as a broken string.
        self.assertIn("Preview continuation brief", ui.HTML)
        self.assertIn("What you get", ui.HTML)
        self.assertIn("Fresh Start", ui.HTML)
        self.assertIn("renderIdentityStrip", ui.HTML)
        self.assertIn("identity_label", ui.HTML)
        self.assertIn("Review the handoff, then copy it into a fresh", ui.HTML)
        self.assertIn("copyFreshStartFromDrawer", ui.HTML)
        self.assertIn("const canOpenRuntime = !!runtime.available", ui.HTML)
        self.assertNotIn("runtime.available && runtime.level !== 'app'", ui.HTML)
        self.assertIn("Fresh Start receipt saved", ui.HTML)
        self.assertIn("Loading session details for", ui.HTML)
        self.assertIn("/api/session-summary", ui.HTML)
        self.assertIn("/api/handoff-basic", ui.HTML)
        # One verb opens the drawer. "Open Fresh Start", "Start fresh" and
        # "Try Fresh Start demo" were three names for the same action.
        self.assertNotIn("Test Fresh Start with sample data", ui.HTML)
        self.assertNotIn("Try it with sample data", ui.HTML)
        self.assertIn('id="handoffType"', ui.HTML)
        self.assertIn('id="handoffObjective"', ui.HTML)
        self.assertIn('id="handoffSources"', ui.HTML)
        self.assertIn('id="handoffConstraints"', ui.HTML)
        self.assertIn('id="handoffAcceptance"', ui.HTML)
        self.assertIn("Regenerate brief", ui.HTML)
        self.assertIn("handoffPayload", ui.HTML)
        self.assertIn("postJson('/api/handoff'", ui.HTML)
        # The copy handler always records the decision now; the sample-data
        # demo, which used to skip it, is gone.
        self.assertNotIn("isDemo", ui.HTML)
        # The dashboard-side copy of this explanation sat in a render function
        # nothing called, so no user ever saw it. The live one is server-built
        # and reaches the Prove view as a receipt's proof_reason.
        self.assertIn("AIWatcher will not claim saved tokens until one is linked",
                      inspect.getsource(ui))
        # Stated once beneath the coverage table rather than on all ten rows:
        # what "automatic" or "companion only" means is a property of the
        # status, not of the tool, so repeating it per row was ten copies of
        # five sentences.
        self.assertIn("Protection:", ui.HTML)
        self.assertIn("coverage-legend", ui.HTML)
        self.assertIn("companion/history-only until proven otherwise", ui.HTML)
        self.assertIn("renderSessionSummary", ui.HTML)
        self.assertIn("Loading session identity for", ui.HTML)
        self.assertIn("Building Fresh Start brief", ui.HTML)
        # Retries now name themselves and count down, because re-entering
        # selectSession reset the message and made a retry look like a freeze.
        self.assertIn("Still looking for this session", ui.HTML)
        self.assertIn("SESSION_LOOKUP_ATTEMPTS", ui.HTML)
        self.assertIn("returnToRuntime", ui.HTML)
        self.assertIn("requestRuntimeReturn", ui.HTML)
        self.assertIn("/api/runtime-return", ui.HTML)
        self.assertIn("method: 'POST'", ui.HTML)
        self.assertIn("JSON.stringify({session_id: sessionId})", ui.HTML)
        # The cluster now shows two controls at rest and folds the rest into
        # More, so handoff is unconditionally primary when it exists. The
        # server's recommendation still ranks the no-handoff case.
        self.assertIn("data-review-status", ui.HTML)
        self.assertIn('class="action-more"', ui.HTML)
        self.assertIn("onclick=\"openHandoff", ui.HTML)
        self.assertIn("watch --notify", ui.HTML)
        self.assertIn("/api/handoff", ui.HTML)
        self.assertIn("/api/handoff-decision", ui.HTML)
        self.assertIn("/api/handoff-receipts-viewed", ui.HTML)
        self.assertIn("/api/companion-skip", ui.HTML)
        self.assertIn("markFreshStartReceiptsViewed", ui.HTML)
        self.assertIn("quietFreshStartReminders", ui.HTML)
        # The Home tile opens the drawer now; the copy-then-bubble helpers that
        # served the old silent-copy path are gone rather than orphaned.
        self.assertNotIn("handoffDecisionBubble", ui.HTML)
        self.assertNotIn("renderHandoffCopied", ui.HTML)
        self.assertNotIn('id="handoffBubble"', ui.HTML)
        self.assertIn("Fresh Start ready", ui.HTML)
        self.assertIn("Fresh Start receipt saved", ui.HTML)
        self.assertIn("Snooze all 48h", ui.HTML)
        self.assertIn("continueFreshStartProject", ui.HTML)
        self.assertIn("Suggested next step", ui.HTML)
        self.assertIn("Recorded context evidence", ui.HTML)
        self.assertIn("session_short", ui.HTML)
        self.assertNotIn("Copy handoff", ui.HTML)
        self.assertIn("Include prompt excerpt", ui.HTML)
        self.assertIn("Evidence captured", ui.HTML)
        self.assertNotIn("window.alert", ui.HTML)

    def test_tool_bars_are_measured_in_tokens_not_dollars(self) -> None:
        """A plan-based tool priced at zero must not render as an unused one.

        Codex is deliberately $0 -- it is a subscription product -- so sizing the
        tool bars by api_value_usd drew it as an empty stub labelled "$0.00",
        which is indistinguishable from a tool that was never opened. Tokens
        exist for every tool.
        """
        self.assertIn('bars(data.tools, "tokens_label", "tool", "tokens")', ui.HTML)
        # Projects too: a project worked on entirely in Codex would otherwise
        # show $0.00, which is the same defect one level up. The Home bars are
        # gone, so the rule now lives on the Projects view's own column -- the
        # measure has to stay tokens wherever projects are sized.
        self.assertIn("${esc(p.tokens_label)}", ui.HTML)
        # Models stay in money -- that card is the cost breakdown, and there the
        # plan-based label is what stops $0.00 reading as unused.
        self.assertIn('bars(data.models, "api_value_label", "model")', ui.HTML)
        # Tokens-but-no-dollars is labelled rather than left reading as free.
        self.assertIn("plan-based", ui.HTML)
        # A genuinely zero row gets no bar; a 2% stub would read as "a little".
        self.assertIn("const width = weight > 0 ? Math.max(2,", ui.HTML)
        # Both numbers on a priced row. A token count alone is not something
        # anyone can feel -- the dollar figure is the anchor -- but tokens alone
        # is all a plan-based row has, so neither can be dropped.
        self.assertIn('<span class="bar-note">${esc(row.tokens_label)} tokens</span>', ui.HTML)

    def _short_session(self, session_id: str, calls: int, cost: float = 0.2) -> LocalSession:
        now = datetime.now(timezone.utc)
        return LocalSession(
            session_id=session_id,
            tool="claude-code",
            project_path="/repo",
            started_at=now - timedelta(hours=2),
            updated_at=now,
            agent_calls=calls,
            cost_usd=cost,
        )

    def test_false_starts_card_counts_short_sessions_that_left_nothing(self) -> None:
        rows = [self._short_session(f"empty{i}", 5) for i in range(6)]
        rows += [self._short_session(f"landed{i}", 8) for i in range(2)]
        rows += [self._short_session("long-empty", 400)]  # too long to count
        snapshots = {row.session_id: {"commit_shas": []} for row in rows}
        for i in range(2):
            snapshots[f"landed{i}"] = {"commit_shas": ["abc"]}

        with patch.object(ui, "evidence_snapshots_for_sessions", return_value=snapshots):
            card = ui._false_starts_card(rows)

        assert card is not None
        self.assertEqual(card["id"], "false-starts")
        self.assertIn("6 short sessions", card["title"])
        # 6 of 8 short sessions; the 400-call one is not short and must not count.
        self.assertIn("Of 8 sessions", card["body"])
        self.assertIn("75%", card["body"])
        # No dollar figure: the money is not recoverable, so ranking it among the
        # dollar findings would promise a saving that does not exist.
        self.assertIsNone(card["impact_usd"])
        # Says plainly what it cannot distinguish, like the unbanked card does.
        self.assertIn("research and uncommitted work can still be useful", card["body"])
        self.assertNotIn("left nothing behind", card["body"])

    def test_false_starts_card_stays_silent_below_the_pattern_threshold(self) -> None:
        """Three of four is a coin flip, not a habit."""
        rows = [self._short_session(f"s{i}", 5) for i in range(4)]
        snapshots = {row.session_id: {"commit_shas": []} for row in rows}
        with patch.object(ui, "evidence_snapshots_for_sessions", return_value=snapshots):
            self.assertIsNone(ui._false_starts_card(rows))

    def test_false_starts_card_skips_sessions_with_no_stored_evidence(self) -> None:
        """No snapshot is "not looked at", which is not "produced nothing"."""
        rows = [self._short_session(f"s{i}", 5) for i in range(8)]
        with patch.object(ui, "evidence_snapshots_for_sessions", return_value={}):
            self.assertIsNone(ui._false_starts_card(rows))

    def _model_session(self, session_id: str, tool: str, surface: str | None, breakdown: dict) -> LocalSession:
        now = datetime.now(timezone.utc)
        return LocalSession(
            session_id=session_id,
            tool=tool,
            surface=surface,
            project_path="/repo",
            started_at=now - timedelta(hours=1),
            updated_at=now,
            model_breakdown=breakdown,
        )

    def test_model_scatter_marks_landed_separately_from_unexamined(self) -> None:
        """Filled, hollow and faded are three states, not two.

        A session nobody has looked at must not be drawn as one that produced
        nothing -- that is the same conflation the cliff chart had to avoid.
        """
        now = datetime.now(timezone.utc)
        rows = [
            LocalSession(
                session_id=f"s{i}", tool="claude-code", project_path="/repo",
                started_at=now - timedelta(hours=2), updated_at=now,
                model="claude-sonnet-5" if i % 2 else "claude-opus-5",
                tokens_in=10_000 * (i + 1), tokens_out=500, cost_usd=1.5 * (i + 1),
            )
            for i in range(10)
        ]
        snapshots = {
            "s0": {"commit_shas": ["a"], "inferred_outcome": "useful"},
            "s1": {"commit_shas": [], "inferred_outcome": None},
            "s2": {"commit_shas": ["b"], "inferred_outcome": "churned"},
        }
        with patch.object(ui, "evidence_snapshots_for_sessions", return_value=snapshots):
            scatter = ui._model_scatter(rows)

        assert scatter is not None
        by_id = {point["session_id"]: point for point in scatter["points"]}
        self.assertIs(by_id["s0"]["landed"], True)
        self.assertIs(by_id["s1"]["landed"], False, "a snapshot with no commits did not land")
        self.assertIs(by_id["s2"]["landed"], False, "churned is not landed")
        self.assertIsNone(by_id["s3"]["landed"], "no snapshot means unexamined, not failed")
        self.assertEqual(scatter["unexamined"], 7)

    def test_model_scatter_counts_the_plan_based_sessions_it_cannot_plot(self) -> None:
        """A card headed "one dot per session" must own the sessions it drops.

        A plan-based tool is priced at zero on purpose, so it cannot go on a
        logarithmic cost axis -- and drawn at the floor it would claim the work
        was nearly free, which is a stronger and wronger claim than "unpriced".
        Withholding is right; withholding silently is what the replay chart's
        clipped turns already cost us.
        """
        now = datetime.now(timezone.utc)
        rows = [
            LocalSession(
                session_id=f"s{i}", tool="claude-code", project_path="/repo",
                started_at=now - timedelta(hours=2), updated_at=now,
                model="claude-sonnet-5" if i % 2 else "claude-opus-5",
                tokens_in=10_000 * (i + 1), tokens_out=500, cost_usd=1.5 * (i + 1),
            )
            for i in range(10)
        ]
        rows += [
            LocalSession(
                session_id=f"codex{i}", tool="codex", project_path="/repo",
                started_at=now - timedelta(hours=2), updated_at=now,
                model="codex", tokens_in=20_000, tokens_out=1_000, cost_usd=0.0,
            )
            for i in range(3)
        ]
        # Real tokens, no cost: this is the one that must be counted.
        rows.append(LocalSession(
            session_id="empty", tool="cursor", project_path="/repo",
            started_at=now, updated_at=now, model="claude-opus-5",
            tokens_in=0, tokens_out=0, cost_usd=0.0,
        ))
        with patch.object(ui, "evidence_snapshots_for_sessions", return_value={}):
            scatter = ui._model_scatter(rows)

        assert scatter is not None
        drawn = {point["session_id"] for point in scatter["points"]}
        self.assertEqual(len(drawn), 10, "only the priced sessions can be placed")
        self.assertNotIn("codex0", drawn)

        unpriced = scatter["unpriced"]
        self.assertEqual(unpriced["sessions"], 3)
        self.assertEqual(unpriced["tokens"], 63_000)
        self.assertEqual(unpriced["tools"], ["codex"])
        # A session with no tokens did no work to withhold, so it is not counted
        # as work the chart is hiding.
        self.assertNotIn("cursor", unpriced["tools"])

    def test_model_scatter_says_nothing_when_every_session_is_priced(self) -> None:
        """The note is a disclosure, not a permanent fixture."""
        now = datetime.now(timezone.utc)
        rows = [
            LocalSession(
                session_id=f"s{i}", tool="claude-code", project_path="/repo",
                started_at=now, updated_at=now,
                model="claude-sonnet-5" if i % 2 else "claude-opus-5",
                tokens_in=10_000, tokens_out=500, cost_usd=1.5,
            )
            for i in range(10)
        ]
        with patch.object(ui, "evidence_snapshots_for_sessions", return_value={}):
            scatter = ui._model_scatter(rows)
        assert scatter is not None
        self.assertEqual(scatter["unpriced"]["sessions"], 0)
        self.assertEqual(scatter["unpriced"]["tools"], [])

    def test_scatter_legend_names_the_state_the_faded_dot_is_drawn_in(self) -> None:
        """Three states are drawn, so three are named.

        The payload has always separated "not judged" from "did not land", and
        the dot has always been drawn faded -- but the legend offered two keys,
        so a faded dot read as a failed one, and the card copy told the reader
        to hunt for exactly that misreading.
        """
        self.assertIn("not judged yet", ui.HTML)
        self.assertIn("scatter-key unexamined", ui.HTML)
        # The key is withheld when nothing on the chart is faded.
        self.assertIn("scatter.unexamined > 0", ui.HTML)
        self.assertIn(".scatter-key.unexamined { opacity: 0.35; }", ui.HTML)
        # Card copy no longer lets "hollow" absorb the faded case.
        self.assertIn("A faded dot is one nobody has judged yet", ui.HTML)

    def test_scatter_withheld_note_is_written_as_text_not_markup(self) -> None:
        """Tool names come from a scan; they go through textContent, not innerHTML."""
        self.assertIn("function renderScatterWithheld(unpriced)", ui.HTML)
        self.assertIn("note.textContent =", ui.HTML)
        self.assertNotIn("modelScatterWithheld').innerHTML", ui.HTML)
        self.assertIn("billed by a plan rather than per token", ui.HTML)

    def test_scatter_dots_open_their_session_with_a_usable_hit_target(self) -> None:
        """A 5px mark you must hit dead-centre is not a control.

        The hit circle is far larger than the dot and drawn after every mark so
        it sits on top. The handler is attached to the node rather than written
        into an onclick string, so a scanner-supplied session id never has to be
        escaped into markup.
        """
        self.assertIn("class: 'scatter-hit'", ui.HTML)
        self.assertIn("r: 12", ui.HTML)
        self.assertIn("hit.addEventListener('click', () => selectSession(point.session_id));", ui.HTML)
        # Says what a click does before it is clicked, and what the dot means.
        self.assertIn("Click to open this session", ui.HTML)
        self.assertIn("produced nothing that lasted", ui.HTML)
        self.assertIn("no evidence recorded yet", ui.HTML)
        self.assertIn(".scatter-hit { fill: transparent; cursor: pointer; }", ui.HTML)

    def test_model_scatter_needs_enough_points_and_more_than_one_model(self) -> None:
        now = datetime.now(timezone.utc)
        def session(i, model):
            return LocalSession(
                session_id=f"x{i}", tool="claude-code", project_path="/repo",
                started_at=now, updated_at=now, model=model,
                tokens_in=1000, tokens_out=10, cost_usd=0.5,
            )
        with patch.object(ui, "evidence_snapshots_for_sessions", return_value={}):
            # Too few points for a pattern to be anything but imagined.
            self.assertIsNone(ui._model_scatter([session(i, "claude-opus-5") for i in range(4)]))
            # Enough points, but one model is a single cloud, not a comparison.
            self.assertIsNone(ui._model_scatter([session(i, "claude-opus-5") for i in range(12)]))

    def test_tool_model_breakdown_names_every_tool_own_leading_model(self) -> None:
        """A minority tool's model must not vanish into "Other".

        Ranking models globally put the three Claude models in the legend and
        folded Codex's model away -- losing the label on the one row whose model
        the user did not choose, which is the row worth looking at.
        """
        rows = [
            self._model_session("a", "claude-code", "desktop", {
                "claude-sonnet-5": {"tokens_in": 900_000, "tokens_out": 10_000},
                "claude-opus-5": {"tokens_in": 400_000, "tokens_out": 5_000},
                "claude-opus-4-8": {"tokens_in": 100_000, "tokens_out": 1_000},
            }),
            self._model_session("b", "codex-cli", "desktop", {
                "gpt-5.2-codex": {"tokens_in": 4_000, "tokens_out": 100},
            }),
        ]
        breakdown = ui._tool_model_breakdown(rows)
        assert breakdown is not None
        labels = [entry["label"] for entry in breakdown["legend"]]
        self.assertIn("gpt-5.2-codex", labels, "the Codex leader must be named, not folded")
        self.assertLessEqual(
            len([e for e in breakdown["legend"] if e["kind"] == "item"]),
            ui.COMPOSITION_SLICES,
            "named models are capped at the palette's non-status hues",
        )

        by_tool = {row["tool"]: row for row in breakdown["tools"]}
        self.assertEqual(by_tool["codex-cli (desktop)"]["top_model"], "gpt-5.2-codex")
        codex = [s for s in by_tool["codex-cli (desktop)"]["segments"] if s["tokens"] > 0]
        self.assertEqual([s["label"] for s in codex], ["gpt-5.2-codex"])
        self.assertEqual(codex[0]["pct"], 100.0)
        # Tools are ordered by volume, so the biggest is read first.
        self.assertEqual(breakdown["tools"][0]["tool"], "claude-code (desktop)")

    def test_tool_model_breakdown_needs_something_to_cross(self) -> None:
        """One tool running one model is two facts already stated above it."""
        rows = [self._model_session("a", "claude-code", "desktop", {
            "claude-opus-5": {"tokens_in": 1_000, "tokens_out": 10},
        })]
        self.assertIsNone(ui._tool_model_breakdown(rows))

    def test_composition_folds_to_three_slices_plus_other(self) -> None:
        """Three is the number of hues here that do not already mean something.

        Amber and red are warning and error on every other surface, so a project
        cannot borrow one; the tail folds into a single neutral slice instead.
        """
        rows = [
            {"name": "/home/dev/alpha", "short_name": "alpha", "tokens": 500},
            {"name": "/home/dev/beta", "short_name": "beta", "tokens": 300},
            {"name": "/home/dev/gamma", "short_name": "gamma", "tokens": 100},
            {"name": "/home/dev/delta", "short_name": "delta", "tokens": 60},
            {"name": "/home/dev/epsilon", "short_name": "epsilon", "tokens": 40},
        ]
        chart = ui._composition_chart(rows)
        assert chart is not None
        self.assertEqual([s["label"] for s in chart["segments"]], ["alpha", "beta", "gamma", "2 more"])
        self.assertEqual([s["pct"] for s in chart["segments"]], [50.0, 30.0, 10.0, 10.0])
        self.assertEqual(chart["total_tokens"], 1000)
        self.assertFalse(chart["dominant"])

    def test_composition_reports_a_dominant_slice_without_hiding_it(self) -> None:
        """The degenerate case is stated, not withheld -- for now.

        A chart that is one colour is a number in disguise, and this dashboard
        usually stays silent rather than showing one. Here it renders with a
        caveat so the case can be reviewed; COMPOSITION_HIDE_WHEN_DOMINANT flips
        that without touching anything else.
        """
        rows = [
            {"name": "claude-code", "short_name": "claude-code", "tokens": 999_000},
            {"name": "codex-cli", "short_name": "codex-cli", "tokens": 1_000},
        ]
        chart = ui._composition_chart(rows)
        assert chart is not None
        self.assertTrue(chart["dominant"])
        self.assertEqual(chart["dominant_pct"], 99.9)
        self.assertFalse(chart["hide_when_dominant"], "shown with a caveat while under review")
        self.assertEqual([s["label"] for s in chart["segments"]], ["claude-code", "codex-cli"])

    def test_composition_labels_projects_by_name_not_full_path(self) -> None:
        """Paths sharing a parent differ only where truncation bites."""
        rows = [
            {"name": r"C:\Users\dev\Downloads\AgentWatch\aiwatcher-local-public", "short_name": "...ocal-public", "tokens": 900},
            {"name": "/home/dev/AgentWatch/aiwatcher-local-pr46", "short_name": "...local-pr46", "tokens": 100},
        ]
        chart = ui._composition_chart(rows)
        assert chart is not None
        self.assertEqual(
            [s["label"] for s in chart["segments"]],
            ["aiwatcher-local-public", "aiwatcher-local-pr46"],
        )
        # The full path stays reachable rather than being thrown away.
        self.assertEqual(chart["segments"][0]["title"], r"C:\Users\dev\Downloads\AgentWatch\aiwatcher-local-public")

    def test_composition_is_withheld_when_there_is_nothing_to_compare(self) -> None:
        self.assertIsNone(ui._composition_chart([]))
        self.assertIsNone(ui._composition_chart([{"name": "solo", "tokens": 100}]))
        # Rows with no tokens at all cannot form a share of anything.
        self.assertIsNone(ui._composition_chart([{"name": "a", "tokens": 0}, {"name": "b", "tokens": 0}]))

    # ------------------------------------------------------------------
    # Tile sparklines
    # ------------------------------------------------------------------
    def _trend_fixture(self):
        """A window with a session that started before it and ran on into it."""
        now = datetime.now().astimezone().replace(hour=12, minute=0, second=0, microsecond=0)
        since = now - timedelta(days=4)

        # Afternoon by default: the window opens at midday on day zero, so a
        # morning timestamp there is legitimately outside it.
        def day(offset: int, hour: int = 15) -> datetime:
            return (since + timedelta(days=offset)).replace(hour=hour)

        rows = [
            # Opened well before the window; the spend below happens inside it.
            LocalSession(session_id="old", tool="claude-code", project_path="/repo",
                         started_at=since - timedelta(days=20), updated_at=now, cost_usd=30.0),
            LocalSession(session_id="new", tool="claude-code", project_path="/repo",
                         started_at=day(2), updated_at=day(2, 18), cost_usd=5.0),
            LocalSession(session_id="last", tool="claude-code", project_path="/repo",
                         started_at=day(4), updated_at=now, cost_usd=4.0),
        ]
        events = [
            LocalEvent(event_id="e0", session_id="old", tool="claude-code",
                       event_type="assistant", timestamp=day(1), cost_usd=10.0),
            LocalEvent(event_id="e1", session_id="old", tool="claude-code",
                       event_type="assistant", timestamp=day(3), cost_usd=20.0),
            LocalEvent(event_id="e2", session_id="new", tool="claude-code",
                       event_type="assistant", timestamp=day(2), cost_usd=5.0),
            LocalEvent(event_id="e3", session_id="last", tool="claude-code",
                       event_type="assistant", timestamp=day(4), cost_usd=4.0),
        ]
        return rows, events, since, now

    def test_tile_trends_bucket_spend_by_event_not_session_start(self) -> None:
        """A session outlives the day it was opened, and its money does not.

        Sessions keep their original started_at through clipping, so bucketing by
        it posts every dollar to the day the session was opened -- for a session
        older than the window, off the left edge entirely, where the chart would
        quietly lose it while the tile above still counted it.
        """
        rows, events, since, now = self._trend_fixture()
        trends = ui._tile_trends(rows, events, {}, [], since, now)

        assert trends is not None
        spend = trends["series"]["apiValue"]["values"]
        self.assertEqual(len(spend), len(trends["days"]))
        self.assertAlmostEqual(sum(spend), 39.0, places=6)
        # Day 1 and day 3 carry the older session's two turns; nothing lands on
        # its own start date, which is three weeks outside this window.
        self.assertAlmostEqual(spend[1], 10.0, places=6)
        self.assertAlmostEqual(spend[3], 20.0, places=6)
        self.assertAlmostEqual(spend[0], 0.0, places=6)

    def test_tile_trends_keep_empty_days_as_zero(self) -> None:
        """A missing day is not an absent day -- it drags the rest of the week left."""
        rows, events, since, now = self._trend_fixture()
        trends = ui._tile_trends(rows, events, {}, [], since, now)

        assert trends is not None
        self.assertEqual(trends["days"], sorted(trends["days"]))
        self.assertEqual(len(trends["days"]), 5)
        for series in trends["series"].values():
            self.assertEqual(len(series["values"]), 5)

    def test_tile_trends_count_each_session_once_so_bars_sum_to_the_tile(self) -> None:
        """A three-day session counted on all three days outnumbers its own tile."""
        rows, events, since, now = self._trend_fixture()
        trends = ui._tile_trends(rows, events, {}, [], since, now)

        assert trends is not None
        sessions = trends["series"]["sessions"]["values"]
        self.assertEqual(sum(sessions), len(rows))
        # The long session lands on its first in-window turn, not on every day
        # it happened to be running.
        self.assertEqual(sessions[1], 1)
        self.assertEqual(sessions[3], 0)

    def test_tile_trends_exclude_spend_from_before_the_window_opened(self) -> None:
        """The window opens at a moment, not at midnight.

        Matching on the date alone lets in everything earlier that same morning
        -- spend the tile has already clipped away, which made the sparkline sum
        to more than the number printed above it.
        """
        rows, events, since, now = self._trend_fixture()
        events = [*events, LocalEvent(
            event_id="early", session_id="old", tool="claude-code", event_type="assistant",
            timestamp=since - timedelta(hours=3), cost_usd=99.0,
        )]
        trends = ui._tile_trends(rows, events, {}, [], since, now)

        assert trends is not None
        self.assertAlmostEqual(sum(trends["series"]["apiValue"]["values"]), 39.0, places=6)

    def test_tile_trends_place_outcomes_on_the_work_not_on_the_review(self) -> None:
        """Outcomes are stamped when you marked them, which is not when they happened.

        A weekend spent judging a fortnight of sessions would draw one spike on
        the weekend and an empty fortnight -- a chart of reviewing habits under a
        label promising a chart of results.
        """
        rows, events, since, now = self._trend_fixture()
        outcomes = {
            "old": {"outcome": "useful", "recorded_at": now.isoformat()},
            "new": {"outcome": "useful", "recorded_at": now.isoformat()},
        }
        with patch.object(ui, "TILE_SPARK_MIN_ACTIVE_DAYS", 2):
            trends = ui._tile_trends(rows, events, outcomes, [], since, now)

        assert trends is not None
        useful = trends["series"]["usefulOutcomes"]["values"]
        self.assertEqual(sum(useful), 2)
        # Both were recorded today; they are drawn on the days the work ran.
        self.assertEqual(useful[1], 1)
        self.assertEqual(useful[2], 1)
        self.assertEqual(useful[-1], 0)

    def test_tile_trends_withhold_the_unjudged_tail_rather_than_drawing_zero(self) -> None:
        """An unjudged session is not a session that produced nothing.

        Drawing the line on through days nobody has reviewed makes it fall to
        zero and read as work that stopped landing.
        """
        rows, events, since, now = self._trend_fixture()
        outcomes = {"old": {"outcome": "useful"}, "new": {"outcome": "useful"}}
        with patch.object(ui, "TILE_SPARK_MIN_ACTIVE_DAYS", 2):
            trends = ui._tile_trends(rows, events, outcomes, [], since, now)

        assert trends is not None
        useful = trends["series"]["usefulOutcomes"]
        # Judged coverage ends on day 2; days 3 and 4 hold no verdict at all.
        self.assertEqual(useful["judged_through"], 2)
        self.assertIn("not judged yet", useful["caveat"])
        # Spend needs no verdict, so it is still drawn to the right edge.
        self.assertNotIn("judged_through", trends["series"]["apiValue"])

    def test_tile_trends_withhold_outcomes_entirely_when_nothing_is_judged(self) -> None:
        rows, events, since, now = self._trend_fixture()
        trends = ui._tile_trends(rows, events, {}, [], since, now)

        assert trends is not None
        self.assertNotIn("usefulOutcomes", trends["series"])

    def test_tile_trends_withhold_a_series_too_sparse_to_have_a_shape(self) -> None:
        """One spike and a flat line is not a trend."""
        rows, events, since, now = self._trend_fixture()
        trends = ui._tile_trends(rows, events, {}, [], since, now)

        assert trends is not None
        # A single turn leaves one active day, under the three-day floor.
        sparse = ui._tile_trends(rows, events[:1], {}, [], since, now)
        self.assertNotIn("apiValue", (sparse or {"series": {}})["series"])
        # Preflight had no decisions at all in this fixture.
        self.assertNotIn("preflightDecisions", trends["series"])

    def test_tile_trends_keep_sessions_that_emit_no_events(self) -> None:
        """Cursor and the Codex sqlite path have no turns to bucket by.

        Dropped, they would vanish from a chart that is supposed to sum to the
        tile counting them.
        """
        rows, events, since, now = self._trend_fixture()
        rows = [*rows, LocalSession(
            session_id="cursor", tool="cursor", project_path="/repo",
            started_at=(since + timedelta(days=0)).replace(hour=16),
            updated_at=now, cost_usd=1.0,
        )]
        trends = ui._tile_trends(rows, events, {}, [], since, now)

        assert trends is not None
        self.assertEqual(sum(trends["series"]["sessions"]["values"]), 4)
        # Bucketed by its own clock, since it has no turns to be placed by.
        self.assertEqual(trends["series"]["sessions"]["values"][0], 1)

    def test_tile_trends_bucket_preflight_by_when_the_decision_was_made(self) -> None:
        rows, events, since, now = self._trend_fixture()
        interventions = [
            {"created_at": (since + timedelta(days=index)).replace(hour=16).isoformat()}
            for index in (0, 1, 1, 3)
        ]
        trends = ui._tile_trends(rows, events, {}, interventions, since, now)

        assert trends is not None
        preflight = trends["series"]["preflightDecisions"]["values"]
        self.assertEqual(preflight, [1, 2, 0, 1, 0])
        self.assertEqual(sum(preflight), len(interventions))

    # ------------------------------------------------------------------
    # Daily spend against a trailing band
    # ------------------------------------------------------------------
    def _spend_events(self, spend_by_offset, *, since, hour=15):
        """One event per day, offset 0 being the first day of the window."""
        return [
            LocalEvent(
                event_id=f"e{offset}-{index}", session_id="s", tool="claude-code",
                event_type="assistant",
                timestamp=(since + timedelta(days=offset)).replace(hour=hour),
                cost_usd=amount,
            )
            for index, (offset, amount) in enumerate(sorted(spend_by_offset.items()))
        ]

    def _spend_fixture(self, window_days=5, history_days=20, daily=10.0):
        """A window preceded by enough steady history to earn a baseline."""
        now = datetime.now().astimezone().replace(hour=12, minute=0, second=0, microsecond=0)
        since = now - timedelta(days=window_days - 1)
        history = {-(offset + 1): daily for offset in range(history_days)}
        return now, since, history

    def test_daily_spend_needs_enough_active_days_before_it_will_draw(self) -> None:
        """A band from a handful of days is a guess wearing a reference's clothes.

        Below the floor a bootstrap of this distribution calls roughly one
        ordinary day in eight a spike -- a new user's first fortnight peppered
        with false alarms about a tool they are still learning to trust.
        """
        window_days = 3
        now, since, _ = self._spend_fixture(window_days=window_days)
        window = {offset: 10.0 for offset in range(window_days)}
        # The latest day is the one that has to qualify, and the window's own
        # earlier days count towards its history too.
        in_window_before_latest = window_days - 1

        def prior(count):
            return {-(offset + 1): 10.0 for offset in range(count)}

        thin = prior(ui.SPEND_BASELINE_MIN_ACTIVE_DAYS - in_window_before_latest - 1)
        self.assertIsNone(ui._daily_spend_chart(
            self._spend_events({**thin, **window}, since=since), since, now,
        ))

        enough = prior(ui.SPEND_BASELINE_MIN_ACTIVE_DAYS - in_window_before_latest)
        chart = ui._daily_spend_chart(
            self._spend_events({**enough, **window}, since=since), since, now,
        )
        assert chart is not None
        self.assertEqual(chart["kind"], "daily_spend")

    def test_daily_spend_baseline_trails_so_growth_is_not_read_as_anomaly(self) -> None:
        """A fixed baseline turns "you use this more than you used to" into an alarm.

        Computed once over all history, the reference is whatever the user was
        doing when they started, and every later day reads as excessive.
        """
        now, since, history = self._spend_fixture(window_days=5, history_days=20, daily=1.0)
        # Spend steps up tenfold and then holds there for the whole window.
        window = {offset: 10.0 for offset in range(5)}
        chart = ui._daily_spend_chart(
            self._spend_events({**history, **window}, since=since), since, now,
        )
        assert chart is not None
        # The band climbs to meet the new normal, so the later days stop being
        # remarkable even though they are ten times the original history.
        self.assertGreater(chart["band_high"][-1], chart["band_high"][0])
        self.assertFalse(chart["spikes"][-1], "a sustained new level is a new normal, not a spike")

    def test_daily_spend_marks_only_days_well_past_the_edge(self) -> None:
        """The edge is not precise enough to support a finer call.

        Resampling moves it by about half the band's own width, so a day sitting
        just above it is inside the uncertainty of where "just above" is.
        """
        now, since, history = self._spend_fixture(window_days=4, history_days=20, daily=10.0)
        window = {0: 10.0, 1: 11.0, 2: 60.0, 3: 10.0}
        chart = ui._daily_spend_chart(
            self._spend_events({**history, **window}, since=since), since, now,
        )
        assert chart is not None
        edge = chart["band_high"][1]
        self.assertFalse(chart["spikes"][1], f"${window[1]} is barely over an edge at ${edge}")
        self.assertTrue(chart["spikes"][2], "6x the edge is past any reasonable doubt")
        self.assertEqual(chart["spike_count"], 1)

    def test_daily_spend_never_marks_a_day_for_being_low(self) -> None:
        """A quiet day may be a day off, or a day that is not over yet."""
        now, since, history = self._spend_fixture(window_days=4, history_days=20, daily=10.0)
        window = {0: 10.0, 1: 0.01, 2: 10.0, 3: 10.0}
        chart = ui._daily_spend_chart(
            self._spend_events({**history, **window}, since=since), since, now,
        )
        assert chart is not None
        self.assertEqual(chart["spike_count"], 0)
        self.assertNotIn(True, chart["spikes"])

    def test_daily_spend_holds_quiet_days_apart_from_cheap_ones(self) -> None:
        """Drawn as zero, a day off sits below the band and reads as restraint.

        Same call pace_vs_baseline makes when it drops inactive windows rather
        than averaging them in.
        """
        now, since, history = self._spend_fixture(window_days=4, history_days=20, daily=10.0)
        window = {0: 10.0, 2: 10.0, 3: 10.0}  # day 1 never happened
        chart = ui._daily_spend_chart(
            self._spend_events({**history, **window}, since=since), since, now,
        )
        assert chart is not None
        self.assertEqual(chart["active"], [True, False, True, True])
        self.assertEqual(chart["quiet_days"], 1)
        self.assertEqual(chart["values"][1], 0)
        self.assertFalse(chart["spikes"][1])

    def test_daily_spend_leaves_the_band_undrawn_where_it_cannot_be_computed(self) -> None:
        """Better a gap than a backdrop borrowed from a later day."""
        now = datetime.now().astimezone().replace(hour=12, minute=0, second=0, microsecond=0)
        since = now - timedelta(days=6)
        # History begins partway through the window, so the earliest plotted days
        # have nothing behind them to form a band from.
        # Eight prior days: too few for the first plotted day to have a band, but
        # once the window's own days are added, enough for the last one.
        spend = {offset: 10.0 for offset in range(-8, 7)}
        chart = ui._daily_spend_chart(self._spend_events(spend, since=since), since, now)
        assert chart is not None
        self.assertIsNone(chart["band_high"][0], "no history behind the first day")
        self.assertIsNotNone(chart["band_high"][-1], "the latest day must have a band")

    def test_daily_spend_ignores_history_older_than_the_recency_cap(self) -> None:
        """A returning user is not measured against habits from a quarter ago."""
        now = datetime.now().astimezone().replace(hour=12, minute=0, second=0, microsecond=0)
        since = now - timedelta(days=2)
        stale = {
            -(ui.SPEND_BASELINE_MAX_AGE_DAYS + offset + 5): 10.0
            for offset in range(ui.SPEND_BASELINE_MIN_ACTIVE_DAYS + 4)
        }
        stale[0] = 10.0
        stale[1] = 10.0
        stale[2] = 10.0
        self.assertIsNone(
            ui._daily_spend_chart(self._spend_events(stale, since=since), since, now),
            "history beyond the cap cannot prop up a baseline",
        )

    def test_daily_spend_labels_every_day_including_the_ones_with_no_bar(self) -> None:
        """The hover text is per day, so every day needs its strings.

        A day with no spend and a day before the baseline exists are the two
        that most need explaining, and both are exactly the days a chart tends
        to leave without anything to point at.
        """
        now = datetime.now().astimezone().replace(hour=12, minute=0, second=0, microsecond=0)
        since = now - timedelta(days=6)
        spend = {offset: 10.0 for offset in range(-8, 7)}
        del spend[3]  # a day off, inside the window
        chart = ui._daily_spend_chart(self._spend_events(spend, since=since), since, now)

        assert chart is not None
        count = len(chart["days"])
        for key in ("day_labels", "band_labels", "labels", "values", "active", "spikes"):
            self.assertEqual(len(chart[key]), count, f"{key} must cover every plotted day")
        self.assertFalse(chart["active"][3])
        self.assertTrue(chart["day_labels"][3], "a day off still needs a date to show")
        # Formatted strings ride alongside the raw numbers, never replace them.
        self.assertIsNone(chart["band_labels"][0], "no band means no band label")
        self.assertIsNone(chart["band_low"][0])
        self.assertIn(" to ", chart["band_labels"][-1])

    def test_daily_spend_band_is_a_percentile_range_not_mean_plus_deviation(self) -> None:
        """Daily spend is skewed enough that mean minus a deviation goes negative.

        There is no drawing a band whose floor is below zero dollars.
        """
        now, since, _ = self._spend_fixture(window_days=3)
        # A long tail: mostly small days with a few very large ones.
        history = {-(offset + 1): (200.0 if offset % 7 == 0 else 3.0) for offset in range(21)}
        window = {0: 5.0, 1: 5.0, 2: 5.0}
        chart = ui._daily_spend_chart(
            self._spend_events({**history, **window}, since=since), since, now,
        )
        assert chart is not None
        self.assertGreaterEqual(chart["band_low"][-1], 0.0)
        self.assertLessEqual(chart["band_low"][-1], chart["band_mid"][-1])
        self.assertLessEqual(chart["band_mid"][-1], chart["band_high"][-1])

    def _pressure_session(
        self, session_id: str, *, minutes_idle: float, turn_tokens: int, model: str | None = None,
    ):
        """A heavy session, last touched `minutes_idle` ago.

        With no model there is no known window, so size alone makes nothing
        critical; pass a model and a turn at its window for a critical one.
        """
        now = datetime.now(timezone.utc)
        updated = now - timedelta(minutes=minutes_idle)
        session = LocalSession(
            session_id=session_id, tool="claude-code", project_path="/repo",
            started_at=updated - timedelta(hours=6), updated_at=updated,
            tokens_in=turn_tokens * 3, tokens_out=1000, cost_usd=5.0, model=model,
        )
        events = [
            LocalEvent(
                event_id=f"{session_id}-{index}", session_id=session_id, tool="claude-code",
                event_type="assistant", timestamp=updated - timedelta(minutes=index),
                tokens_in=turn_tokens, tokens_out=200, cost_usd=1.0, project_path="/repo",
                model=model,
            )
            for index in range(4)
        ]
        return session, events

    def test_health_card_charts_a_session_you_can_still_act_on(self) -> None:
        """The buttons are instructions to do something in the charted session.

        Ranking on size alone charted the biggest number in the project whether
        or not anyone was still in it -- a session abandoned hours ago at 824K
        outranked the one running right now at 343K, which was also critical and
        never appeared. None of start fresh, hand off or copy a compact prompt
        can be carried out in a session that has ended.
        """
        big_but_gone, gone_events = self._pressure_session(
            "abandoned", minutes_idle=6 * 60, turn_tokens=824_000,
        )
        smaller_but_live, live_events = self._pressure_session(
            "live", minutes_idle=1, turn_tokens=343_000,
        )
        cards = ui._context_health_cards(
            [big_but_gone, smaller_but_live], [*gone_events, *live_events],
        )

        self.assertEqual(len(cards), 1, "both sessions are in one project")
        self.assertEqual(cards[0]["session_id"], "live")
        self.assertEqual(cards[0]["session_count"], 2)

    def test_health_card_falls_back_to_the_worst_when_nothing_is_live(self) -> None:
        """With no session still reachable, size decides as it always did."""
        big, big_events = self._pressure_session(
            "big", minutes_idle=48 * 60, turn_tokens=824_000,
        )
        small, small_events = self._pressure_session(
            "small", minutes_idle=30 * 60, turn_tokens=343_000,
        )
        cards = ui._context_health_cards([big, small], [*big_events, *small_events])

        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["session_id"], "big")

    def test_health_card_charts_the_live_session_over_an_ended_critical_one(self) -> None:
        """Reachability outranks severity.

        It used to break ties inside a severity only. Then an ended session,
        critical on bloat alone, charted instead of the one running now, the
        project had no live card, and Home read "no per-turn numbers to show"
        while a session was running. The ended session is not lost: it still
        counts as critical in the project's total.
        """
        critical, critical_events = self._pressure_session(
            "critical-gone", minutes_idle=6 * 60, turn_tokens=200_000, model="claude-haiku-4-5",
        )
        # 20K a turn with no model: healthy, and above the 5K floor below which a
        # session is not analysed at all. At 2K it was dropped before ranking, so
        # this test never actually compared the two sessions.
        healthy, healthy_events = self._pressure_session(
            "healthy-live", minutes_idle=1, turn_tokens=20_000,
        )
        cards = ui._context_health_cards(
            [critical, healthy], [*critical_events, *healthy_events],
        )

        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["session_count"], 2, "both sessions were ranked")
        self.assertEqual(cards[0]["session_id"], "healthy-live")
        self.assertTrue(cards[0]["charted_because_live"])
        self.assertEqual(cards[0]["critical_sessions"], 1)

    def _replay_turns(self, count=6, *, write_turn=None):
        """Turns that mostly read cache, with one optionally writing it."""
        now = datetime.now(timezone.utc)
        events = []
        for index in range(count):
            writing = index == write_turn
            events.append(LocalEvent(
                event_id=f"t{index}", session_id="s", tool="claude-code",
                event_type="assistant", timestamp=now - timedelta(minutes=count - index),
                model="claude-opus-5", project_path="/repo",
                # tokens_in is all billed input; the cache counters are a subset.
                tokens_in=(40_000 if writing else 800_000),
                tokens_out=500,
                cache_read_tokens=(2_000 if writing else 780_000),
                cache_write_tokens=(700_000 if writing else 400),
            ))
        for event in events:
            event.cost_usd = estimate_cost(
                event.model,
                max(0, event.tokens_in - event.cache_read_tokens - event.cache_write_tokens),
                event.tokens_out,
                cache_write_1h=event.cache_write_tokens,
                cache_read=event.cache_read_tokens,
                when=event.timestamp,
            )
        return events

    def test_replay_chart_bands_sum_to_what_the_turn_actually_cost(self) -> None:
        """Three bands, and nothing may fall between them.

        The write cost is a residual, so if it were computed wrongly the error
        would land silently in one of the other two rather than showing up.
        """
        events = self._replay_turns(write_turn=2)
        chart = ui._replay_turn_chart("s", events)

        assert chart is not None
        for index, event in enumerate(events):
            banded = (
                chart["fresh_usd"][index]
                + chart["written_usd"][index]
                + chart["replayed_usd"][index]
            )
            self.assertAlmostEqual(banded, event.cost_usd, places=5)
        self.assertAlmostEqual(
            chart["session_total_usd"], sum(e.cost_usd for e in events), places=5,
        )

    def test_replay_chart_does_not_call_a_cache_write_new_context(self) -> None:
        """Writing the conversation down is not new work being done.

        Folded into the fresh band it read as a burst of work: on this repo's own
        history the worst turn showed $7.54 of "new context" against $0.05 of
        actual new work.
        """
        events = self._replay_turns(write_turn=2)
        chart = ui._replay_turn_chart("s", events)

        assert chart is not None
        self.assertGreater(chart["written_usd"][2], chart["fresh_usd"][2] * 10)
        # And the ordinary turns are not suddenly full of writes either.
        self.assertLess(chart["written_usd"][0], chart["replayed_usd"][0])

    def test_replay_chart_flags_only_real_cache_writes(self) -> None:
        """Every turn tops the cache up by a few hundred tokens.

        Listed as their own short list rather than a mostly-zero column per turn:
        they are about one turn in seventy of a long session.
        """
        events = self._replay_turns(write_turn=2)
        chart = ui._replay_turn_chart("s", events)

        assert chart is not None
        self.assertEqual([write["i"] for write in chart["write_turns"]], [2])
        self.assertEqual(chart["write_turns"][0]["tokens"], events[2].cache_write_tokens)

    def test_replay_chart_carries_turn_times_as_offsets_not_strings(self) -> None:
        """One start plus a seconds offset each, not 900 formatted timestamps."""
        events = self._replay_turns()
        chart = ui._replay_turn_chart("s", events)

        assert chart is not None
        self.assertIsNotNone(chart["started_at"])
        self.assertEqual(len(chart["second_offsets"]), len(events))
        self.assertEqual(chart["second_offsets"][0], 0)
        self.assertEqual(chart["second_offsets"], sorted(chart["second_offsets"]))
        # Everything a hover needs is derivable client-side from raw numbers.
        for key in ("resent_tokens", "fresh_usd", "written_usd", "replayed_usd"):
            self.assertEqual(len(chart[key]), len(events))

    def test_replay_chart_keeps_a_long_session_whole(self) -> None:
        """The compounding is in the early turns, so the tail alone cannot show it.

        Still bounded, though -- the summary is cached to disk and read on every
        paint, and no chart should be the reason that grows without limit.
        """
        events = self._replay_turns(count=300)
        chart = ui._replay_turn_chart("s", events)

        assert chart is not None
        self.assertEqual(chart["turns"], 300)
        self.assertEqual(chart["first_turn_no"], 1)
        self.assertLessEqual(chart["turns"], ui.REPLAY_CHART_MAX_TURNS)

    def test_unbanked_chart_splits_by_where_and_places_every_dollar(self) -> None:
        """Segments must sum to the headline, or the bar quietly contradicts it."""
        ledger = ui.Ledger()
        ledger.unbanked_by_repo = {
            "/home/dev/alpha": 60.0,
            "/home/dev/beta": 25.0,
            "/home/dev/gamma": 10.0,
            "/home/dev/delta": 4.0,
            "/home/dev/epsilon": 1.0,
        }
        ledger.unbanked_by_reason = {ui.UNBANKED_OUTSIDE_REPO: 20.0}

        chart = ui._unbanked_chart(ledger)
        assert chart is not None
        labels = [segment["label"] for segment in chart["segments"]]
        kinds = [segment["kind"] for segment in chart["segments"]]

        # Top three repos by name, the rest folded, then outside-any-repo last.
        self.assertEqual(labels, ["alpha", "beta", "gamma", "2 more repos", "Outside any repo"])
        self.assertEqual(kinds, ["repo", "repo", "repo", "other", "outside"])
        # 60 + 25 + 10 + (4 + 1) + 20
        self.assertAlmostEqual(chart["total_usd"], 120.0)
        self.assertAlmostEqual(sum(s["usd"] for s in chart["segments"]), 120.0)
        # Labels are repo names; the full path stays reachable as a title.
        self.assertEqual(chart["segments"][0]["title"], ui.short_path("/home/dev/alpha"))

    def test_unbanked_chart_is_withheld_when_it_would_be_a_single_block(self) -> None:
        """One segment is a stat, not a chart -- the headline already says it."""
        ledger = ui.Ledger()
        ledger.unbanked_by_repo = {"/home/dev/only": 90.0}
        ledger.unbanked_by_reason = {}
        self.assertIsNone(ui._unbanked_chart(ledger))

        empty = ui.Ledger()
        self.assertIsNone(ui._unbanked_chart(empty))

    def test_unbanked_colours_follow_segment_kind_not_position(self) -> None:
        """Colour follows what a segment is, so a quiet week cannot repaint it."""
        self.assertIn("function unbankedColours(segments)", ui.HTML)
        self.assertIn("if (segment.kind === 'outside') return '--amber';", ui.HTML)
        self.assertIn("if (segment.kind === 'other') return '--faint';", ui.HTML)
        # Status hues are reserved elsewhere in this dashboard, so repos never
        # take red; the repo ramp is the non-status hues only.
        self.assertIn("const UNBANKED_REPO_COLOURS = ['--blue', '--cyan', '--green'];", ui.HTML)

    def test_the_runway_deadline_is_computed_in_one_place(self) -> None:
        """One function decides how long a session has.

        This used to say "both surfaces read runwayVerdict() so they cannot
        disagree" -- Home carried a copy of the context-health card. Home is the
        ambient surface now and no longer does, so there is one reader rather
        than two. The rule that mattered survives the move: whoever states the
        deadline derives it here rather than recomputing it. It is worded as room
        left now, in roomVerdict, because the turns projection it replaced read
        "40+" on every 1M-window session.
        """
        self.assertIn("function runwayVerdict(chart)", ui.HTML)
        self.assertIn("runwayVerdict(row.chart)", ui.HTML)
        self.assertIn("function roomVerdict(limit, latest, largest, mayNotFit, resent)", ui.HTML)
        self.assertIn("At the context window", ui.HTML)
        # And the other reason: no window on file for this model.
        self.assertIn("Context window unknown", ui.HTML)
        self.assertNotIn("turns_to_critical", ui.HTML)

    def test_api_equivalent_value_tile_carries_no_status_colour(self) -> None:
        """The figure is counterfactual, so no rail may imply a loss.

        API-equivalent value is what these tokens would have cost at API rates --
        for a subscription user no money moved, and spending more is not a failure
        in any case. The dashboard judges ratios (cost per useful change, cost per
        surviving line), never the raw total, which is the same reason
        pace_vs_baseline compares you to yourself rather than to a limit. Pinned
        because a red or amber rail is the default anyone would reach for here.
        """
        # The figure moved from a Home tile to the ambient surface's quiet-state
        # hero, so the rule is now that the idle state gets no status colour --
        # only a running session's context pressure earns one.
        css = ui.HTML[ui.HTML.index("<style>"):ui.HTML.index("</style>")]
        for state in ("critical", "warning", "healthy"):
            with self.subTest(state=state):
                self.assertIn('.ambient[data-state="%s"]' % state, css)
        self.assertNotIn('.ambient[data-state="idle"]', css)
        self.assertIn("api_value_label", ui.HTML)
        # The carve-out this test used to make -- that useful outcomes keeps its
        # green rail while the counterfactual total gets none -- no longer has a
        # subject: the Home metric tiles are gone. If a judged tile returns, it
        # should earn its colour the way that one did.

    def test_companion_state_surfaces_control_recommendation(self) -> None:
        with (
            patch.object(ui, "build_summary_cached", return_value={
            "handoff_bubble": {
                "intervention": {"eligible": True, "observed_at": datetime.now(timezone.utc).isoformat()},
                "session_id": "sess-1",
                "tool": "codex-cli",
                "severity": "critical",
                "body": "Context is getting expensive.",
                "runtime_attachment": {"surface": "cli"},
            },
            "intervention_receipts": [],
            "handoff_decisions": [],
            "insights": [],
            "watcher": {"running": True},
            }),
            patch.object(ui, "companion_skip_active", return_value=False),
            patch.object(ui, "foreground_tool", return_value="terminal"),
        ):
            state = ui.build_companion_state()

        self.assertEqual(state["state"], "control_recommended")
        self.assertEqual(state["primary_label"], "Fresh Start")
        self.assertEqual(state["primary_action"], "copy_fresh_start")
        self.assertEqual(state["primary_session_id"], "sess-1")
        self.assertEqual(state["primary_url"], "/?session=sess-1")
        self.assertEqual(state["continue_label"], "Continue")
        self.assertEqual(state["continue_session_id"], "sess-1")
        self.assertEqual(state["skip_label"], "Skip")
        self.assertEqual(state["skip_state"], "control_recommended")
        self.assertEqual(state["skip_session_id"], "sess-1")
        self.assertEqual(state["plan_url"], "/?view=prompt")

    def test_companion_state_saves_fresh_start_review_when_ai_tool_is_not_foreground(self) -> None:
        with (
            patch.object(ui, "build_summary_cached", return_value={
                "context_health": [{
                    "intervention": {"eligible": True, "observed_at": datetime.now(timezone.utc).isoformat()},
                    "session_id": "sess-1",
                    "project_full": "/repo/app",
                    "severity": "critical",
                    "can_handoff": True,
                }],
                "handoff_bubble": {
                    "intervention": {"eligible": True, "observed_at": datetime.now(timezone.utc).isoformat()},
                    "session_id": "sess-1",
                    "project_full": "/repo/app",
                    "tool": "codex-cli",
                    "severity": "critical",
                    "body": "Context is getting expensive.",
                    "runtime_attachment": {"surface": "cli"},
                },
                "intervention_receipts": [],
                "handoff_decisions": [],
                "insights": [],
                "watcher": {"running": True},
            }),
            patch.object(ui, "companion_skip_active", return_value=False),
            patch.object(ui, "foreground_tool", return_value="chrome"),
        ):
            state = ui.build_companion_state()

        self.assertEqual(state["state"], "context_review")
        self.assertEqual(state["label"], "Review when ready")
        self.assertEqual(state["primary_label"], "Open review")
        self.assertEqual(state["primary_url"], "/?view=watch#contextHealth")
        self.assertEqual(state["badge"]["tone"], "info")
        self.assertEqual(state["waiting_sessions"][0]["scope"], "general")

    def test_companion_state_groups_multiple_fresh_start_projects(self) -> None:
        with (
            patch.object(ui, "build_summary_cached", return_value={
                "context_health": [
                    {
                        "intervention": {"eligible": True, "observed_at": datetime.now(timezone.utc).isoformat()},
                        "session_id": "sess-1",
                        "project": "app",
                        "project_full": "/repo/app",
                        "tool": "codex-cli",
                        "severity": "critical",
                        "can_handoff": True,
                        "estimated_replayed_context_tokens": 200_000,
                        "runtime_attachment": {"surface": "cli"},
                    },
                    {
                        "intervention": {"eligible": True, "observed_at": datetime.now(timezone.utc).isoformat()},
                        "session_id": "sess-2",
                        "project": "api",
                        "project_full": "/repo/api",
                        "tool": "codex-cli",
                        "severity": "warning",
                        "can_handoff": True,
                        "estimated_replayed_context_tokens": 80_000,
                        "runtime_attachment": {"surface": "cli"},
                    },
                ],
                "handoff_bubble": {
                    "intervention": {"eligible": True, "observed_at": datetime.now(timezone.utc).isoformat()},
                    "session_id": "sess-1",
                    "project_full": "/repo/app",
                    "tool": "codex-cli",
                    "severity": "critical",
                    "body": "Context is getting expensive.",
                    "runtime_attachment": {"surface": "cli"},
                },
                "intervention_receipts": [],
                "handoff_decisions": [],
                "insights": [],
                "watcher": {"running": True},
            }),
            patch.object(ui, "companion_skip_active", return_value=False),
            patch.object(ui, "foreground_tool", return_value="terminal"),
        ):
            state = ui.build_companion_state()

        self.assertEqual(state["state"], "context_review")
        self.assertEqual(state["label"], "Review when ready")
        self.assertEqual(state["primary_label"], "Review all")
        self.assertEqual(state["primary_url"], "/?view=watch#contextHealth")
        self.assertEqual(state["badge"]["tone"], "info")
        self.assertEqual(state["waiting_sessions"][0]["scope"], "general")
        self.assertEqual(state["skip_label"], "Snooze all")
        self.assertEqual(state["waiting_sessions"][1]["scope"], "general")
        self.assertEqual(state["skip_state"], "control_recommended_group")
        self.assertEqual(state["fresh_start_project_count"], 2)
        self.assertIn("/repo/app", state["skip_project"])
        self.assertIn("/repo/api", state["skip_project"])

    def test_handoff_bubble_skips_project_during_fresh_start_cooldown(self) -> None:
        rows = [
            {
                "intervention": {"eligible": True, "observed_at": datetime.now(timezone.utc).isoformat()},
                "session_id": "skipped",
                "project": "skipped",
                "project_full": "/repo/skipped",
                "tool": "codex-cli",
                "severity": "critical",
                "can_handoff": True,
                "estimated_replayed_context_label": "200.0k",
            },
            {
                "intervention": {"eligible": True, "observed_at": datetime.now(timezone.utc).isoformat()},
                "session_id": "ready",
                "project": "ready",
                "project_full": "/repo/ready",
                "tool": "codex-cli",
                "severity": "warning",
                "can_handoff": True,
                "estimated_replayed_context_label": "80.0k",
            },
        ]
        with patch.object(
            ui,
            "companion_skip_active",
            side_effect=lambda key: key == "control_recommended_project:/repo/skipped",
        ):
            bubble = ui._handoff_bubble(rows)

        self.assertIsNotNone(bubble)
        self.assertEqual(bubble["session_id"], "ready")

    def test_companion_allows_app_level_fresh_start_return(self) -> None:
        with (
            patch.object(ui, "build_summary_cached", return_value={
                "handoff_bubble": {
                    "intervention": {"eligible": True, "observed_at": datetime.now(timezone.utc).isoformat()},
                    "session_id": "sess-1",
                    "tool": "claude-code",
                    "severity": "critical",
                    "body": "Context is getting expensive.",
                    "runtime_attachment": {
                        "available": True,
                        "level": "app",
                        "action_label": "Open Claude",
                        "surface": "desktop",
                    },
                },
                "intervention_receipts": [],
                "handoff_decisions": [],
                "insights": [],
                "watcher": {"running": True},
            }),
            patch.object(ui, "companion_skip_active", return_value=False),
            patch.object(ui, "foreground_tool", return_value="claude"),
        ):
            state = ui.build_companion_state()

        self.assertEqual(state["state"], "control_recommended")
        self.assertTrue(state["primary_runtime_available"])

    def test_companion_state_surfaces_prompt_workflow_label(self) -> None:
        with (
            patch.object(ui, "active_prompt_gate", return_value={
                "tool": "codex",
                "risk": "medium",
                "score": 5,
                "url": "http://127.0.0.1:5555/",
                "workflow_label": "Fork this task",
                "workflow_reward": "Likely reward: isolates exploratory context.",
            }),
            patch.object(ui, "build_summary_cached", return_value={
                "totals": {"sessions": 1, "api_value_label": "$0.10", "tokens_label": "1.0k"},
                "handoff_bubble": None,
                "intervention_receipts": [],
                "handoff_decisions": [],
                "insights": [],
                "watcher": {"running": True},
            }),
        ):
            state = ui.build_companion_state()

        self.assertEqual(state["state"], "prompt_gate")
        self.assertEqual(state["label"], "Fork this task")
        self.assertEqual(state["subtitle"], "Likely reward: isolates exploratory context.")
        self.assertEqual(state["primary_label"], "Review Gate")

    def test_companion_state_does_not_blink_for_generic_insights(self) -> None:
        with (
            patch.object(ui, "active_prompt_gate", return_value=None),
            patch.object(ui, "build_summary_cached", return_value={
                "totals": {"sessions": 2, "api_value_label": "$0.50", "tokens_label": "12.0k"},
                "handoff_bubble": None,
                "intervention_receipts": [],
                "handoff_decisions": [],
                "insights": [{"title": "Top project", "body": "Review this later."}],
                "watcher": {"running": True},
            }),
        ):
            state = ui.build_companion_state()

        self.assertEqual(state["state"], "watching")
        self.assertEqual(state["label"], "Watching quietly")
        self.assertEqual(state["primary_label"], "Console")

    def test_companion_state_stays_quiet_when_watching(self) -> None:
        # The resting subtitle is the live presence line -- what is happening
        # now -- and the retrospective 7-day rollup moves to `detail`, which
        # the widgets surface as a tooltip rather than headline text.
        with (
            patch.object(ui, "active_prompt_gate", return_value=None),
            patch.object(ui, "_cached_session_rows", return_value=[]),
            patch.object(ui, "session_waiting_signals", return_value={}),
            patch.object(ui, "build_summary_cached", return_value={
                "totals": {
                    "window_label": "Last 7 days",
                    "sessions": 3,
                    "api_value_label": "$1.25",
                    "tokens_label": "42.0k",
                },
                "handoff_bubble": None,
                "intervention_receipts": [],
                "handoff_decisions": [],
                "insights": [],
                "watcher": {"running": True},
            }),
        ):
            state = ui.build_companion_state()

        self.assertEqual(state["state"], "watching")
        self.assertEqual(state["label"], "Watching quietly")
        self.assertEqual(state["primary_label"], "Console")
        self.assertEqual(state["subtitle"], state["presence"]["line"])
        self.assertIn("7 days: 3 runs · $1.25 · 42.0k tokens", state["detail"])

    def test_companion_state_surfaces_active_prompt_gate(self) -> None:
        with (
            patch.object(ui, "active_prompt_gate", return_value={
                "id": "gate-1",
                "tool": "claude",
                "risk": "high",
                "score": 8,
                "url": "http://127.0.0.1:9999/",
            }),
            patch.object(ui, "mark_active_prompt_gate_seen") as mark_seen,
            patch.object(ui, "build_summary_cached", return_value={
                "handoff_bubble": {
                    "intervention": {"eligible": True, "observed_at": datetime.now(timezone.utc).isoformat()},
                    "session_id": "sess-1",
                    "severity": "critical",
                    "body": "Context is getting expensive.",
                },
                "intervention_receipts": [],
                "handoff_decisions": [],
                "insights": [],
                "watcher": {"running": True},
            }),
        ):
            state = ui.build_companion_state()

        self.assertEqual(state["state"], "prompt_gate")
        self.assertEqual(state["label"], "Prompt Gate")
        self.assertEqual(state["primary_label"], "Review Gate")
        self.assertEqual(state["primary_url"], "http://127.0.0.1:9999/")
        self.assertEqual(state["continue_label"], "Continue")
        self.assertEqual(state["continue_action"], "run_original_prompt")
        self.assertEqual(state["continue_url"], "http://127.0.0.1:9999/")
        mark_seen.assert_called_once_with("gate-1")

    def test_companion_state_surfaces_active_command_gate(self) -> None:
        with (
            patch.object(ui, "active_prompt_gate", return_value=None),
            patch.object(ui, "active_command_gate", return_value={
                "id": "cmd-gate-1",
                "tool": "Claude Code",
                "command_preview": "cat .env",
                "pattern_id": "credential-read",
                "reason": "Reading a credential/secret file can expose its contents.",
                "url": "http://127.0.0.1:9998/",
                "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=30)).isoformat(),
            }),
            patch.object(ui, "mark_active_command_gate_seen") as mark_seen,
            patch.object(ui, "build_summary_cached", return_value={
                "handoff_bubble": {
                    "intervention": {"eligible": True, "observed_at": datetime.now(timezone.utc).isoformat()},
                    "session_id": "sess-1",
                    "severity": "critical",
                    "body": "Context is getting expensive.",
                },
                "intervention_receipts": [],
                "handoff_decisions": [],
                "insights": [],
                "watcher": {"running": True},
            }),
        ):
            state = ui.build_companion_state()

        self.assertEqual(state["state"], "command_gate")
        self.assertEqual(state["label"], "Command needs approval")
        self.assertEqual(state["primary_label"], "Review command")
        self.assertEqual(state["primary_action"], "open_prompt_gate")
        self.assertEqual(state["primary_url"], "http://127.0.0.1:9998/")
        self.assertEqual(state["subtitle"], "Reading a credential/secret file can expose its contents.")
        self.assertNotIn("cat .env", state["subtitle"])
        self.assertNotIn("cat .env", state["detail"])
        self.assertIn("inspect the full command", state["detail"])
        self.assertIsInstance(state["expires_in_seconds"], int)
        mark_seen.assert_called_once_with("cmd-gate-1")

    def test_companion_state_surfaces_fresh_start_proof_as_passive_status(self) -> None:
        with (
            patch.object(ui, "build_summary_cached", return_value={
            "handoff_bubble": None,
            "intervention_receipts": [],
            "handoff_decisions": [{
                "created_at": datetime.now(timezone.utc).isoformat(),
                "proof_status": "Proof pending",
                "proof_reason": "No later same-project local session has been observed yet.",
            }],
            "insights": [],
            "watcher": {"running": True},
            }),
            patch.object(ui, "companion_skip_active", return_value=False),
        ):
            state = ui.build_companion_state()

        self.assertEqual(state["state"], "watching")
        self.assertEqual(state["label"], "Watching proof")
        self.assertEqual(state["primary_label"], "Console")
        self.assertEqual(state["primary_url"], "/?view=receipts")

    def test_companion_state_does_not_stay_stuck_on_stale_proof_pending(self) -> None:
        with (
            patch.object(ui, "build_summary_cached", return_value={
                "handoff_bubble": None,
                "intervention_receipts": [],
                "handoff_decisions": [{
                    "created_at": (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(),
                    "proof_status": "Proof pending",
                    "proof_reason": "No later same-project local session has been observed yet.",
                }],
                "insights": [],
                "watcher": {"running": True},
            }),
            patch.object(ui, "companion_skip_active", return_value=False),
        ):
            state = ui.build_companion_state()

        self.assertEqual(state["state"], "watching")
        self.assertEqual(state["label"], "Watching quietly")

    def test_companion_state_quiets_after_proof_pending_receipt_is_viewed(self) -> None:
        with (
            patch.object(ui, "build_summary_cached", return_value={
                "handoff_bubble": None,
                "intervention_receipts": [],
                "handoff_decisions": [{
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "proof_status": "Proof pending",
                    "proof_reason": "No later same-project local session has been observed yet.",
                    "receipt_viewed_at": datetime.now(timezone.utc).isoformat(),
                }],
                "insights": [],
                "watcher": {"running": True},
            }),
            patch.object(ui, "companion_skip_active", return_value=False),
        ):
            state = ui.build_companion_state()

        self.assertEqual(state["state"], "watching")
        self.assertEqual(state["primary_label"], "Console")

    def test_companion_state_prioritizes_live_control_over_pending_receipt(self) -> None:
        with (
            patch.object(ui, "build_summary_cached", return_value={
                "handoff_bubble": {
                    "intervention": {"eligible": True, "observed_at": datetime.now(timezone.utc).isoformat()},
                    "session_id": "sess-live",
                    "tool": "codex-cli",
                    "severity": "critical",
                    "body": "Context is getting expensive.",
                    "runtime_attachment": {"surface": "cli"},
                },
                "intervention_receipts": [],
                "handoff_decisions": [{
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "proof_status": "Proof pending",
                    "proof_reason": "No later same-project local session has been observed yet.",
                }],
                "insights": [],
                "watcher": {"running": True},
            }),
            patch.object(ui, "companion_skip_active", return_value=False),
            patch.object(ui, "foreground_tool", return_value="terminal"),
        ):
            state = ui.build_companion_state()

        self.assertEqual(state["state"], "control_recommended")
        self.assertEqual(state["primary_url"], "/?session=sess-live")

    def test_companion_state_quiets_after_continue_here(self) -> None:
        decision = {
            "session_id": "sess-live",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "decision": "continue_here",
        }
        with (
            patch.object(ui, "build_summary_cached", return_value={
                "handoff_bubble": {
                    "intervention": {"eligible": True, "observed_at": datetime.now(timezone.utc).isoformat()},
                    "session_id": "sess-live",
                    "severity": "critical",
                    "body": "Context is getting expensive.",
                },
                "intervention_receipts": [],
                "handoff_decisions": [decision],
                "insights": [],
                "watcher": {"running": True},
            }),
            patch.object(ui, "recent_handoff_decisions", return_value=[]),
            patch.object(ui, "companion_skip_active", return_value=False),
        ):
            state = ui.build_companion_state()

        self.assertEqual(state["state"], "watching")
        self.assertEqual(state["label"], "Watching quietly")
        self.assertEqual(state["primary_label"], "Console")

    def test_companion_state_quiets_from_direct_decision_before_summary_refresh(self) -> None:
        with (
            patch.object(ui, "build_summary_cached", return_value={
                "handoff_bubble": {
                    "intervention": {"eligible": True, "observed_at": datetime.now(timezone.utc).isoformat()},
                    "session_id": "sess-live",
                    "severity": "critical",
                    "body": "Context is getting expensive.",
                },
                "intervention_receipts": [],
                "handoff_decisions": [],
                "insights": [],
                "watcher": {"running": True},
            }),
            patch.object(ui, "recent_handoff_decisions", return_value=[{
                "session_id": "sess-live",
                "created_at": datetime.now(timezone.utc).isoformat(),
                "decision": "continue_here",
            }]),
        ):
            state = ui.build_companion_state()

        self.assertEqual(state["state"], "watching")
        self.assertEqual(state["subtitle"], "Fresh Start snoozed for this project")

    def test_companion_state_moves_to_proof_pending_after_fresh_start_copy(self) -> None:
        with (
            patch.object(ui, "build_summary_cached", return_value={
                "handoff_bubble": {
                    "intervention": {"eligible": True, "observed_at": datetime.now(timezone.utc).isoformat()},
                    "session_id": "sess-live",
                    "severity": "critical",
                    "body": "Context is getting expensive.",
                },
                "intervention_receipts": [],
                "handoff_decisions": [{
                    "session_id": "sess-live",
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "decision": "copy_handoff",
                }],
                "insights": [],
                "watcher": {"running": True},
            }),
            patch.object(ui, "recent_handoff_decisions", return_value=[]),
        ):
            state = ui.build_companion_state()

        self.assertEqual(state["state"], "watching")
        self.assertEqual(state["label"], "Watching proof")
        self.assertEqual(state["primary_label"], "Console")

    def test_companion_state_quiets_viewed_fresh_start_copy_even_with_live_bubble(self) -> None:
        viewed_at = datetime.now(timezone.utc).isoformat()
        with (
            patch.object(ui, "build_summary_cached", return_value={
                "handoff_bubble": {
                    "intervention": {"eligible": True, "observed_at": datetime.now(timezone.utc).isoformat()},
                    "session_id": "sess-live",
                    "severity": "critical",
                    "body": "Context is getting expensive.",
                },
                "intervention_receipts": [],
                "handoff_decisions": [],
                "insights": [],
                "watcher": {"running": True},
            }),
            patch.object(ui, "recent_handoff_decisions", return_value=[{
                "session_id": "sess-live",
                "created_at": datetime.now(timezone.utc).isoformat(),
                "decision": "copy_handoff",
                "receipt_viewed_at": viewed_at,
            }]),
        ):
            state = ui.build_companion_state()

        self.assertEqual(state["state"], "watching")
        self.assertEqual(state["subtitle"], "Fresh Start receipt reviewed; proof still pending.")

    def test_companion_state_surfaces_optimize_soft_nudge(self) -> None:
        with (
            patch.object(ui, "active_prompt_gate", return_value=None),
            patch.object(ui, "companion_skip_active", return_value=False),
            patch.object(ui, "build_summary_cached", return_value={
                "totals": {"sessions": 4, "api_value_label": "$1.20", "tokens_label": "1.4M"},
                "handoff_bubble": None,
                "handoff_decisions": [],
                "optimize": {
                    "status": "needs_action",
                    "summary": "1 cleanup opportunity found.",
                    "impact_label": "~1.4M context at risk",
                    "top": {"project_full": "/repo/app", "kind": "unlanded_work", "unlanded_count": 3, "lines_at_stake": 467},
                    "candidate_count": 5,
                    "candidates": [],
                },
                "intervention_receipts": [],
                "insights": [],
                "watcher": {"running": True},
            }),
        ):
            state = ui.build_companion_state()

        self.assertEqual(state["state"], "optimize_available")
        self.assertEqual(state["label"], "Protect work")
        self.assertEqual(state["primary_label"], "Check work")
        self.assertEqual(state["primary_url"], "/?view=control#optimizeWorkspace")
        self.assertEqual(state["skip_state"], "optimize_available")
        self.assertIn("3 change(s) look absent from main", state["subtitle"])
        self.assertIn("467 added lines", state["subtitle"])
        self.assertIn("Check before assuming shipped", state["subtitle"])

    def test_companion_state_exposes_ask_deep_link(self) -> None:
        with (
            patch.object(ui, "active_prompt_gate", return_value=None),
            patch.object(ui, "build_summary_cached", return_value={
                "totals": {"window_label": "Last 7 days", "sessions": 1, "api_value_label": "$0.00", "tokens_label": "12.0k"},
                "handoff_bubble": None,
                "handoff_decisions": [],
                "optimize": {"status": "quiet"},
                "watcher": {"running": True},
            }),
        ):
            state = ui.build_companion_state()

        self.assertEqual(state["ask_url"], "/?ask=1")
        self.assertIn("Ask AIWatcher", ui.HTML)
        self.assertIn("/api/ask-aiwatcher", ui.HTML)

    def test_ask_aiwatcher_answers_archive_question_from_local_evidence(self) -> None:
        with patch.object(ui, "build_summary_cached", return_value={
            "optimize": {
                "top": {
                    "project_full": "/repo/app",
                    "impact_label": "~1.4M context at risk",
                    "summary": "4 inactive same-project sessions are carrying old context.",
                    "session_count": 4,
                },
                "candidates": [],
            },
        }):
            answer = ui.answer_local_question("Can I archive this chat?")

        self.assertIn("archive candidate", answer["answer"])
        self.assertTrue(any("Do not" in bullet or "cannot archive" in bullet for bullet in answer["bullets"]))
        self.assertEqual(answer["actions"][0]["url"], "/?view=control#optimizeWorkspace")

    def test_ask_aiwatcher_answers_context_health_from_local_evidence(self) -> None:
        with patch.object(ui, "build_summary_cached", return_value={
            "context_health": [{
                "intervention": {"eligible": True, "observed_at": datetime.now(timezone.utc).isoformat()},
                "session_id": "sess-1",
                "project": "/repo/app",
                "tool": "codex-cli",
                "severity": "critical",
                "latest_turn_tokens": "203.0k",
                "recommendation": "Build a Fresh Start brief before continuing.",
                "can_handoff": True,
            }],
        }):
            answer = ui.answer_local_question("What is my context health?")

        self.assertIn("needs attention", answer["answer"])
        self.assertIn("203.0k", " ".join(answer["bullets"]))
        self.assertEqual(answer["actions"][0]["label"], "Build Fresh Start")

    def test_ask_aiwatcher_can_use_ai_assist_with_cache(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            config = {
                "mode": "cloud",
                "provider": "openai",
                "source_access": "metadata_only",
                "max_daily_usd": 0.25,
                "enabled_workflows": ["ask_aiwatcher"],
                "api_keys": {"openai": "sk-secret"},
            }
            status = {
                "ready": True,
                "mode": "cloud",
                "provider": "openai",
                "active_label": "Cloud AI Assist",
                "status_label": "Ready",
                "config": {
                    "mode": "cloud",
                    "provider": "openai",
                    "source_access": "metadata_only",
                    "require_confirmation": True,
                    "enabled_workflows": ["ask_aiwatcher"],
                },
            }
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}),
                patch.object(ui, "build_summary_cached", return_value={
                    "totals": {"window_label": "Last 7 days", "sessions": 2, "tokens_label": "120.0k"},
                    "context_health": [{
                        "intervention": {"eligible": True, "observed_at": datetime.now(timezone.utc).isoformat()},
                        "session_id": "sess-1",
                        "project_full": "/repo/app",
                        "tool": "codex-cli",
                        "severity": "warning",
                        "latest_turn_tokens_label": "80.0k",
                    }],
                }),
                patch.object(ui, "ai_assist_config", return_value=config),
                patch.object(ui, "build_ai_assist_status", return_value=status),
                patch.object(ui, "compose_ask_aiwatcher_answer", return_value={
                    "workflow": "ask_aiwatcher",
                    "status": "used",
                    "mode": "cloud",
                    "provider": "openai",
                    "model": "gpt-test",
                    "source_access": "metadata_only",
                    "answer": "AI says this session should watch context pressure first.",
                    "bullets": ["Top session: /repo/app"],
                    "confidence": "AI-assisted local evidence",
                    "input_chars": 320,
                    "output_chars": 100,
                    "usage": {"prompt_tokens": 70, "completion_tokens": 20},
                    "structured": {"answer": "AI says this session should watch context pressure first."},
                }) as composer,
            ):
                first = ui.answer_ai_assisted_question("What should I do next?", days=7)
                second = ui.answer_ai_assisted_question("What should I do next?", days=7)
                runs = recent_ai_assist_runs(limit=5)

        self.assertEqual(first["ai_assist_result"]["status"], "used")
        self.assertEqual(second["ai_assist_result"]["status"], "cached")
        self.assertEqual(composer.call_count, 1)
        self.assertIn("AI says", first["answer"])
        self.assertEqual(first["actions"], second["actions"])
        self.assertEqual(runs[0]["workflow"], "ask_aiwatcher")
        self.assertTrue(runs[0]["cache_hit"])

    def test_ask_aiwatcher_cache_does_not_replay_another_provider(self) -> None:
        current_config = {
            "value": {
                "mode": "cloud",
                "provider": "openai",
                "source_access": "metadata_only",
                "max_daily_usd": 0.25,
                "enabled_workflows": ["ask_aiwatcher"],
                "api_keys": {"openai": "sk-secret"},
            },
        }

        def config(*, with_secrets: bool = False):
            return dict(current_config["value"])

        def status(config_value):
            return {
                "ready": True,
                "mode": config_value.get("mode"),
                "provider": config_value.get("provider"),
                "active_label": "Cloud AI Assist",
                "status_label": "Ready",
                "config": {
                    "mode": config_value.get("mode"),
                    "provider": config_value.get("provider"),
                    "source_access": "metadata_only",
                    "require_confirmation": True,
                    "enabled_workflows": ["ask_aiwatcher"],
                },
            }

        openai_answer = {
            "workflow": "ask_aiwatcher", "status": "used", "mode": "cloud",
            "provider": "openai", "model": "gpt-test", "source_access": "metadata_only",
            "answer": "OpenAI answer.", "bullets": ["OpenAI"], "confidence": "AI-assisted local evidence",
            "input_chars": 320, "output_chars": 80, "usage": {"prompt_tokens": 70, "completion_tokens": 20},
            "structured": {"answer": "OpenAI answer."},
            "text": json.dumps({"answer": "OpenAI answer.", "bullets": ["OpenAI"], "confidence": "AI-assisted local evidence"}),
        }
        anthropic_answer = {
            **openai_answer,
            "provider": "anthropic",
            "model": "claude-test",
            "answer": "Claude answer.",
            "bullets": ["Claude"],
            "text": json.dumps({"answer": "Claude answer.", "bullets": ["Claude"], "confidence": "AI-assisted local evidence"}),
        }

        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}),
                patch.object(ui, "build_summary_cached", return_value={
                    "totals": {"window_label": "Last 7 days", "sessions": 2, "tokens_label": "120.0k"},
                }),
                patch.object(ui, "ai_assist_config", side_effect=config),
                patch.object(ui, "build_ai_assist_status", side_effect=status),
                patch.object(ui, "compose_ask_aiwatcher_answer", side_effect=[openai_answer, anthropic_answer]) as composer,
            ):
                first = ui.answer_ai_assisted_question("What should I do next?", days=7)
                again = ui.answer_ai_assisted_question("What should I do next?", days=7)
                current_config["value"] = {
                    **current_config["value"],
                    "provider": "anthropic",
                    "api_keys": {"anthropic": "sk-ant-secret"},
                }
                switched = ui.answer_ai_assisted_question("What should I do next?", days=7)

        self.assertEqual(first["ai_assist_result"]["status"], "used")
        self.assertEqual(again["ai_assist_result"]["status"], "cached")
        self.assertEqual(switched["ai_assist_result"]["status"], "used")
        self.assertIn("Claude", switched["answer"])
        self.assertEqual(composer.call_count, 2)

    def test_ask_aiwatcher_daily_cap_stops_cloud_calls_once_reached(self) -> None:
        first_answer = {
            "workflow": "ask_aiwatcher", "status": "used", "mode": "cloud",
            "provider": "openai", "model": "gpt-4o-mini", "source_access": "metadata_only",
            "answer": "AI answer.", "bullets": ["Review context"], "confidence": "AI-assisted local evidence",
            "input_chars": 320, "output_chars": 80, "usage": {"prompt_tokens": 1_000_000, "completion_tokens": 0},
            "structured": {"answer": "AI answer."},
            "text": json.dumps({"answer": "AI answer.", "bullets": ["Review context"], "confidence": "AI-assisted local evidence"}),
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}, clear=True),
                patch.object(ui, "build_summary_cached", return_value={
                    "totals": {"window_label": "Last 7 days", "sessions": 2, "tokens_label": "120.0k"},
                }),
                patch.object(ui, "compose_ask_aiwatcher_answer", return_value=first_answer) as composer,
            ):
                ui.record_ai_assist_config({
                    "mode": "cloud", "provider": "openai", "api_key": "sk-secret", "max_daily_usd": 0.10,
                })
                first = ui.answer_ai_assisted_question("What should I do next?", days=7)
                spend = ui.ai_assist_day_spend()
                second = ui.answer_ai_assisted_question("What should I inspect now?", days=7)
                runs = recent_ai_assist_runs(limit=3)

        self.assertEqual(first["ai_assist_result"]["status"], "used")
        self.assertAlmostEqual(spend["spent_usd"], 0.15, places=4)
        self.assertEqual(second["ai_assist_result"]["status"], "skipped")
        self.assertIn("daily spend threshold reached: $0.15 of $0.10", second["ai_assist_result"]["reason"])
        self.assertEqual(composer.call_count, 1)
        self.assertEqual(runs[0]["status"], "skipped")
        self.assertTrue(runs[1]["priced"])

    def test_ask_aiwatcher_prompt_opt_in_adds_session_prompt_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            source_path = os.path.join(temp_dir, "session.jsonl")
            with open(source_path, "w", encoding="utf-8") as handle:
                handle.write(json.dumps({
                    "type": "user",
                    "message": {"content": "Fix the checkout flow and preserve the Stripe webhook guardrails."},
                }) + "\n")
                handle.write(json.dumps({
                    "type": "assistant",
                    "message": {"model": "claude-sonnet-5", "usage": {"input_tokens": 1200, "output_tokens": 300}},
                }) + "\n")
            row = LocalSession(
                session_id="sess-prompt",
                tool="claude-code",
                project_path=temp_dir,
                source_path=source_path,
                updated_at=datetime.now(timezone.utc),
                tokens_in=1200,
                tokens_out=300,
                agent_calls=1,
            )
            summary = {
                "context_health": [{
                    "intervention": {"eligible": True, "observed_at": datetime.now(timezone.utc).isoformat()},
                    "session_id": "sess-prompt",
                    "project_full": temp_dir,
                    "tool": "claude-code",
                    "severity": "warning",
                }],
            }
            local = {
                "answer": "Context health needs attention.",
                "confidence": "Observed local context signal",
                "actions": [{"label": "Inspect Session", "url": "/?session=sess-prompt"}],
            }
            with patch.object(ui, "_find_session_row", return_value=row):
                metadata_only = ui._ask_ai_evidence_packet(
                    "tell me context health",
                    local,
                    summary,
                    days=7,
                    source_access="metadata_only",
                )
                prompt_opt_in = ui._ask_ai_evidence_packet(
                    "tell me context health",
                    local,
                    summary,
                    days=7,
                    source_access="prompt_opt_in",
                )

        self.assertNotIn("Stripe webhook", json.dumps(metadata_only))
        self.assertIn("Prompt text not included", json.dumps(metadata_only))
        self.assertIn("Stripe webhook", json.dumps(prompt_opt_in))
        self.assertIn("recent_prompt_turns", json.dumps(prompt_opt_in))
        self.assertIn("Hidden/system/developer/tool instructions are not forwarded", json.dumps(prompt_opt_in))

    def test_fresh_start_receipt_rows_show_observed_next_session_proof(self) -> None:
        now = datetime.now(timezone.utc)
        source = LocalSession(
            session_id="source",
            tool="claude-code",
            project_path="/repo/app",
            started_at=now - timedelta(hours=2),
            updated_at=now - timedelta(hours=1),
            tokens_in=180_000,
            tokens_out=12_000,
            cost_usd=1.25,
            agent_calls=10,
            tool_calls=6,
        )
        next_session = LocalSession(
            session_id="next",
            tool="codex-cli",
            project_path="/repo/app",
            started_at=now + timedelta(minutes=5),
            updated_at=now + timedelta(minutes=12),
            tokens_in=14_000,
            tokens_out=2_000,
            cost_usd=0.08,
            agent_calls=4,
            tool_calls=2,
        )
        record = record_handoff_decision(
            session_id="source",
            decision="new_chat",
            reason="Context pressure.",
            expected_saved_context_tokens=166_000,
        )
        link_handoff_decision_next_session(
            record["id"],
            next_session_id="next",
            correlation={"status": "confirmed", "method": "explicit_receipt", "confidence": "high", "reason": "receipt matched"},
        )
        record_outcome("next", "useful")
        record_evidence_snapshot(
            "next",
            {
                "inferred_outcome": "useful",
                "confidence": "observed",
                "commits": [{"sha": "abc123"}],
                "tests": [{"artifact": "pytest"}],
            },
        )

        rows = ui._handoff_decision_rows(limit=5, sessions=[source, next_session])

        self.assertEqual(rows[0]["proof_status"], "Follow-up observed")
        self.assertEqual(rows[0]["source_session_id"], "source")
        self.assertEqual(rows[0]["next_session_id"], "next")
        self.assertEqual(rows[0]["next_usage"]["tokens_label"], "16.0k")
        self.assertEqual(rows[0]["source_usage"]["api_value_label"], "$1.25")
        self.assertEqual(rows[0]["next_usage"]["cost_per_model_call_label"], "$0.02")
        self.assertEqual(rows[0]["outcome"], "useful")
        self.assertEqual(rows[0]["inferred_outcome"], "useful")
        self.assertEqual(rows[0]["proof_evidence"]["label"], "observed")
        self.assertEqual(rows[0]["proof_evidence"]["commits"], 1)
        self.assertEqual(rows[0]["proof_evidence"]["tests"], 1)
        self.assertEqual(rows[0]["observed_followup"]["source_tokens_label"], "192.0k")
        self.assertEqual(rows[0]["observed_followup"]["next_tokens_label"], "16.0k")
        self.assertEqual(rows[0]["observed_followup"]["source_api_value_label"], "$1.25")
        self.assertEqual(rows[0]["observed_followup"]["next_api_value_label"], "$0.08")
        self.assertEqual(rows[0]["observed_followup"]["next_tokens_per_model_call_label"], "4.0k")
        self.assertEqual(rows[0]["observed_followup"]["direction"], "smaller")
        self.assertIn("not a final saved-token", rows[0]["observed_followup"]["basis"])

    def test_source_session_summary_exposes_linked_fresh_start_completion(self) -> None:
        source = LocalSession(
            session_id="source",
            tool="codex-cli",
            project_path="/repo/app",
            updated_at=datetime.now(timezone.utc),
        )
        receipt = {
            "id": "receipt-1",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "source_session_id": "source",
            "decision": "copy_handoff",
            "next_session_id": "follow-up",
            "next_session_correlation": {
                "status": "confirmed",
                "method": "explicit_receipt",
                "confidence": "high",
                "reason": "The follow-up included the receipt identifier.",
            },
        }
        with (
            patch.object(ui, "recent_handoff_decisions", return_value=[receipt]),
            patch.object(ui, "get_outcome", return_value=None),
            patch.object(ui, "safe_runtime_processes", return_value=[]),
        ):
            summary = ui.session_summary_json(source)

        completion = summary["fresh_start_completion"]
        self.assertEqual(completion["status"], "completed")
        self.assertEqual(completion["next_session_id"], "follow-up")
        self.assertEqual(completion["confidence"], "high")

    def test_source_session_summary_exposes_pending_fresh_start_receipt(self) -> None:
        receipt = {
            "id": "receipt-1",
            "source_session_id": "source",
            "decision": "copy_handoff",
            "next_session_id": None,
            "next_session_correlation": {"status": "waiting", "reason": "Waiting for a later session."},
        }
        with patch.object(ui, "recent_handoff_decisions", return_value=[receipt]):
            completion = ui._fresh_start_completion("source")

        self.assertEqual(completion["status"], "proof_pending")
        self.assertIsNone(completion["next_session_id"])

    def test_inferred_fresh_start_match_is_not_rendered_as_completed(self) -> None:
        receipt = {
            "id": "receipt-1",
            "source_session_id": "source",
            "decision": "copy_handoff",
            "next_session_id": "legacy-auto-match",
            "next_session_correlation": {
                "status": "linked",
                "method": "first_following_local_session",
                "confidence": "high",
                "reason": "Observed a later same-project session.",
            },
        }
        with patch.object(ui, "recent_handoff_decisions", return_value=[receipt]):
            completion = ui._fresh_start_completion("source")

        self.assertEqual(completion["status"], "possible_followup")
        self.assertEqual(completion["label"], "Possible follow-up found")
        self.assertIsNone(completion["next_session_id"])
        self.assertEqual(completion["candidate_session_id"], "legacy-auto-match")

    def test_inferred_fresh_start_match_stays_in_cleanup_queue(self) -> None:
        decision = {
            "id": "legacy-receipt",
            "created_at": (datetime.now(timezone.utc) - timedelta(hours=3)).isoformat(),
            "source_session_id": "source",
            "source_project_path": "/repo/app",
            "decision": "copy_handoff",
            "expected_saved_context_tokens": 120_000,
            "next_session_id": "legacy-auto-match",
            "next_session_correlation": {
                "status": "linked",
                "method": "first_following_local_session",
                "confidence": "high",
            },
        }
        with (
            patch.object(ui, "safe_runtime_processes", return_value=[]),
            patch.object(ui, "_agent_workspace_rows", return_value=[]),
            patch.object(ui, "recent_optimize_decisions", return_value=[]),
        ):
            inventory = ui.build_optimize_inventory([], outcomes={}, handoff_decisions=[decision])

        self.assertEqual(inventory["top"]["kind"], "fresh_start_pending")
        self.assertIn("explicit follow-up proof", inventory["top"]["summary"])
        self.assertEqual(inventory["top"]["impact_label"], "~120.0k source-session tokens recorded")

    def test_grouped_fresh_starts_report_the_oldest_receipt_age(self) -> None:
        """The card says "oldest copied X", and X used to be the newest.

        recent_handoff_decisions returns newest-first, so the first candidate
        the grouper saw was the newest one. A group whose oldest brief was
        copied in August read as two days old.
        """
        now = datetime.now(timezone.utc)
        decisions = [
            {
                "id": f"receipt-{label}",
                "created_at": (now - timedelta(days=days)).isoformat(),
                "source_session_id": f"source-{label}",
                "source_project_path": "/repo/app",
                "decision": "copy_handoff",
            }
            for label, days in (("newest", 2), ("middle", 30), ("oldest", 76))
        ]
        with (
            patch.object(ui, "safe_runtime_processes", return_value=[]),
            patch.object(ui, "_agent_workspace_rows", return_value=[]),
            patch.object(ui, "recent_optimize_decisions", return_value=[]),
        ):
            inventory = ui.build_optimize_inventory([], outcomes={}, handoff_decisions=decisions)

        group = inventory["top"]
        self.assertEqual(group["kind"], "fresh_start_pending")
        self.assertEqual(group["session_count"], 3)
        self.assertIn("oldest copied 76d ago", group["activity_summary"])
        self.assertEqual(group["updated_label"], "76d ago")
        self.assertEqual(
            group["last_activity"],
            min(str(decision["created_at"]) for decision in decisions),
        )

    def test_two_surfaces_recording_one_fresh_start_count_once(self) -> None:
        """The Companion bubble and the session drawer both wrote a receipt for
        one decision, 29s apart, and the card counted two sessions waiting.
        Both receipt ids still have to survive: the cleanup prompt and the
        receipts view are keyed on them."""
        now = datetime.now(timezone.utc)
        copied_at = now - timedelta(days=76)
        decisions = [
            {
                "id": "receipt-drawer",
                "created_at": (copied_at + timedelta(seconds=29)).isoformat(),
                "source_session_id": "shared-source",
                "source_project_path": "/repo/app",
                "decision": "copy_handoff",
                "action_channel": "dashboard_session",
                "expected_saved_context_tokens": 120_000,
            },
            {
                "id": "receipt-companion",
                "created_at": copied_at.isoformat(),
                "source_session_id": "shared-source",
                "source_project_path": "/repo/app",
                "decision": "copy_handoff",
                "action_channel": "companion",
                "expected_saved_context_tokens": 120_000,
            },
        ]
        with (
            patch.object(ui, "safe_runtime_processes", return_value=[]),
            patch.object(ui, "_agent_workspace_rows", return_value=[]),
            patch.object(ui, "recent_optimize_decisions", return_value=[]),
        ):
            inventory = ui.build_optimize_inventory([], outcomes={}, handoff_decisions=decisions)

        group = inventory["top"]
        self.assertEqual(group["session_count"], 1)
        self.assertEqual(group["source_session_ids"], ["shared-source"])
        self.assertEqual(sorted(group["receipt_ids"]), ["receipt-companion", "receipt-drawer"])
        self.assertNotIn("2 source sessions", group["activity_summary"])
        self.assertIn("2 receipts", group["activity_summary"])
        # One session's context, not two: the pair describes the same source.
        self.assertEqual(group["impact_label"], "~120.0k source-session tokens recorded")

    def test_the_same_session_copying_again_later_is_a_second_decision(self) -> None:
        # The dedup window is for two surfaces writing one action, not for a
        # user who came back to a long session a day later.
        now = datetime.now(timezone.utc)
        decisions = [
            {
                "id": "receipt-second",
                "created_at": (now - timedelta(days=3)).isoformat(),
                "source_session_id": "shared-source",
                "source_project_path": "/repo/app",
                "decision": "copy_handoff",
            },
            {
                "id": "receipt-first",
                "created_at": (now - timedelta(days=4)).isoformat(),
                "source_session_id": "shared-source",
                "source_project_path": "/repo/app",
                "decision": "copy_handoff",
            },
        ]
        with (
            patch.object(ui, "safe_runtime_processes", return_value=[]),
            patch.object(ui, "_agent_workspace_rows", return_value=[]),
            patch.object(ui, "recent_optimize_decisions", return_value=[]),
        ):
            inventory = ui.build_optimize_inventory([], outcomes={}, handoff_decisions=decisions)

        group = inventory["top"]
        self.assertEqual(group["session_count"], 2)
        self.assertIn("2 source sessions waiting", group["activity_summary"])
        self.assertIn("oldest copied 4d ago", group["activity_summary"])

    @staticmethod
    def _waiting_receipt(
        *,
        receipt_id: str,
        age_hours: float,
        correlation: dict | None = None,
        **overrides,
    ) -> dict:
        stored = {
            "status": "waiting",
            "method": "first_following_local_session",
            "window_hours": 24,
            "confidence": None,
            "reason": "No later same-project local session has been observed yet.",
        }
        stored.update(correlation or {})
        record = {
            "id": receipt_id,
            "receipt_kind": "fresh_start",
            "created_at": (datetime.now(timezone.utc) - timedelta(hours=age_hours)).isoformat(),
            "source_session_id": f"source-{receipt_id}",
            "source_project_path": "/repo/app",
            "decision": "copy_handoff",
            "next_session_id": None,
            "next_session_correlation": stored,
        }
        record.update(overrides)
        return record

    @staticmethod
    def _inventory(decisions: list[dict]) -> dict:
        with (
            patch.object(ui, "safe_runtime_processes", return_value=[]),
            patch.object(ui, "_agent_workspace_rows", return_value=[]),
            patch.object(ui, "recent_optimize_decisions", return_value=[]),
        ):
            return ui.build_optimize_inventory([], outcomes={}, handoff_decisions=decisions)

    def test_fresh_start_receipt_inside_its_window_still_needs_cleanup(self) -> None:
        inventory = self._inventory([self._waiting_receipt(receipt_id="live", age_hours=12)])

        self.assertEqual(inventory["top"]["kind"], "fresh_start_pending")
        self.assertEqual(inventory["top"]["session_count"], 1)

    def test_expired_fresh_start_receipts_leave_no_cleanup_card(self) -> None:
        """The card used to be unremovable: nothing the user could do resolved a
        receipt whose 24h matching window had closed, so it returned every day."""
        decisions = [
            self._waiting_receipt(receipt_id=f"old-{index}", age_hours=76 * 24)
            for index in range(3)
        ]

        inventory = self._inventory(decisions)

        self.assertEqual(
            [row for row in inventory["candidates"] if row.get("kind") == "fresh_start_pending"],
            [],
        )

    def test_cleanup_count_holds_only_receipts_that_can_still_resolve(self) -> None:
        decisions = [
            self._waiting_receipt(receipt_id="live", age_hours=12),
            *(
                self._waiting_receipt(receipt_id=f"old-{index}", age_hours=76 * 24)
                for index in range(3)
            ),
        ]

        inventory = self._inventory(decisions)

        group = inventory["top"]
        self.assertEqual(group["kind"], "fresh_start_pending")
        self.assertEqual(group["session_count"], 1)
        self.assertEqual(group["receipt_ids"], ["live"])
        self.assertEqual(group["title"], "Finish Fresh Start cleanup")

    def test_linked_receipt_past_the_window_still_needs_review(self) -> None:
        """A possible match is a decision the user can still make, unlike a
        window that closed with nothing observed."""
        inventory = self._inventory([
            self._waiting_receipt(
                receipt_id="linked",
                age_hours=76 * 24,
                correlation={"status": "linked", "confidence": "high"},
                next_session_id="legacy-auto-match",
            )
        ])

        self.assertEqual(inventory["top"]["kind"], "fresh_start_pending")
        self.assertEqual(inventory["top"]["session_count"], 1)

    def test_rendered_receipt_rows_keep_the_expiry_the_card_reads(self) -> None:
        """The dashboard feeds rendered receipt rows back into the Optimize
        inventory, and those rows carry no correlation; re-deriving the state
        from one read every expired receipt as plainly pending."""
        decisions = [
            self._waiting_receipt(receipt_id="old", age_hours=76 * 24),
            self._waiting_receipt(receipt_id="live", age_hours=12),
        ]
        with patch.object(ui, "recent_handoff_decisions", return_value=decisions):
            rows = ui._handoff_decision_rows(limit=10, sessions=[])

        inventory = self._inventory(rows)

        expired_row = next(row for row in rows if row["id"] == "old")
        self.assertEqual(expired_row["proof_status"], "Follow-up window closed")
        self.assertIn("No later same-project local session has been observed.", expired_row["proof_reason"])
        self.assertIn("24h matching window has closed", expired_row["proof_reason"])
        # Expiry stops the to-do, it does not erase what was observed.
        self.assertIn("The brief was copied", expired_row["proof_reason"])
        self.assertEqual(expired_row["followup"]["state"], "expired")
        self.assertEqual(next(row for row in rows if row["id"] == "live")["proof_status"], "Proof pending")
        self.assertEqual(inventory["top"]["kind"], "fresh_start_pending")
        self.assertEqual(inventory["top"]["receipt_ids"], ["live"])

    def test_receipts_from_different_projects_get_their_own_card(self) -> None:
        decisions = [
            self._waiting_receipt(receipt_id="app", age_hours=12),
            self._waiting_receipt(receipt_id="api", age_hours=12, source_project_path="/repo/api"),
        ]

        inventory = self._inventory(decisions)

        cards = [row for row in inventory["candidates"] if row.get("kind") == "fresh_start_pending"]
        self.assertEqual(
            sorted(str(card["project_full"]) for card in cards),
            ["/repo/api", "/repo/app"],
        )
        self.assertEqual([card["session_count"] for card in cards], [1, 1])

    def test_summary_builds_the_cleanup_card_from_stored_receipts(self) -> None:
        """The card used to be fed the rendered receipt rows, which carry no
        source_project_path, so receipts from every project collapsed into one
        card labelled "Unattributed sessions"."""
        decisions = [
            self._waiting_receipt(receipt_id="app", age_hours=12),
            self._waiting_receipt(receipt_id="api", age_hours=12, source_project_path="/repo/api"),
        ]
        with (
            patch.object(ui, "scan_all", return_value=[]),
            patch.object(ui, "scan_all_events", return_value=[]),
            patch.object(ui, "discover_tools", return_value={}),
            patch.object(ui, "survival_by_session", return_value={}),
            patch.object(ui, "recent_handoff_decisions", return_value=decisions),
            patch.object(ui, "safe_runtime_processes", return_value=[]),
            patch.object(ui, "_agent_workspace_rows", return_value=[]),
            patch.object(ui, "recent_optimize_decisions", return_value=[]),
            patch.object(ui, "link_recent_fresh_start_receipts_to_sessions", return_value=0),
            patch.object(ui, "link_recent_interventions_to_sessions", return_value=0),
        ):
            summary = ui.build_summary(7)

        cards = [
            row for row in summary["optimize"]["candidates"]
            if row.get("kind") == "fresh_start_pending"
        ]
        self.assertEqual(
            sorted(str(card["project_full"]) for card in cards),
            ["/repo/api", "/repo/app"],
        )
        self.assertNotIn(ui.UNATTRIBUTED_PROJECT_LABEL, [card["project"] for card in cards])

    def test_session_drawer_reports_a_closed_window_rather_than_progress(self) -> None:
        receipt = self._waiting_receipt(receipt_id="old", age_hours=76 * 24, source_session_id="source")
        with patch.object(ui, "recent_handoff_decisions", return_value=[receipt]):
            completion = ui._fresh_start_completion("source")

        self.assertEqual(completion["status"], "window_closed")
        self.assertEqual(completion["label"], "Fresh Start copied; follow-up window closed")
        self.assertIn("stopped waiting", completion["reason"])
        self.assertEqual(completion["receipt_id"], "old")

    def test_handoff_receipt_labels_inferred_match_as_possible(self) -> None:
        source = LocalSession(session_id="source", tool="codex-cli", project_path="/repo/app")
        candidate = LocalSession(session_id="candidate", tool="codex-cli", project_path="/repo/app")
        decision = {
            "id": "legacy-receipt",
            "source_session_id": "source",
            "decision": "copy_handoff",
            "next_session_id": "candidate",
            "next_session_correlation": {
                "status": "linked",
                "method": "first_following_local_session",
                "confidence": "high",
            },
        }
        with patch.object(ui, "recent_handoff_decisions", return_value=[decision]):
            rows = ui._handoff_decision_rows(limit=5, sessions=[source, candidate])

        self.assertEqual(rows[0]["proof_status"], "Possible follow-up")
        self.assertIsNone(rows[0]["next_session_id"])
        self.assertEqual(rows[0]["candidate_session_id"], "candidate")
        self.assertIsNone(rows[0]["observed_followup"])

    def test_optimize_inventory_detects_work_that_is_not_in_main(self) -> None:
        now = datetime.now(timezone.utc)
        rows = [
            LocalSession(
                session_id=f"sess-{index}",
                tool="codex-cli",
                project_path="/repo/app",
                started_at=now - timedelta(hours=9 + index),
                updated_at=now - timedelta(hours=8 + index),
                tokens_in=240_000,
                tokens_out=20_000,
                cost_usd=0.15,
                agent_calls=55,
                tool_calls=20,
            )
            for index in range(3)
        ]
        outcomes = {"sess-0": {"outcome": "useful"}}
        landing = LandingReport(repo="/repo/app", main_ref="origin/main", branches_scanned=4)
        landing.changes.append(UnlandedChange(
            sha="c0ffee123456", branch="fix/desktop-coverage", subject="prove Desktop coverage by session id",
            committed_at=now - timedelta(days=80), lines_added=192, lines_present=7,
            files_measured=3, measurable=True, merged_into=("origin/codex/parent-branch",),
        ))
        with (
            patch.object(ui, "safe_runtime_processes", return_value=[]),
            patch.object(ui, "_agent_workspace_rows", return_value=[]),
            patch.object(ui, "recent_optimize_decisions", return_value=[]),
            patch.object(ui, "unlanded_work_for_project", return_value=landing),
        ):
            inventory = ui.build_optimize_inventory(rows, outcomes=outcomes, handoff_decisions=[])

        top = inventory["top"]
        self.assertEqual(inventory["status"], "needs_action")
        self.assertEqual(top["kind"], "unlanded_work")
        self.assertEqual(top["project_full"], "/repo/app")
        self.assertEqual(top["unlanded_count"], 1)
        self.assertEqual(top["lines_at_stake"], 185)
        self.assertEqual(top["changes"][0]["merged_into"], ["origin/codex/parent-branch"])
        # The card replaced one that advertised historical tokens as if they were
        # a saving. Nothing here may imply a resource is reclaimed.
        self.assertNotIn("tokens_at_risk", top)
        self.assertNotIn("token_volume", top)
        self.assertNotIn("historical_tokens_observed", top)
        self.assertIn("No disk, token or memory saving", top["reward_basis"])
        self.assertIn("185 added lines absent from origin/main", top["activity_summary"])
        self.assertIn("4 idle branches scanned", top["activity_summary"])
        self.assertEqual(top["impact_label"], "185 added lines not in main")
        self.assertNotIn("context at risk", json.dumps(inventory))
        self.assertNotIn("historical tokens", json.dumps(inventory))
        self.assertIn("not in origin/main", top["summary"])
        self.assertIn("why_inactive", top)
        self.assertEqual(top["action_label"], "Copy check prompt")
        prompt = inventory["top"]["cleanup_prompt"]
        # One prompt per candidate; the separate "checklist" copy that drifted
        # from it is gone.
        self.assertNotIn("checklist", inventory["top"])
        self.assertIn("AIWatcher Optimize cleanup prompt", prompt)
        self.assertIn("Full path: /repo/app", prompt)
        self.assertIn("Signal: 185 added lines absent", prompt)
        self.assertIn("git cherry origin/main", prompt)
        self.assertIn("proves nothing here", prompt)
        self.assertIn("Safe to archive/review", prompt)
        self.assertIn("Keep active", prompt)
        self.assertIn("Unknown", prompt)
        self.assertIn("Do not delete files", prompt)
        self.assertIn("Do not stop or kill any running process", prompt)
        self.assertIn("latest branch, PR, commit, or handoff receipt", prompt)
        self.assertIn("Tool: codex-cli", prompt)
        self.assertIn("Return these buckets", prompt)
        for phrase in ("remove only", "delete only", "stop only"):
            self.assertNotIn(phrase, prompt.lower())
        self.assertIn("evidence_hash", inventory["top"])

    def test_a_branch_no_other_branch_merged_is_counted_but_never_shown(self) -> None:
        """An open pull request's own branch must not become a finding.

        Its commits are absent from main by definition until it merges, so the
        card would otherwise accuse every branch in flight. Idle branches are
        skipped earlier; this is the second guard, for one that sits open past
        that window.
        """
        now = datetime.now(timezone.utc)
        rows = [
            LocalSession(
                session_id="sess-0", tool="codex-cli", project_path="/repo/app",
                started_at=now - timedelta(hours=9), updated_at=now - timedelta(hours=8),
            )
        ]
        landing = LandingReport(repo="/repo/app", main_ref="origin/main", branches_scanned=2)
        landing.changes.append(UnlandedChange(
            sha="5tranded0001", branch="fix/stacked", subject="work a parent branch swallowed",
            committed_at=now - timedelta(days=40), lines_added=80, lines_present=1,
            files_measured=1, measurable=True, merged_into=("origin/codex/parent",),
        ))
        landing.changes.append(UnlandedChange(
            sha="0penpr000001", branch="feat/still-open", subject="an open pull request's own commit",
            committed_at=now - timedelta(days=20), lines_added=900, lines_present=0,
            files_measured=4, measurable=True, merged_into=(),
        ))

        with (
            patch.object(ui, "safe_runtime_processes", return_value=[]),
            patch.object(ui, "_agent_workspace_rows", return_value=[]),
            patch.object(ui, "recent_optimize_decisions", return_value=[]),
            patch.object(ui, "unlanded_work_for_project", return_value=landing),
        ):
            top = ui.build_optimize_inventory(rows, outcomes={}, handoff_decisions=[])["top"]

        self.assertEqual([change["sha"] for change in top["changes"]], ["5tranded0001"])
        self.assertEqual(top["unlanded_count"], 1)
        self.assertEqual(top["unmerged_anywhere_count"], 1)
        # The 900 absent lines of the open branch must not inflate the headline.
        self.assertEqual(top["lines_at_stake"], 79)
        self.assertNotIn("feat/still-open", json.dumps(top))

    def test_a_commit_marked_checked_never_comes_back(self) -> None:
        """Git history does not age out, so quieting for a day is not enough.

        The rest of Optimize quiets a candidate for 24 hours against an evidence
        hash built partly from a relative time label, so the row returns as soon
        as the clock ticks. A finding here is keyed by commit sha instead.
        """
        now = datetime.now(timezone.utc)
        rows = [
            LocalSession(
                session_id="sess-0", tool="claude-code", project_path="/repo/app",
                started_at=now - timedelta(hours=9), updated_at=now - timedelta(hours=8),
            )
        ]
        landing = LandingReport(repo="/repo/app", main_ref="origin/main", branches_scanned=2)
        for sha in ("5tranded0001", "5tranded0002"):
            landing.changes.append(UnlandedChange(
                sha=sha, branch="fix/stacked", subject=f"stranded {sha}",
                committed_at=now - timedelta(days=40), lines_added=80, lines_present=1,
                files_measured=1, measurable=True, merged_into=("origin/codex/parent",),
            ))

        def inventory(settled):
            with (
                patch.object(ui, "safe_runtime_processes", return_value=[]),
                patch.object(ui, "_agent_workspace_rows", return_value=[]),
                patch.object(ui, "recent_optimize_decisions", return_value=[]),
                patch.object(ui, "unlanded_work_for_project", return_value=landing),
                patch.object(ui, "unlanded_resolutions", return_value=settled),
            ):
                return ui.build_optimize_inventory(rows, outcomes={}, handoff_decisions=[])

        both = inventory({})["top"]
        self.assertEqual(both["unlanded_count"], 2)

        one_checked = inventory({"5tranded0001": {"decision": "resolved"}})["top"]
        self.assertEqual([change["sha"] for change in one_checked["changes"]], ["5tranded0002"])
        self.assertEqual(one_checked["resolved_count"], 1)

        # Every finding settled means no card at all, not a quieter one.
        self.assertIsNone(inventory({
            "5tranded0001": {"decision": "resolved"},
            "5tranded0002": {"decision": "relanded"},
        })["top"])

    def test_optimize_inventory_surfaces_stale_runtime_review_plan(self) -> None:
        runtime = SimpleNamespace(stale=True, rss_kb=147251)
        with (
            patch.object(ui, "safe_runtime_processes", return_value=[runtime]),
            patch.object(ui, "_agent_workspace_rows", return_value=[]),
            patch.object(ui, "recent_optimize_decisions", return_value=[]),
        ):
            inventory = ui.build_optimize_inventory([], outcomes={}, handoff_decisions=[])

        self.assertEqual(inventory["status"], "needs_action")
        self.assertEqual(inventory["top"]["kind"], "stale_processes")
        self.assertEqual(inventory["top"]["project"], "Local machine")
        self.assertEqual(inventory["top"]["review_command"], "aiwatcher processes --stale-only")
        self.assertIn("143.8 MB local RSS to review", inventory["impact_label"])
        self.assertIn("143.8 MB RSS observed", inventory["top"]["impact_label"])
        self.assertIn("143.8 MB RAM relief", inventory["top"]["reward_label"])
        self.assertIn("not provider billing", inventory["top"]["evidence"])
        self.assertIn("not model/API spend", inventory["top"]["resource_note"])
        self.assertIn("unknown from RSS alone", inventory["top"]["cost_note"])
        self.assertIn("prompt/source content", inventory["top"]["privacy_note"])
        self.assertIn("Run: aiwatcher processes --stale-only", inventory["top"]["safe_review_steps"])
        self.assertIn("separate user stop decision", " ".join(inventory["top"]["safe_review_steps"]))
        self.assertIn("before-minus-after local memory signal", " ".join(inventory["top"]["safe_review_steps"]))
        self.assertIn("Reward: Potential local reward", inventory["top"]["cleanup_prompt"])
        self.assertIn("aiwatcher processes --stale-only", inventory["top"]["cleanup_prompt"])
        self.assertIn("Unknown", inventory["top"]["cleanup_prompt"])
        self.assertIn("Copy safe review steps", inventory["top"]["action_label"])
        self.assertIn("Do not stop or kill any running process", inventory["top"]["cleanup_prompt"])
        self.assertNotIn("stop only", inventory["top"]["cleanup_prompt"].lower())

    def test_optimize_inventory_surfaces_old_agent_scratch_workspace(self) -> None:
        now = datetime.now(timezone.utc)
        old_workspace = {
            "path": "/private/tmp/codex-export-test",
            "source": "scratch_scan",
            "agent_owned": True,
            "mtime": now - timedelta(hours=5),
        }
        with (
            patch.object(ui, "safe_runtime_processes", return_value=[]),
            patch.object(ui, "_agent_workspace_rows", return_value=[old_workspace]),
            patch.object(ui, "recent_optimize_decisions", return_value=[]),
        ):
            inventory = ui.build_optimize_inventory([], outcomes={}, handoff_decisions=[])

        self.assertEqual(inventory["status"], "needs_action")
        self.assertEqual(inventory["top"]["kind"], "agent_workspace")
        self.assertEqual(inventory["top"]["title"], "Review AI workspace")
        self.assertEqual(inventory["top"]["project_full"], "/private/tmp/codex-export-test")
        self.assertIn("Scratch workspace", inventory["top"]["activity_summary"])
        self.assertIn("last signal", inventory["top"]["activity_summary"])
        self.assertEqual(inventory["top"]["safety_state"], "review")
        self.assertTrue(any(
            reason in inventory["top"]["why_inactive"]
            for reason in ("evidence is incomplete", "could not be matched")
        ))
        self.assertIn("bounded lower bound", inventory["top"]["evidence"])
        self.assertEqual(inventory["top"]["action_label"], "Copy cleanup prompt")
        self.assertIn("if it looks disposable", inventory["top"]["cleanup_prompt"])
        self.assertIn("separate cleanup decision", inventory["top"]["cleanup_prompt"])
        self.assertNotIn("delete only", inventory["top"]["cleanup_prompt"].lower())

    def test_optimize_inventory_skips_recent_agent_scratch_workspace(self) -> None:
        now = datetime.now(timezone.utc)
        recent_workspace = {
            "path": "/private/tmp/codex-active-test",
            "source": "scratch_scan",
            "agent_owned": True,
            "mtime": now - timedelta(hours=1),
        }
        with (
            patch.object(ui, "safe_runtime_processes", return_value=[]),
            patch.object(ui, "_agent_workspace_rows", return_value=[recent_workspace]),
            patch.object(ui, "recent_optimize_decisions", return_value=[]),
        ):
            inventory = ui.build_optimize_inventory([], outcomes={}, handoff_decisions=[])

        self.assertEqual(inventory["status"], "quiet")
        self.assertEqual(inventory["top"]["safety_state"], "active")
        self.assertFalse(inventory["notify_companion"])

    def test_agent_workspace_rows_scans_bounded_temp_roots(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            codex_workspace = Path(temp_dir) / "codex-export-test"
            plain_folder = Path(temp_dir) / "plain-project"
            codex_workspace.mkdir()
            plain_folder.mkdir()
            with (
                patch.object(ui, "_worktree_rows", return_value=[]),
                patch.object(ui, "_agent_workspace_scan_roots", return_value=[Path(temp_dir)]),
            ):
                rows = ui._agent_workspace_rows(set())

        self.assertEqual([row["path"] for row in rows], [str(codex_workspace.resolve())])
        self.assertEqual(rows[0]["source"], "scratch_scan")
        self.assertTrue(rows[0]["agent_owned"])

    def test_ai_assisted_optimize_cleanup_prompt_uses_cache(self) -> None:
        candidate = {
            "id": "sessions:/repo/app",
            "review_contract_version": ui.OPTIMIZE_REVIEW_CONTRACT_VERSION,
            "kind": "session_cluster",
            "title": "Archive completed or stale chats",
            "project": "repo/app",
            "project_full": "/repo/app",
            "summary": "Three inactive sessions are carrying context.",
            "why_inactive": "Last local activity was 8h ago.",
            "evidence_label": "Observed",
            "evidence": "Observed from local session timestamps.",
            "impact_label": "~780.0k context at risk",
            "session_count": 3,
            "tool": "codex-cli",
            "last_activity": "2026-09-05T12:00:00+00:00",
            "updated_label": "8h ago",
        }
        candidate["cleanup_prompt"] = ui._optimize_candidate_prompt(candidate)
        candidate["evidence_hash"] = ui._optimize_candidate_evidence_hash(candidate)
        config = {
            "mode": "cloud",
            "provider": "openai",
            "max_daily_usd": 0.25,
            "source_access": "metadata_only",
            "enabled_workflows": ["optimize_cleanup"],
            "api_keys": {"openai": "sk-secret"},
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}),
                patch.object(ui, "build_summary_cached", return_value={"optimize": {"candidates": [candidate]}}),
                patch.object(ui, "ai_assist_config", return_value=config),
                patch.object(ui, "build_ai_assist_status", return_value={
                    "ready": True,
                    "mode": "cloud",
                    "active_label": "Cloud AI Assist",
                    "config": {"source_access": "metadata_only", "require_confirmation": True},
                }),
                patch.object(ui, "compose_optimize_cleanup_prompt", return_value={
                    "status": "used",
                    "mode": "cloud",
                    "provider": "openai",
                    "model": "gpt-test",
                    "input_chars": 700,
                    "output_chars": 320,
                    "source_access": "metadata_only",
                    "text": "AIWatcher AI-assisted Optimize cleanup prompt\n\nNext verification\n- Review only.",
                    "structured": {"next_verification": ["Review only."]},
                    "usage": {"prompt_tokens": 120, "completion_tokens": 60},
                }) as compose,
            ):
                first = ui.build_ai_assisted_optimize_cleanup_prompt("sessions:/repo/app", days=7)
                second = ui.build_ai_assisted_optimize_cleanup_prompt("sessions:/repo/app", days=7)
                runs = recent_ai_assist_runs(limit=5)

        self.assertEqual(first["ai_assist_result"]["status"], "used")
        self.assertEqual(second["ai_assist_result"]["status"], "cached")
        self.assertEqual(compose.call_count, 1)
        self.assertIn("AIWatcher AI-assisted Optimize cleanup prompt", second["prompt"])
        self.assertEqual(runs[0]["workflow"], "optimize_cleanup")
        self.assertTrue(runs[0]["cache_hit"])
        self.assertEqual(runs[1]["evidence_hash"], candidate["evidence_hash"])
        self.assertNotIn("sk-secret", json.dumps(runs))

    def test_ai_assist_provider_auth_failure_marks_key_rejected(self) -> None:
        candidate = {
            "id": "sessions:/repo/app",
            "review_contract_version": ui.OPTIMIZE_REVIEW_CONTRACT_VERSION,
            "kind": "session_cluster",
            "title": "Archive completed or stale chats",
            "project": "repo/app",
            "project_full": "/repo/app",
            "summary": "Three inactive sessions are carrying context.",
            "evidence_label": "Observed",
            "evidence": "Observed from local session timestamps.",
            "impact_label": "~780.0k context at risk",
            "session_count": 3,
            "tool": "codex-cli",
            "last_activity": "2026-09-05T12:00:00+00:00",
        }
        candidate["cleanup_prompt"] = ui._optimize_candidate_prompt(candidate)
        candidate["evidence_hash"] = ui._optimize_candidate_evidence_hash(candidate)
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}, clear=True),
                patch.object(ui, "build_summary_cached", return_value={"optimize": {"candidates": [candidate]}}),
                patch.object(
                    ui,
                    "compose_optimize_cleanup_prompt",
                    side_effect=ui.AiAssistUnavailable(
                        "AI Assist provider rejected the API key or credentials (HTTP 401). "
                        "Paste a valid replacement key in Settings -> AI Assist, then try again.",
                        status_code=401,
                        provider_code="invalid_api_key",
                    ),
                ),
            ):
                ui.record_ai_assist_config({
                    "mode": "cloud",
                    "provider": "openai",
                    "api_key": "sk-secret-value",
                    "enabled_workflows": ["optimize_cleanup"],
                })
                result = ui.build_ai_assisted_optimize_cleanup_prompt("sessions:/repo/app", days=7)
                config = ui.ai_assist_config()
                runs = recent_ai_assist_runs(limit=1)

        self.assertEqual(result["ai_assist_result"]["status"], "failed")
        self.assertEqual(result["ai_assist"]["status_label"], "Key rejected")
        self.assertFalse(result["ai_assist"]["ready"])
        self.assertEqual(config["provider_checks"]["openai"]["status"], "failed")
        self.assertEqual(config["provider_checks"]["openai"]["code"], "invalid_api_key")
        self.assertIn("provider rejected the API key", result["ai_assist_result"]["reason"])
        self.assertNotIn("sk-secret-value", json.dumps(result))
        self.assertNotIn("sk-secret-value", json.dumps(runs))

    def _cleanup_candidate(self) -> dict:
        candidate = {
            "id": "sessions:/repo/app",
            "review_contract_version": ui.OPTIMIZE_REVIEW_CONTRACT_VERSION,
            "kind": "session_cluster",
            "title": "Archive completed or stale chats",
            "project": "repo/app",
            "project_full": "/repo/app",
            "summary": "Three inactive sessions are carrying context.",
            "evidence_label": "Observed",
            "evidence": "Observed from local session timestamps.",
            "impact_label": "~780.0k context at risk",
            "session_count": 3,
            "tool": "codex-cli",
            "last_activity": "2026-09-05T12:00:00+00:00",
        }
        candidate["cleanup_prompt"] = ui._optimize_candidate_prompt(candidate)
        candidate["evidence_hash"] = ui._optimize_candidate_evidence_hash(candidate)
        return candidate

    def test_ai_assist_transient_failure_keeps_a_verified_key_verified(self) -> None:
        # A timeout says nothing about the key. Before, any failure that was not
        # a 401/403 rewrote the check as "untested", so a Wi-Fi drop demoted a
        # verified key to "Configured, not tested".
        candidate = self._cleanup_candidate()
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}, clear=True),
                patch.object(ui, "build_summary_cached", return_value={"optimize": {"candidates": [candidate]}}),
                patch.object(
                    ui,
                    "compose_optimize_cleanup_prompt",
                    side_effect=ui.AiAssistUnavailable("AI Assist provider call failed: timed out"),
                ),
            ):
                ui.record_ai_assist_config({"mode": "cloud", "provider": "openai", "api_key": "sk-secret-value"})
                ui.record_ai_assist_provider_check("openai", "verified", message="Last AI Assist call succeeded.")
                result = ui.build_ai_assisted_optimize_cleanup_prompt("sessions:/repo/app", days=7)
                config = ui.ai_assist_config()

        self.assertEqual(result["ai_assist_result"]["status"], "failed")
        self.assertIn("timed out", result["ai_assist_result"]["reason"])
        self.assertEqual(config["provider_checks"]["openai"]["status"], "verified")
        self.assertEqual(result["ai_assist"]["status_label"], "Ready")

    def test_ai_assist_auto_provider_records_the_rejected_key_it_resolved_to(self) -> None:
        # The dashboard's cloud default is provider "auto". The exception now
        # carries the provider that actually answered, so the rejection lands
        # on that key and Settings can show "Key rejected".
        candidate = self._cleanup_candidate()
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}, clear=True),
                patch.object(ui, "build_summary_cached", return_value={"optimize": {"candidates": [candidate]}}),
                patch.object(
                    ui,
                    "compose_optimize_cleanup_prompt",
                    side_effect=ui.AiAssistUnavailable(
                        "AI Assist provider rejected the API key or credentials (HTTP 401).",
                        status_code=401,
                        provider_code="invalid_api_key",
                        provider="openai",
                    ),
                ),
            ):
                ui.record_ai_assist_config({"mode": "cloud", "provider": "openai", "api_key": "sk-secret-value"})
                ui.record_ai_assist_config({"mode": "cloud", "provider": "auto"})
                result = ui.build_ai_assisted_optimize_cleanup_prompt("sessions:/repo/app", days=7)
                config = ui.ai_assist_config()

        self.assertEqual(config["provider"], "auto")
        self.assertEqual(config["provider_checks"]["openai"]["status"], "failed")
        self.assertEqual(result["ai_assist"]["status_label"], "Key rejected")
        self.assertFalse(result["ai_assist"]["ready"])

    def test_ai_assist_unexpected_exception_becomes_a_failed_receipt(self) -> None:
        # A surprise from a local model server used to escape do_POST and drop
        # the connection with no response and no receipt.
        candidate = self._cleanup_candidate()
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}, clear=True),
                patch.object(ui, "build_summary_cached", return_value={"optimize": {"candidates": [candidate]}}),
                patch.object(ui, "compose_optimize_cleanup_prompt", side_effect=AttributeError("'list' object has no attribute 'get'")),
            ):
                ui.record_ai_assist_config({"mode": "cloud", "provider": "openai", "api_key": "sk-secret-value"})
                result = ui.build_ai_assisted_optimize_cleanup_prompt("sessions:/repo/app", days=7)
                runs = recent_ai_assist_runs(limit=1)

        self.assertEqual(result["ai_assist_result"]["status"], "failed")
        self.assertIn("AI Assist failed unexpectedly (AttributeError)", result["ai_assist_result"]["reason"])
        self.assertEqual(runs[0]["status"], "failed")
        self.assertEqual(runs[0]["evidence_hash"], candidate["evidence_hash"])
        self.assertIn("Do not stop or kill any running process", result["prompt"])

    def test_ai_assist_daily_cap_stops_cloud_calls_once_reached(self) -> None:
        # The cap is a budget, not a switch: priced cloud runs from today are
        # summed from receipts and the next call is refused at the cap.
        candidate = self._cleanup_candidate()
        composed = {
            "status": "used", "mode": "cloud", "provider": "openai", "model": "gpt-4o-mini",
            "input_chars": 700, "output_chars": 320, "source_access": "metadata_only",
            "text": "AIWatcher AI-assisted Optimize cleanup prompt\n\nNext verification\n- Review only.",
            "structured": {}, "usage": {"prompt_tokens": 1_000_000, "completion_tokens": 0},
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}, clear=True),
                patch.object(ui, "build_summary_cached", return_value={"optimize": {"candidates": [candidate]}}),
                patch.object(ui, "compose_optimize_cleanup_prompt", return_value=composed) as compose,
            ):
                ui.record_ai_assist_config({
                    "mode": "cloud", "provider": "openai", "api_key": "sk-secret", "max_daily_usd": 0.10,
                })
                first = ui.build_ai_assisted_optimize_cleanup_prompt("sessions:/repo/app", days=7)
                spend = ui.ai_assist_day_spend()
                # Different evidence so the second click is not a cache hit.
                candidate["last_activity"] = "2026-10-11T12:00:00+00:00"
                second = ui.build_ai_assisted_optimize_cleanup_prompt("sessions:/repo/app", days=7)
                runs = recent_ai_assist_runs(limit=3)

        self.assertEqual(first["ai_assist_result"]["status"], "used")
        self.assertAlmostEqual(spend["spent_usd"], 0.15, places=4)  # 1M gpt-4o-mini input tokens
        self.assertEqual(second["ai_assist_result"]["status"], "skipped")
        self.assertIn("daily spend threshold reached: $0.15 of $0.10", second["ai_assist_result"]["reason"])
        self.assertEqual(compose.call_count, 1)
        self.assertEqual(runs[0]["status"], "skipped")
        self.assertAlmostEqual(runs[1]["cost_usd"], 0.15, places=4)
        self.assertTrue(runs[1]["priced"])

    def test_ai_assist_daily_cap_names_runs_it_could_not_price(self) -> None:
        candidate = self._cleanup_candidate()
        composed = {
            "status": "used", "mode": "cloud", "provider": "openai_compatible", "model": "mystery-9b",
            "input_chars": 700, "output_chars": 320, "source_access": "metadata_only",
            "text": "AIWatcher AI-assisted Optimize cleanup prompt", "structured": {},
            "usage": {"prompt_tokens": 500, "completion_tokens": 50},
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}, clear=True),
                patch.object(ui, "build_summary_cached", return_value={"optimize": {"candidates": [candidate]}}),
                patch.object(ui, "compose_optimize_cleanup_prompt", return_value=composed),
            ):
                ui.record_ai_assist_config({
                    "mode": "cloud", "provider": "openai_compatible", "base_url": "https://llm.example/v1",
                    "api_key": "sk-secret", "max_daily_usd": 0.10,
                })
                result = ui.build_ai_assisted_optimize_cleanup_prompt("sessions:/repo/app", days=7)
                spend = ui.ai_assist_day_spend()
                runs = recent_ai_assist_runs(limit=1)

        self.assertEqual(result["ai_assist_result"]["status"], "used")
        self.assertIsNone(runs[0]["cost_usd"])
        self.assertFalse(runs[0]["priced"])
        self.assertEqual(spend["unpriced_runs"], 1)
        self.assertEqual(spend["spent_usd"], 0.0)

    def test_ai_assist_config_default_view_carries_no_secret(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}, clear=True):
                saved = ui.record_ai_assist_config({"mode": "cloud", "provider": "openai", "api_key": "sk-secret-value"})
                public = ui.ai_assist_config()
                private = ui.ai_assist_config(with_secrets=True)
                status = ui.build_ai_assist_status(public)
                settings = ui.dashboard_settings()

        for view in (saved, public, settings["ai_assist"], status):
            self.assertNotIn("sk-secret-value", json.dumps(view))
        self.assertNotIn("api_keys", public)
        self.assertTrue(public["stored_keys"]["openai"])
        self.assertEqual(private["api_keys"], {"openai": "sk-secret-value"})
        self.assertTrue(status["config"]["stored_keys"]["openai"])
        self.assertTrue(status["cloud_providers"][0]["stored"])

    def test_ai_assist_cache_does_not_replay_another_provider(self) -> None:
        # Same candidate, same evidence, but the user switched from a local
        # model to a cloud key in between. The second compose must call the
        # new provider rather than serve the local model's text as a hit.
        candidate = self._cleanup_candidate()
        local_config = {
            "mode": "local", "provider": "auto", "max_daily_usd": 0.25,
            "source_access": "metadata_only", "enabled_workflows": ["optimize_cleanup"],
        }
        cloud_config = {
            "mode": "cloud", "provider": "openai", "max_daily_usd": 0.25,
            "source_access": "metadata_only", "enabled_workflows": ["optimize_cleanup"],
            "api_keys": {"openai": "sk-secret"},
        }
        composed = {
            "status": "used", "mode": "local", "provider": "ollama", "model": "llama3.2",
            "input_chars": 700, "output_chars": 320, "source_access": "metadata_only",
            "text": "AIWatcher AI-assisted Optimize cleanup prompt\n\nNext verification\n- Review only.",
            "structured": {}, "usage": {},
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}),
                patch.object(ui, "build_summary_cached", return_value={"optimize": {"candidates": [candidate]}}),
                patch.object(ui, "build_ai_assist_status", return_value={"ready": True, "mode": "cloud", "config": {}}),
                patch.object(ui, "compose_optimize_cleanup_prompt", return_value=composed) as compose,
            ):
                with patch.object(ui, "ai_assist_config", return_value=local_config):
                    first = ui.build_ai_assisted_optimize_cleanup_prompt("sessions:/repo/app", days=7)
                    again = ui.build_ai_assisted_optimize_cleanup_prompt("sessions:/repo/app", days=7)
                with patch.object(ui, "ai_assist_config", return_value=cloud_config):
                    switched = ui.build_ai_assisted_optimize_cleanup_prompt("sessions:/repo/app", days=7)

        self.assertEqual(first["ai_assist_result"]["status"], "used")
        self.assertEqual(again["ai_assist_result"]["status"], "cached")
        self.assertEqual(switched["ai_assist_result"]["status"], "used")
        self.assertEqual(compose.call_count, 2)

    def test_detected_tools_are_listed_without_measured_spend(self) -> None:
        rows = [{
            "name": "claude-code (desktop)",
            "id": "claude-code (desktop)",
            "short_name": "claude-code (desktop)",
            "sessions": 2,
            "tokens": 1200,
            "tokens_label": "1.2k",
            "api_value_usd": 1.5,
            "api_value_label": "$1.50",
            "calls": 3,
            "tool_calls": 1,
        }]
        tools = ui._append_detected_tool_rows(rows, {"cursor": True, "ollama": True})

        labels = {row["name"]: row for row in tools}
        self.assertTrue(labels["Cursor"]["detected_only"])
        self.assertEqual(labels["Cursor"]["status_label"], "Detected, not measured")
        self.assertTrue(labels["Ollama"]["detected_only"])
        self.assertEqual(labels["Ollama"]["api_value_label"], "$0.00")

    def test_optimize_inventory_suppresses_recently_reviewed_project(self) -> None:
        now = datetime.now(timezone.utc)
        rows = [
            LocalSession(
                session_id=f"sess-{index}",
                tool="codex-cli",
                project_path="/repo/app",
                started_at=now - timedelta(hours=9 + index),
                updated_at=now - timedelta(hours=8 + index),
                tokens_in=240_000,
                tokens_out=20_000,
                agent_calls=55,
            )
            for index in range(3)
        ]
        with (
            patch.object(ui, "safe_runtime_processes", return_value=[]),
            patch.object(ui, "_agent_workspace_rows", return_value=[]),
            patch.object(ui, "recent_optimize_decisions", return_value=[{
                "decision": "marked_done",
                "project_path": "/repo/app",
                "created_at": now.isoformat(),
            }]),
        ):
            inventory = ui.build_optimize_inventory(rows, outcomes={}, handoff_decisions=[])

        self.assertEqual(inventory["status"], "quiet")
        self.assertEqual(inventory["candidates"], [])

    def test_fresh_start_receipt_rows_wait_before_follow_up_is_observed(self) -> None:
        record_handoff_decision(
            session_id="source",
            decision="copy_handoff",
            reason="Context pressure.",
            expected_saved_context_tokens=42_000,
        )

        rows = ui._handoff_decision_rows(limit=5, sessions=[
            LocalSession(session_id="source", tool="claude-code", project_path="/repo/app")
        ])

        self.assertEqual(rows[0]["proof_status"], "Proof pending")
        self.assertIn("will not claim saved tokens", rows[0]["proof_reason"])
        self.assertIsNone(rows[0]["next_usage"])
        self.assertIsNone(rows[0]["outcome"])

    def test_overlay_page_is_a_local_handoff_companion(self) -> None:
        self.assertIn("AIWatcher Fresh Start", ui.OVERLAY_HTML)
        self.assertIn("/api/summary?days=7", ui.OVERLAY_HTML)
        self.assertIn("/api/handoff-decision", ui.OVERLAY_HTML)
        self.assertIn("/api/ambient-intervention-action", ui.OVERLAY_HTML)
        self.assertIn("/api/ambient-intervention?id=", ui.OVERLAY_HTML)
        self.assertIn("Copy Fresh Start brief", ui.OVERLAY_HTML)
        # The per-signal wording is no longer pinned here. It used to be, which
        # is what made the second copy of _PRESENTATIONS in overlay.js look
        # maintained while it silently lost its entry for a blocked session.
        # The page now reads both from the intervention payload.
        self.assertIn("intervention.title", ui.OVERLAY_HTML)
        self.assertIn("intervention.primary_label", ui.OVERLAY_HTML)
        self.assertIn("Loading this session evidence", ui.OVERLAY_HTML)
        self.assertIn("Local session", ui.OVERLAY_HTML)
        self.assertIn("Last activity:", ui.OVERLAY_HTML)
        self.assertIn("Snooze 15 min", ui.OVERLAY_HTML)
        self.assertIn("Dismiss", ui.OVERLAY_HTML)
        self.assertIn("Prompt/source content is not stored", ui.OVERLAY_HTML)

    def test_overlay_script_is_valid_javascript(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node not available to check JS syntax")
        script = re.search(r"<script>(.*?)</script>", ui.OVERLAY_HTML, re.S).group(1)
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as handle:
            handle.write(script)
            script_path = handle.name
        try:
            completed = subprocess.run([node, "-c", script_path], capture_output=True, text=True)
        finally:
            os.unlink(script_path)
        self.assertEqual(completed.returncode, 0, f"Overlay inline JS has a syntax error:\n{completed.stderr}")

    def _render_overlay_for(
        self,
        intervention: dict,
        summary: dict | None = None,
        runtime_return: dict | None = None,
        click_primary: bool = False,
    ) -> str:
        """Run the real overlay script against one intervention.

        Returns the HTML it drew, or -- with click_primary -- the calls it made
        after the primary button was pressed, followed by what it drew next.
        """
        node = shutil.which("node")
        if not node:
            self.skipTest("node not available to run the overlay script")
        script = re.search(r"<script>(.*?)</script>", ui.OVERLAY_HTML, re.S).group(1)
        stubs = (
            STUBS_TEMPLATE
            .replace("__INTERVENTION__", json.dumps(intervention))
            .replace(
                "__SUMMARY__",
                json.dumps(summary if summary is not None else {"handoff_bubble": None, "context_health": []}),
            )
            .replace(
                "__RUNTIME_RETURN__",
                json.dumps(runtime_return if runtime_return is not None else {"ok": True, "message": "Opened exact chat link."}),
            )
        )
        with tempfile.NamedTemporaryFile("w", suffix=".mjs", delete=False, encoding="utf-8") as handle:
            handle.write(stubs + script + (CLICK_TAIL if click_primary else TAIL))
            script_path = handle.name
        try:
            completed = subprocess.run([node, script_path], capture_output=True, text=True)
        finally:
            os.unlink(script_path)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return completed.stdout

    def test_overlay_renders_a_signal_that_has_no_fresh_start_bubble(self) -> None:
        """handoff_bubble is built from context health alone, so a loop, a
        velocity spike, or a waiting session has none behind it. The page used
        to fall through to "No Fresh Start needed right now" -- the opposite of
        the signal that opened the window -- and nothing caught it because the
        overlay was unreachable whenever the Companion bar was running."""
        drawn = self._render_overlay_for({
            "fingerprint": "fp-1",
            "session_id": "sess-1",
            "signal_kind": "loop",
            "action": "recover_loop",
            "severity": "critical",
            "reason": "The same tool call repeated 9 times.",
            "title": "Possible loop detected",
            "primary_label": "Inspect and stop",
        })

        self.assertIn("Possible loop detected", drawn)
        self.assertIn("Inspect and stop", drawn)
        self.assertNotIn("No Fresh Start needed right now", drawn)

    def test_return_to_session_focuses_the_tool_rather_than_copying_a_brief(self) -> None:
        """A blocked session is alive and stopped on a permission prompt. It
        needs an answer in the tool, so the button asks the server to focus it.
        It used to copy a target=generic Fresh Start brief and tell you to
        paste it -- which abandons work that only needed a yes."""
        out = self._render_overlay_for(
            {
                "fingerprint": "fp-1",
                "session_id": "sess-1",
                "signal_kind": "session_blocked",
                "action": "return_session",
                "severity": "warning",
                "reason": "Waiting for permission. This session cannot continue until you answer it.",
                "title": "A session is waiting for you",
                "primary_label": "Return to session",
            },
            runtime_return={"ok": True, "message": "Opened exact chat link."},
            click_primary=True,
        )

        self.assertIn("POST /api/runtime-return", out)
        self.assertNotIn("/api/handoff-basic", out)
        self.assertIn("Opened exact chat link.", out)

    def test_return_to_session_says_why_when_there_is_nothing_to_attach_to(self) -> None:
        """A browser session has no deep link, so the return can fail for an
        ordinary reason. Reporting a return that did not happen is the failure
        this mode exists to stop, so it names the reason and leaves the
        evidence one click away."""
        out = self._render_overlay_for(
            {
                "fingerprint": "fp-1",
                "session_id": "sess-1",
                "signal_kind": "session_blocked",
                "action": "return_session",
                "severity": "warning",
                "reason": "Waiting for permission. This session cannot continue until you answer it.",
                "title": "A session is waiting for you",
                "primary_label": "Return to session",
            },
            runtime_return={"ok": False, "message": "No runtime process is attached to this session."},
            click_primary=True,
        )

        self.assertIn("Could not return you to the session", out)
        self.assertIn("No runtime process is attached to this session.", out)
        self.assertIn("/?session=sess-1", out)

    def test_return_failure_prefers_the_servers_own_reason(self) -> None:
        """perform_runtime_return answers with `message`; the not-found path
        answers with `error`. Falling back to our own generic sentence when the
        server said something specific throws away the useful half."""
        out = self._render_overlay_for(
            {
                "fingerprint": "fp-1",
                "session_id": "sess-1",
                "signal_kind": "session_blocked",
                "action": "return_session",
                "severity": "warning",
                "reason": "Waiting for permission.",
                "title": "A session is waiting for you",
                "primary_label": "Return to session",
            },
            runtime_return={"ok": False, "error": "session not found"},
            click_primary=True,
        )

        self.assertIn("session not found", out)
        self.assertNotIn("AIWatcher could not reach the tool from here.", out)

    def test_return_mode_keeps_the_secondary_inspect_button(self) -> None:
        """Inspect is a different act from returning, so unlike inspect mode --
        where a second button would repeat the primary -- it stays offered."""
        drawn = self._render_overlay_for(            {
                "fingerprint": "fp-1",
                "session_id": "sess-1",
                "signal_kind": "session_blocked",
                "action": "return_session",
                "severity": "warning",
                "reason": "Waiting for permission. This session cannot continue until you answer it.",
                "title": "A session is waiting for you",
                "primary_label": "Return to session",
            })

        self.assertIn("Return to session", drawn)
        self.assertIn('id="inspect"', drawn)

    def test_overlay_does_not_borrow_another_sessions_bubble(self) -> None:
        """handoff_bubble is whichever session the dashboard is worried about,
        not necessarily the one the window was opened for. A blocked session is
        the case that collides: it is waiting, not heavy, so it has no
        context-health row of its own, and the page used to draw the
        intervention's title over the other session's identity, tokens and
        spend -- then point the button at that other session."""
        drawn = self._render_overlay_for(
            {
                "fingerprint": "fp-1",
                "session_id": "sess-1",
                "signal_kind": "session_blocked",
                "action": "return_session",
                "severity": "warning",
                "reason": "Waiting for permission. This session cannot continue until you answer it.",
                "title": "A session is waiting for you",
                "primary_label": "Return to session",
            },
            summary={
                "handoff_bubble": {
                    "intervention": {"eligible": True, "observed_at": datetime.now(timezone.utc).isoformat()},
                    "session_id": "sess-other",
                    "project": "/repo/unrelated",
                    "tool": "claude-code",
                    "severity": "critical",
                    "body": "Context is 860,652 tokens/turn.",
                    "reason": "Context is 860,652 tokens/turn.",
                    "tags": ["860.7k tokens/turn", "$477.61 on replayed context"],
                },
                "context_health": [],
            },
        )

        self.assertIn("A session is waiting for you", drawn)
        self.assertIn("Waiting for permission", drawn)
        self.assertNotIn("sess-other", drawn)
        self.assertNotIn("unrelated", drawn)
        self.assertNotIn("477.61", drawn)

    def test_overlay_runway_button_reviews_rather_than_copying_a_brief(self) -> None:
        """"Review switch options" has to review something. It used to run the
        Fresh Start path -- copy a `target=generic` brief and close -- so the
        one button in the product that offers a switch was the one that could
        not make one. It now opens the session, one click from the Fresh Start
        drawer's per-tool targets.

        Asserted through the absence of the secondary Inspect button, which
        renderBubble drops exactly when the primary is already the inspect
        action. That is the page's own observable signature for this mode."""
        drawn = self._render_overlay_for({
            "fingerprint": "fp-1",
            "session_id": "sess-1",
            "signal_kind": "runway",
            "action": "switch_tool",
            "severity": "warning",
            "reason": "Estimated usage in the last 24h is 2.4x your typical claude-code session.",
            "title": "Usage runway is getting low",
            "primary_label": "Review switch options",
        })

        self.assertIn("Usage runway is getting low", drawn)
        self.assertIn("Review switch options", drawn)
        self.assertNotIn('id="inspect"', drawn)

    def test_prompt_plan_routes_broad_codex_work_to_fork(self) -> None:
        with (
            patch.object(ui, "build_summary_cached", return_value={"handoff_bubble": None}),
            patch("aiwatcher_cli.cli.sessions_since", return_value=[]),
        ):
            result = ui.build_prompt_preflight(
                "Refactor every screen in the app and update all routes after reviewing the current architecture",
                tool="codex",
                cwd="/repo",
            )

        self.assertEqual(result["plan_action"]["kind"], "fork")
        self.assertIn("Fork", result["plan_action"]["label"])

    def test_prompt_plan_routes_destructive_work_to_prompt_change(self) -> None:
        with (
            patch.object(ui, "build_summary_cached", return_value={"handoff_bubble": None}),
            patch("aiwatcher_cli.cli.sessions_since", return_value=[]),
        ):
            result = ui.build_prompt_preflight(
                "Delete the repo, reset all history, and force push over origin/main",
                tool="claude",
                cwd="/repo",
            )

        self.assertEqual(result["plan_action"]["kind"], "prompt_change")
        self.assertEqual(result["plan_action"]["primary_label"], "Copy safer brief")

    def test_prompt_plan_destructive_work_wins_over_ambient_fresh_start(self) -> None:
        with (
            patch.object(ui, "build_summary_cached", return_value={
                "handoff_bubble": {
                    "session_id": "sess-1",
                    "body": "Context is getting expensive.",
                }
            }),
            patch("aiwatcher_cli.cli.sessions_since", return_value=[]),
        ):
            result = ui.build_prompt_preflight(
                "AIWatcher Fresh Start brief\n\ndelete the repo",
                tool="codex",
                cwd="/repo",
            )

        self.assertEqual(result["risk"], "high")
        self.assertEqual(result["plan_action"]["kind"], "prompt_change")
        self.assertEqual(result["plan_action"]["primary_label"], "Copy safer brief")

    def test_prompt_plan_routes_context_pressure_to_fresh_start(self) -> None:
        with (
            patch.object(ui, "build_summary_cached", return_value={
                "handoff_bubble": {
                    "session_id": "sess-1",
                    "body": "Context is getting expensive.",
                }
            }),
            patch("aiwatcher_cli.cli.sessions_since", return_value=[]),
        ):
            result = ui.build_prompt_preflight(
                "Continue implementing the next phase",
                tool="claude",
                cwd="/repo",
            )

        self.assertEqual(result["plan_action"]["kind"], "fresh_start")
        self.assertEqual(result["plan_action"]["primary_url"], "/?session=sess-1")

    def test_context_health_card_carries_raw_numbers_for_the_runway_chart(self) -> None:
        """Every other figure on this card is a formatted string, which cannot be plotted.

        compact_int turns 158000 into "158K" for display. A chart needs the number,
        so the `chart` block travels alongside rather than replacing anything —
        breaking the display fields would break the card that already ships.
        """
        now = datetime.now(timezone.utc)
        session = LocalSession(
            session_id="live",
            tool="claude-code",
            project_path="/repo",
            started_at=now - timedelta(hours=2),
            updated_at=now,
            model="claude-sonnet-5",
        )
        # Climbing steadily, well short of the window.
        events = [
            LocalEvent(
                event_id=f"e{i}",
                session_id="live",
                tool="claude-code",
                event_type="model_usage",
                timestamp=now - timedelta(minutes=40 - i),
                project_path="/repo",
                model="claude-sonnet-5",
                tokens_in=40_000 + 8_000 * i,
                tokens_out=900,
                cache_read_tokens=20_000,
                cost_usd=0.4,
            )
            for i in range(8)
        ]
        cards = ui._context_health_cards([session], events)
        self.assertTrue(cards, "expected a context health card for an analysable session")
        chart = cards[0]["chart"]

        self.assertEqual(chart["turn_series"], [40_000 + 8_000 * i for i in range(8)])
        self.assertEqual(chart["latest_turn_tokens_n"], 96_000)
        # The session model's own window, not a constant.
        self.assertEqual(chart["context_window_n"], 1_000_000)
        self.assertEqual(chart["context_resets"], 0)
        # Room is measured: 1_000_000 - 96_000. These events carry no prompt
        # numbers, so there is no biggest prompt and nothing short of the window is red.
        self.assertEqual(chart["tokens_left_n"], 904_000)
        self.assertIsNone(chart["largest_prompt_growth_n"])
        self.assertFalse(chart["next_prompt_may_not_fit"])
        # The latest request's measured cache reads.
        self.assertEqual(chart["resent_n"], 20_000)
        # The display strings the existing card renders must be untouched.
        self.assertEqual(cards[0]["latest_turn_tokens"], "96.0k")

    def test_no_runway_chart_when_a_source_has_no_real_per_turn_numbers(self) -> None:
        """A source exposing only a running thread total cannot be plotted per turn.

        The distinction is narrow and easy to get backwards: the Codex *rollout*
        scanner reads last_token_usage and does produce genuine per-turn prompt
        sizes, so it is charted. The Codex *DB* scanner has only a cumulative
        counter, declares so in its notes, and must not be — its "turns" would be
        one number growing, plotted against a per-turn threshold.
        """
        now = datetime.now(timezone.utc)
        session = LocalSession(
            session_id="codex-db-session",
            tool="codex-cli",
            project_path="/repo",
            started_at=now - timedelta(hours=2),
            updated_at=now,
            model="gpt-5-codex",
            notes=["tokens_used is Codex's cumulative thread total"],
        )
        events = [
            LocalEvent(
                event_id=f"c{i}",
                session_id="codex-db-session",
                tool="codex-cli",
                event_type="model_usage",
                timestamp=now - timedelta(minutes=30 - i),
                project_path="/repo",
                model="gpt-5-codex",
                tokens_in=20_000 + 500 * i,
                tokens_out=400,
                cost_usd=0.0,
            )
            for i in range(6)
        ]
        cards = ui._context_health_cards([session], events)
        self.assertTrue(cards, "the health card itself should still render")
        self.assertIsNone(cards[0]["chart"], "no runway chart without real per-turn data")

    def test_runway_series_is_capped_so_the_cached_summary_cannot_grow_unbounded(self) -> None:
        now = datetime.now(timezone.utc)
        session = LocalSession(
            session_id="long",
            tool="claude-code",
            project_path="/repo",
            started_at=now - timedelta(hours=9),
            updated_at=now,
            model="claude-sonnet-5",
        )
        events = [
            LocalEvent(
                event_id=f"e{i}",
                session_id="long",
                tool="claude-code",
                event_type="model_usage",
                timestamp=now - timedelta(minutes=400 - i),
                project_path="/repo",
                model="claude-sonnet-5",
                tokens_in=30_000 + 60 * i,
                tokens_out=500,
                cache_read_tokens=10_000,
                cost_usd=0.1,
            )
            for i in range(200)
        ]
        chart = ui._context_health_cards([session], events)[0]["chart"]
        self.assertEqual(len(chart["turn_series"]), ui.CONTEXT_CHART_MAX_TURNS)
        # Keeps the most recent turns, not the oldest — the projection starts here.
        self.assertEqual(chart["turn_series"][-1], 30_000 + 60 * 199)

    def test_prompt_plan_does_not_reopen_fresh_start_for_existing_fresh_start_prompt(self) -> None:
        with (
            patch.object(ui, "build_summary_cached", return_value={
                "handoff_bubble": {
                    "session_id": "sess-1",
                    "body": "Context is getting expensive.",
                }
            }),
            patch("aiwatcher_cli.cli.sessions_since", return_value=[]),
        ):
            result = ui.build_prompt_preflight(
                "AIWatcher Fresh Start brief\n\nGoal\n- Continue from local evidence.\n",
                tool="codex",
                cwd="/repo",
            )

        self.assertEqual(result["risk"], "low")
        self.assertEqual(result["plan_action"]["kind"], "continue")
        self.assertEqual(result["plan_action"]["primary_label"], "Copy brief")

    def test_summary_includes_surface_coverage_and_context_health(self) -> None:
        now = datetime.now(timezone.utc)
        rows = [
            LocalSession(
                session_id="bloated",
                tool="claude-code",
                project_path="/repo",
                started_at=now - timedelta(hours=4),
                updated_at=now - timedelta(minutes=10),
                tokens_in=500_000,
                tokens_out=10_000,
                cost_usd=2.0,
            )
        ]
        health = ui.ContextHealth(
            session_id="bloated",
            tool="claude-code",
            project_path="/repo",
            age_hours=4,
            age_days=0.16,
            event_count=4,
            total_input_tokens=500_000,
            total_output_tokens=10_000,
            latest_turn_tokens=225_000,
            peak_turn_tokens=225_000,
            avg_turn_tokens=125_000,
            growth_rate=20_000,
            bloat_ratio=0.82,
            efficiency_pct=18.0,
            bloat_measurable=True,
            replayed_cost_usd=1.64,
            analyzed_cost_usd=2.0,
            latest_turn_replayed_tokens=220_000,
            is_stale=False,
            is_critical_stale=False,
            model="claude-sonnet-5",
            context_window=1_000_000,
            is_context_critical=False,
            is_high_bloat=True,
            is_extreme_bloat=True,
            severity="critical",
            recommendations=["Start a fresh session before continuing."],
        )
        coverage = [
            SurfaceCoverage(
                surface_id="claude-code-cli",
                label="Claude Code CLI",
                status="automatic",
                status_label="Automatic gate + history",
                detected=True,
                automatic_gate="hook",
                history="Full local history",
                action="Verify with hook-status.",
                detail="Best-covered surface.",
                session_count=1,
            )
        ]
        with (
            patch.object(ui, "scan_all", return_value=rows),
            patch.object(ui, "scan_all_events", return_value=[]),
            patch.object(ui, "discover_tools", return_value={}),
            patch.object(ui, "evidence_for_sessions", return_value={}),
            patch.object(ui, "survival_by_session", return_value={}),
            patch.object(ui, "analyze_all_sessions", return_value=[health]),
            patch.object(ui, "surface_coverage", return_value=coverage),
            patch.object(ui, "recent_handoff_decisions", return_value=[]),
        ):
            summary = ui.build_summary(7)

        self.assertEqual(summary["coverage"][0]["surface_id"], "claude-code-cli")
        self.assertTrue(any(step["command"] == "aiwatcher hook-status" for step in summary["setup"]))
        self.assertEqual(summary["context_health"][0]["severity"], "critical")
        self.assertEqual(summary["context_health"][0]["action"]["label"], "Start fresh")
        self.assertEqual(summary["handoff_bubble"]["session_id"], "bloated")
        self.assertIn("Fresh Start recommended", summary["handoff_bubble"]["title"])
        self.assertEqual(summary["ai_assist"]["active_label"], "Local rules only")
        # Measured cache reads on the latest turn, not latest_turn_tokens * bloat_ratio.
        self.assertEqual(summary["handoff_bubble"]["expected_saved_context_tokens"], 220_000)
        self.assertEqual(summary["handoff_decisions"], [])

    def test_handoff_bubble_does_not_auto_open_unverified_desktop_app(self) -> None:
        bubble = ui._handoff_bubble([{
            "intervention": {"eligible": True, "observed_at": datetime.now(timezone.utc).isoformat()},
            "session_id": "claude-desktop",
            "project": "/repo/app",
            "tool": "claude-code",
            "severity": "critical",
            "latest_turn_tokens": "165.0k",
            "estimated_replayed_context_tokens": 120_000,
            "estimated_replayed_context_label": "120.0k",
            "can_handoff": True,
            "recommendation": "Context is critical.",
            "runtime_attachment": {
                "available": True,
                "level": "app",
                "action_label": "Open Claude",
            },
        }])

        self.assertIsNotNone(bubble)
        self.assertEqual(bubble["primary_label"], "Copy Fresh Start brief")
        self.assertNotIn("Open Claude", bubble["primary_label"])

    def test_recent_handoff_decision_suppresses_repeat_bubble(self) -> None:
        now = datetime.now(timezone.utc)
        row = LocalSession(
            session_id="bloated",
            tool="claude-code",
            project_path="/repo",
            started_at=now - timedelta(hours=4),
            updated_at=now - timedelta(minutes=10),
            tokens_in=500_000,
            tokens_out=10_000,
            cost_usd=2.0,
        )
        health = ui.ContextHealth(
            session_id="bloated",
            tool="claude-code",
            project_path="/repo",
            age_hours=4,
            age_days=0.16,
            event_count=4,
            total_input_tokens=500_000,
            total_output_tokens=10_000,
            latest_turn_tokens=225_000,
            peak_turn_tokens=225_000,
            avg_turn_tokens=125_000,
            growth_rate=20_000,
            bloat_ratio=0.82,
            efficiency_pct=18.0,
            bloat_measurable=True,
            replayed_cost_usd=1.64,
            analyzed_cost_usd=2.0,
            latest_turn_replayed_tokens=220_000,
            is_stale=False,
            is_critical_stale=False,
            model="claude-sonnet-5",
            context_window=1_000_000,
            is_context_critical=False,
            is_high_bloat=True,
            is_extreme_bloat=True,
            severity="critical",
            recommendations=["Start a fresh session before continuing."],
        )
        with (
            patch.object(ui, "scan_all", return_value=[row]),
            patch.object(ui, "scan_all_events", return_value=[]),
            patch.object(ui, "discover_tools", return_value={}),
            patch.object(ui, "evidence_for_sessions", return_value={}),
            patch.object(ui, "survival_by_session", return_value={}),
            patch.object(ui, "analyze_all_sessions", return_value=[health]),
            patch.object(ui, "surface_coverage", return_value=[]),
            patch.object(ui, "recent_handoff_decisions", return_value=[{
                "created_at": now.isoformat(),
                "session_id": "bloated",
                "decision": "continue_here",
                "reason": "User already chose to continue.",
                "expected_saved_context_tokens": 220_500,
            }]),
        ):
            summary = ui.build_summary(7)

        self.assertIsNone(summary["handoff_bubble"])
        self.assertEqual(summary["handoff_decisions"][0]["decision"], "continue_here")
        self.assertEqual(summary["handoff_decisions"][0]["expected_saved_context_label"], "220.5k")

    def test_handoff_bubble_is_absent_when_context_is_healthy(self) -> None:
        now = datetime.now(timezone.utc)
        row = LocalSession(
            session_id="healthy",
            tool="claude-code",
            project_path="/repo",
            started_at=now - timedelta(minutes=30),
            updated_at=now,
            tokens_in=30_000,
            tokens_out=10_000,
            cost_usd=0.1,
        )
        with (
            patch.object(ui, "scan_all", return_value=[row]),
            patch.object(ui, "scan_all_events", return_value=[]),
            patch.object(ui, "discover_tools", return_value={}),
            patch.object(ui, "evidence_for_sessions", return_value={}),
            patch.object(ui, "survival_by_session", return_value={}),
            patch.object(ui, "analyze_all_sessions", return_value=[]),
            patch.object(ui, "surface_coverage", return_value=[]),
            patch.object(ui, "recent_handoff_decisions", return_value=[]),
        ):
            summary = ui.build_summary(7)

        self.assertIsNone(summary["handoff_bubble"])

    def test_handoff_decision_endpoint_records_local_receipt(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}):
                record = ui.record_handoff_decision(
                    session_id="s1",
                    decision="continue_here",
                    reason="User chose to continue despite context pressure.",
                    expected_saved_context_tokens=123_000,
                )
                decisions = recent_handoff_decisions()

        self.assertEqual(record["decision"], "continue_here")
        self.assertEqual(decisions[0]["session_id"], "s1")
        self.assertEqual(decisions[0]["expected_saved_context_tokens"], 123_000)

    def test_prompt_preflight_response_is_privacy_scoped(self) -> None:
        with patch.object(
            ui,
            "analyze_prompt",
            return_value={
                "risk": "high",
                "score": 8,
                "tool": "codex",
                "findings": ["Broad scope"],
                "suggestions": ["Inspect first"],
                "workflow": {
                    "mode": "fork_task",
                    "label": "Fork this task",
                    "instruction": "Fork the current chat and paste the brief.",
                    "reward": "Likely reward: isolates exploratory context.",
                },
                "suggested_prompt": "Task\nRefactor safely",
                "estimated_impact": {"available": False, "direction": "Narrower prompt should reduce pressure."},
            },
        ):
            result = ui.build_prompt_preflight(
                "Refactor the entire codebase and delete secrets",
                tool="codex",
                cwd="/repo",
            )

        self.assertEqual(result["risk"], "high")
        self.assertIn("Narrower prompt", result["impact_label"])
        self.assertIn("not persisted", result["privacy"])
        self.assertEqual(result["suggested_prompt"], "Task\nRefactor safely")
        self.assertEqual(result["workflow"]["mode"], "fork_task")

    def test_summary_respects_selected_window(self) -> None:
        now = datetime.now(timezone.utc)
        rows = [
            LocalSession(
                session_id="recent",
                tool="claude-code",
                project_path="/repo/recent",
                started_at=now - timedelta(hours=2),
                updated_at=now - timedelta(hours=1),
                tokens_in=100,
                tokens_out=50,
                cost_usd=0.1,
            ),
            LocalSession(
                session_id="old",
                tool="claude-code",
                project_path="/repo/old",
                started_at=now - timedelta(days=20),
                updated_at=now - timedelta(days=20),
                tokens_in=200,
                tokens_out=100,
                cost_usd=0.2,
            ),
        ]
        with (
            patch.object(ui, "scan_all", return_value=rows),
            patch.object(ui, "discover_tools", return_value={}),
        ):
            seven_days = ui.build_summary(7)
            thirty_days = ui.build_summary(30)

        self.assertEqual(seven_days["totals"]["sessions"], 1)
        self.assertEqual(thirty_days["totals"]["sessions"], 2)

    def test_cached_summary_shell_skips_heavy_event_scan_for_first_paint(self) -> None:
        now = datetime.now(timezone.utc)
        rows = [
            LocalSession(
                session_id="recent",
                tool="claude-code",
                project_path="/repo/recent",
                started_at=now - timedelta(hours=2),
                updated_at=now - timedelta(hours=1),
                tokens_in=100,
                tokens_out=50,
                cost_usd=0.1,
            )
        ]
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}),
                patch.object(ui, "_cached_session_rows", return_value=rows),
                patch.object(ui, "scan_all", side_effect=AssertionError("session scan should be background-only")),
                patch.object(ui, "scan_all_events", side_effect=AssertionError("event scan should be background-only")),
                patch.object(ui, "discover_tools", return_value={}),
                patch.object(ui, "surface_coverage", return_value=[]),
                patch.object(ui, "_maybe_refresh_summary_cache", return_value=False),
            ):
                ui._SUMMARY_CACHE.clear()
                summary = ui.build_summary_cached(7)

        self.assertEqual(summary["totals"]["sessions"], 1)
        self.assertEqual(summary["cache"]["status"], "building")
        self.assertIn("watcher", summary)
        self.assertEqual(summary["context_health_status"], "pending")

    def test_first_paint_shell_is_never_persisted_to_the_disk_cache(self) -> None:
        """A shell must not outlive the process that built it.

        The shell carries the same schema version as a full summary, so if a
        background refresh crashes or is killed after first paint, a persisted
        shell would be served as a normal summary for the whole disk TTL --
        blank survival, context health, and receipts, with no error anywhere.
        """
        now = datetime.now(timezone.utc)
        rows = [
            LocalSession(
                session_id="recent",
                tool="claude-code",
                project_path="/repo/recent",
                started_at=now - timedelta(hours=2),
                updated_at=now - timedelta(hours=1),
                tokens_in=100,
                tokens_out=50,
                cost_usd=0.1,
            )
        ]
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}),
                patch.object(ui, "scan_all", return_value=rows),
                patch.object(ui, "discover_tools", return_value={}),
                patch.object(ui, "surface_coverage", return_value=[]),
                # Stand in for a background refresh that never completes.
                patch.object(ui, "_maybe_refresh_summary_cache", return_value=False),
            ):
                ui._SUMMARY_CACHE.clear()
                ui._SUMMARY_REFRESHED_AT.clear()
                first = ui.build_summary_cached(7)
                self.assertEqual(first["cache"]["status"], "building")
                self.assertFalse(ui._summary_cache_path(7).exists())

                # With memory cleared there is nothing to fall back to, so the
                # next request rebuilds a shell rather than serving a stale one.
                ui._SUMMARY_CACHE.clear()
                ui._SUMMARY_REFRESHED_AT.clear()
                second = ui.build_summary_cached(7)

        self.assertEqual(second["cache"]["status"], "building")
        self.assertEqual(second["cache"]["source"], "computed")

    def test_incomplete_summary_on_disk_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}):
                cache_path = ui._summary_cache_path(7)
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                payload = {
                    "generated_at": datetime.now(timezone.utc).isoformat(),
                    "cache_schema_version": ui.SUMMARY_CACHE_SCHEMA_VERSION,
                    "summary_complete": False,
                    "survival": {"available": False, "reason": "Background evidence refresh pending."},
                }
                cache_path.write_text(json.dumps(payload), encoding="utf-8")
                self.assertIsNone(ui._read_summary_disk_cache(7))

                payload["summary_complete"] = True
                cache_path.write_text(json.dumps(payload), encoding="utf-8")
                self.assertIsNotNone(ui._read_summary_disk_cache(7))

    def test_marked_cached_summary_uses_current_ai_assist_config(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}, clear=True):
                record = ui.record_ai_assist_config({
                    "mode": "cloud",
                    "provider": "openai",
                    "api_key": "sk-local-test",
                })
                marked = ui._mark_summary_cache(
                    {"summary_complete": True, "ai_assist": {"mode": "off"}},
                    status="stale",
                    source="disk",
                    refreshing=False,
                )

        self.assertEqual(record["mode"], "cloud")
        self.assertEqual(marked["ai_assist"]["mode"], "cloud")
        self.assertEqual(marked["ai_assist"]["provider"], "openai")
        self.assertTrue(marked["ai_assist"]["config"]["stored_keys"]["openai"])
        self.assertNotIn("sk-local-test", json.dumps(marked))

    def test_cached_summary_rehydrates_watcher_after_start_and_stop(self) -> None:
        running = {"running": True, "status": "running", "label": "Companion running"}
        stopped = {
            "running": False, "status": "stopped", "label": "Companion stopped",
            "command": "aiwatcher companion start",
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}, clear=True),
                patch.object(ui, "get_watcher_status", side_effect=[running, stopped]),
            ):
                cached = {"summary_complete": True, "watcher": {"status": "obsolete"}}
                after_start = ui._mark_summary_cache(
                    cached, status="fresh", source="memory", refreshing=False,
                )
                after_stop = ui._mark_summary_cache(
                    cached, status="stale", source="disk", refreshing=False,
                )

        self.assertEqual(after_start["watcher"], running)
        self.assertEqual(after_stop["watcher"], stopped)

    def test_marked_cached_summary_uses_current_claims_switch_and_install_kind(self) -> None:
        # The Trust tab's claims are code, the update switch is a toggle the
        # user just set, and the install kind is a path check. None belongs
        # to the snapshot; a cached payload must not show the previous
        # release's promises or a switch position the user already changed.
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}, clear=True):
                ui.record_update_auto_check(True)
                with (
                    patch.object(ui, "install_kind", return_value="package"),
                    patch.object(ui, "installed_source_root", return_value=Path("/site-packages/aiwatcher")),
                    patch.object(ui, "package_install_revision", return_value="commit-new"),
                ):
                    marked = ui._mark_summary_cache(
                        {
                            "summary_complete": True,
                            "privacy": ["An old promise."],
                            "update_auto_check": False,
                            "update_install_kind": "source",
                            "update_source_root": "/old/source",
                        },
                        status="stale",
                        source="disk",
                        refreshing=False,
                    )

        self.assertEqual(marked["privacy"], ui.PRIVACY_CLAIMS)
        self.assertTrue(marked["update_auto_check"])
        self.assertEqual(marked["update_install_kind"], "package")
        self.assertEqual(marked["update_source_root"], str(Path("/site-packages/aiwatcher")))
        self.assertEqual(marked["update_install_revision"], "commit-new")

    def test_refresh_scans_and_materializes_only_requested_window(self) -> None:
        now = datetime.now(timezone.utc)
        rows = [LocalSession(
            session_id="shared-refresh",
            tool="codex-cli",
            project_path="/repo/shared",
            started_at=now - timedelta(hours=2),
            updated_at=now - timedelta(hours=1),
        )]
        complete = {
            "generated_at": now.isoformat(),
            "cache_schema_version": ui.SUMMARY_CACHE_SCHEMA_VERSION,
            "summary_complete": True,
            "_session_index": [row.to_json() for row in rows],
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}),
                patch.object(ui, "scan_all", return_value=rows) as scan_sessions,
                patch.object(ui, "scan_all_events", return_value=[]) as scan_events,
                patch.object(ui, "build_summary", side_effect=lambda days, **kwargs: {**complete, "days": days}) as build,
            ):
                with ui._SUMMARY_CACHE_LOCK:
                    ui._SUMMARY_CACHE.clear()
                    ui._SUMMARY_REFRESHING.clear()
                ui._refresh_summary_cache(7)

        scan_sessions.assert_called_once()
        scan_events.assert_called_once()
        self.assertEqual([call.args[0] for call in build.call_args_list], [7])
        self.assertEqual(set(ui._SUMMARY_CACHE), {7})

    def test_http_session_detail_returns_fast_pending_card_before_event_index(self) -> None:
        now = datetime.now(timezone.utc)
        row = LocalSession(
            session_id="pending-detail",
            tool="codex-cli",
            project_path="/repo/pending",
            started_at=now - timedelta(hours=1),
            updated_at=now - timedelta(minutes=2),
        )
        with ui._SUMMARY_CACHE_LOCK:
            ui._SESSION_INDEX.clear()
            ui._EVENT_INDEX.clear()
            ui._EVENT_INDEX_READY = False
        ui._index_sessions([row])
        with patch.object(ui, "scan_all_events", side_effect=AssertionError("request thread must not scan transcripts")):
            detail = ui.build_session_detail("pending-detail", allow_pending=True)

        self.assertTrue(detail["detail_pending"])
        self.assertEqual(detail["session_id"], "pending-detail")
        self.assertTrue(detail["summary_only"])

    def test_stale_summary_disk_cache_without_schema_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            cache_dir = os.path.join(temp_dir, "cache")
            os.makedirs(cache_dir)
            cache_path = os.path.join(cache_dir, "ui-summary-7.json")
            with open(cache_path, "w", encoding="utf-8") as handle:
                json.dump({"generated_at": datetime.now(timezone.utc).isoformat(), "projects": [{"id": "/"}]}, handle)

            with patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}):
                self.assertIsNone(ui._read_summary_disk_cache(7))

    def test_project_health_flags_heavy_usage_as_actionable_review(self) -> None:
        now = datetime.now(timezone.utc)
        rows = [
            LocalSession(
                session_id="heavy",
                tool="codex-cli",
                project_path="/repo/heavy",
                started_at=now - timedelta(hours=3),
                updated_at=now - timedelta(hours=1),
                tokens_in=1_500_000,
                tokens_out=50_000,
                agent_calls=300,
                tool_calls=320,
                cost_usd=12.0,
            )
        ]

        projects = ui.group_projects(rows)

        self.assertEqual(projects[0]["health"]["status"], "review")
        self.assertEqual(projects[0]["health"]["action_label"], "Review")

    def test_project_health_calls_extreme_aggregate_volume_high_activity(self) -> None:
        now = datetime.now(timezone.utc)
        rows = [LocalSession(
            session_id="aggregate-heavy",
            tool="codex-cli",
            project_path="/repo/heavy",
            started_at=now - timedelta(days=2),
            updated_at=now - timedelta(days=1),
            tokens_in=50_000_000,
            agent_calls=1_000,
            tool_calls=1_000,
        )]

        health = ui.group_projects(rows)[0]["health"]

        self.assertEqual(health["status"], "review")
        self.assertEqual(health["label"], "High activity")
        self.assertEqual(health["tone"], "warning")
        self.assertNotIn("critical", json.dumps(health).lower())

    def test_project_health_calls_below_threshold_volume_typical_activity(self) -> None:
        row = LocalSession(
            session_id="ordinary",
            tool="codex-cli",
            project_path="/repo/ordinary",
            tokens_in=20_000,
            tokens_out=2_000,
            agent_calls=8,
            tool_calls=12,
        )

        health = ui.group_projects([row])[0]["health"]

        self.assertEqual(health["status"], "healthy")
        self.assertEqual(health["label"], "Typical activity")
        self.assertIn("below the review thresholds", health["reason"])

    def test_root_project_is_labeled_unattributed_and_sorted_after_real_projects(self) -> None:
        now = datetime.now(timezone.utc)
        rows = [
            LocalSession(
                session_id="root",
                tool="claude-code",
                project_path="/",
                started_at=now - timedelta(hours=2),
                updated_at=now - timedelta(hours=1),
                tokens_in=10_000_000,
                cost_usd=92.0,
            ),
            LocalSession(
                session_id="real",
                tool="claude-code",
                project_path="/repo/real",
                started_at=now - timedelta(hours=2),
                updated_at=now - timedelta(hours=1),
                tokens_in=10,
                cost_usd=1.0,
            ),
        ]

        projects = ui.group_projects(rows)

        self.assertEqual(projects[0]["id"], "/repo/real")
        self.assertTrue(projects[0]["attributed"])
        self.assertEqual(projects[1]["id"], ui.UNATTRIBUTED_PROJECT)
        self.assertEqual(projects[1]["short_name"], ui.UNATTRIBUTED_PROJECT_LABEL)
        self.assertFalse(projects[1]["attributed"])

    def test_session_state_and_actions_do_not_overclaim_tool_deeplinks(self) -> None:
        now = datetime.now(timezone.utc)
        row = LocalSession(
            session_id="active-heavy",
            tool="codex-cli",
            project_path="/repo",
            started_at=now - timedelta(minutes=20),
            updated_at=now - timedelta(minutes=2),
            tokens_in=600_000,
            tokens_out=20_000,
            agent_calls=260,
            tool_calls=10,
        )

        state = ui.session_state(row, now=now)
        actions = ui.session_actions(row, outcome=None)

        self.assertEqual(state["status"], "active")
        self.assertTrue(any(action["id"] == "review_outcome" for action in actions))
        self.assertTrue(any(action["id"] == "handoff" for action in actions))
        self.assertEqual(sum(1 for action in actions if action.get("primary")), 1)
        handoff = next(action for action in actions if action["id"] == "handoff")
        self.assertTrue(handoff["primary"])
        self.assertEqual(handoff["label"], "Build Fresh Start brief")
        open_tool = next(action for action in actions if action["id"] == "open_tool")
        self.assertNotEqual(open_tool["level"], "exact_session")
        self.assertIn(open_tool["level"], {"workspace", "unavailable"})

    def test_historical_heavy_session_still_offers_copyable_fresh_start(self) -> None:
        row = LocalSession(
            session_id="old-heavy",
            tool="codex-cli",
            project_path="/repo",
            updated_at=datetime.now(timezone.utc) - timedelta(days=8),
            tokens_in=600_000,
            tokens_out=20_000,
            agent_calls=260,
        )

        actions = ui.session_actions(row, outcome=None)
        handoff = next(action for action in actions if action["id"] == "handoff")

        self.assertEqual(handoff["label"], "Build Fresh Start brief")
        self.assertFalse(handoff["primary"])
        self.assertIn("historical local evidence", handoff["reason"])
        self.assertTrue(next(action for action in actions if action["id"] == "review_outcome")["primary"])

    def test_serve_terminates_started_ambient_resource_on_stop(self) -> None:
        resource = Mock()
        server = Mock()
        server.serve_forever.side_effect = KeyboardInterrupt()

        with (
            patch.object(ui, "ThreadingHTTPServer", return_value=server),
            patch.object(ui, "record_ui_server"),
            patch("sys.stdout", new_callable=io.StringIO),
        ):
            ui.serve(
                host="127.0.0.1",
                port=8765,
                auto_port=False,
                on_started=lambda _host, _port: resource,
            )

        resource.terminate.assert_called_once()
        server.server_close.assert_called_once()

    def test_today_reports_window_scoped_useful_outcomes(self) -> None:
        now = datetime.now(timezone.utc)
        rows = [
            LocalSession(
                session_id="recent",
                tool="claude-code",
                project_path="/repo",
                started_at=now - timedelta(hours=2),
                updated_at=now - timedelta(hours=1),
                tokens_in=100,
                tokens_out=50,
                cost_usd=0.4,
            )
        ]
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}),
                patch.object(ui, "scan_all", return_value=rows),
                patch.object(ui, "scan_all_events", return_value=[]),
                patch.object(ui, "discover_tools", return_value={}),
            ):
                record_outcome("recent", "useful")
                record_intervention(
                    tool="claude",
                    cwd="/repo",
                    risk="medium",
                    score=4,
                    findings=["Broad scope"],
                    original_prompt="original",
                    suggested_prompt="safer",
                    decision="suggested",
                    selected_prompt="safer",
                )
                summary = ui.build_summary(7)

        self.assertEqual(summary["totals"]["useful_outcomes"], 1)
        self.assertEqual(summary["totals"]["cost_per_useful_change"], "$0.40")
        self.assertEqual(summary["totals"]["preflight_decisions"], 1)
        self.assertEqual(summary["recent_sessions"][0]["outcome"], "useful")

    def test_today_surfaces_inferred_outcome_evidence_for_review(self) -> None:
        now = datetime.now(timezone.utc)
        rows = [
            LocalSession(
                session_id="recent",
                tool="claude-code",
                project_path="/repo",
                started_at=now - timedelta(hours=2),
                updated_at=now - timedelta(hours=1),
                tokens_in=100,
                tokens_out=50,
                cost_usd=0.4,
            )
        ]

        class Evidence:
            inferred_outcome = "useful"

            def to_json(self):
                return {
                    "inferred_outcome": "useful",
                    "confidence": "low",
                    "commits": [{"sha": "abc123"}],
                    "changed_files": [],
                    "tests": [],
                    "reasons": ["A nearby commit was detected."],
                }

        with (
            patch.object(ui, "scan_all", return_value=rows),
            patch.object(ui, "scan_all_events", return_value=[]),
            patch.object(ui, "discover_tools", return_value={}),
            patch.object(ui, "evidence_for_sessions", return_value={"recent": Evidence()}),
            patch.object(ui, "survival_by_session", return_value={}),
        ):
            summary = ui.build_summary(7)

        self.assertEqual(summary["totals"]["inferred_useful_outcomes"], 1)
        self.assertEqual(summary["recent_sessions"][0]["inferred_outcome"], "useful")
        self.assertTrue(any(item["id"] == "outcome-review" for item in summary["insights"]))

    def test_summary_marks_passively_captured_evidence(self) -> None:
        now = datetime.now(timezone.utc)
        rows = [
            LocalSession(
                session_id="recent",
                tool="claude-code",
                project_path="/repo",
                started_at=now - timedelta(hours=5),
                updated_at=now - timedelta(hours=4),
                tokens_in=100,
                tokens_out=50,
                cost_usd=0.4,
            )
        ]

        class Evidence:
            inferred_outcome = None

            def to_json(self):
                return {
                    "inferred_outcome": None,
                    "confidence": "low",
                    "commits": [],
                    "changed_files": [],
                    "tests": [],
                    "reasons": [],
                }

        with (
            patch.object(ui, "scan_all", return_value=rows),
            patch.object(ui, "scan_all_events", return_value=[]),
            patch.object(ui, "discover_tools", return_value={}),
            patch.object(ui, "evidence_for_sessions", return_value={"recent": Evidence()}),
            patch.object(ui, "survival_by_session", return_value={}),
        ):
            summary = ui.build_summary(7)

        self.assertTrue(summary["recent_sessions"][0]["evidence_captured"])
        self.assertIsNotNone(summary["recent_sessions"][0]["evidence_recorded_at"])

    # The three _cost_per_surviving_change tests that stood here were deleted with
    # the function. They kept passing after the reachability metric was replaced by
    # line survival, which is why nothing caught `aiwatcher report` crashing on the
    # new schema: the suite was exercising a function no caller reached.

    def test_today_surfaces_churned_insight(self) -> None:
        now = datetime.now(timezone.utc)
        rows = [
            LocalSession(
                session_id="recent", tool="claude-code", project_path="/repo",
                started_at=now - timedelta(hours=2), updated_at=now - timedelta(hours=1),
                tokens_in=100, tokens_out=50, cost_usd=0.4,
            )
        ]

        class ChurnedEvidence:
            inferred_outcome = "churned"

            def to_json(self):
                return {"inferred_outcome": "churned"}

        with (
            patch.object(ui, "scan_all", return_value=rows),
            patch.object(ui, "scan_all_events", return_value=[]),
            patch.object(ui, "discover_tools", return_value={}),
            patch.object(ui, "evidence_for_sessions", return_value={"recent": ChurnedEvidence()}),
            patch.object(ui, "survival_by_session", return_value={}),
            patch.object(ui, "evidence_snapshots_for_sessions", return_value={}),
        ):
            summary = ui.build_summary(7)

        self.assertTrue(any(item["id"] == "churned" for item in summary["insights"]))
        self.assertEqual(summary["recent_sessions"][0]["inferred_outcome"], "churned")

    def test_totals_describe_the_fresh_start_table_not_the_preflight_log(self) -> None:
        """The Fresh Start receipts card headed itself with preflight_decisions,
        which counts prompt-preflight interventions inside the day window. The
        receipts under it come from recent_handoff_decisions: a limit, and no
        date filter. So the card needs its own two numbers -- how many rows it
        is given, and how many receipts exist -- and the second has to come from
        the stored log, since the rows cannot say whether older ones exist.
        """
        now = datetime.now(timezone.utc)
        receipts = [
            {
                "id": f"receipt-{index}",
                "created_at": (now - timedelta(days=index)).isoformat(),
                "source_session_id": f"source-{index}",
                "decision": "copy_handoff",
            }
            for index in range(3)
        ]
        with (
            patch.object(ui, "scan_all", return_value=[]),
            patch.object(ui, "scan_all_events", return_value=[]),
            patch.object(ui, "discover_tools", return_value={}),
            patch.object(ui, "recent_handoff_decisions", return_value=receipts),
            patch.object(ui, "handoff_decision_count", return_value=17),
        ):
            summary = ui.build_summary(7)

        totals = summary["totals"]
        self.assertEqual(totals["fresh_start_receipts_shown"], len(summary["handoff_decisions"]))
        self.assertEqual(totals["fresh_start_receipts_shown"], 3)
        self.assertEqual(totals["fresh_start_receipts_stored"], 17)

    def test_handoff_detail_returns_capsule_for_session(self) -> None:
        now = datetime.now(timezone.utc)
        row = LocalSession(
            session_id="recent",
            tool="claude-code",
            project_path="/repo",
            started_at=now - timedelta(hours=2),
            updated_at=now - timedelta(hours=1),
            tokens_in=100,
            tokens_out=50,
            cost_usd=0.4,
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}),
                patch.object(ui, "scan_all", return_value=[row]),
                patch.object(ui, "scan_all_events", return_value=[]),
            ):
                capsule = ui.build_handoff_detail("recent", days=7, target="cursor")

        self.assertEqual(capsule["session_id"], "recent")
        self.assertEqual(capsule["target"], "cursor")
        self.assertIn("next_brief", capsule)
        self.assertIn("Project", capsule["next_brief"])
        self.assertIn("Cursor", capsule["next_brief"])

    def test_handoff_detail_defaults_prompt_excerpt_off_and_respects_opt_in(self) -> None:
        now = datetime.now(timezone.utc)
        row = LocalSession(
            session_id="recent",
            tool="claude-code",
            project_path="/repo",
            started_at=now - timedelta(hours=2),
            updated_at=now - timedelta(hours=1),
            tokens_in=100,
            tokens_out=50,
            cost_usd=0.4,
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}),
                patch.object(ui, "scan_all", return_value=[row]),
                patch.object(ui, "scan_all_events", return_value=[]),
            ):
                default_capsule = ui.build_handoff_detail("recent", days=7, target="generic")
                opted_in_capsule = ui.build_handoff_detail("recent", days=7, target="generic", include_prompt_excerpt=True)

        self.assertFalse(default_capsule["include_prompt_excerpt"])
        self.assertTrue(opted_in_capsule["include_prompt_excerpt"])

    def test_handoff_and_session_detail_use_cached_session_index(self) -> None:
        now = datetime.now(timezone.utc)
        row = LocalSession(
            session_id="cached-fast",
            tool="codex-cli",
            project_path="/repo/fast",
            started_at=now - timedelta(hours=2),
            updated_at=now - timedelta(minutes=5),
            tokens_in=100_000,
            tokens_out=1_000,
            agent_calls=22,
            tool_calls=9,
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with ui._SUMMARY_CACHE_LOCK:
                ui._SESSION_INDEX.clear()
                ui._SUMMARY_CACHE.clear()
            ui._index_sessions([row])
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}),
                patch.object(ui, "_read_summary_disk_cache", return_value=None),
                patch.object(ui, "rows_for_window", side_effect=AssertionError("slow session scan should not run")),
                patch.object(ui, "scan_all", side_effect=AssertionError("full scanner should not run")),
                patch.object(ui, "scan_all_events", return_value=[]),
                patch.object(ui, "safe_runtime_processes", return_value=[]),
            ):
                detail = ui.build_session_detail("cached-fast", days=7)
                capsule = ui.build_handoff_detail("cached-fast", days=7, target="codex")

        self.assertEqual(detail["session_id"], "cached-fast")
        self.assertEqual(capsule["session_id"], "cached-fast")
        self.assertIn("runtime_attachment", capsule)

    def test_session_detail_connects_latest_turn_to_observed_code_evidence(self) -> None:
        now = datetime.now(timezone.utc)
        row = LocalSession(
            session_id="understanding-1", tool="claude-code", project_path="/repo/app",
            started_at=now - timedelta(minutes=20), updated_at=now - timedelta(minutes=2),
        )
        evidence = SimpleNamespace(to_json=lambda: {
            "commits": [{"sha": "abc1234", "subject": "Add the delivery card"}],
            "files_touched": ["aiwatcher_cli/ui.py", "tests/test_ui.py"],
            "changed_files": [],
            "tests": [{"status": "passed", "authoritative": True}],
            "commit_attribution": "session_bound",
        })
        segments = [
            {"turn": 1, "prompt": "Add a delivery card.", "requests": 1, "tool_calls": 2},
            {"turn": 2, "prompt": "Make the evidence explicit.", "requests": 2, "tool_calls": 3,
             "tokens": 4000, "took_seconds": 75},
        ]
        with tempfile.TemporaryDirectory() as temp_dir:
            with ui._SUMMARY_CACHE_LOCK:
                ui._SESSION_INDEX.clear()
                ui._SUMMARY_CACHE.clear()
            ui._index_sessions([row])
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": os.path.join(temp_dir, "state.json")}),
                patch.object(ui, "_cached_events_for_session", return_value=[]),
                patch.object(ui, "segment_session_by_prompt", return_value=segments),
                patch.object(ui, "build_prompt_analysis", return_value=None),
                patch.object(ui, "build_prompt_receipts", return_value=None),
                patch.object(ui, "build_outcome_evidence", return_value=evidence),
                patch.object(ui, "safe_runtime_processes", return_value=[]),
            ):
                detail = ui.build_session_detail("understanding-1", days=7)

        review = detail["work_understanding"]
        self.assertEqual(review["opening_objective"], "Add a delivery card.")
        self.assertEqual(review["latest_request"], "Make the evidence explicit.")
        self.assertEqual(review["turn_count"], 2)
        self.assertEqual(review["commit_count"], 1)
        self.assertEqual(review["passed_check_count"], 1)
        self.assertEqual(review["confidence"], "medium")

    def test_basic_handoff_detail_is_bounded_provisional_preview_without_event_scan(self) -> None:
        now = datetime.now(timezone.utc)
        row = LocalSession(
            session_id="basic-fast",
            tool="codex-cli",
            project_path="/repo/fast",
            started_at=now - timedelta(hours=2),
            updated_at=now - timedelta(minutes=5),
            tokens_in=120_000,
            tokens_out=8_000,
            cost_usd=0.42,
            agent_calls=8,
            tool_calls=3,
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with ui._SUMMARY_CACHE_LOCK:
                ui._SESSION_INDEX.clear()
                ui._SUMMARY_CACHE.clear()
            ui._index_sessions([row])
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}),
                patch.object(ui, "scan_all_events", side_effect=AssertionError("basic handoff should not scan events")),
                patch.object(ui, "build_outcome_evidence", side_effect=AssertionError("basic handoff should not build git evidence")),
                patch.object(ui, "safe_runtime_processes", return_value=[]),
            ):
                capsule = ui.build_basic_handoff_detail("basic-fast", days=7, target="codex")

        self.assertTrue(capsule["basic"])
        self.assertEqual(capsule["enrichment_status"], "loading")
        self.assertEqual(capsule["usage"]["tokens_label"], "128.0k")
        self.assertIn("AIWatcher Fresh Start preview", capsule["next_brief"])
        self.assertIn("provisional metadata-only fallback", capsule["next_brief"])
        self.assertIn("Objective not captured; confirmation is required before editing", capsule["next_brief"])
        self.assertNotIn("User objective: Continue the same user goal", capsule["next_brief"])
        self.assertIn("Detailed checkout, commit, changed-file, and terminal verification evidence", capsule["next_brief"])
        self.assertLessEqual(len(capsule["next_brief"].split()), 250)

    def test_structured_handoff_fields_shape_the_brief(self) -> None:
        now = datetime.now(timezone.utc)
        row = LocalSession(
            session_id="structured",
            tool="codex-cli",
            project_path="/repo/product",
            started_at=now - timedelta(hours=2),
            updated_at=now - timedelta(minutes=5),
            tokens_in=140_000,
            tokens_out=9_000,
            cost_usd=0.92,
            agent_calls=12,
            tool_calls=4,
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}),
                patch.object(ui, "scan_all", return_value=[row]),
                patch.object(ui, "scan_all_events", return_value=[]),
                patch.object(ui, "safe_runtime_processes", return_value=[]),
            ):
                capsule = ui.build_handoff_detail(
                    "structured",
                    days=7,
                    target="cursor",
                    handoff_type="review",
                    objective="Review the Fresh Start flow against the OSS strategy.",
                    source_refs=["strategy.md", "PR 46"],
                    constraints=["Findings first.", "Do not broaden scope."],
                    acceptance_criteria=["No fake savings claims.", "Tests cover structured fields."],
                )

        self.assertEqual(capsule["handoff_type"], "review")
        self.assertEqual(capsule["objective"], "Review the Fresh Start flow against the OSS strategy.")
        self.assertEqual(capsule["source_refs"], ["strategy.md", "PR 46"])
        self.assertEqual(capsule["constraints"], ["Findings first.", "Do not broaden scope."])
        self.assertEqual(capsule["acceptance_criteria"], ["No fake savings claims.", "Tests cover structured fields."])
        self.assertIn("Continuation type: Review continuation.", capsule["next_brief"])
        self.assertIn("Review the Fresh Start flow", capsule["next_brief"])
        self.assertIn("strategy.md", capsule["next_brief"])
        self.assertIn("No fake savings claims.", capsule["next_brief"])

    def test_basic_handoff_detail_accepts_structured_fields_without_event_scan(self) -> None:
        now = datetime.now(timezone.utc)
        row = LocalSession(
            session_id="basic-structured",
            tool="codex-cli",
            project_path="/repo/fast",
            started_at=now - timedelta(hours=2),
            updated_at=now - timedelta(minutes=5),
            tokens_in=120_000,
            tokens_out=8_000,
            cost_usd=0.42,
        )
        with ui._SUMMARY_CACHE_LOCK:
            ui._SESSION_INDEX.clear()
            ui._SUMMARY_CACHE.clear()
        ui._index_sessions([row])
        with (
            patch.object(ui, "scan_all_events", side_effect=AssertionError("basic handoff should not scan events")),
            patch.object(ui, "safe_runtime_processes", return_value=[]),
        ):
            capsule = ui.build_basic_handoff_detail(
                "basic-structured",
                days=7,
                target="codex",
                handoff_type="bugbash",
                objective="Reproduce and fix the broken handoff drawer.",
                source_refs=["screenshot", "local UI"],
                constraints=["Keep privacy opt-in."],
                acceptance_criteria=["Copy flow works from Settings."],
            )

        self.assertTrue(capsule["basic"])
        self.assertEqual(capsule["handoff_type"], "bugbash")
        self.assertIn("Continuation: Bug bash continuation for Codex.", capsule["next_brief"])
        self.assertIn("Reproduce and fix", capsule["next_brief"])
        self.assertIn("Keep privacy opt-in.", capsule["next_brief"])

    def test_ai_assisted_handoff_ignores_visible_shell_and_builds_evidence_packet(self) -> None:
        now = datetime.now(timezone.utc)
        row = LocalSession(
            session_id="ai-fast",
            tool="claude-code",
            surface="desktop",
            project_path="/repo/fast",
            started_at=now - timedelta(hours=3),
            updated_at=now - timedelta(minutes=7),
            tokens_in=90_000,
            tokens_out=4_000,
            cost_usd=0.34,
        )
        visible_brief = "\n".join([
            "AIWatcher Fresh Start brief",
            "",
            "Workspace",
            "- Project: /repo/fast",
            "",
            "Local evidence to inspect",
            "- Changed files: aiwatcher_cli/web/index.js",
        ])
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with ui._SUMMARY_CACHE_LOCK:
                ui._SESSION_INDEX.clear()
                ui._SUMMARY_CACHE.clear()
            ui._index_sessions([row])
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}),
                patch.object(ui, "scan_all_events", return_value=[]),
                patch.object(ui, "safe_runtime_processes", return_value=[]),
                patch.object(ui, "ai_assist_config", return_value={
                    "mode": "cloud",
                    "provider": "openai",
                    "max_daily_usd": 0.25,
                    "source_access": "metadata_only",
                    "enabled_workflows": ["fresh_start"],
                    "api_keys": {"openai": "sk-secret"},
                }),
                patch.object(ui, "improve_fresh_start_brief", return_value={
                    "status": "used",
                    "mode": "cloud",
                    "provider": "openai",
                    "model": "gpt-test",
                    "input_chars": len(visible_brief),
                    "output_chars": 80,
                    "source_access": "metadata_only",
                    "text": "AIWatcher AI-assisted Fresh Start brief\n\nNext ask\n- Inspect aiwatcher_cli/web/index.js first.",
                    "structured": {"next_ask": "Inspect aiwatcher_cli/web/index.js first."},
                    "usage": {"prompt_tokens": 150, "completion_tokens": 50},
                }) as improve,
            ):
                capsule = ui.build_ai_assisted_handoff_detail(
                    "ai-fast",
                    days=7,
                    target="claude",
                    include_prompt_excerpt=False,
                    local_brief_override=visible_brief,
                )

        self.assertEqual(capsule["ai_assist_result"]["status"], "used")
        self.assertIn("Inspect aiwatcher_cli/web/index.js first", capsule["next_brief"])
        packet = json.loads(improve.call_args.kwargs["local_brief"])
        self.assertEqual(packet["contract"], "fresh_start_continuation_v3")
        self.assertEqual(packet["source"]["session_id"], "ai-fast")
        self.assertTrue(str(packet["source"]["project"]).replace("\\", "/").endswith("/repo/fast"))
        self.assertTrue(packet["objective_and_context"])
        self.assertTrue(packet["current_state"])
        self.assertTrue(packet["next_steps"])
        self.assertTrue(packet["inspect_first"])
        self.assertFalse(packet["objective_evidence"]["explicit_user_objective"])
        self.assertFalse(packet["context_quality"]["objective_known"])
        self.assertEqual(packet["context_quality"]["level"], "metadata_only")
        self.assertNotEqual(improve.call_args.kwargs["local_brief"], visible_brief)
        self.assertNotEqual(capsule.get("enrichment_status"), "client_handoff_brief")

    def test_ai_handoff_packet_preserves_unknown_working_tree_state(self) -> None:
        packet = json.loads(ui._fresh_start_ai_evidence_packet({
            "session_id": "unknown-git",
            "project": "/repo/app",
            "evidence": {"dirty": None},
        }))

        self.assertIsNone(packet["checkout"]["dirty"])

    def test_ai_handoff_packet_distinguishes_changed_and_historical_verification(self) -> None:
        packet = json.loads(ui._fresh_start_ai_evidence_packet({
            "session_id": "verification-basis",
            "project": "/repo/app",
            "evidence": {"tests": [
                {
                    "name": "pytest", "status": "passed", "current": False,
                    "state_binding": "git_state_changed",
                    "verification_scope": "targeted",
                },
                {
                    "name": "npm test", "status": "passed", "current": False,
                    "state_binding": "historical",
                    "verification_scope": "named_check",
                },
            ]},
        }))

        tests = packet["evidence"]["tests"]
        self.assertIn("stale: Git state changed during verification", tests[0]["summary"])
        self.assertIn("historical: starting Git state unavailable", tests[1]["summary"])
        self.assertIn("targeted or parameterized scope; target details not stored", tests[0]["summary"])
        self.assertIn("named check", tests[1]["summary"])
        self.assertEqual(
            tests[0]["summary"],
            "passed | stale: Git state changed during verification | "
            "targeted or parameterized scope; target details not stored | pytest",
        )
        self.assertFalse(tests[0]["authoritative"])
        self.assertFalse(tests[1]["authoritative"])
        self.assertFalse(tests[0]["current"])
        self.assertEqual(tests[0]["state_binding"], "git_state_changed")

    def test_handoff_detail_reuses_recent_authoritative_evidence(self) -> None:
        now = datetime.now(timezone.utc)
        row = LocalSession(
            session_id="cached-handoff",
            tool="codex-cli",
            project_path="/repo/cache",
            started_at=now - timedelta(hours=2),
            updated_at=now - timedelta(minutes=2),
        )
        with ui._SUMMARY_CACHE_LOCK:
            ui._SESSION_INDEX.clear()
            ui._HANDOFF_DETAIL_CACHE.clear()
        ui._index_sessions([row])
        with (
            patch.object(ui, "scan_all_events", return_value=[]) as scan,
            patch.object(ui, "safe_runtime_processes", return_value=[]),
            patch.object(ui, "ai_assist_config", return_value={"mode": "off"}),
        ):
            first = ui.build_handoff_detail("cached-handoff", days=7)
            second = ui.build_handoff_detail("cached-handoff", days=7)

        self.assertFalse(first.get("error"))
        self.assertEqual(first["next_brief"], second["next_brief"])
        self.assertEqual(scan.call_count, 1)

    def test_rejected_answer_is_billed_and_not_retried_automatically(self) -> None:
        config = {"mode": "cloud", "max_daily_usd": 5, "provider": "anthropic", "model": "claude-haiku-4-5"}
        rejection = ui.AiAssistRejected(
            "AI Assist returned a generic handoff",
            provider="anthropic", mode="cloud", model="claude-haiku-4-5",
            usage={"input_tokens": 1_000_000, "output_tokens": 0},
        )
        compose = Mock(side_effect=rejection)

        def run(retry_rejected: bool) -> dict[str, object]:
            return ui._run_ai_assist_workflow(
                workflow="fresh_start", config=config, evidence_hash="same-evidence",
                local_text="packet", compose=compose, session_id="s1",
                reason_used="used", reason_cached="cached", retry_rejected=retry_rejected,
            )

        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}):
                first = run(retry_rejected=False)
                automatic_again = run(retry_rejected=False)
                clicked = run(retry_rejected=True)

        self.assertEqual(first["result"]["receipt"]["status"], "rejected")
        self.assertEqual(first["result"]["receipt"]["cost_usd"], 1.0)
        self.assertEqual(automatic_again["result"]["status"], "skipped")
        self.assertEqual(clicked["result"]["receipt"]["status"], "rejected")
        self.assertEqual(compose.call_count, 2)

    def test_identical_concurrent_ai_assist_requests_share_one_model_call(self) -> None:
        entered = threading.Event()
        release = threading.Event()
        compose = Mock()

        def compose_once() -> dict[str, object]:
            entered.set()
            self.assertTrue(release.wait(2), "test did not release the model call")
            return {
                "text": "AI-assisted handoff",
                "mode": "local",
                "provider": "ollama",
                "model": "test-model",
                "input_chars": 6,
                "source_access": "metadata_only",
                "usage": {},
            }

        compose.side_effect = compose_once
        results: list[dict[str, object]] = []
        errors: list[BaseException] = []
        follower_checked_cache = threading.Event()
        cache_get = ui.ai_assist_cache_get

        def observed_cache_get(workflow: str, evidence_hash: str) -> dict[str, object] | None:
            cached = cache_get(workflow, evidence_hash)
            if threading.current_thread().name == "ai-assist-follower":
                if cached is None:
                    follower_checked_cache.set()
            return cached

        def run() -> None:
            try:
                results.append(ui._run_ai_assist_workflow(
                    workflow="fresh_start",
                    config={"mode": "local", "provider": "ollama", "model": "test-model"},
                    evidence_hash="same-concurrent-evidence",
                    local_text="packet",
                    compose=compose,
                    session_id="s1",
                    reason_used="used",
                    reason_cached="cached",
                ))
            except BaseException as exc:  # pragma: no cover - surfaced below
                errors.append(exc)

        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}):
                with patch.object(ui, "ai_assist_cache_get", side_effect=observed_cache_get):
                    with ui._AI_ASSIST_INFLIGHT_LOCK:
                        ui._AI_ASSIST_INFLIGHT.clear()
                    first = threading.Thread(target=run, name="ai-assist-owner")
                    second = threading.Thread(target=run, name="ai-assist-follower")
                    first.start()
                    self.assertTrue(entered.wait(2), "first request never reached the model call")
                    second.start()
                    self.assertTrue(follower_checked_cache.wait(2), "follower never checked the cache")
                    release.set()
                    first.join(3)
                    second.join(3)
                    self.assertFalse(first.is_alive())
                    self.assertFalse(second.is_alive())

        self.assertEqual(errors, [])
        self.assertEqual(compose.call_count, 1)
        self.assertEqual(sorted(item["result"]["status"] for item in results), ["cached", "used"])
        with ui._AI_ASSIST_INFLIGHT_LOCK:
            self.assertEqual(ui._AI_ASSIST_INFLIGHT, {})

    def test_zero_cloud_cap_still_allows_a_free_cache_hit(self) -> None:
        config = {"mode": "cloud", "provider": "openai", "model": "gpt-4o-mini", "max_daily_usd": 1}
        compose = Mock(return_value={
            "text": "Cached AI handoff",
            "mode": "cloud",
            "provider": "openai",
            "model": "gpt-4o-mini",
            "input_chars": 6,
            "source_access": "metadata_only",
            "usage": {"prompt_tokens": 100, "completion_tokens": 20},
        })

        def run(current_config: dict[str, object]) -> dict[str, object]:
            return ui._run_ai_assist_workflow(
                workflow="fresh_start",
                config=current_config,
                evidence_hash="cached-at-zero-cap",
                local_text="packet",
                compose=compose,
                session_id="s1",
                reason_used="used",
                reason_cached="cached",
            )

        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}):
                first = run(config)
                cached = run({**config, "max_daily_usd": 0})

        self.assertEqual(first["result"]["status"], "used")
        self.assertEqual(cached["result"]["status"], "cached")
        self.assertEqual(compose.call_count, 1)

    def test_identical_waiter_recovers_when_the_owner_fails(self) -> None:
        entered = threading.Event()
        release = threading.Event()
        follower_missed_cache = threading.Event()
        results: list[dict[str, object]] = []
        cache_get = ui.ai_assist_cache_get

        def compose_failure() -> dict[str, object]:
            entered.set()
            self.assertTrue(release.wait(2), "test did not release the failed call")
            raise RuntimeError("provider offline")

        compose = Mock(side_effect=compose_failure)

        def observed_cache_get(workflow: str, evidence_hash: str) -> dict[str, object] | None:
            cached = cache_get(workflow, evidence_hash)
            if threading.current_thread().name == "failed-owner-waiter" and cached is None:
                follower_missed_cache.set()
            return cached

        def run() -> None:
            results.append(ui._run_ai_assist_workflow(
                workflow="fresh_start",
                config={"mode": "local", "provider": "ollama", "model": "test-model"},
                evidence_hash="failed-owner-evidence",
                local_text="packet",
                compose=compose,
                session_id="s1",
                reason_used="used",
                reason_cached="cached",
            ))

        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}),
                patch.object(ui, "ai_assist_cache_get", side_effect=observed_cache_get),
            ):
                owner = threading.Thread(target=run, name="failed-owner")
                waiter = threading.Thread(target=run, name="failed-owner-waiter")
                owner.start()
                self.assertTrue(entered.wait(2), "owner never reached the model call")
                waiter.start()
                self.assertTrue(follower_missed_cache.wait(2), "waiter never observed the cache miss")
                release.set()
                owner.join(3)
                waiter.join(3)

        self.assertFalse(owner.is_alive())
        self.assertFalse(waiter.is_alive())
        self.assertEqual(compose.call_count, 1)
        self.assertEqual(sorted(item["result"]["status"] for item in results), ["failed", "skipped"])
        with ui._AI_ASSIST_INFLIGHT_LOCK:
            self.assertEqual(ui._AI_ASSIST_INFLIGHT, {})

    def test_different_cloud_requests_cannot_race_the_spend_threshold(self) -> None:
        entered = threading.Event()
        release = threading.Event()
        errors: list[BaseException] = []
        owner_result: list[dict[str, object]] = []
        config = {"mode": "cloud", "provider": "openai", "model": "gpt-4o-mini", "max_daily_usd": 0.10}

        def compose_once() -> dict[str, object]:
            entered.set()
            self.assertTrue(release.wait(2), "test did not release the cloud call")
            return {
                "text": "Cloud answer",
                "mode": "cloud",
                "provider": "openai",
                "model": "gpt-4o-mini",
                "input_chars": 6,
                "source_access": "metadata_only",
                "usage": {"prompt_tokens": 1_000_000, "completion_tokens": 0},
            }

        compose = Mock(side_effect=compose_once)

        def run_owner() -> None:
            try:
                owner_result.append(ui._run_ai_assist_workflow(
                    workflow="fresh_start", config=config, evidence_hash="owner-evidence",
                    local_text="packet", compose=compose, session_id="owner",
                    reason_used="used", reason_cached="cached",
                ))
            except BaseException as exc:  # pragma: no cover - surfaced below
                errors.append(exc)

        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}):
                owner = threading.Thread(target=run_owner)
                owner.start()
                self.assertTrue(entered.wait(2), "owner never reached the cloud call")
                competing = ui._run_ai_assist_workflow(
                    workflow="fresh_start", config=config, evidence_hash="different-evidence",
                    local_text="packet", compose=compose, session_id="competitor",
                    reason_used="used", reason_cached="cached",
                )
                release.set()
                owner.join(3)
                runs = recent_ai_assist_runs(limit=5)

        self.assertEqual(errors, [])
        self.assertFalse(owner.is_alive())
        self.assertEqual(owner_result[0]["result"]["status"], "used")
        self.assertEqual(competing["result"]["status"], "skipped")
        self.assertIn("already running", competing["result"]["reason"])
        self.assertEqual(compose.call_count, 1)
        self.assertEqual(sum(1 for item in runs if item["status"] == "used" and not item["cache_hit"]), 1)

    def test_handoff_detail_cache_misses_after_a_commit_or_edit(self) -> None:
        # A commit changes the Git evidence without touching the session log;
        # reusing the cached capsule would hand the model pre-commit evidence.
        now = datetime.now(timezone.utc)
        row = LocalSession(
            session_id="cached-handoff-git",
            tool="codex-cli",
            project_path="/repo/cache",
            started_at=now - timedelta(hours=2),
            updated_at=now - timedelta(minutes=2),
        )
        with ui._SUMMARY_CACHE_LOCK:
            ui._SESSION_INDEX.clear()
            ui._HANDOFF_DETAIL_CACHE.clear()
        ui._index_sessions([row])
        with (
            patch.object(ui, "scan_all_events", return_value=[]) as scan,
            patch.object(ui, "safe_runtime_processes", return_value=[]),
            patch.object(ui, "ai_assist_config", return_value={"mode": "off"}),
            patch.object(ui, "repo_state_fingerprint", side_effect=["head-a", "head-a", "head-b"]),
        ):
            first = ui.build_handoff_detail("cached-handoff-git", days=7)
            second = ui.build_handoff_detail("cached-handoff-git", days=7)
            changed = ui.build_handoff_detail("cached-handoff-git", days=7)

        self.assertEqual(scan.call_count, 2)
        self.assertEqual(first["fresh_start_evidence_id"], second["fresh_start_evidence_id"])
        self.assertNotEqual(first["fresh_start_evidence_id"], changed["fresh_start_evidence_id"])

    def test_fresh_start_context_quality_has_one_definition(self) -> None:
        # The drawer chip, the first-paint shell, and the model packet must agree.
        prompt = {"prompt": "Fix the gate"}
        cases = [
            ({}, "metadata_only", False),
            ({"objective": "  "}, "metadata_only", False),
            ({"include_prompt_excerpt": True, "costliest_prompt": None}, "metadata_only", False),
            ({"objective": "Ship it"}, "partial", True),
            ({"include_prompt_excerpt": True, "costliest_prompt": prompt}, "metadata_only", False),
            ({"objective": "Ship it", "include_prompt_excerpt": True, "costliest_prompt": prompt}, "strong", True),
        ]
        for capsule, level, known in cases:
            with self.subTest(capsule=capsule):
                quality = ui._fresh_start_context_quality(capsule)
                self.assertEqual(quality["level"], level)
                self.assertEqual(quality["objective_known"], known)

    def test_ai_assisted_handoff_composes_paste_ready_brief_and_receipt(self) -> None:
        now = datetime.now(timezone.utc)
        row = LocalSession(
            session_id="ai-brief",
            tool="codex-cli",
            project_path="/repo/ai",
            started_at=now - timedelta(hours=2),
            updated_at=now - timedelta(minutes=5),
            tokens_in=160_000,
            tokens_out=10_000,
            cost_usd=0.9,
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with ui._SUMMARY_CACHE_LOCK:
                ui._SESSION_INDEX.clear()
                ui._SUMMARY_CACHE.clear()
            ui._index_sessions([row])
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}),
                patch.object(ui, "scan_all_events", return_value=[]),
                patch.object(ui, "safe_runtime_processes", return_value=[]),
                patch.object(ui, "ai_assist_config", return_value={
                    "mode": "cloud",
                    "provider": "openai",
                    "max_daily_usd": 0.25,
                    "source_access": "metadata_only",
                    "enabled_workflows": ["fresh_start"],
                    "api_keys": {"openai": "sk-secret"},
                }),
                patch.object(ui, "improve_fresh_start_brief", return_value={
                    "status": "used",
                    "mode": "cloud",
                    "provider": "openai",
                    "model": "gpt-test",
                    "input_chars": 1200,
                    "output_chars": 240,
                    "source_access": "metadata_only",
                    "text": "\n".join([
                        "AIWatcher AI-assisted Fresh Start brief",
                        "",
                        "Goal",
                        "- Validate Fresh Start.",
                        "",
                        "What appears done",
                        "- AI Assist settings are configured.",
                        "",
                        "Next ask",
                        "- Inspect only the handoff flow and verify the smallest checkpoint.",
                    ]),
                    "structured": {
                        "next_ask": "Inspect only the handoff flow and verify the smallest checkpoint.",
                    },
                    "usage": {"prompt_tokens": 300, "completion_tokens": 80, "raw": "ignored"},
                }) as improve,
            ):
                first_capsule = ui.build_ai_assisted_handoff_detail(
                    "ai-brief",
                    days=7,
                    target="codex",
                    include_prompt_excerpt=True,
                )
                capsule = ui.build_ai_assisted_handoff_detail(
                    "ai-brief",
                    days=7,
                    target="codex",
                    include_prompt_excerpt=True,
                )
                runs = recent_ai_assist_runs()

        self.assertEqual(first_capsule["ai_assist_result"]["status"], "used")
        self.assertEqual(capsule["ai_assist_result"]["status"], "cached")
        self.assertEqual(improve.call_count, 1)
        self.assertIn("AIWatcher AI-assisted Fresh Start brief", capsule["next_brief"])
        self.assertIn("Goal", capsule["next_brief"])
        self.assertIn("AI Assist receipt", capsule["next_brief"])
        self.assertIn("local_next_brief", capsule)
        self.assertFalse(capsule["include_prompt_excerpt"])
        self.assertTrue(capsule["ai_assist_prompt_excerpt_requested"])
        self.assertFalse(capsule["ai_assist_prompt_excerpt_included"])
        self.assertIn("observations are timestamped snapshots; candidate associations", capsule["next_brief"])
        self.assertEqual(runs[0]["workflow"], "fresh_start")
        self.assertEqual(runs[0]["status"], "used")
        self.assertTrue(runs[0]["cache_hit"])
        self.assertEqual(runs[1]["status"], "used")
        self.assertFalse(runs[1]["cache_hit"])
        self.assertEqual(runs[1]["usage"]["prompt_tokens"], 300)
        self.assertNotIn("sk-secret", json.dumps(runs))

    def test_invalid_handoff_type_falls_back_to_the_default(self) -> None:
        options = ui._handoff_options_from_query({"type": ["bad"]}, default_type="product")

        self.assertEqual(options["handoff_type"], "product")

    def test_session_summary_uses_cached_index_without_event_scan(self) -> None:
        now = datetime.now(timezone.utc)
        row = LocalSession(
            session_id="summary-fast",
            tool="codex-cli",
            project_path="/repo/fast",
            started_at=now - timedelta(hours=1),
            updated_at=now - timedelta(minutes=3),
            tokens_in=60_000,
            tokens_out=3_000,
            agent_calls=12,
            tool_calls=5,
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with ui._SUMMARY_CACHE_LOCK:
                ui._SESSION_INDEX.clear()
                ui._SUMMARY_CACHE.clear()
            ui._index_sessions([row])
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}),
                patch.object(ui, "_read_summary_disk_cache", return_value=None),
                patch.object(ui, "rows_for_window", side_effect=AssertionError("slow session scan should not run")),
                patch.object(ui, "scan_all_events", side_effect=AssertionError("event scan should not run")),
                patch.object(ui, "safe_runtime_processes", return_value=[]),
            ):
                summary = ui.build_session_summary("summary-fast", days=7)

        self.assertEqual(summary["session_id"], "summary-fast")
        self.assertTrue(summary["summary_only"])
        self.assertEqual(summary["detail_status"], "loading")
        self.assertIn("runtime_attachment", summary)

    def test_recent_log_does_not_claim_live_chat_attachment(self) -> None:
        now = datetime.now(timezone.utc)
        row = LocalSession(
            session_id="recent-log",
            tool="codex-cli",
            project_path="/repo/fast",
            source_path="/Users/test/.codex/sessions/recent-log.jsonl",
            started_at=now - timedelta(minutes=10),
            updated_at=now - timedelta(minutes=2),
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with ui._SUMMARY_CACHE_LOCK:
                ui._SESSION_INDEX.clear()
                ui._SUMMARY_CACHE.clear()
            ui._index_sessions([row])
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}),
                patch.object(ui, "_read_summary_disk_cache", return_value=None),
                patch.object(ui, "scan_all_events", return_value=[]),
                patch.object(ui, "safe_runtime_processes", return_value=[]),
                patch("aiwatcher_cli.runtime_attachment.sys.platform", "darwin"),
                patch("aiwatcher_cli.runtime_attachment.shutil.which", return_value=None),
            ):
                detail = ui.build_session_detail("recent-log", days=7)
                capsule = ui.build_handoff_detail("recent-log", days=7)

        self.assertEqual(detail["state"]["label"], "Active log")
        self.assertEqual(detail["runtime_attachment"]["action_label"], "Open workspace")
        self.assertEqual(detail["runtime_attachment"]["identity_label"], "Likely workspace")
        self.assertFalse(detail["runtime_attachment"]["exact_return_available"])
        self.assertEqual(detail["runtime_attachment"]["exact_return_label"], "Workspace only")
        self.assertIn("Exact AI chat return is not available", detail["runtime_attachment"]["reason"])
        self.assertEqual(capsule["source_path"], "/Users/test/.codex/sessions/recent-log.jsonl")
        self.assertEqual(capsule["runtime_attachment"]["exact_return_label"], "Workspace only")
        self.assertEqual(capsule["runtime_attachment"]["identity_label"], "Likely workspace")
        self.assertNotIn("/Users/test/.codex/sessions/recent-log.jsonl", capsule["next_brief"])

    def test_context_health_groups_duplicate_project_sessions(self) -> None:
        now = datetime.now(timezone.utc)
        rows = [
            LocalSession(session_id="s1", tool="codex-cli", project_path="/repo/app", updated_at=now),
            LocalSession(session_id="s2", tool="codex-cli", project_path="/repo/app", updated_at=now - timedelta(minutes=2)),
            LocalSession(session_id="s3", tool="claude-code", project_path="/repo/docs", updated_at=now - timedelta(minutes=3)),
        ]

        def _health(
            session_id: str,
            project_path: str,
            latest_tokens: int,
            *,
            tool: str = "codex-cli",
            severity: str = "critical",
            hours: float = 1.0,
        ) -> ui.ContextHealth:
            return ui.ContextHealth(
                session_id=session_id,
                tool=tool,
                project_path=project_path,
                age_hours=hours,
                age_days=hours / 24,
                event_count=4,
                total_input_tokens=latest_tokens * 2,
                total_output_tokens=1_000,
                latest_turn_tokens=latest_tokens,
                peak_turn_tokens=latest_tokens,
                avg_turn_tokens=latest_tokens,
                growth_rate=1_000,
                bloat_ratio=0.98,
                efficiency_pct=2.0,
                bloat_measurable=True,
                replayed_cost_usd=0.25,
                analyzed_cost_usd=0.5,
                latest_turn_replayed_tokens=int(latest_tokens * 0.98),
                is_stale=False,
                is_critical_stale=False,
                model="gpt-5-codex",
                context_window=400_000,
                is_context_critical=False,
                is_high_bloat=True,
                is_extreme_bloat=True,
                severity=severity,
                recommendations=["Start a fresh session before continuing."],
            )

        health_rows = [
            _health("s1", "/repo/app", 200_000, hours=2),
            _health("s2", "/repo/app", 150_000, hours=1),
            _health("s3", "/repo/docs", 100_000, tool="claude-code", hours=1),
        ]
        # identity_label and return_label are derived from _workspace_mode, which
        # answers "can AIWatcher open this workspace" from the host it runs on:
        # true if the Cursor or VS Code launcher is on PATH, and true on macOS
        # regardless. Left to the environment, this test asserted "Likely
        # workspace"/"Workspace only" and so passed on macOS CI and on any
        # machine with `code` installed, while failing on Linux and Windows.
        # The workspace answer is pinned so the assertions below are about the
        # card carrying the attachment's labels, which is what this test is for.
        from aiwatcher_cli import runtime_attachment

        with patch.object(ui, "analyze_all_sessions", return_value=health_rows),                 patch.object(runtime_attachment, "_workspace_mode",
                             return_value=("vscode", "Open the project in VS Code.", True)):
            cards = ui._context_health_cards(rows, [])

        self.assertEqual(len(cards), 2)
        app_card = next(card for card in cards if card["project"] == "/repo/app")
        self.assertEqual(app_card["session_id"], "s1")
        self.assertEqual(app_card["session_short"], "s1")
        self.assertEqual(app_card["session_count"], 2)
        self.assertEqual(app_card["critical_sessions"], 2)
        # s1 and s2 were both updated in the last few minutes, so the card is the
        # live one and the claim is scoped to live sources.
        self.assertIn("highest-pressure live source", app_card["context_summary"])
        self.assertIn("fresh session", app_card["intent_summary"])
        self.assertIn("Likely workspace", app_card["identity_label"])
        self.assertIn("Workspace only", app_card["return_label"])
        self.assertIn("2 sessions need attention", app_card["group_note"])
        self.assertEqual(len(app_card["related_sessions"]), 2)

    def test_context_health_preserves_quieted_projects_as_evidence(self) -> None:
        now = datetime.now(timezone.utc)
        rows = [
            LocalSession(session_id="quiet", tool="codex-cli", project_path="/repo/quiet", updated_at=now),
            LocalSession(session_id="ready", tool="codex-cli", project_path="/repo/ready", updated_at=now),
        ]

        def _health(session_id: str, project_path: str, severity: str = "critical") -> ui.ContextHealth:
            return ui.ContextHealth(
                session_id=session_id,
                tool="codex-cli",
                project_path=project_path,
                age_hours=1,
                age_days=1 / 24,
                event_count=4,
                total_input_tokens=400_000,
                total_output_tokens=1_000,
                latest_turn_tokens=200_000,
                peak_turn_tokens=200_000,
                avg_turn_tokens=200_000,
                growth_rate=1_000,
                bloat_ratio=0.98,
                efficiency_pct=2.0,
                bloat_measurable=True,
                replayed_cost_usd=0.25,
                analyzed_cost_usd=0.5,
                latest_turn_replayed_tokens=196_000,
                is_stale=False,
                is_critical_stale=False,
                model="gpt-5-codex",
                context_window=400_000,
                is_context_critical=False,
                is_high_bloat=True,
                is_extreme_bloat=True,
                severity=severity,
                recommendations=["Start a fresh session before continuing."],
            )

        with (
            patch.object(ui, "analyze_all_sessions", return_value=[
                _health("quiet", "/repo/quiet", "healthy"),
                _health("ready", "/repo/ready"),
            ]),
            patch.object(
                ui,
                "companion_skip_active",
                side_effect=lambda key: key == "control_recommended_project:/repo/quiet",
            ),
        ):
            cards = ui._context_health_cards(rows, [])

        self.assertEqual({card["project_full"] for card in cards}, {"/repo/ready", "/repo/quiet"})
        quiet_card = next(card for card in cards if card["project_full"] == "/repo/quiet")
        ready_card = next(card for card in cards if card["project_full"] == "/repo/ready")
        self.assertTrue(quiet_card["fresh_start_quiet"])
        self.assertFalse(quiet_card["actionable"])
        self.assertFalse(ready_card["fresh_start_quiet"])
        self.assertTrue(ready_card["actionable"])

    def test_session_detail_degrades_when_state_snapshot_read_fails(self) -> None:
        now = datetime.now(timezone.utc)
        row = LocalSession(
            session_id="recent",
            tool="claude-code",
            project_path="/repo",
            started_at=now - timedelta(hours=2),
            updated_at=now - timedelta(hours=1),
            tokens_in=100,
            tokens_out=50,
            cost_usd=0.4,
        )
        with (
            patch.object(ui, "rows_for_window", return_value=[row]),
            patch.object(ui, "scan_all_events", return_value=[]),
            patch.object(ui, "evidence_snapshots_for_sessions", side_effect=OSError("locked")),
            patch.object(ui, "get_outcome", side_effect=OSError("locked")),
        ):
            detail = ui.build_session_detail("recent", days=7)

        self.assertEqual(detail["session_id"], "recent")
        self.assertEqual(detail["project"], "/repo")
        self.assertIsNone(detail["outcome"])

    def test_receipt_combines_prediction_observation_and_outcome(self) -> None:
        now = datetime.now(timezone.utc)
        session = LocalSession(
            session_id="result-1",
            tool="claude-code",
            project_path="/repo",
            started_at=now - timedelta(minutes=1),
            updated_at=now,
            tokens_in=1_000,
            tokens_out=200,
            cost_usd=0.03,
            agent_calls=2,
            tool_calls=1,
        )
        intervention = {
            "id": "intervention-1",
            "created_at": now.isoformat(),
            "tool": "claude",
            "cwd": "/repo",
            "risk": "high",
            "score": 8,
            "selected_risk": "low",
            "selected_score": 2,
            "risk_points_reduced": 6,
            "decision": "brief_accepted",
            "session_id": "result-1",
            "predicted_impact": {
                "available": True,
                "confidence": "medium",
                "basis": "10 comparable sessions",
                "original": {
                    "tokens": [5_000, 7_000],
                    "model_calls": [8, 12],
                    "tool_calls": [5, 9],
                    "api_value_usd": [0.1, 0.2],
                },
                "savings": {
                    "tokens": [3_000, 5_000],
                    "model_calls": [4, 8],
                    "tool_calls": [2, 6],
                    "api_value_usd": [0.05, 0.12],
                },
            },
        }
        receipts = ui._build_intervention_receipts(
            [intervention], [session], {"result-1": {"outcome": "useful"}}
        )

        receipt = receipts[0]
        self.assertEqual(receipt["risk_points_reduced"], 6)
        self.assertEqual(receipt["actual"]["tokens"], 1_200)
        self.assertEqual(receipt["outcome"], "useful")
        self.assertEqual(set(receipt["inferred"]), {"label", "disclaimer"})
        self.assertEqual(receipt["inferred"]["label"], "No causal savings claimed")

    def test_receipt_uses_post_intervention_events_for_existing_thread(self) -> None:
        now = datetime.now(timezone.utc)
        session = LocalSession(
            session_id="existing-thread",
            tool="claude-code",
            project_path="/repo",
            started_at=now - timedelta(days=3),
            updated_at=now + timedelta(seconds=10),
            tokens_in=900_000,
            tokens_out=20_000,
            agent_calls=500,
        )
        intervention = {
            "id": "intervention-existing",
            "created_at": now.isoformat(),
            "tool": "claude",
            "cwd": "/repo",
            "risk": "high",
            "score": 8,
            "decision": "brief_accepted",
            "session_id": "existing-thread",
        }
        events = [
            LocalEvent(
                event_id="event-1",
                session_id="existing-thread",
                tool="claude-code",
                event_type="assistant",
                timestamp=now + timedelta(seconds=5),
                tokens_in=1_200,
                tokens_out=300,
            )
        ]

        receipt = ui._build_intervention_receipts(
            [intervention], [session], {}, events
        )[0]

        self.assertTrue(receipt["actual"]["reliable"])
        self.assertEqual(receipt["actual"]["tokens"], 1_500)

    def test_blocked_receipt_does_not_claim_a_resulting_session(self) -> None:
        now = datetime.now(timezone.utc)
        blocked_session = LocalSession(
            session_id="session-after-block",
            tool="claude-code",
            project_path="/repo",
            started_at=now,
            updated_at=now,
        )
        receipts = ui._build_intervention_receipts([{
            "id": "blocked-1",
            "created_at": now.isoformat(),
            "tool": "claude",
            "cwd": "/repo",
            "decision": "blocked",
            "risk": "high",
            "score": 8,
            "session_id": blocked_session.session_id,
        }], [blocked_session], {}, [])

        self.assertEqual(receipts[0]["session_status"], "No session expected")
        self.assertIsNone(receipts[0]["session_id"])
        self.assertIsNone(receipts[0]["actual"])

    def test_cumulative_codex_totals_do_not_create_false_context_insight(self) -> None:
        now = datetime.now(timezone.utc)
        cumulative = LocalSession(
            session_id="codex-cumulative",
            tool="codex-cli",
            project_path="/repo",
            started_at=now - timedelta(hours=1),
            updated_at=now,
            model="gpt-5.5",
            tokens_in=500_000_000,
            agent_calls=500,
            notes=["tokens_used is Codex's cumulative thread total"],
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}),
                patch.object(ui, "scan_all", return_value=[cumulative]),
                patch.object(ui, "discover_tools", return_value={}),
            ):
                summary = ui.build_summary(1)

        titles = {item["title"] for item in summary["insights"]}
        self.assertNotIn("Large-context session", titles)
        self.assertNotIn("Possible iterative loop", titles)
        self.assertEqual(
            summary["totals"]["tokens_scope_label"],
            "Cumulative thread totals; not bounded to this window",
        )
        with patch.object(ui, "rows_for_window", return_value=[cumulative]):
            detail = ui.build_project_detail("/repo", days=1)
        self.assertEqual(
            detail["totals"]["tokens_scope_label"],
            "Cumulative thread totals; not bounded to this window",
        )
        self.assertEqual(detail["health"]["status"], "limited")
        self.assertEqual(detail["health"]["label"], "Cumulative totals only")


class WeeklyDigestTests(unittest.TestCase):
    def _session(self, session_id: str, *, cost_usd: float = 1.0, hours_ago: int = 1) -> LocalSession:
        now = datetime.now(timezone.utc)
        return LocalSession(
            session_id=session_id,
            tool="claude-code",
            project_path="/repo",
            started_at=now - timedelta(hours=hours_ago, minutes=5),
            updated_at=now - timedelta(hours=hours_ago),
            cost_usd=cost_usd,
        )

    def test_digest_outcome_breakdown_uses_window_scoped_sessions(self) -> None:
        rows = [self._session("useful-1"), self._session("rework-1")]
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}),
                patch.object(ui, "scan_all", return_value=rows),
                patch.object(ui, "scan_all_events", return_value=[]),
                patch.object(ui, "evidence_for_sessions", return_value={}),
                patch.object(ui, "survival_by_session", return_value={}),
            ):
                record_outcome("useful-1", "useful")
                record_outcome("rework-1", "rework")
                digest = ui.build_weekly_digest(7)

        self.assertEqual(digest["outcomes"]["useful"], 1)
        self.assertEqual(digest["outcomes"]["rework"], 1)
        self.assertEqual(digest["outcomes"]["abandoned"], 0)

    def test_digest_picks_highest_cost_useful_session(self) -> None:
        rows = [
            self._session("cheap", cost_usd=1.0),
            self._session("expensive", cost_usd=9.0),
            self._session("not-useful", cost_usd=99.0),
        ]
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}),
                patch.object(ui, "scan_all", return_value=rows),
                patch.object(ui, "scan_all_events", return_value=[]),
                patch.object(ui, "evidence_for_sessions", return_value={}),
                patch.object(ui, "survival_by_session", return_value={}),
            ):
                record_outcome("cheap", "useful")
                record_outcome("expensive", "useful")
                record_outcome("not-useful", "rework")
                digest = ui.build_weekly_digest(7)

        self.assertEqual(digest["highest_cost_useful_session"]["api_value_label"], "$9.00")

    def test_digest_surfaces_loop_and_velocity_candidates(self) -> None:
        rows = [self._session("s1")]
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}),
                patch.object(ui, "scan_all", return_value=rows),
                patch.object(ui, "scan_all_events", return_value=[]),
                patch.object(ui, "evidence_for_sessions", return_value={}),
                patch.object(ui, "survival_by_session", return_value={}),
                patch.object(ui, "_loop_signal", return_value={"diagnosis": "Possible loop: identical content repeated 4x."}),
                patch.object(ui, "_velocity_signal", return_value={"ratio": 3.2}),
            ):
                digest = ui.build_weekly_digest(7)

        self.assertEqual(len(digest["loop_candidates"]), 1)
        self.assertIn("identical content", digest["loop_candidates"][0]["diagnosis"])
        self.assertEqual(len(digest["velocity_candidates"]), 1)
        self.assertEqual(digest["velocity_candidates"][0]["ratio_label"], "3.2x baseline pace")

    def test_digest_counts_gates_fired_and_blocked_within_window(self) -> None:
        rows: list[LocalSession] = []
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}),
                patch.object(ui, "scan_all", return_value=rows),
                patch.object(ui, "scan_all_events", return_value=[]),
                patch.object(ui, "evidence_for_sessions", return_value={}),
                patch.object(ui, "survival_by_session", return_value={}),
            ):
                record_command_decision(tool="claude", command="rm -rf /", pattern_id="rm_rf", reason="destructive", decision="block")
                record_command_decision(tool="claude", command="git push -f", pattern_id="git_push_force", reason="force push", decision="allow_once")
                digest = ui.build_weekly_digest(7)

        self.assertEqual(digest["command_gate"]["gates_fired"], 2)
        self.assertEqual(digest["command_gate"]["commands_blocked"], 1)

    def test_digest_prompt_gate_counts_flagged_and_modified(self) -> None:
        rows: list[LocalSession] = []

        def _intervention(decision: str) -> None:
            record_intervention(
                tool="claude", cwd="/repo", risk="high", score=8, findings=["Broad scope"],
                original_prompt="delete everything", suggested_prompt="inspect first",
                decision=decision, selected_prompt="inspect first",
            )

        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}),
                patch.object(ui, "scan_all", return_value=rows),
                patch.object(ui, "scan_all_events", return_value=[]),
                patch.object(ui, "evidence_for_sessions", return_value={}),
                patch.object(ui, "survival_by_session", return_value={}),
            ):
                _intervention("brief_accepted")
                _intervention("brief_edited")
                _intervention("auto_brief_headless")
                _intervention("context_added")
                _intervention("allowed_original")
                _intervention("cancelled")
                _intervention("blocked")
                digest = ui.build_weekly_digest(7)

        self.assertEqual(digest["prompt_gate"]["flagged"], 7)
        self.assertEqual(digest["prompt_gate"]["modified"], 4)

    def test_digest_top_sessions_lists_costliest_regardless_of_outcome(self) -> None:
        rows = [
            self._session("cheap", cost_usd=1.0),
            self._session("expensive-unmarked", cost_usd=50.0),
            self._session("useful", cost_usd=9.0),
        ]
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}),
                patch.object(ui, "scan_all", return_value=rows),
                patch.object(ui, "scan_all_events", return_value=[]),
                patch.object(ui, "evidence_for_sessions", return_value={}),
                patch.object(ui, "survival_by_session", return_value={}),
            ):
                record_outcome("useful", "useful")
                digest = ui.build_weekly_digest(7)

        top = digest["top_sessions"]
        self.assertEqual([s["api_value_label"] for s in top], ["$50.00", "$9.00", "$1.00"])
        self.assertEqual(top[0]["outcome"], None)
        self.assertEqual(top[1]["outcome"], "useful")
        self.assertEqual(top[0]["session_id"], "expensive-unmarked")
        self.assertTrue(all(s["session_id"] for s in top), "top_sessions must carry session_id for UI drill-down links")
        # The list is capped at DIGEST_CANDIDATE_LIMIT, so without a share the reader
        # cannot tell a top five worth most of the window from one worth a tenth of it.
        self.assertEqual([s["share_pct"] for s in top], [83.3, 15.0, 1.7])
        self.assertEqual(digest["top_sessions_share_pct"], 100.0)
        self.assertEqual(digest["top_sessions_window_total_label"], "$60.00")

    def test_digest_top_session_shares_are_none_when_window_has_no_priced_spend(self) -> None:
        """A plan-only window is "not measurable here", which is not a claim of 0%."""
        rows = [self._session("plan-only", cost_usd=0.0)]
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}),
                patch.object(ui, "scan_all", return_value=rows),
                patch.object(ui, "scan_all_events", return_value=[]),
                patch.object(ui, "evidence_for_sessions", return_value={}),
                patch.object(ui, "survival_by_session", return_value={}),
            ):
                digest = ui.build_weekly_digest(7)

        self.assertIsNone(digest["top_sessions"][0]["share_pct"])
        self.assertIsNone(digest["top_sessions_share_pct"])

    def test_digest_recommendation_prioritizes_blocked_commands(self) -> None:
        rows = [self._session("s1")]
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}),
                patch.object(ui, "scan_all", return_value=rows),
                patch.object(ui, "scan_all_events", return_value=[]),
                patch.object(ui, "evidence_for_sessions", return_value={}),
                patch.object(ui, "survival_by_session", return_value={}),
                patch.object(ui, "_loop_signal", return_value={"diagnosis": "Possible loop: identical content repeated 4x."}),
            ):
                record_command_decision(tool="claude", command="rm -rf /", pattern_id="rm_rf", reason="destructive", decision="block")
                digest = ui.build_weekly_digest(7)

        self.assertIn("blocked", digest["recommendation"])
        self.assertIn("hook-status", digest["recommendation"])

    def test_digest_recommendation_falls_back_to_healthy_with_no_signals(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}),
                patch.object(ui, "scan_all", return_value=[]),
                patch.object(ui, "scan_all_events", return_value=[]),
                patch.object(ui, "evidence_for_sessions", return_value={}),
                patch.object(ui, "survival_by_session", return_value={}),
            ):
                digest = ui.build_weekly_digest(7)

        self.assertIn("healthy", digest["recommendation"])

    def test_build_report_includes_digest(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}),
                patch.object(ui, "scan_all", return_value=[]),
                patch.object(ui, "scan_all_events", return_value=[]),
                patch.object(ui, "evidence_for_sessions", return_value={}),
                patch.object(ui, "survival_by_session", return_value={}),
            ):
                report = ui.build_report(7)

        self.assertIn("digest", report)
        self.assertIn("recommendation", report["digest"])


class SessionSearchTests(unittest.TestCase):
    """S-27 UI surface: build_session_search() must delegate matching to
    cli.filter_sessions() rather than re-implementing it (issue #34)."""

    def _session(self, session_id: str, *, project_path: str = "/repo", cost_usd: float = 1.0, hours_ago: int = 1) -> LocalSession:
        now = datetime.now(timezone.utc)
        return LocalSession(
            session_id=session_id,
            tool="claude-code",
            project_path=project_path,
            started_at=now - timedelta(hours=hours_ago, minutes=5),
            updated_at=now - timedelta(hours=hours_ago),
            cost_usd=cost_usd,
        )

    def test_session_rows_preserve_cumulative_token_provenance(self) -> None:
        cumulative = self._session("codex-thread")
        cumulative.tool = "codex-cli"
        cumulative.tokens_in = 403_800_000
        cumulative.notes = ["tokens_used is Codex's cumulative thread total"]
        session = self._session("claude-session")
        session.tokens_in = 12_000

        cumulative_json = ui._session_row_json(cumulative, {}, {})
        session_json = ui._session_row_json(session, {}, {})

        self.assertEqual(cumulative_json["tokens_scope"], "cumulative_thread")
        self.assertEqual(cumulative_json["tokens_scope_label"], "Cumulative thread total")
        self.assertEqual(session_json["tokens_scope"], "session")
        self.assertEqual(session_json["tokens_scope_label"], "Session total")

    def test_session_search_filters_by_text_and_outcome(self) -> None:
        rows = [
            self._session("s1", project_path="/repo/alpha"),
            self._session("s2", project_path="/repo/alpha"),
        ]
        with tempfile.TemporaryDirectory() as temp_dir:
            state_file = os.path.join(temp_dir, "state.json")
            with (
                patch.dict(os.environ, {"AIWATCHER_STATE_FILE": state_file}),
                patch.object(ui, "_cached_session_rows", return_value=rows),
                patch.object(ui, "evidence_for_sessions", return_value={}),
                patch.object(ui, "survival_by_session", return_value={}),
            ):
                record_outcome("s1", "useful")
                result = ui.build_session_search(30, search="alpha", outcome="useful")

        self.assertEqual(result["total_matched"], 1)
        self.assertEqual(result["sessions"][0]["session_id"], "s1")
        self.assertEqual(result["query"], {"search": "alpha", "outcome": "useful", "evidence": "", "state": ""})

    def test_session_search_no_match_returns_empty_list(self) -> None:
        rows = [self._session("s1", project_path="/repo/alpha")]
        with (
            tempfile.TemporaryDirectory() as temp_dir,
            patch.dict(os.environ, {"AIWATCHER_STATE_FILE": os.path.join(temp_dir, "state.json")}),
            patch.object(ui, "_cached_session_rows", return_value=rows),
            patch.object(ui, "evidence_for_sessions", return_value={}),
            patch.object(ui, "survival_by_session", return_value={}),
            patch("aiwatcher_cli.cli.evidence_for_sessions", return_value={}),
        ):
            result = ui.build_session_search(30, search="nonexistent-project-xyz")

        self.assertEqual(result["total_matched"], 0)
        self.assertEqual(result["sessions"], [])

    def test_session_search_result_carries_session_id_for_drilldown(self) -> None:
        rows = [self._session("s1")]
        with (
            tempfile.TemporaryDirectory() as temp_dir,
            patch.dict(os.environ, {"AIWATCHER_STATE_FILE": os.path.join(temp_dir, "state.json")}),
            patch.object(ui, "_cached_session_rows", return_value=rows),
            patch.object(ui, "evidence_for_sessions", return_value={}),
            patch.object(ui, "survival_by_session", return_value={}),
        ):
            result = ui.build_session_search(30)

        self.assertEqual(result["sessions"][0]["session_id"], "s1")
        self.assertIn("api_value", result["sessions"][0])
        self.assertEqual(result["sessions"][0]["state"]["status"], "recent")
        self.assertTrue(result["sessions"][0]["actions"])

    def test_session_search_filters_by_actionable_session_state(self) -> None:
        rows = [
            self._session("active", project_path="/repo/active", hours_ago=0),
            self._session("stale", project_path="/repo/stale", hours_ago=24 * 8),
        ]
        with (
            tempfile.TemporaryDirectory() as temp_dir,
            patch.dict(os.environ, {"AIWATCHER_STATE_FILE": os.path.join(temp_dir, "state.json")}),
            patch.object(ui, "_cached_session_rows", return_value=rows),
            patch.object(ui, "evidence_for_sessions", return_value={}),
            patch.object(ui, "survival_by_session", return_value={}),
        ):
            active = ui.build_session_search(30, state_filter="active_recent")
            history = ui.build_session_search(30, state_filter="history")

        self.assertEqual([row["session_id"] for row in active["sessions"]], ["active"])
        self.assertEqual([row["session_id"] for row in history["sessions"]], ["stale"])

    def test_session_search_skips_evidence_lookup_without_evidence_filter(self) -> None:
        # evidence_for_sessions() shells out to git per session with no cache --
        # it's the dominant cost of a search request, so it must only run when
        # the caller actually filters by evidence. Regression test for a bug
        # where every search unconditionally paid this cost (multi-second lag
        # on every keystroke, even a plain outcome filter or no filter at all).
        rows = [self._session("s1"), self._session("s2")]
        with (
            tempfile.TemporaryDirectory() as temp_dir,
            patch.dict(os.environ, {"AIWATCHER_STATE_FILE": os.path.join(temp_dir, "state.json")}),
            patch.object(ui, "_cached_session_rows", return_value=rows),
            patch.object(ui, "evidence_for_sessions") as mock_evidence,
        ):
            ui.build_session_search(30)
            ui.build_session_search(30, outcome="useful")

        mock_evidence.assert_not_called()

    def test_session_search_evidence_filter_labels_results_without_recomputing(self) -> None:
        rows = [self._session("s1")]
        with (
            tempfile.TemporaryDirectory() as temp_dir,
            patch.dict(os.environ, {"AIWATCHER_STATE_FILE": os.path.join(temp_dir, "state.json")}),
            patch.object(ui, "_cached_session_rows", return_value=rows),
            patch.object(ui, "evidence_for_sessions") as mock_evidence,
            patch("aiwatcher_cli.cli.evidence_for_sessions", return_value={"s1": SimpleNamespace(inferred_outcome="needs_review")}),
        ):
            result = ui.build_session_search(30, evidence="needs_review")

        # filter_sessions() already computed this internally to filter -- build_session_search()
        # must label results from the `evidence` param directly, not call evidence_for_sessions again.
        mock_evidence.assert_not_called()
        self.assertEqual(result["sessions"][0]["inferred_outcome"], "needs_review")


class CompanionNotificationClarityTests(unittest.TestCase):
    """One notification must not be mistakable for another, or vanish unexplained."""

    def test_the_cleanup_nudge_does_not_borrow_the_word_review(self) -> None:
        # A context-health row's own button says "Review". The bar swaps between
        # that state and this one in place, so sharing the word means the click
        # lands on whichever arrived last -- which is how a context review
        # turned into a cleanup screen.
        with (
            patch.object(ui, "active_prompt_gate", return_value=None),
            patch.object(ui, "companion_skip_active", return_value=False),
            patch.object(ui, "build_summary_cached", return_value={
                "handoff_bubble": None,
                "handoff_decisions": [],
                "optimize": {
                    "status": "needs_action",
                    "summary": "1 cleanup opportunity found.",
                    "candidate_count": 1,
                    "top": {"kind": "session_cluster", "session_count": 2, "project_full": "p"},
                },
                "insights": [],
                "watcher": {"running": True},
            }),
        ):
            state = ui.build_companion_state()

        self.assertEqual(state["state"], "optimize_available")
        self.assertEqual(state["primary_label"], "Tidy up")

    def test_small_or_protected_disk_findings_do_not_interrupt(self) -> None:
        with (
            patch.object(ui, "active_prompt_gate", return_value=None),
            patch.object(ui, "companion_skip_active", return_value=False),
            patch.object(ui, "build_summary_cached", return_value={
                "handoff_bubble": None, "handoff_decisions": [], "insights": [],
                "optimize": {
                    "status": "needs_action", "notify_companion": False,
                    "candidate_count": 1,
                    "top": {"kind": "worktree", "safety_state": "preserve", "project_full": "/repo"},
                },
                "watcher": {"running": True},
            }),
        ):
            state = ui.build_companion_state()
        self.assertNotEqual(state["state"], "optimize_available")

    def test_meaningful_clean_disk_relief_gets_specific_companion_copy(self) -> None:
        summary = "1.4 GB · 3 clean AI worktrees ready"
        with (
            patch.object(ui, "active_prompt_gate", return_value=None),
            patch.object(ui, "companion_skip_active", return_value=False),
            patch.object(ui, "build_summary_cached", return_value={
                "handoff_bubble": None, "handoff_decisions": [], "insights": [],
                "optimize": {
                    "status": "needs_action", "notify_companion": True,
                    "disk_notify_bytes": ui.OPTIMIZE_DISK_NOTIFY_BYTES,
                    "companion_summary": summary, "candidate_count": 3,
                    "top": {"kind": "worktree", "safety_state": "ready", "project_full": "/repo"},
                },
                "watcher": {"running": True},
            }),
        ):
            state = ui.build_companion_state()
        self.assertEqual(state["state"], "optimize_available")
        self.assertEqual(state["label"], "Reclaim disk")
        self.assertEqual(state["primary_label"], "Review space")
        self.assertEqual(state["subtitle"], summary)

    def test_unlanded_work_leads_mixed_disk_notification(self) -> None:
        with (
            patch.object(ui, "active_prompt_gate", return_value=None),
            patch.object(ui, "companion_skip_active", return_value=False),
            patch.object(ui, "build_summary_cached", return_value={
                "handoff_bubble": None, "handoff_decisions": [], "insights": [],
                "optimize": {
                    "status": "needs_action", "notify_companion": True,
                    "disk_notify_bytes": 2 * ui.OPTIMIZE_DISK_NOTIFY_BYTES,
                    "candidate_count": 2,
                    "top": {"id": "unlanded:/repo", "kind": "unlanded_work", "project_full": "/repo",
                            "unlanded_count": 1, "lines_at_stake": 42, "evidence_hash": "e"},
                },
                "watcher": {"running": True},
            }),
        ):
            state = ui.build_companion_state()
        self.assertEqual(state["label"], "Protect work")
        self.assertEqual(state["primary_label"], "Check work")
        self.assertIn("absent from main", state["subtitle"])

    def _proof_state(self, viewed: bool) -> dict:
        receipt = {
            "session_id": "sess-1",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "decision": "copy_handoff",
            "proof_status": "Proof pending",
            "proof_reason": "No later same-project local session has been observed yet.",
        }
        if viewed:
            receipt["receipt_viewed_at"] = datetime.now(timezone.utc).isoformat()
        with (
            patch.object(ui, "build_summary_cached", return_value={
                "handoff_bubble": None,
                "intervention_receipts": [],
                "handoff_decisions": [receipt],
                "insights": [],
                "watcher": {"running": True},
            }),
            patch.object(ui, "companion_skip_active", return_value=False),
        ):
            return ui.build_companion_state()

    def test_the_bar_says_the_row_was_snoozed_not_just_that_it_is_waiting(self) -> None:
        # The row disappearing was the complaint; "Waiting to observe the
        # follow-up session" never explained where it went.
        state = self._proof_state(viewed=False)
        self.assertIn("snoozed 24h", state["subtitle"])
        self.assertIn("copied", state["subtitle"])
        self.assertIn("24 hours", state["detail"])

    def test_reading_the_receipt_does_not_erase_the_explanation(self) -> None:
        # Viewing the receipt still stops the proof reminder -- that is
        # deliberate -- but inside the hold the bar is the only place that says
        # why the context row went quiet.
        state = self._proof_state(viewed=True)
        self.assertEqual(state["state"], "watching")
        self.assertEqual(state["primary_label"], "Console")
        self.assertIn("snoozed 24h", state["subtitle"])
        self.assertIn("Receipt reviewed", state["detail"])

    def test_the_hold_still_expires(self) -> None:
        # It explains a swap; it does not become a third notification.
        stale = {
            "session_id": "sess-1",
            "created_at": (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat(),
            "decision": "copy_handoff",
            "proof_status": "Proof pending",
        }
        with (
            patch.object(ui, "build_summary_cached", return_value={
                "handoff_bubble": None,
                "intervention_receipts": [],
                "handoff_decisions": [stale],
                "insights": [],
                "watcher": {"running": True},
            }),
            patch.object(ui, "companion_skip_active", return_value=False),
        ):
            state = ui.build_companion_state()
        self.assertEqual(state["label"], "Watching quietly")


class ContextHealthHandoffMarkerTests(unittest.TestCase):
    """Watch must not flag a session the bar has already stood down on."""

    def _cards(self, created_at, session_id="sess-1"):
        cards = [{"session_id": "sess-1", "severity": "warning"}]
        ui._mark_context_health_handoffs(cards, [{
            "session_id": session_id,
            "created_at": created_at.isoformat(),
            "decision": "copy_handoff",
        }])
        return cards

    def test_a_recent_handoff_is_recorded_on_the_card(self) -> None:
        cards = self._cards(datetime.now(timezone.utc) - timedelta(minutes=20))
        self.assertEqual(cards[0]["handoff_decision"]["decision"], "copy_handoff")
        self.assertEqual(cards[0]["handoff_decision"]["age_label"], "20m ago")

    def test_the_row_is_marked_not_removed(self) -> None:
        # The warning is true; hiding it to agree with the bar would trade one
        # wrong answer for another. Only the "already acted on" fact was absent.
        cards = self._cards(datetime.now(timezone.utc))
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["severity"], "warning")

    def test_an_old_handoff_leaves_the_card_alone(self) -> None:
        cards = self._cards(datetime.now(timezone.utc) - timedelta(hours=30))
        self.assertNotIn("handoff_decision", cards[0])

    def test_another_sessions_handoff_is_not_borrowed(self) -> None:
        cards = self._cards(datetime.now(timezone.utc), session_id="sess-other")
        self.assertNotIn("handoff_decision", cards[0])


if __name__ == "__main__":
    unittest.main()


class InsightFeedRankingTests(unittest.TestCase):
    """The feed replaced three panels that each restated the same facts. Its
    contract is: ranked by money, and nothing in it that lacks a comparison."""

    def _card(self, card_id: str, impact):
        return {"intervention": {"eligible": True, "observed_at": datetime.now(timezone.utc).isoformat()}, "id": card_id, "title": card_id, "body": "", "impact_usd": impact,
                "session_id": None, "severity": "info"}

    def test_dollar_cards_rank_above_and_within_themselves(self) -> None:
        cards = [self._card("small", 1.0), self._card("none", None), self._card("big", 100.0)]
        with_impact = [c for c in cards if c["impact_usd"] is not None]
        without = [c for c in cards if c["impact_usd"] is None]
        with_impact.sort(key=lambda c: float(c["impact_usd"] or 0), reverse=True)
        ordered = [*with_impact, *without]
        self.assertEqual([c["id"] for c in ordered], ["big", "small", "none"])

    def test_feed_ranks_by_impact_and_labels_only_dollar_cards(self) -> None:
        now = datetime.now(timezone.utc)
        rows = [
            ui.LocalSession(
                session_id=f"s{i}", tool="claude-code", project_path="/repo",
                started_at=now, updated_at=now, model="claude-sonnet-5",
                tokens_in=5_000_000, tokens_out=1_000, cache_read_tokens=4_900_000,
                cost_usd=20.0,
            )
            for i in range(3)
        ]
        feed = ui._insight_feed(rows, rows, [], days=7, inferred_useful=1, needs_review=0, churned=0)
        impacts = [c["impact_usd"] for c in feed if c["impact_usd"] is not None]

        self.assertEqual(impacts, sorted(impacts, reverse=True))
        self.assertTrue(all(c["impact_label"] for c in feed if c["impact_usd"] is not None))
        self.assertTrue(all(c["impact_label"] == "" for c in feed if c["impact_usd"] is None))

    def test_coverage_gaps_stay_off_the_feed(self) -> None:
        # Tools detected but not scanned are a setup concern that never
        # changes. Mixing them in is what made the old list read as noise.
        now = datetime.now(timezone.utc)
        rows = [ui.LocalSession(
            session_id="s1", tool="claude-code", project_path="/repo",
            started_at=now, updated_at=now, model="claude-sonnet-5",
            tokens_in=5_000_000, tokens_out=1_000, cache_read_tokens=4_900_000, cost_usd=20.0,
        )]
        feed = ui._insight_feed(rows, rows, [], days=7, inferred_useful=0, needs_review=0, churned=0)
        joined = " ".join(f"{c['title']} {c['body']}" for c in feed).lower()
        for tool in ("cursor", "cline", "windsurf"):
            self.assertNotIn(tool, joined)

    def test_every_card_carries_a_stable_id(self) -> None:
        now = datetime.now(timezone.utc)
        rows = [ui.LocalSession(
            session_id="s1", tool="claude-code", project_path="/repo",
            started_at=now, updated_at=now, model="claude-sonnet-5",
            tokens_in=5_000_000, tokens_out=1_000, cache_read_tokens=4_900_000, cost_usd=20.0,
        )]
        feed = ui._insight_feed(rows, rows, [], days=7, inferred_useful=2, needs_review=1, churned=1)
        ids = [c["id"] for c in feed]
        self.assertTrue(all(ids))
        self.assertEqual(len(ids), len(set(ids)))


class LivePresencePayloadTests(unittest.TestCase):
    """What the dashboard is told about sessions running right now."""

    def _rows(self, now):
        return [
            LocalSession(
                session_id="busy",
                tool="claude-code",
                project_path="/repo/a",
                started_at=now - timedelta(hours=2),
                updated_at=now - timedelta(seconds=20),
                tokens_in=100,
                tokens_out=50,
                cost_usd=0.1,
            ),
            LocalSession(
                session_id="paused",
                tool="codex-cli",
                project_path="/repo/b",
                started_at=now - timedelta(hours=1),
                updated_at=now - timedelta(minutes=6),
                tokens_in=100,
                tokens_out=50,
                cost_usd=0.1,
            ),
            LocalSession(
                session_id="finished",
                tool="claude-code",
                project_path="/repo/c",
                started_at=now - timedelta(days=2),
                updated_at=now - timedelta(days=2),
                tokens_in=200,
                tokens_out=100,
                cost_usd=0.2,
            ),
        ]

    def test_the_summary_carries_who_is_running(self):
        now = datetime.now(timezone.utc)
        with (
            patch.object(ui, "scan_all", return_value=self._rows(now)),
            patch.object(ui, "discover_tools", return_value={}),
        ):
            summary = ui.build_summary(7)

        presence = summary["presence"]
        self.assertEqual(presence["working"], 1)
        self.assertEqual(presence["quiet"], 1)
        self.assertEqual(presence["live"], 2)
        self.assertEqual({row["tool"] for row in presence["tools"]}, {"claude-code", "codex-cli"})

    def test_the_count_does_not_move_when_the_window_does(self):
        # Whether something is running right now is not a question about the
        # last seven days. A count that changed with the dropdown would be
        # answering a different question from the one its label asks.
        now = datetime.now(timezone.utc)
        with (
            patch.object(ui, "scan_all", return_value=self._rows(now)),
            patch.object(ui, "discover_tools", return_value={}),
        ):
            day = ui.build_summary(1)
            month = ui.build_summary(30)

        self.assertEqual(day["presence"]["live"], month["presence"]["live"])

    def test_the_first_paint_carries_it_too(self):
        # The strip is on every view, so it must not appear a second late.
        now = datetime.now(timezone.utc)
        with patch.object(ui, "discover_tools", return_value={}):
            shell = ui._build_summary_shell(7, all_rows=self._rows(now))
        self.assertEqual(shell["presence"]["live"], 2)

    def test_the_payload_states_its_scope(self):
        with (
            patch.object(ui, "scan_all", return_value=[]),
            patch.object(ui, "discover_tools", return_value={}),
        ):
            summary = ui.build_summary(7)
        self.assertEqual(summary["presence"]["scope"], "this machine")

    def test_analyst_spawns_are_counted_but_marked(self):
        now = datetime.now(timezone.utc)
        rows = self._rows(now) + [
            LocalSession(
                session_id="analyst",
                tool="claude-code",
                project_path="/repo/a",
                raw_cwd="/repo/a/.aiwatcher/analyst",
                started_at=now - timedelta(minutes=5),
                updated_at=now - timedelta(seconds=15),
                tokens_in=10,
                tokens_out=5,
                cost_usd=0.01,
            ),
        ]
        with (
            patch.object(ui, "scan_all", return_value=rows),
            patch.object(ui, "discover_tools", return_value={}),
        ):
            summary = ui.build_summary(7)

        self.assertEqual(summary["presence"]["live"], 3)
        self.assertEqual(summary["presence"]["analyst_runs"], 1)
