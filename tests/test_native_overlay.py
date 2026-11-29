from __future__ import annotations

import unittest
from unittest import mock
import inspect
import os
import re
import sys

from aiwatcher_cli import native_overlay
from aiwatcher_cli.native_overlay import overlay_config


class AnchoredOriginTests(unittest.TestCase):
    # Tk's y-down space; a 1920x1080 screen unless a test says otherwise.
    def test_a_bubble_parked_on_the_right_opens_leftward(self) -> None:
        self.assertEqual(
            native_overlay._anchored_origin(1860, 980, 52, 52, 560, 58, 1920, 1080),
            (1352, 974),
        )

    def test_a_bubble_parked_on_the_left_opens_rightward(self) -> None:
        self.assertEqual(
            native_overlay._anchored_origin(10, 980, 52, 52, 560, 58, 1920, 1080),
            (10, 974),
        )

    def test_a_bubble_near_the_top_opens_downward(self) -> None:
        self.assertEqual(
            native_overlay._anchored_origin(1860, 20, 52, 52, 560, 148, 1920, 1080),
            (1352, 20),
        )

    def test_collapsing_lands_the_bubble_back_where_it_was_parked(self) -> None:
        bar = native_overlay._anchored_origin(1860, 980, 52, 52, 560, 58, 1920, 1080)
        self.assertEqual(
            native_overlay._anchored_origin(bar[0], bar[1], 560, 58, 52, 52, 1920, 1080),
            (1860, 980),
        )

    def test_the_startup_bar_collapses_into_the_corner_not_mid_screen(self) -> None:
        # The bar starts expanded at screen_width - 560 - 24; collapsing kept
        # its left edge, leaving the bubble ~580px in from the right.
        self.assertEqual(
            native_overlay._anchored_origin(1336, 930, 560, 58, 52, 52, 1920, 1080),
            (1844, 936),
        )

    def test_a_bar_that_would_overflow_is_clamped_on_screen(self) -> None:
        # A bubble just left of centre on a narrow screen opens rightward but
        # is pulled back so the full 560px fits.
        self.assertEqual(
            native_overlay._anchored_origin(470, 500, 52, 52, 560, 58, 1024, 768),
            (456, 494),
        )
        # Dragged partly off the right edge, it still opens fully on screen.
        self.assertEqual(
            native_overlay._anchored_origin(1900, 500, 52, 52, 560, 58, 1920, 1080),
            (1352, 500),
        )


class CompanionExpressionTests(unittest.TestCase):
    def test_completion_outranks_unrelated_active_work(self) -> None:
        self.assertEqual(
            native_overlay._companion_expression(
                "session_finished", working=True, needs_attention=False, phase=2, reduce_motion=False,
            ),
            (0, -1, "#7fdbff"),
        )

    def test_connecting_is_not_drawn_as_a_live_companion(self) -> None:
        # A probe that has not answered yet is not evidence the dashboard is
        # down, but it is not evidence it is up either. "connecting" wears the
        # same claim-free grey as offline rather than the resting face, whose
        # cyan quietly asserts a watch that is not confirmed to be running.
        self.assertEqual(
            native_overlay._companion_expression(
                "connecting", working=False, needs_attention=False, phase=0, reduce_motion=False,
            ),
            (0, 1, "#808f9f"),
        )

    def test_reduced_motion_keeps_working_identity_but_centres_gaze(self) -> None:
        self.assertEqual(
            native_overlay._companion_expression(
                "watching", working=True, needs_attention=False, phase=2, reduce_motion=True,
            ),
            (0, 0, "#78f0c2"),
        )

    def test_reduce_motion_environment_override_is_explicit(self) -> None:
        with mock.patch.dict(os.environ, {"AIWATCHER_REDUCE_MOTION": "yes"}):
            self.assertTrue(native_overlay._reduce_motion_requested())
        with mock.patch.dict(os.environ, {"AIWATCHER_REDUCE_MOTION": "off"}):
            self.assertFalse(native_overlay._reduce_motion_requested())

    def test_macos_reduce_motion_preference_is_detected(self) -> None:
        result = mock.Mock(stdout="1\n")
        with (
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch.object(native_overlay.sys, "platform", "darwin"),
            mock.patch.object(native_overlay.subprocess, "run", return_value=result) as run,
        ):
            self.assertTrue(native_overlay._reduce_motion_requested())
        self.assertEqual(
            run.call_args.args[0],
            ["defaults", "read", "com.apple.universalaccess", "reduceMotion"],
        )

    def test_compact_face_and_every_gaze_fit_inside_the_52px_bubble(self) -> None:
        mac = native_overlay.MACOS_SWIFT_PRESENCE
        panel_match = re.search(
            r"collapsedFacePanel\.frame = CGRect\(x: ([\d.]+), y: ([\d.]+), width: ([\d.]+), height: ([\d.]+)\)",
            mac,
        )
        self.assertIsNotNone(panel_match)
        panel_x, panel_y, panel_width, panel_height = map(float, panel_match.groups())
        mark_height = 22.0
        mark_width = 429.0 * mark_height / 349.0
        self.assertGreaterEqual(panel_x, 0)
        self.assertGreaterEqual(panel_y, 0)
        self.assertLessEqual(panel_x + panel_width, mark_width)
        self.assertLessEqual(panel_y + panel_height, mark_height)

        eye_frames = re.findall(
            r"collapsed(?:Left|Right)Eye\.frame = CGRect\(x: ([\d.]+), y: ([\d.]+), width: ([\d.]+), height: ([\d.]+)\)",
            mac,
        )
        self.assertEqual(len(eye_frames), 2)
        for raw_x, raw_y, raw_width, raw_height in eye_frames:
            eye_x, eye_y, eye_width, eye_height = map(float, (raw_x, raw_y, raw_width, raw_height))
            self.assertGreaterEqual(eye_x - 1.0, 0)
            self.assertGreaterEqual(eye_y - 0.9, 0)
            self.assertLessEqual(eye_x + 1.0 + eye_width, panel_width)
            self.assertLessEqual(eye_y + 0.8 + eye_height, panel_height)


class NativeOverlayConfigTests(unittest.TestCase):
    def test_review_acknowledgement_clears_only_the_exact_visible_receipt(self) -> None:
        self.assertTrue(
            native_overlay._can_clear_reviewed_checkpoint(
                "delivery_review_ready", "receipt-a", "receipt-a",
            )
        )
        self.assertFalse(
            native_overlay._can_clear_reviewed_checkpoint(
                "prompt_gate", "receipt-a", "receipt-a",
            )
        )
        self.assertFalse(
            native_overlay._can_clear_reviewed_checkpoint(
                "delivery_review_ready", "receipt-b", "receipt-a",
            )
        )

    def test_reviewed_receipt_tombstone_rejects_late_review_payload_only(self) -> None:
        reviewed = ["receipt-a"]
        self.assertTrue(
            native_overlay._is_stale_review_payload(
                "delivery_review_ready", "receipt-a", reviewed,
            )
        )
        self.assertFalse(
            native_overlay._is_stale_review_payload("prompt_gate", "receipt-a", reviewed)
        )
        self.assertFalse(
            native_overlay._is_stale_review_payload(
                "delivery_review_ready", "receipt-b", reviewed,
            )
        )

    def test_restart_helper_uses_exact_interpreter_and_current_source_root(self) -> None:
        with (
            mock.patch.object(sys, "executable", "/venv/bin/python"),
            mock.patch.object(native_overlay.subprocess, "Popen") as popen,
            mock.patch("builtins.open", mock.mock_open()),
        ):
            self.assertTrue(native_overlay._launch_aiwatcher_restart(
                "http://127.0.0.1:8899", "top-left", "ai-apps", 45,
            ))

        command = popen.call_args.args[0]
        kwargs = popen.call_args.kwargs
        self.assertEqual(command[:5], ["/venv/bin/python", "-m", "aiwatcher_cli", "restart", "--from-companion"])
        self.assertIn("--ui-port", command)
        self.assertEqual(command[command.index("--ui-port") + 1], "8899")
        self.assertEqual(command[command.index("--interval") + 1], "45")
        self.assertEqual(kwargs["cwd"], os.path.dirname(os.path.dirname(native_overlay.__file__)))
        self.assertTrue(kwargs["env"]["PYTHONPATH"].startswith(kwargs["cwd"]))
        if sys.platform != "win32":
            self.assertTrue(kwargs["start_new_session"])

    def test_swift_restart_request_launches_only_after_presence_exits(self) -> None:
        exited = False

        def run_presence(command: list[str], **_kwargs: object) -> mock.Mock:
            nonlocal exited
            with open(command[-1], "w", encoding="utf-8") as handle:
                handle.write("restart\n")
            exited = True
            return mock.Mock(returncode=0)

        def launch(*_args: object) -> bool:
            self.assertTrue(exited)
            return True

        with (
            mock.patch.object(native_overlay.sys, "platform", "darwin"),
            mock.patch.object(native_overlay.shutil, "which", return_value="/usr/bin/swift"),
            mock.patch.object(native_overlay.subprocess, "run", side_effect=run_presence),
            mock.patch.object(native_overlay, "_launch_aiwatcher_restart", side_effect=launch) as restart,
        ):
            result = native_overlay._run_macos_swift_presence(
                "http://127.0.0.1:8765", "http://127.0.0.1:8765/?view=prompt", "bottom-right", "always",
            )

        self.assertEqual(result, 0)
        restart.assert_called_once_with("http://127.0.0.1:8765", "bottom-right", "always", 30)

    def test_velocity_recommends_focus_not_a_fresh_chat(self) -> None:
        config = overlay_config("velocity")

        self.assertEqual(config.primary_mode, "copy")
        self.assertEqual(config.primary_label, "Copy focused brief")
        self.assertNotIn("fresh", config.title.lower())

    def test_critical_context_offers_fresh_session_brief(self) -> None:
        config = overlay_config("critical_context")

        self.assertEqual(config.primary_mode, "copy")
        self.assertEqual(config.primary_label, "Copy fresh-session brief")

    def test_blocked_session_returns_rather_than_handing_off(self) -> None:
        config = overlay_config("session_blocked")

        self.assertEqual(config.primary_mode, "return")
        self.assertEqual(config.primary_label, "Return to session")
        # Not a handoff: the session is waiting, not heavy.
        self.assertNotIn("fresh", config.title.lower())
        self.assertNotIn("brief", config.primary_label.lower())

    def test_waiting_aliases_reach_the_blocked_session_config(self) -> None:
        for alias in ("waiting", "session_waiting", "blocked"):
            with self.subTest(alias=alias):
                self.assertEqual(native_overlay._normalize_signal_kind(alias), "session_blocked")

    def test_loop_prioritizes_inspection(self) -> None:
        config = overlay_config("loop", action_endpoint_available=True)

        self.assertEqual(config.primary_mode, "inspect")
        self.assertEqual(config.primary_label, "Stop and inspect")

    def test_primary_label_can_be_overridden_by_watch_presentation(self) -> None:
        config = overlay_config("runway", primary_label="Copy cross-tool Fresh Start")

        self.assertEqual(config.primary_label, "Copy cross-tool Fresh Start")

    def test_generic_fresh_start_title_infers_critical_context(self) -> None:
        self.assertEqual(
            native_overlay._infer_signal_kind_from_title("generic", "AIWatcher: start a fresh chat"),
            "critical_context",
        )

    def test_runtime_return_uses_post_body(self) -> None:
        with mock.patch.object(native_overlay, "_request_json", return_value={"ok": True}) as request_json:
            self.assertTrue(native_overlay._request_runtime_return("http://127.0.0.1:8765", "sess-1"))

        request_json.assert_called_once_with("http://127.0.0.1:8765/api/runtime-return", {"session_id": "sess-1"})

    def test_macos_overlay_records_handoff_only_for_critical_context_copy(self) -> None:
        self.assertIn('if signalKind == "critical_context"', native_overlay.MACOS_SWIFT_OVERLAY)
        self.assertIn("/api/handoff?id=", native_overlay.MACOS_SWIFT_OVERLAY)
        self.assertNotIn("/api/handoff-basic", native_overlay.MACOS_SWIFT_OVERLAY)
        self.assertIn('postDecision("copy_handoff")', native_overlay.MACOS_SWIFT_OVERLAY)
        self.assertIn('if action == "snooze"', native_overlay.MACOS_SWIFT_OVERLAY)
        self.assertNotIn('action == "dismiss" ? "dismissed" : "copy_handoff"', native_overlay.MACOS_SWIFT_OVERLAY)

    def test_macos_overlay_is_nonactivating_and_has_one_primary_action(self) -> None:
        source = native_overlay.MACOS_SWIFT_OVERLAY

        self.assertIn(".nonactivatingPanel", source)
        self.assertNotIn("NSApp.activate", source)
        self.assertIn('NSButton(title: "Continue here"', source)
        self.assertIn('NSButton(title: "..."', source)

    def test_tk_overlay_records_handoff_only_for_critical_context_copy(self) -> None:
        source = inspect.getsource(native_overlay.run_native_overlay)

        self.assertIn('_normalize_signal_kind(signal_kind) == "critical_context"', source)
        self.assertIn('_record_decision(base, session_id, "copy_handoff"', source)

    def test_tk_overlay_returns_without_touching_the_clipboard(self) -> None:
        source = inspect.getsource(native_overlay.run_native_overlay)

        self.assertIn('if primary_mode == "return":', source)
        self.assertIn("_runtime_return_result(base, session_id)", source)
        # The handler itself never touches the clipboard, and the dispatch
        # reaches it before the copy path. A brief on the clipboard is the
        # thing this mode exists to stop.
        handler = source.split("def return_to_session()")[1].split("def primary_action()")[0]
        self.assertNotIn("clipboard_append", handler)
        self.assertNotIn("clipboard_clear", handler)
        dispatch = source.split("def primary_action()")[1]
        self.assertLess(
            dispatch.index('if primary_mode == "return":'),
            dispatch.index("clipboard_append"),
        )

    def test_swift_overlay_returns_and_reports_why_it_could_not(self) -> None:
        source = native_overlay.MACOS_SWIFT_OVERLAY

        self.assertIn('if primaryMode == "return" {', source)
        self.assertIn("func requestRuntimeReturnResult()", source)
        self.assertIn("Could not reach the tool from here", source)
        # Unlike the fire-and-forget call, this one waits: a button that
        # reports a return has to know whether one happened.
        self.assertIn("sem.wait(timeout: .now() + 4)", source)

    def test_macos_presence_is_collapsed_nonactivating_companion(self) -> None:
        source = native_overlay.MACOS_SWIFT_PRESENCE

        self.assertIn(".nonactivatingPanel", source)
        self.assertIn(".canJoinAllSpaces", source)
        self.assertIn('"AIWatcher"', source)
        self.assertIn('"Watching quietly"', source)
        self.assertIn('@objc func openDashboard', source)
        self.assertIn('@objc func openPrompt', source)
        self.assertIn('@objc func scanNow', source)
        self.assertIn('@objc func openPrimary', source)
        self.assertIn('@objc func toggleCollapsed', source)
        self.assertIn('final class DragView', source)
        self.assertIn('window.isMovableByWindowBackground = true', source)
        # The collapsed bubble drags as well as clicks: the full-size button
        # hands a moving press to the window and keeps a stationary one.
        self.assertIn('final class DraggableButton', source)
        self.assertIn('window?.performDrag(with: next)', source)
        self.assertIn('brandMarkView', source)
        self.assertIn('stateName', source)
        self.assertIn('pulseOn', source)
        self.assertIn('updateAppearance()', source)
        self.assertIn('schedulePulse()', source)
        self.assertIn('primaryButton.layer?.backgroundColor', source)
        self.assertIn('continueButton', source)
        self.assertIn('continueHere', source)
        self.assertIn('continuePromptGate', source)
        self.assertIn('"run_original_prompt"', source)
        self.assertIn('"decision": "run_original"', source)
        self.assertIn('skipButton', source)
        self.assertIn('skipCurrent', source)
        self.assertIn('/api/handoff-decision', source)
        self.assertIn('/api/companion-skip', source)
        self.assertIn('/api/companion-scan', source)
        self.assertIn('/api/handoff-receipts-viewed', source)
        self.assertIn('"prompt_gate"', source)
        self.assertIn('"control_review"', source)
        self.assertNotIn('"proof_pending", "needs_review"', source)
        self.assertIn('0.93, green: 0.42, blue: 0.14', source)
        # The collapsed bubble: a transparent window (no square corners behind
        # the circle), the mark hosted outside the flipped NSButton layer, and
        # attention carried by the blue ring, not an orange ground.
        self.assertIn('window.isOpaque = false', source)
        self.assertIn('collapsedMarkView', source)
        self.assertIn("collapsedBlueRing.borderColor = ringColor.cgColor", source)
        self.assertIn('"/api/companion-state"', source)
        self.assertIn('"Plan"', source)
        self.assertIn('"Scan"', source)
        self.assertIn('"UI"', source)
        self.assertIn("targetHeight / 2", source)
        # The brand mark: brand blue, and the two ring heights that differ on
        # purpose -- equalising them breaks the fit to the original artwork.
        self.assertIn('makeBrandMark', source)
        self.assertIn('0.00, green: 0.32, blue: 0.96', source)
        self.assertIn('260.0 * s', source)
        self.assertIn('232.0 * s', source)
        self.assertIn('85.0 * s', source)
        self.assertIn('rootView.layer?.borderWidth = collapsed ? 0 : 1', source)
        self.assertIn("setCollapsed(true)", source)
        # Resizes anchor on where the bubble was dragged, not the configured
        # corner -- a left-parked bubble opened off the left edge otherwise.
        self.assertIn("anchoredFrame(width: targetWidth, height: targetHeight)", source)
        self.assertIn("anchoredFrame(width: expandedWidth, height: target)", source)
        self.assertIn("current.midX > screen.midX ? current.maxX - width : current.minX", source)
        self.assertNotIn('position.contains("right") ? current.maxX', source)
        self.assertIn("hasPrimaryAction", source)
        self.assertIn("scheduleAutoCollapse", source)
        self.assertIn('self.primaryButton.title = "Restart"', source)
        self.assertIn('self.primaryAction = "restart_aiwatcher"', source)
        self.assertIn('self.subtitleLabel.stringValue = "Start dashboard + Companion"', source)
        self.assertIn('try Data("restart\\n".utf8).write', source)
        self.assertIn("NSApp.terminate(nil)", source)
        self.assertIn('let states = ["offline",', source)
        self.assertIn("self.consoleButton.isEnabled = false", source)

    def test_presence_bars_draw_the_waiting_queue_and_countdown(self) -> None:
        # Both bars render the additive companion-state fields: waiting_sessions
        # queue rows, the presence waiting count on the collapsed pill, the
        # prompt-gate countdown, and `detail` as a tooltip where the toolkit
        # has one.
        mac = native_overlay.MACOS_SWIFT_PRESENCE
        self.assertIn('json["waiting_sessions"]', mac)
        self.assertIn('json["expires_in_seconds"]', mac)
        self.assertIn('json["presence"]', mac)
        self.assertIn("@objc func openWaitingRow", mac)
        self.assertIn("visibleWaitingRows", mac)
        self.assertIn("let maxWaitingRows = 5", mac)
        self.assertIn("rowDisplayText", mac)
        self.assertIn("reviewTitle", mac)
        self.assertIn("applyOfflineState", mac)
        self.assertIn("skipProjects", mac)
        self.assertIn('return "\\(visibleWaitingRows) of \\(reviewCount) projects need review"', mac)
        self.assertIn("\\(hidden) more saved in Watch. Review all or pick a project.", mac)
        self.assertIn('row["review_label"]', mac)
        self.assertIn('if ["context_review", "control_review"].contains(kind) { return "Review" }', mac)
        self.assertIn('row["activity_label"]', mac)
        self.assertIn('row["severity_label"]', mac)
        self.assertIn('row["scope_label"]', mac)
        # Height follows the queue, and the resize keeps the parked corner
        # fixed the same way setCollapsed does.
        self.assertIn("func applyWindowSize()", mac)
        self.assertIn("CGFloat(visibleWaitingRows) * rowHeight", mac)
        # The waiting count rides the white bubble as a badge; the ground
        # itself never floods, per the brand rule that attention is carried by
        # the mark's blue ring turning orange.
        self.assertIn("collapsedBadge", mac)
        self.assertIn("collapsedBadge.stringValue = waitingCount > 0", mac)
        self.assertIn('json.keys.contains("badge")', mac)
        self.assertIn("titleLabel.toolTip", mac)
        # Context review queues keep both scopes: row-level Review and Review all.
        self.assertIn(
            'rowsShown == 0 || ["control_review", "context_review", "delivery_review_ready"].contains(stateName)',
            mac,
        )
        self.assertIn("skipButton.frame = NSRect(x: 542, y: utilityY, width: 50, height: 28)", mac)
        self.assertIn("consoleButton.frame = NSRect(x: 596, y: utilityY, width: 38, height: 28)", mac)
        self.assertNotIn("consoleButton.isHidden = true", mac)

        tk_source = inspect.getsource(native_overlay.run_native_presence)
        self.assertIn("waiting_sessions", tk_source)
        self.assertIn("expires_in_seconds", tk_source)
        self.assertIn("def visible_waiting_rows", tk_source)
        self.assertIn("max_waiting_rows = 5", tk_source)
        self.assertIn("def open_waiting_row", tk_source)
        self.assertIn("def apply_waiting_rows", tk_source)
        self.assertIn("badge_x, badge_y, text=badge_text", tk_source)
        self.assertIn('"badge" in payload', tk_source)
        self.assertIn(
            'or state_var.get() in {"control_review", "context_review", "delivery_review_ready"}',
            tk_source,
        )
        self.assertIn("def row_display_text", tk_source)
        self.assertIn('row.get("activity_label")', tk_source)
        self.assertIn('row.get("severity_label")', tk_source)
        self.assertIn("def review_title", tk_source)
        self.assertIn('return f"{shown} of {count} projects need review"', tk_source)
        self.assertIn('f"{hidden} more saved in Watch. Review all or pick a project."', tk_source)
        self.assertIn('row.get("review_label")', tk_source)
        # No scope_label on the Tk row: "Review when ready" repeats the bar's
        # own header, and at 640px it cost the replay figure at the tail. The
        # macOS bar still carries it -- it is 706px wide, asserted above.
        self.assertNotIn('row.get("scope_label")', tk_source)
        self.assertIn("parts = [project, tool, severity, activity, review]", tk_source)
        self.assertIn("def apply_offline_state", tk_source)
        self.assertIn("skip_projects_var", tk_source)

    def test_the_subtitle_gets_the_width_its_46_character_cap_needs(self) -> None:
        # The bar caps its subtitle at 46 characters (`prefix(46)`, and the
        # payload side trims to the same number), and 46 characters of 9pt
        # system text measure ~205-210pt: "claude-code · aiwatcher-local ·
        # waited 12m 30s" is 208. Until 2026-09-10 the label was 150pt wide
        # beside the meter and 170 beside the Copy button, so every compact
        # stage clipped its session name to "...calibrat". Every layout must
        # give the label the width the cap needs, and overflow must end in
        # an ellipsis rather than a hard cut.
        mac = native_overlay.MACOS_SWIFT_PRESENCE
        self.assertIn("prefix(46)", mac)
        self.assertIn("subtitleLabel.lineBreakMode = .byTruncatingTail", mac)
        widths = []
        for line in mac.splitlines():
            if "subtitleLabel.frame = NSRect(" not in line:
                continue
            width_expr = line.split("width:", 1)[1].split(", height", 1)[0]
            widths.extend(int(n) for n in re.findall(r"\d+", width_expr))
        self.assertGreaterEqual(len(widths), 3)
        self.assertGreaterEqual(min(widths), 216, widths)
        # The width came out of the bar's own budget: the collapse button
        # sits 22pt in from the right edge, so the two move together.
        self.assertIn("let expandedWidth: CGFloat = 848", mac)
        self.assertIn("collapseButton.frame = NSRect(x: 826,", mac)

    def test_the_title_fits_every_workflow_label(self) -> None:
        # The bar's title carries the preflight planner's workflow label on a
        # prompt gate. The 18-character cap the bar launched with cut
        # "Continue only after confirmation" to "Continue only afte" while the
        # frame had room for it. The Swift bar now truncates by pixel with an
        # ellipsis under a loose sanity bound; the Tk bar, with no ellipsis,
        # keeps a character cap wide enough for the longest label.
        from aiwatcher_cli import cli

        planner = inspect.getsource(cli._prompt_workflow_recommendation)
        labels = re.findall(r'"label": "([^"]+)"', planner)
        self.assertIn("Continue only after confirmation", labels)
        longest = max(len(label) for label in labels)

        mac = native_overlay.MACOS_SWIFT_PRESENCE
        self.assertIn("titleLabel.lineBreakMode = .byTruncatingTail", mac)
        title_assignment = next(
            line for line in mac.splitlines()
            if 'self.titleLabel.stringValue = String((json["label"]' in line
        )
        self.assertNotIn("prefix(18)", title_assignment)
        self.assertEqual(mac.count("prefix(40)"), 2)
        self.assertLessEqual(longest, 40)

        tk_source = inspect.getsource(native_overlay.run_native_presence)
        title_assignment = next(
            line for line in tk_source.splitlines()
            if 'title_var.set(str(payload.get("label")' in line
        )
        self.assertNotIn("[:18]", title_assignment)
        self.assertEqual(tk_source.count("[:34]"), 2)
        self.assertLessEqual(longest, 34)

    def test_presence_bars_draw_the_meter_and_missed_signal_chip(self) -> None:
        # The meter draws only when the payload says the number is measurable
        # -- unmeasurable must not render as an empty bar -- and the chip
        # borrows Plan/Ask's slot only outside attention states.
        mac = native_overlay.MACOS_SWIFT_PRESENCE
        self.assertIn('json["pressure"]', mac)
        self.assertIn('json["recent_signal"]', mac)
        self.assertIn("let showMeter = pressureAvailable", mac)
        self.assertIn("@objc func openSignal", mac)
        self.assertIn("!signalChipText.isEmpty && !attention", mac)
        # The fill clamps at 100%; the percent label does not: a 250K turn is
        # past the limit and the number should say so.
        self.assertIn("min(max(pressurePct, 0), 100)", mac)

        # The running-totals label rides the pressure block as plain muted
        # text -- a total is not a verdict, so no status colour touches it.
        self.assertIn('pressure?["stats_label"]', mac)
        self.assertIn("statsLabel", mac)

        tk_source = inspect.getsource(native_overlay.run_native_presence)
        self.assertIn("pressure_stats_var", tk_source)
        self.assertIn('payload.get("pressure")', tk_source)
        self.assertIn('payload.get("recent_signal")', tk_source)
        self.assertIn("def open_signal", tk_source)
        self.assertIn("pressure_available_var.get() and not collapsed.get()", tk_source)

    def test_presence_bars_return_to_the_blocked_tool_honestly(self) -> None:
        # A queue row (or a lone session's primary) whose runtime attachment is
        # reachable posts /api/runtime-return and reports the result; failure
        # says so and opens the session in AIWatcher instead. Never a claimed
        # jump that did not happen.
        mac = native_overlay.MACOS_SWIFT_PRESENCE
        self.assertIn('"return_available"', mac)
        self.assertIn("func requestRuntimeReturn(sessionID:", mac)
        self.assertIn('primaryAction == "runtime_return"', mac)
        self.assertIn("func rowActionLabel(index: Int)", mac)
        self.assertIn('"No live return. Opened in AIWatcher."', mac)
        # The result is awaited, with a bounded timeout, off the main thread.
        self.assertIn("request.timeoutInterval = 4", mac)
        self.assertIn("DispatchQueue.main.async", mac)

        tk_source = inspect.getsource(native_overlay.run_native_presence)
        self.assertIn("def request_runtime_return", tk_source)
        self.assertIn('"runtime_return"', tk_source)
        self.assertIn("return_available", tk_source)
        self.assertIn("def row_action_label", tk_source)
        self.assertIn("No live return. Opened in AIWatcher.", tk_source)

    def test_presence_bars_send_group_skip_payloads(self) -> None:
        mac = native_overlay.MACOS_SWIFT_PRESENCE
        self.assertIn('"projects": skipProjects.isEmpty ? splitLines(skipProject) : skipProjects', mac)
        self.assertIn('"session_ids": skipSessionIDs.isEmpty ? splitLines(skipSessionID) : skipSessionIDs', mac)
        self.assertIn('"Could not save Later. Open UI."', mac)
        self.assertIn('"Could not clear notices. Open UI."', mac)
        self.assertIn('prefix(10)', mac)

        tk_source = inspect.getsource(native_overlay.run_native_presence)
        self.assertIn('"projects": split_lines(skip_projects_var.get()) or split_lines(skip_project_var.get())', tk_source)
        self.assertIn('"session_ids": split_lines(skip_session_ids_var.get()) or split_lines(skip_session_id_var.get())', tk_source)
        self.assertIn("short_skip_failure_message", tk_source)
        self.assertIn("width=9", tk_source)

    def test_prompt_rows_ride_the_queue_with_their_status(self) -> None:
        # A row per live chat's current prompt: the server writes the whole
        # line, the tag says working or done, and the button opens the chat.
        mac = native_overlay.MACOS_SWIFT_PRESENCE
        self.assertIn('json["activity_sections"]', mac)
        self.assertIn('if kind.hasPrefix("prompt_") {\n            return row["text"] as? String ?? ""', mac)
        self.assertIn('if kind.hasPrefix("prompt_") { return "Open" }', mac)
        self.assertIn('let tagged = kind == "compact" || kind.hasPrefix("prompt_")', mac)
        self.assertIn('if kind == "prompt_working" {', mac)
        self.assertIn('"prompt_done"', mac)

        tk_source = inspect.getsource(native_overlay.run_native_presence)
        self.assertIn('activity_sections = payload.get("activity_sections")', tk_source)
        self.assertIn('if kind.startswith("prompt_"):\n            return str(row.get("text") or "")', tk_source)
        self.assertIn('if kind.startswith("prompt_"):\n            return "Open"', tk_source)
        self.assertIn('elif kind.startswith("prompt_"):', tk_source)
        self.assertIn('incoming_state in {"watching", "prompt_status"}', tk_source)

    def test_compaction_rows_ride_the_queue_with_their_own_copy(self) -> None:
        # Several windows can qualify after one commit. Each gets a row with
        # its own command and stage tag; a row past the nudge stage is a fact
        # and draws no button. Only the nudge step carries the single
        # primary, so the later steps fall back to the calm layout.
        mac = native_overlay.MACOS_SWIFT_PRESENCE
        self.assertIn('json["compact_rows"]', mac)
        self.assertIn('if waitingRowTexts.isEmpty { return 0 }', mac)
        self.assertIn('if kind == "compact" { return "Review" }', mac)
        self.assertIn('rowButtons[index].isHidden = !visible || action == "none" || (kind == "compact" && action.isEmpty)', mac)
        self.assertIn('kind == "compact" ? tag :', mac)
        self.assertIn("func copyCompactRow(index: Int)", mac)
        self.assertIn("func writeClipboard", mac)
        self.assertIn("Copy failed", mac)
        self.assertIn("Paste /compact into that session", mac)
        self.assertIn('waitingRowActions[index] == "copy_compact"', mac)
        self.assertIn('stateName == "compact_recommended" && primaryAction == "none"', mac)
        # Collapsed, the bubble carries the nudge as the calm blue count the
        # review states use -- otherwise a nudge is invisible until the bar
        # happens to be open.
        self.assertIn(
            '["control_review", "context_review", "compact_recommended", "delivery_review_ready"].contains(incomingState)',
            mac,
        )
        # The click is a note on the receipt for the row's own session.
        self.assertIn('recordCompactDecision("copied", sessionID: sessionID, sha: sha)', mac)
        self.assertIn('self.titleLabel.stringValue = "Copied"', mac)

        tk_source = inspect.getsource(native_overlay.run_native_presence)
        self.assertIn('waiting_sessions = payload.get("compact_rows")', tk_source)
        self.assertIn('if not waiting_row_texts:', tk_source)
        self.assertIn(
            '{"control_review", "context_review", "compact_recommended", "delivery_review_ready"}',
            tk_source,
        )
        self.assertIn('if kind == "compact":\n            return "Review"', tk_source)
        self.assertIn("def copy_compact_row(index: int)", tk_source)
        self.assertIn("def set_clipboard_text", tk_source)
        self.assertIn("Copy failed", tk_source)
        self.assertIn("Paste /compact into that session", tk_source)
        self.assertIn('waiting_row_actions[index] == "copy_compact"', tk_source)
        self.assertIn('primary_action_var.get() == "none"', tk_source)
        self.assertIn('record_compact_decision(session_id, sha, "copied")', tk_source)
        self.assertIn('title_var.set("Copied")', tk_source)

    def test_presence_rows_say_what_the_session_wants(self) -> None:
        # The "wants" tag is the hook's closed-vocabulary phrase; the row only
        # ever renders "wants: <phrase>" or nothing at all.
        mac = native_overlay.MACOS_SWIFT_PRESENCE
        self.assertIn('row["wants"]', mac)
        self.assertIn("rowTags", mac)
        self.assertIn('wants.isEmpty ? "" : "wants: \\(wants)"', mac)

        tk_source = inspect.getsource(native_overlay.run_native_presence)
        self.assertIn("waiting_row_wants", tk_source)
        self.assertIn('f"wants: {wants}" if wants else ""', tk_source)

    def test_finished_earns_the_primary_but_never_the_collapsed_badge(self) -> None:
        # session_finished sits in hasPrimaryAction (Review, compact layout)
        # and deliberately not in needsAttentionState: "review when ready"
        # must not wear the "blocked on you" treatment. Completed work is
        # reward/status text after expansion, not a mystery number on the
        # collapsed bubble, and the window still shows in nudges-only mode via
        # the soft-attention check.
        mac = native_overlay.MACOS_SWIFT_PRESENCE
        self.assertIn("session_finished", mac.split("func hasPrimaryAction")[1][:400])
        self.assertNotIn("session_finished", mac.split("func needsAttentionState")[1][:400])
        self.assertIn('["session_finished", "away_digest", "delivery_review_ready"].contains(stateName)', mac)
        self.assertIn('json["finished_sessions"]', mac)
        self.assertIn("waitingCount <= 0 && reviewCount <= 0", mac)
        self.assertNotIn("finishedCount > 0 ? String(finishedCount)", mac)
        self.assertIn("recently quiet", mac)

        tk_source = inspect.getsource(native_overlay.run_native_presence)
        self.assertIn("session_finished", tk_source.split("def has_primary_action()")[1][:600])
        self.assertNotIn(
            "session_finished",
            tk_source.split("else state_var.get() in {")[1][:300],
        )
        self.assertIn('activity_tone_var.get() == "attention"', tk_source)
        self.assertIn("badge_count = waiting_count or review_count", tk_source)
        # The badge disc is rasterised now, so the colour is an argument to
        # _paint_disc rather than a fill= on a Tk oval.
        self.assertIn('attention_bg if waiting_count > 0 or needs_attention else "#0052F5"', tk_source)

    def test_the_away_digest_rides_the_queue_rows(self) -> None:
        # History entries reuse the waiting-row machinery: mint/amber dots by
        # kind, Review buttons, and the calm treatment -- away_digest earns
        # the compact layout without joining the attention lists.
        mac = native_overlay.MACOS_SWIFT_PRESENCE
        self.assertIn('json["digest_rows"]', mac)
        self.assertIn('"away_digest"', mac)
        self.assertNotIn("away_digest", mac.split("func needsAttentionState")[1][:400])
        self.assertIn('kind.isEmpty ? "Open" : "Review"', mac)

        tk_source = inspect.getsource(native_overlay.run_native_presence)
        self.assertIn('payload.get("digest_rows")', tk_source)
        self.assertIn('"away_digest"', tk_source)
        self.assertNotIn(
            "away_digest",
            tk_source.split("else state_var.get() in {")[1][:300],
        )
        self.assertIn('"Review" if kind else "Open"', tk_source)

    def test_the_running_arc_orbits_the_bubble(self) -> None:
        # The owner's pick from the mockup candidates: a short mint arc
        # circling the bubble rim while a session works. Attention outranks
        # it. Reduce Motion and Quiet keep the arc as a static shape so working
        # never becomes a color-only state.
        mac = native_overlay.MACOS_SWIFT_PRESENCE
        self.assertIn("orbitLayer", mac)
        self.assertIn('CABasicAnimation(keyPath: "transform.rotation.z")', mac)
        self.assertIn("accessibilityDisplayShouldReduceMotion", mac)
        self.assertIn('let showOrbit = collapsed && window.isVisible && workingCount > 0 && !needsAttention', mac)
        self.assertIn('let animateOrbit = showOrbit && !reduceMotion && motionMode != "quiet"', mac)
        self.assertIn('orbitLayer.isHidden = !showOrbit', mac)
        self.assertIn('orbitLayer.removeAnimation(forKey: "orbit")', mac)
        self.assertIn("self.schedulePulse(after: animate ? 0.8 : (dormant ? 30.0 : 10.0))", mac)

        tk_source = inspect.getsource(native_overlay.run_native_presence)
        self.assertIn("orbit_angle_var", tk_source)
        self.assertIn('style="arc", outline="#43d9a3"', tk_source)

    def test_the_companion_mark_has_evidence_driven_expression(self) -> None:
        # The product logo remains the product logo; only the compact Companion
        # adds a tiny viewport and eyes. Gaze follows real state: active work
        # scans left/down/right, attention looks toward the badge, completion
        # looks up, and offline looks down. Significant transitions get one
        # short focus-lock rather than perpetual decorative movement.
        mac = native_overlay.MACOS_SWIFT_PRESENCE
        self.assertIn("collapsedFacePanel", mac)
        self.assertIn("collapsedLeftEye", mac)
        self.assertIn("collapsedRightEye", mac)
        self.assertIn("func updateWatcherExpression(blink: Bool = false)", mac)
        self.assertIn("CGPoint(x: 1.0, y: 0.8)", mac)
        self.assertIn("CGPoint(x: 0.0, y: -0.8)", mac)
        self.assertIn('let delivered = !deliveryReceiptID.isEmpty && deliveryReceiptID != previousDeliveryReceiptID', mac)
        self.assertIn('stateName == "offline"', mac)
        self.assertIn("func playWatcherTransition", mac)
        self.assertIn('forKey: "watcher-focus-lock"', mac)
        transition = mac.split("func playWatcherTransition")[1].split("func scheduleExpression")[0]
        self.assertIn("if !collapsed { return }", transition)
        self.assertNotIn("brandMarkView", transition)
        self.assertIn("func scheduleExpression", mac)
        self.assertIn("accessibilityDisplayShouldReduceMotion", mac)
        self.assertIn('self.collapsed && self.window.isVisible && !reduceMotion && self.motionMode == "expressive"', mac)
        self.assertIn('self.scheduleExpression(after: activelyScanning ? 1.1 : (dormant ? 30.0 : 8.0))', mac)
        self.assertIn("brandMarkView.layer?.addSublayer(expandedMark.mark)", mac)
        self.assertIn("collapsedMarkView.layer?.addSublayer(collapsedFacePanel)", mac)
        self.assertIn("self.workingCount = 0", mac.split("func applyOfflineState")[1][:900])
        self.assertIn('self.activityTone = ""', mac.split("func applyOfflineState")[1][:900])
        self.assertIn('CATransaction.setAnimationDuration((reduceMotion || motionMode == "quiet") ? 0 : 0.22)', mac)
        self.assertIn('blink && !reduceMotion && motionMode != "quiet"', mac)

        tk_source = inspect.getsource(native_overlay.run_native_presence)
        self.assertIn("expression_phase_var", tk_source)
        self.assertIn("focus_lock_ticks_var", tk_source)
        self.assertIn("_companion_expression(", tk_source)
        self.assertIn("def reduce_motion_active()", tk_source)
        self.assertIn("root.after(800 if animate_surface else (30000 if not visible_surface else 8000)", tk_source)
        self.assertIn("entered_attention or activity_changed or delivered or recovered", tk_source)
        # The eyes moved into _paint_face, which draws them into the face
        # image; the round cap survives as the Tk fallback's stroke.
        self.assertIn("capstyle=tk_module.ROUND", inspect.getsource(native_overlay._paint_face))
        self.assertIn("working_count_var.set(0)", tk_source.split("def apply_offline_state")[1][:900])
        self.assertIn('activity_tone_var.set("")', tk_source.split("def apply_offline_state")[1][:900])

    def test_grouped_rows_actions_motion_and_accessibility_share_one_contract(self) -> None:
        mac = native_overlay.MACOS_SWIFT_PRESENCE
        self.assertIn('json["activity_sections"]', mac)
        self.assertIn('row["normalized_action"]', mac)
        self.assertIn('row["_section_label"]', mac)
        self.assertIn('self.expandButton.setAccessibilityLabel("AIWatcher Companion")', mac)
        self.assertIn('preferences?["motion_mode"]', mac)
        self.assertIn('self.deliveryConfirmed = json["delivery_confirmed"] as? Bool ?? false', mac)
        self.assertIn('self.deliveryReceiptID = json["delivery_receipt_id"] as? String ?? ""', mac)
        self.assertIn('waitingRowActions[index] == "copy_fresh_start"', mac)
        self.assertIn("let remainingSections = activeSections.count - sectionIndex - 1", mac)

        tk_source = inspect.getsource(native_overlay.run_native_presence)
        self.assertIn('payload.get("activity_sections")', tk_source)
        self.assertIn('row.get("normalized_action")', tk_source)
        self.assertIn('row.get("_section_label")', tk_source)
        self.assertIn('preferences.get("motion_mode")', tk_source)
        self.assertIn('delivery_confirmed_var.set(bool(payload.get("delivery_confirmed")))', tk_source)
        self.assertIn('delivery_receipt_id_var.set(str(payload.get("delivery_receipt_id") or ""))', tk_source)
        self.assertIn('waiting_row_actions[index] == "copy_fresh_start"', tk_source)
        self.assertIn("remaining_sections = len(active_sections) - active_index - 1", tk_source)
        self.assertIn('takefocus=True', tk_source)
        self.assertIn('collapsed_canvas.bind("<Return>"', tk_source)

    def test_delivery_checkpoint_uses_one_native_review_card_on_both_platforms(self) -> None:
        mac = native_overlay.MACOS_SWIFT_PRESENCE
        self.assertIn("func openCheckpointCard()", mac)
        self.assertIn('heading.stringValue = "Review delivery checkpoint"', mac)
        self.assertIn('NSButton(title: "Confirm"', mac)
        self.assertIn('NSButton(title: "Decline"', mac)
        self.assertIn('NSButton(title: "Retry"', mac)
        self.assertIn('NSButton(title: "More details"', mac)
        self.assertIn('checkpointGoal.placeholderString = cached ? "Refreshing goal draft..." : "Enter the intended goal"', mac)
        self.assertIn('/api/companion-delivery-decision', mac)
        self.assertIn('/api/delivery-reviews?limit=1&receipt_id=', mac)
        self.assertIn('request.timeoutInterval = 3', mac)
        self.assertIn('applyCheckpointPreview(deliveryCheckpointPreview)', mac)
        self.assertIn('checkpointReviewCache[checkpointReceiptID]', mac)
        self.assertIn('let receiptID = checkpointReceiptID', mac)
        self.assertIn('Cached facts remain visible. Retry or open More details.', mac)
        self.assertIn('self.usageContext.stringValue = selected["context_label"] as? String ?? "Usage unavailable"', mac)
        self.assertIn('primaryAction == "open_delivery_card"', mac)
        self.assertIn('waiting = waiting.filter { ($0["kind"] as? String) != "delivery_confirmed" }', mac)
        self.assertIn('let animateCheckpoint = self.stateName == "delivery_review_ready" && !self.collapsed', mac)
        self.assertIn('usagePopover?.isShown == true || checkpointPopover?.isShown == true', mac)
        self.assertIn('checkpointDeclineButton.isEnabled = false', mac)
        self.assertIn('func acknowledgeCheckpointDecision(_ receiptID: String)', mac)
        self.assertIn('self.acknowledgeCheckpointDecision(submittedReceiptID)', mac)
        self.assertIn('guard stateName == "delivery_review_ready", deliveryReceiptID == receiptID', mac)
        self.assertIn('reviewedCheckpointReceiptIDs.contains(incomingDeliveryReceiptID)', mac)
        self.assertIn('func checkpointLines(', mac)
        self.assertIn('func checkpointLine(', mac)
        self.assertIn('size(withAttributes: [.font: font]).width', mac)
        self.assertIn('checkpointChecks = checkpointText(content.view, y: 286, height: 56', mac)
        self.assertIn('field.maximumNumberOfLines = max(1, Int(height / 16))', mac)
        self.assertIn('more in details', mac)
        self.assertIn('Goal inferred from the linked session. Edit if needed, then confirm.', mac)
        self.assertIn('Goal draft inferred from a commit subject. Edit if needed, then confirm.', mac)
        self.assertIn('let checkpointIdleSeconds: Double = 15.0', mac)
        self.assertIn('scheduleAutoCollapse(after: self.hasPrimaryAction() ? 6.0 : 3.0)', mac)
        self.assertIn('NSEvent.addLocalMonitorForEvents(', mac)
        self.assertIn('NSEvent.addGlobalMonitorForEvents(', mac)
        self.assertIn('self.setCollapsed(true)', mac.split('func startOutsideClickMonitoring', 1)[1].split('\n    func ', 1)[0])
        self.assertIn('matching: [.mouseMoved, .leftMouseDown, .rightMouseDown, .keyDown, .scrollWheel]', mac)
        checkpoint_idle = mac.split("func resetCheckpointIdleTimer", 1)[1].split("\n    func ", 1)[0]
        self.assertIn('self.checkpointPopover?.performClose(nil)', checkpoint_idle)
        self.assertIn('self.setCollapsed(true)', checkpoint_idle)

        tk_source = inspect.getsource(native_overlay.run_native_presence)
        self.assertIn("def open_checkpoint_card()", tk_source)
        self.assertIn('text="Review delivery checkpoint"', tk_source)
        self.assertIn('text="Confirm"', tk_source)
        self.assertIn('text="Decline"', tk_source)
        self.assertIn('text="Retry"', tk_source)
        self.assertIn('text="More details"', tk_source)
        self.assertIn('/api/companion-delivery-decision', tk_source)
        self.assertIn('/api/delivery-reviews?limit=1&receipt_id=', tk_source)
        self.assertIn('text_vars["context"].set(str(selected["context_label"]))', tk_source)
        self.assertIn('primary_action_var.get() == "open_delivery_card"', tk_source)
        self.assertIn('str(row.get("kind") or "") != "delivery_confirmed"', tk_source)
        self.assertIn('"PresenceReview.TButton"', tk_source)
        self.assertIn('checkpoint_window is not None and checkpoint_window.winfo_exists()', tk_source)
        self.assertIn('decline_button.state(["disabled"])', tk_source)
        self.assertIn('def acknowledge_checkpoint_decision()', tk_source)
        self.assertIn('acknowledge_checkpoint_decision()', tk_source)
        self.assertIn('if not _can_clear_reviewed_checkpoint(', tk_source)
        self.assertIn('if _is_stale_review_payload(', tk_source)
        self.assertIn('def compact_lines(', tk_source)
        self.assertIn('def compact_line(', tk_source)
        self.assertIn('checkpoint_font.measure(candidate)', tk_source)
        self.assertIn('more in details', tk_source)
        self.assertIn('Goal inferred from the linked session. Edit if needed, then confirm.', tk_source)
        self.assertIn('Goal draft inferred from a commit subject. Edit if needed, then confirm.', tk_source)
        self.assertIn('checkpoint_idle_ms = 15000', tk_source)
        self.assertIn('schedule_auto_collapse(6000 if has_primary_action() else 3000)', tk_source)
        self.assertIn('urllib.request.urlopen(endpoint, timeout=3)', tk_source)
        self.assertIn('apply_preview(delivery_checkpoint_preview)', tk_source)

        mac_success = mac.split('if ok {', 1)[1].split('} else {', 1)[0]
        self.assertLess(
            mac_success.index('self.acknowledgeCheckpointDecision(submittedReceiptID)'),
            mac_success.index('DispatchQueue.main.asyncAfter'),
        )
        tk_success = tk_source.split('if isinstance(payload, dict) and payload.get("ok"):', 1)[1].split(
            'confirm_button.state(["!disabled"])', 1,
        )[0]
        self.assertLess(
            tk_success.index('acknowledge_checkpoint_decision()'),
            tk_success.index('close_after_success('),
        )
        self.assertIn('Cached facts remain visible. Retry or open More details.', tk_source)
        self.assertIn('panel.bind(sequence, reset_checkpoint_idle, add="+")', tk_source)
        self.assertIn('close_checkpoint(collapse=True)', tk_source)
        self.assertIn('root.bind("<Leave>", schedule_outside_collapse, add="+")', tk_source)
        self.assertIn('root.bind("<FocusOut>", schedule_outside_collapse, add="+")', tk_source)

    def test_expanded_companion_offers_star_and_source_bound_restart(self) -> None:
        self.assertEqual(
            native_overlay.GITHUB_STAR_URL,
            "https://github.com/ai-watcher/aiwatcher-local",
        )

        mac = native_overlay.MACOS_SWIFT_PRESENCE
        self.assertIn('var starButton: NSButton!', mac)
        self.assertIn('NSButton(title: "Star us", target: self, action: #selector(openGitHub))', mac)
        self.assertIn('Data(base64Encoded: githubMarkPNG)', mac)
        self.assertIn('starButton.frame = NSRect(x: 640, y: 15 + yOff, width: 84', mac)
        self.assertIn('openURL(githubStarURL)', mac)
        self.assertIn('var restartButton: NSButton!', mac)
        self.assertIn('action: #selector(restartAIWatcher)', mac)
        self.assertIn('restartButton.image = NSImage(systemSymbolName: "arrow.clockwise"', mac)
        visibility = mac.split("func applyVisibility()", 1)[1]
        collapsed = visibility.split("if collapsed {", 1)[1].split("return", 1)[0]
        self.assertIn("starButton", collapsed)
        self.assertIn("restartButton", collapsed)
        self.assertIn('starButton.isHidden = false', mac)
        self.assertIn('restartButton.isHidden = stateName == "offline"', mac)
        self.assertIn('self.restartButton.isEnabled = false', mac)

        tk_source = inspect.getsource(native_overlay.run_native_presence)
        self.assertIn('tk.PhotoImage(data=GITHUB_MARK_PNG_BASE64)', tk_source)
        self.assertIn('text="Star us"', tk_source)
        self.assertIn('command=open_github', tk_source)
        self.assertIn('webbrowser.open(GITHUB_STAR_URL)', tk_source)
        self.assertIn('text="↻"', tk_source)
        self.assertIn('command=request_restart', tk_source)
        self.assertIn('primary_action_var.get() != "restart_aiwatcher"', tk_source)
        self.assertIn('before=collapse_button', tk_source)
        self.assertIn('expanded_width = 770', tk_source)

    def test_the_marks_ring_says_running(self) -> None:
        # The ring speaks the dashboard favicon's vocabulary: orange for
        # attention, mint #43d9a3 (the favicon's healthy-live colour) while a
        # session is working, brand blue at rest. Attention keeps priority.
        mac = native_overlay.MACOS_SWIFT_PRESENCE
        self.assertIn("workingCount > 0 ? runningMint : brandBlue", mac)
        self.assertIn("0.26, green: 0.85, blue: 0.64", mac)

        tk_source = inspect.getsource(native_overlay.run_native_presence)
        self.assertIn('"#43d9a3" if int(working_count_var.get() or 0) > 0 else "#0052F5"', tk_source)

    def test_the_running_arc_is_wide_enough_to_read(self) -> None:
        # The first arc, 2.5 wide over 17% of the circle, was too slight to
        # read as "in progress" at a glance; the owner asked for a bigger
        # ring, then a quarter more. 5 wide and a third of the circle on the
        # Swift bar, 4 wide and 120 degrees on the Tk canvas, which is 36
        # across rather than 52. The path is inset by half the stroke so the
        # outer edge sits on the bubble's rim instead of clipping.
        mac = native_overlay.MACOS_SWIFT_PRESENCE
        self.assertIn("orbitLayer.lineWidth = 5", mac)
        self.assertIn("orbitLayer.path = CGPath(ellipseIn: CGRect(x: 2.5, y: 2.5, width: 47, height: 47)", mac)
        self.assertIn("orbitLayer.strokeEnd = 0.33", mac)

        tk_source = inspect.getsource(native_overlay.run_native_presence)
        self.assertIn("extent=120", tk_source)
        # The width is brand_mark.ORBIT_STROKE now, because the mark's size is
        # derived from it -- the arc's inner edge is what the mark must clear.
        self.assertIn('style="arc", outline="#43d9a3", width=bubble.orbit_stroke', tk_source)
        self.assertEqual(native_overlay.brand_mark.ORBIT_STROKE, 4.0)

    def test_a_hard_gate_is_never_the_quietest_state(self) -> None:
        # A prompt or command gate holds the user's own prompt until they act,
        # and a reviewer sat with one open and did not notice: the collapsed
        # bubble's only attention signal was the mark's 2.5-point ring turning
        # orange, and a gate carries no count, so it showed less than a
        # control review does. Hard gates now get the full orange rim,
        # pulsing; a "!" badge in place of the missing count; and the bar
        # opens itself once on entry and does not fold away while the gate
        # is pending. Softer attention keeps the rim steady and the calmer
        # treatment.
        mac = native_overlay.MACOS_SWIFT_PRESENCE
        self.assertIn('func isHardGate() -> Bool {\n        return ["prompt_gate", "command_gate"].contains(stateName)', mac)
        self.assertIn("rimLayer = CAShapeLayer()", mac)
        self.assertIn("rimLayer.lineWidth = 5", mac)
        self.assertIn("rimLayer.isHidden = !collapsed || !needsAttention", mac)
        self.assertIn('rimLayer.opacity = (hardGate && !reduceMotion && motionMode != "quiet" && !pulseOn) ? 0.3 : 1.0', mac)
        self.assertIn('(hardGate ? "!" : "")', mac)
        self.assertIn("waitingCount <= 0 && reviewCount <= 0 && !hardGate", mac)
        self.assertIn("if (isHardGate() && !wasHardGate || newCheckpoint) && collapsed", mac)
        auto_collapse = mac.split("func scheduleAutoCollapse", 1)[1].split("\n    func ", 1)[0]
        self.assertIn("if self.isHardGate() {\n                    return", auto_collapse)
        # The rim replaces the flooded-ground and count-badge treatments the
        # soft states never had; they still draw no rim when expanded.
        self.assertNotIn("session_finished", mac.split("func isHardGate")[1][:200])

        tk_source = inspect.getsource(native_overlay.run_native_presence)
        self.assertIn('hard_gate = state_var.get() in {"prompt_gate", "command_gate"}', tk_source)
        # The rim is the layout's, not a typed box; brand_mark derives it as
        # the largest centred circle inside the canvas. It is rasterised now,
        # with _paint_ring keeping the Tk oval as its fallback.
        self.assertIn(
            "_paint_ring(tk, collapsed_canvas, bubble.rim, bubble.orbit_stroke, rim_colour)",
            tk_source,
        )
        self.assertIn(
            "canvas.create_oval(*rect, outline=colour, width=stroke)",
            inspect.getsource(native_overlay._paint_ring),
        )
        self.assertIn('rim_colour = "#f8cdb5"', tk_source)
        self.assertIn('badge_text = str(badge_count) if badge_count > 0 else ("!" if hard_gate else "")', tk_source)
        self.assertIn('(incoming_state in {"prompt_gate", "command_gate"} and not was_hard_gate)', tk_source)
        self.assertIn("or delivered", tk_source)
        self.assertIn('if state_var.get() in {"prompt_gate", "command_gate"}:\n                        return', tk_source)

    def test_tk_presence_opens_dashboard_and_prompt_without_session_claim(self) -> None:
        source = inspect.getsource(native_overlay.run_native_presence)

        self.assertIn("Watching quietly", source)
        self.assertIn("toggle_collapsed", source)
        self.assertIn("state_var", source)
        self.assertIn("pulse_var", source)
        self.assertIn("#ed6a24", source)
        self.assertIn('"#ffffff" if collapsed.get() else "#090d14"', source)
        self.assertIn("PresenceAttention.TButton", source)
        self.assertNotIn('"proof_pending", "needs_review"', source)
        self.assertIn("continue_here", source)
        self.assertIn("run_original_prompt", source)
        self.assertIn("\"decision\": \"run_original\"", source)
        self.assertIn("skip_current", source)
        self.assertIn("/api/handoff-decision", source)
        self.assertIn("/api/companion-skip", source)
        self.assertIn("/api/handoff-receipts-viewed", source)
        self.assertIn("control_review", source)
        self.assertIn("cursor=\"fleur\"", source)
        self.assertIn("webbrowser.open(url)", source)
        self.assertIn("webbrowser.open(prompt_url or url)", source)
        self.assertIn("scan_now", source)
        self.assertIn("/api/companion-state", source)
        self.assertIn("/api/companion-scan", source)
        self.assertIn("text=\"Plan\"", source)
        self.assertIn("text=\"Scan\"", source)
        self.assertIn("text=\"UI\"", source)
        # The mark goes through the painting helper now, which prefers an
        # anti-aliased image and keeps _draw_brand_mark as the fallback for a
        # Tk that cannot read PNG. tests/test_brand_mark.py covers both paths.
        self.assertIn("_paint_brand_mark", source)
        self.assertIn("#0052F5", source)
        self.assertIn("collapsed_button_motion", source)
        self.assertIn("collapsed_button_release", source)
        self.assertIn("set_collapsed(True)", source)
        self.assertIn("resize_window(collapsed_width, collapsed_height)", source)
        self.assertIn("window_box.update(x=new_x, y=new_y)", source)
        self.assertNotIn('root.geometry(f"{collapsed_width}x{collapsed_height}")', source)
        self.assertIn("root.after(3000, refresh_state)", source)
        self.assertIn("has_primary_action", source)
        self.assertIn("schedule_auto_collapse", source)
        self.assertIn('primary_label_var.set("Restart")', source)
        self.assertIn('primary_action_var.set("restart_aiwatcher")', source)
        self.assertIn("_launch_aiwatcher_restart(url, position, visibility, interval)", source)
        self.assertIn('if state_var.get() == "offline":', source)
        self.assertIn("textvariable=primary_label_var", source)
        self.assertIn("primary_runtime_available_var", source)
        self.assertIn("/api/runtime-return", source)
        self.assertIn("if primary_runtime_available_var.get()", source)
        self.assertIn("Clipboard has text", source)
        self.assertIn("Click Replace to copy Fresh Start", source)
        self.assertIn("pending_clipboard_override_session_var", source)
        # Asserted per state rather than as one literal set: the previous form
        # pinned the exact spelling of the line, so adding a state broke it for
        # formatting reasons rather than behavioural ones.
        primary_states = source[source.index("def has_primary_action()"):][:600]
        for state in ("prompt_gate", "control_recommended", "optimize_available",
                      "clipboard_confirm", "session_waiting", "compact_recommended"):
            with self.subTest(state=state):
                self.assertIn(state, primary_states)
        self.assertIn("visibility: str = \"always\"", source)
        self.assertIn("_foreground_looks_like_ai_work", source)
        self.assertIn("root.withdraw()", source)

        mac_source = native_overlay.MACOS_SWIFT_PRESENCE
        self.assertIn("visibilityMode", mac_source)
        self.assertIn("NSWorkspace.shared.frontmostApplication", mac_source)
        self.assertIn("foregroundLooksLikeAIWork", mac_source)
        self.assertIn('visibilityMode == "ai-apps"', mac_source)

    def test_presence_visibility_uses_windows_foreground_api(self) -> None:
        helper_source = inspect.getsource(native_overlay._windows_foreground_text)
        main_source = inspect.getsource(native_overlay.main)

        self.assertIn("GetForegroundWindow", helper_source)
        self.assertIn("GetWindowTextW", helper_source)
        self.assertIn("tasklist", helper_source)
        self.assertIn("--visibility", main_source)
        self.assertIn("visibility=args.visibility", main_source)

    def test_macos_tray_has_console_prompt_scan_and_quit(self) -> None:
        source = native_overlay.MACOS_SWIFT_TRAY

        self.assertIn("NSStatusBar.system.statusItem", source)
        self.assertIn('"AIW"', source)
        self.assertIn("Open Console", source)
        self.assertIn("Plan Prompt", source)
        self.assertIn("Scan Now", source)
        self.assertIn("Quit AIWatcher Menu", source)
        self.assertIn("/api/companion-scan", source)

    def test_windows_tray_uses_shell_notify_icon(self) -> None:
        source = inspect.getsource(native_overlay._run_windows_tray)

        self.assertIn("Shell_NotifyIconW", source)
        self.assertIn("CreatePopupMenu", source)
        self.assertIn("Open Console", source)
        self.assertIn("Plan Prompt", source)
        self.assertIn("Scan Now", source)

    def test_the_running_arc_spins_on_a_frame_clock_not_the_pulse_tick(self) -> None:
        # The arc advanced 103 degrees per 800ms pulse: three frames to a
        # revolution, which reads as a stutter rather than a spin. The angle
        # now belongs to spin_orbit, which nudges the arc's own canvas item --
        # update_attention_style rebuilds both canvases and is far too heavy to
        # run at frame rate.
        source = inspect.getsource(native_overlay.run_native_presence)
        self.assertIn("orbit_frame_ms = 50", source)
        self.assertIn("orbit_step_degrees = 9", source)
        self.assertIn("def spin_orbit()", source)
        self.assertNotIn("- 103) % 360", source)

        spin = source[source.index("def spin_orbit()"):][:1400]
        self.assertIn("collapsed_canvas.itemconfigure(item, start=orbit_angle_var.get())", spin)
        # Reduced motion, quiet mode and an unmapped window each stop it dead,
        # and a rebuilt canvas must not be nudged through a stale item id.
        self.assertIn("not reduce_motion_active()", spin)
        self.assertIn('motion_mode_var.get() != "quiet"', spin)
        self.assertIn("root.winfo_viewable()", spin)
        self.assertIn('orbit_item["id"] = None', source)

        # The frame timer exists only while there is an arc to move: a bar
        # that sits open all day must cost nothing while nothing is running,
        # so spin_orbit returns instead of idling, and the redraw that draws
        # an arc is what starts it again -- without ever stacking two timers.
        self.assertIn('orbit_item["running"] = False\n            return', spin)
        self.assertIn('if not orbit_item["running"]:', source)
        self.assertIn('orbit_item["running"] = True', source)

    def test_the_bar_buttons_are_flat_and_dark_rather_than_stock_clam_chips(self) -> None:
        # clam's stock button is a light grey chip with a bevel, which on this
        # dark bar read as a dialog from another decade.
        source = inspect.getsource(native_overlay.run_native_presence)
        self.assertIn('"background": "#1b2636"', source)
        self.assertIn('"borderwidth": 0', source)
        self.assertIn('"relief": "flat"', source)
        self.assertIn('style.map("Presence.TButton"', source)
        self.assertIn('style.map("PresenceMini.TButton"', source)
        # The attention chip maps its own oranges rather than the dark fills,
        # so its map is spelled across several lines.
        self.assertIn('("pressed", "#b84816")', source)
        self.assertEqual(source.count("style.map("), 4)
        # Nothing on the dark bar is a near-white chip any more.
        self.assertNotIn("#f2f6fb", source)

    def test_main_routes_tray_mode_separately_from_presence(self) -> None:
        source = inspect.getsource(native_overlay.main)

        self.assertIn("--tray", source)
        self.assertIn("run_native_tray", source)
        self.assertIn("run_native_presence", source)

    def test_the_connecting_subtitle_fits_on_one_line(self) -> None:
        # The bar's height is sized for a single subtitle line, so a subtitle
        # wider than the label's 250px wraplength wraps and pushes the row
        # beneath it off the bottom of the window. Measured in the label's
        # font (Helvetica 9), the original wording -- "Dashboard is starting.
        # Its first scan can take a moment." -- is 302px and did exactly that.
        # This wording is 238px. Pinned because nothing on this branch
        # measures it; the pixel-accurate guard arrives with set_subtitle.
        source = inspect.getsource(native_overlay)
        self.assertIn("Dashboard starting. First scan can be slow.", source)
        self.assertNotIn("Dashboard is starting. Its first scan can take a moment.", source)

    def test_an_unanswered_probe_is_not_yet_a_claim_that_the_ui_is_down(self) -> None:
        # A probe that did not answer says "not known yet", not "it is down":
        # the dashboard's first scan over a large local history takes tens of
        # seconds and every probe during it fails. Painting "UI offline" there
        # offered Restart, which starts that scan again, so the false alarm
        # renewed itself. Offline must outlive both a failure count and the
        # scan window before it is claimed.
        source = inspect.getsource(native_overlay.run_native_presence)
        self.assertIn("offline_after_failures = 3", source)
        self.assertIn("offline_after_seconds = 45.0", source)
        self.assertIn("def apply_connecting_state", source)

        refresh = source[source.index("def refresh_state()"):][:3000]
        failure_branch = refresh[refresh.index("def settle()"):]
        self.assertIn("apply_connecting_state()", failure_branch)
        self.assertIn("float(probe[\"failures\"]) >= offline_after_failures", failure_branch)
        self.assertIn("time.monotonic() - unreachable_since >= offline_after_seconds", failure_branch)
        # A good read has to clear the budget, or one slow response early on
        # would leave the count armed for the rest of the session.
        self.assertIn("probe[\"failures\"] = 0.0", source)
        self.assertIn("probe[\"last_ok\"] = time.monotonic()", source)

        # Waiting offers no button and claims nothing: "connecting" is absent
        # from both the primary-action set and the force-show set, so a
        # dashboard that is merely starting cannot pop the bubble open or
        # present Restart.
        primary_states = source[source.index("def has_primary_action()"):][:600]
        self.assertNotIn("connecting", primary_states)
        show_window = source[source.index("def should_show_window()"):][:600]
        self.assertNotIn("connecting", show_window)

        # The request stays off the Tk main thread. Blocking it froze the bar
        # for the whole timeout on every tick, worst exactly when the dashboard
        # was slow and every probe spent its full budget. The worker may only
        # touch the dict -- Tk calls from another thread are not safe.
        self.assertIn("threading.Thread(target=fetch, daemon=True).start()", refresh)
        worker = refresh[refresh.index("def fetch()"):refresh.index("def settle()")]
        self.assertIn("urllib.request.urlopen(request_url, timeout=2.5)", worker)
        self.assertNotIn("root.", worker)
        self.assertNotIn("_var.set(", worker)

        # The macOS bar is the same contract, so the two cannot disagree.
        mac = native_overlay.MACOS_SWIFT_PRESENCE
        self.assertIn("static let offlineAfterFailures = 3", mac)
        self.assertIn("static let offlineAfterSeconds: Double = 45.0", mac)
        self.assertIn("func applyConnectingState()", mac)
        self.assertIn("self.probeFailures >= Self.offlineAfterFailures", mac)
        self.assertIn("Date().timeIntervalSince(unreachableSince) >= Self.offlineAfterSeconds", mac)
        self.assertIn("self.probeFailures = 0", mac)
        self.assertIn("self.lastProbeOK = Date()", mac)


if __name__ == "__main__":
    unittest.main()


class MacosSwiftOverlaySourceTests(unittest.TestCase):
    def test_swift_overlay_source_typechecks(self) -> None:
        """The Swift companion is the macOS delivery path and is stored as a
        Python string, so nothing parses it until a developer on a Mac triggers
        an overlay. A typo here is a window that never opens, reported as
        "Overlay: opened".

        Gated on macOS, not merely on swiftc: the Linux runners ship a Swift
        toolchain too, and it typechecks this file right up to `import Cocoa`,
        which is macOS-only. Checking for the compiler alone turned a
        platform-specific source file into a failure on every Linux job.

        In CI one macOS job owns it (see AIWATCHER_SWIFT_TYPECHECK in
        ci.yml): this source does not vary by Python version, so four macOS
        jobs would pay for the same answer. The gate is on the flag rather
        than on a version number so that a developer on a Mac still gets the
        check whatever Python they run -- the system one here is 3.9, which
        the macOS matrix does not even cover.
        """
        import os
        import shutil as _shutil
        import subprocess
        import sys as _sys
        import tempfile

        swiftc = _shutil.which("swiftc")
        if _sys.platform != "darwin" or not swiftc:
            self.skipTest("the macOS SDK is needed to typecheck a Cocoa source file")
        if os.environ.get("CI") and os.environ.get("AIWATCHER_SWIFT_TYPECHECK") != "1":
            self.skipTest("another macOS job owns the swiftc typecheck in CI")
        # Both embedded Cocoa sources, not just the nudge overlay: the presence
        # bar is the one that changes most and a typo there is a Companion that
        # silently never draws.
        sources = {
            "overlay": native_overlay.MACOS_SWIFT_OVERLAY,
            "presence": native_overlay.MACOS_SWIFT_PRESENCE,
        }
        for name, source in sources.items():
            with self.subTest(source=name):
                with tempfile.NamedTemporaryFile("w", suffix=".swift", delete=False, encoding="utf-8") as handle:
                    handle.write(source)
                    path = handle.name
                try:
                    completed = subprocess.run([swiftc, "-typecheck", path], capture_output=True, text=True)
                finally:
                    os.unlink(path)
                self.assertEqual(completed.returncode, 0, f"Swift {name} source does not typecheck:\n{completed.stderr}")


class ElideToWidthTests(unittest.TestCase):
    """A row label may only use the width the row's button left behind."""

    @staticmethod
    def _measure(text: str) -> int:
        # A fixed-width stand-in for a font's measure(); the real one is
        # proportional, but the helper only asks that it grow with the prefix.
        return 10 * len(text)

    def test_text_that_fits_is_returned_untouched(self) -> None:
        self.assertEqual(native_overlay._elide_to_width("abcde", self._measure, 50), "abcde")

    def test_a_long_line_is_cut_and_marked(self) -> None:
        # 8 characters of budget once the ellipsis has taken its own 10px.
        self.assertEqual(
            native_overlay._elide_to_width("abcdefghijklmno", self._measure, 90),
            "abcdefgh…",
        )

    def test_the_cut_does_not_leave_a_dangling_separator(self) -> None:
        # Cutting mid-separator would render a row promising a field that is
        # not there; the trailing separator goes with it.
        self.assertEqual(
            native_overlay._elide_to_width("project · tool", self._measure, 100),
            "project…",
        )

    def test_no_room_at_all_degrades_instead_of_raising(self) -> None:
        self.assertEqual(native_overlay._elide_to_width("abc", self._measure, 5), "…")
        self.assertEqual(native_overlay._elide_to_width("abc", self._measure, 0), "")
        self.assertEqual(native_overlay._elide_to_width("", self._measure, 99), "")


class WaitingRowLayoutTests(unittest.TestCase):
    """The row's button must survive a long label, and the row must be clickable.

    Tk hands out a row's width in packing order, so an expanding label packed
    before the button leaves it nothing: the button stayed in the widget tree
    and drew at zero width, which read as a row that could not be clicked.
    The widget tree needs a display to build, so this reads the source.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.source = inspect.getsource(native_overlay.run_native_presence)

    def test_the_button_is_packed_before_the_expanding_label(self) -> None:
        block = self.source[self.source.index("row_widgets: list[tuple["):]
        block = block[:block.index("row_widgets.append(")]
        self.assertLess(
            block.index('row_button.pack(side="right")'),
            block.index('row_label.pack(side="left", fill="x", expand=True)'),
        )

    def test_repacking_the_button_keeps_it_ahead_of_the_label(self) -> None:
        # pack_forget()/pack() would otherwise append it to the end of the
        # packing order again and bring the bug straight back.
        repacks = re.findall(r'row_widgets\[index\]\[2\]\.pack\([^)]*\)', self.source)
        self.assertTrue(repacks)
        for call in repacks:
            self.assertIn("before=row_widgets[index][1]", call)

    def test_the_whole_row_opens_it_not_only_the_button(self) -> None:
        self.assertIn('target.bind("<Button-1>"', self.source)

    def test_a_row_with_no_action_stays_inert(self) -> None:
        block = self.source[self.source.index("def open_waiting_row"):]
        self.assertIn('waiting_row_actions[index] == "none"', block[:600])

    def test_the_label_is_elided_to_the_space_the_button_left(self) -> None:
        self.assertIn("_elide_to_width(full_text, row_font.measure, row_text_limit(index))", self.source)


class SubtitleFitTests(unittest.TestCase):
    """The bar's subtitle must stay on one line.

    expanded_height is sized for a single subtitle line, so a wrapped subtitle
    pushes the rows beneath it off the bottom of the window. The Optimize
    state did exactly that: its subtitle, cut to 46 characters, measured 251px
    against a 250px wraplength -- one pixel over -- and the row below lost its
    button off the bottom edge. The widget tree needs a display, so this reads
    the source.
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.source = inspect.getsource(native_overlay.run_native_presence)

    def test_the_subtitle_has_exactly_one_entry_point(self) -> None:
        # Any other writer could put an unfitted string in the label.
        self.assertEqual(self.source.count("subtitle_var.set("), 1)
        block = self.source[self.source.index("def set_subtitle("):]
        self.assertIn("subtitle_var.set(", block[:300])

    def test_the_entry_point_fits_the_text_in_pixels(self) -> None:
        block = self.source[self.source.index("def set_subtitle("):]
        self.assertIn("_elide_to_width(", block[:300])
        self.assertIn("subtitle_font.measure", block[:300])

    def test_the_label_and_the_cap_share_one_number(self) -> None:
        # Stated twice, they drift, and the drift is invisible until a
        # subtitle wraps and eats the row below.
        self.assertIn("wraplength=SUBTITLE_WRAP_PX", self.source)
        self.assertNotIn("wraplength=250", self.source)

    def test_no_character_cap_survives_on_the_subtitle_path(self) -> None:
        # A character count cannot hold a pixel contract on a proportional
        # font; that mismatch is the whole bug.
        self.assertNotIn("subtitle_var.get()[:46]", self.source)
        self.assertNotIn('or "Watching quietly")[:46]', self.source)

    def test_the_optimize_subtitle_is_the_regression_case(self) -> None:
        # Fixed-width stand-in: 6px per character puts the real Optimize
        # subtitle well past the 250px wrap, so it must come back elided.
        text = "5 review groups; top group: 2 older session records. Organization only."
        fitted = native_overlay._elide_to_width(text, lambda value: 6 * len(value), 250)
        self.assertTrue(fitted.endswith("…"))
        self.assertLessEqual(6 * len(fitted), 250)


class PresenceDragTests(unittest.TestCase):
    """The bar is draggable from anywhere, which must not steal row clicks.

    A Tk toplevel binding fires for every descendant, so the bar's drag
    handlers run on presses that land on its buttons as well. They are only
    safe there if the grab is measured against the window and a click has room
    to be imprecise.
    """

    def test_the_grab_is_measured_against_the_window_not_the_widget(self) -> None:
        # Window parked at (500, 20); the press lands on a row button near the
        # right edge, 7px into that button. The grab is 240px into the window,
        # not 7 -- measuring the widget is what made the bar jump to the
        # pointer and cancelled the Open click.
        self.assertEqual(
            native_overlay._drag_grab_offset((740, 60), (500, 20)),
            (240, 40),
        )

    def test_a_drag_keeps_the_grabbed_point_under_the_pointer(self) -> None:
        grab = native_overlay._drag_grab_offset((740, 60), (500, 20))
        pointer = (760, 95)
        moved = (pointer[0] - grab[0], pointer[1] - grab[1])
        self.assertEqual(moved, (520, 55))
        # The button the press started on is still under the pointer, so the
        # release still reaches it.
        self.assertEqual((moved[0] + grab[0], moved[1] + grab[1]), pointer)

    def test_a_click_that_jitters_is_not_a_drag(self) -> None:
        press = (740, 60)
        for pointer in ((740, 60), (741, 60), (742, 61), (740, 63)):
            self.assertFalse(native_overlay._drag_has_travelled(press, pointer), pointer)
        self.assertTrue(native_overlay._drag_has_travelled(press, (744, 60)))
        self.assertTrue(native_overlay._drag_has_travelled(press, (738, 62)))

    def test_the_bar_and_the_bubble_share_one_travel_rule(self) -> None:
        source = inspect.getsource(native_overlay.run_native_presence)
        # The grab and the threshold both come from the helpers, and nothing
        # reads the widget-local coordinates for a drag any more.
        self.assertIn("_drag_grab_offset(", source)
        self.assertEqual(source.count("_drag_has_travelled("), 2)
        self.assertNotIn('drag_start["x"] = int(event.x)', source)


if __name__ == "__main__":
    unittest.main()
