import unittest

from aiwatcher_cli.change_lens import build_change_lens
from aiwatcher_cli.finish_check import build_finish_check


class ChangeLensTests(unittest.TestCase):
    def test_missing_source_has_no_map_prompts_or_export(self):
        row = self.review()
        row["snapshot"]["evidence_available"] = False
        lens = build_change_lens(row)
        self.assertFalse(lens["available"])
        self.assertEqual(lens["focus"], [])
        self.assertEqual(lens["mermaid"], "")
        self.assertEqual(lens["markdown"], "")

    def test_dirty_review_discloses_uncommitted_edits_are_excluded(self):
        row = self.review()
        row["snapshot"]["clean"] = False
        self.assertFalse(build_change_lens(row)["export_available"])

    def review(self):
        row = {"snapshot": {"base_sha": "a" * 40, "head_sha": "b" * 40,
                "branch": "feature/checkout", "changed_files": ["src/pay.py", "tests/test_pay.py"],
                "changed_file_count_total": 2, "commit_count_total": 1,
                "commit_summaries": [{"subject": "Fix checkout retries"}]},
                "event": {"status": "candidate"}, "current_state_matches": True}
        row["finish_check"] = build_finish_check(row)
        return row

    def test_local_milestone_has_portable_map_and_scoped_review_focus(self):
        lens = build_change_lens(self.review())
        self.assertEqual(lens["status"], "Local milestone")
        self.assertFalse(lens["export_available"])
        self.assertEqual(lens["mermaid"], "")
        self.assertEqual(lens["markdown"], "")

    def test_untrusted_subjects_and_paths_cannot_inject_html_or_mermaid(self):
        review = self.review()
        review["snapshot"]["changed_files"] = ['<script>alert(1)</script>', '```\nclick head "https://evil.invalid"']
        review["snapshot"]["commit_summaries"] = [{"subject": '<img src=x onerror=alert(1)> ```'}]
        lens = build_change_lens(review)
        self.assertNotIn("<script>", lens["markdown"])
        self.assertNotIn("<img", lens["markdown"])
        self.assertNotIn("evil.invalid", lens["mermaid"])
        self.assertEqual(lens["markdown"].count("```"), 0)

    def test_partial_and_stale_states_are_visible_in_export(self):
        review = self.review()
        review["current_state_matches"] = False
        review["snapshot"].update(files_complete=False, changed_file_count_total=501)
        lens = build_change_lens(review)
        self.assertFalse(lens["export_available"])
        self.assertTrue(lens["partial"])

    def test_diagram_uses_only_valid_git_identifiers(self):
        review = self.review()
        review["snapshot"]["head_sha"] = '\"] --> injected'
        self.assertEqual(build_change_lens(review)["mermaid"], '')

    def test_later_summary_approval_does_not_reconfirm_an_old_checkpoint(self):
        review = self.review()
        review.update(approval_valid=True, approval={"evidence_hash": "new"},
                      review_decision={"status": "confirmed", "evidence_hash": "old"})
        self.assertEqual(build_change_lens(review)["checkpoint_label"], "Checkpoint confirmation stale")
