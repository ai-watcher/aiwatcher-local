import unittest

from aiwatcher_cli.finish_check import build_finish_check


class FinishCheckTests(unittest.TestCase):
    def review(self, checks=(), **fields):
        return {"snapshot": {"head_sha": "a" * 40}, "current_state_matches": True,
                "verifications": list(checks), **fields}

    def check(self, status="passed", **fields):
        return {"runner": "pytest", "scope": "project_default", "status": status,
                "exact_state": True, "finished_at": "2026-11-24T10:00:00+00:00", **fields}

    def test_missing_is_not_a_claim_that_testing_was_skipped(self):
        result = build_finish_check(self.review())
        self.assertEqual(result["status"], "missing")
        self.assertIn("outside its view", result["detail"])

    def test_stale_pass_does_not_clear_gap(self):
        result = build_finish_check(self.review([self.check(exact_state=False)]))
        self.assertEqual(result["status"], "stale")
        self.assertTrue(result["needs_attention"])

    def test_new_default_check_clears_prior_same_runner_failure(self):
        result = build_finish_check(self.review([
            self.check("failed", finished_at="2026-11-24T09:00:00+00:00"), self.check(),
        ]))
        self.assertEqual(result["status"], "recorded")
        self.assertFalse(result["needs_attention"])

    def test_different_runner_or_target_cannot_hide_failure(self):
        for failure in (self.check("failed", runner="lint"), self.check("failed", scope="targeted")):
            result = build_finish_check(self.review([failure, self.check()]))
            self.assertEqual(result["status"], "failed")

    def test_named_check_orders_by_time_not_timezone_text(self):
        result = build_finish_check(self.review([
            self.check("failed", runner="npm run check", scope="named_check",
                       finished_at="2026-11-24T10:00:00+02:00"),
            self.check(runner="npm run check", scope="named_check",
                       finished_at="2026-11-24T09:00:00Z"),
        ]))
        self.assertEqual(result["status"], "recorded")

    def test_unknown_end_time_cannot_hide_failure(self):
        result = build_finish_check(self.review([self.check("failed", finished_at=None), self.check()]))
        self.assertEqual(result["status"], "failed")

    def test_changed_checkout_does_not_reuse_old_pass(self):
        result = build_finish_check(self.review([self.check()], current_state_matches=False))
        self.assertEqual(result["status"], "changed")

    def test_unreadable_evidence_never_reports_pass(self):
        result = build_finish_check(self.review([self.check()], snapshot={"evidence_available": False}))
        self.assertEqual(result["status"], "unavailable")

    def test_pending_is_not_reported_as_running_or_passed(self):
        result = build_finish_check(self.review([self.check("incomplete")]))
        self.assertEqual(result["status"], "pending")
        self.assertNotIn("still running", result["detail"])

    def test_dismissal_key_changes_with_new_checks_or_current_state(self):
        first = build_finish_check(self.review())
        self.assertNotEqual(first["key"], build_finish_check(self.review([self.check()]))["key"])
        self.assertNotEqual(first["key"], build_finish_check(self.review(finish_state={"head": "b"})) ["key"])

    def test_request_does_not_claim_paths_are_diff_since_check(self):
        result = build_finish_check(self.review())
        self.assertIn("not a reconstructed diff", result["path_note"])
        self.assertIn("do not reset", result["request"])
