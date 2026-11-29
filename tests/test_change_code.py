import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aiwatcher_cli.change_code import build_code_evidence
from aiwatcher_cli.change_lens import build_change_lens
from aiwatcher_cli.delivery_review import build_work_receipt
from aiwatcher_cli.outcome_evidence import verification_git_fingerprint


class CodeEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        self.env = patch.dict(os.environ, AIWATCHER_STATE_FILE=str(self.root / 'state.json'))
        self.env.start()
        self.addCleanup(self.env.stop)
        self.git('init', '-b', 'main')
        self.git('config', 'user.name', 'Test')
        self.git('config', 'user.email', 'test@example.com')
        (self.repo / 'app.py').write_text('def old():\n    return 1\n')
        self.git('add', '.')
        self.git('commit', '-m', 'initial')
        self.git('update-ref', 'refs/remotes/origin/main', 'HEAD')
        self.git('switch', '-c', 'feature')
        self.git('config', 'branch.feature.remote', 'origin')
        self.git('config', 'branch.feature.merge', 'refs/heads/main')

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.repo), *args], stderr=subprocess.DEVNULL, text=True).strip()

    def review(self):
        row = build_work_receipt(str(self.repo), event_status='candidate', sessions=[], persist=False).to_json()
        row['current_state_matches'] = True
        return row

    def test_equal_remote_main_does_not_select_older_history(self):
        row = self.review()
        self.assertEqual(row['snapshot']['base_sha'], self.git('rev-parse', 'HEAD'))
        self.assertEqual(row['snapshot']['commit_shas'], [])

    def test_staged_unstaged_untracked_and_real_imports(self):
        (self.repo / 'helper.py').write_text('def help_me():\n    return 2\n')
        (self.repo / 'app.py').write_text('from helper import help_me\ndef old():\n    return help_me()\n')
        self.git('add', 'app.py')
        (self.repo / 'app.py').write_text('from helper import help_me\ndef old():\n    return help_me() + 1\n')
        row = self.review()
        code = build_code_evidence(str(self.repo), row)
        self.assertTrue(code['available'])
        self.assertEqual(code['total'], 2)
        self.assertEqual(code['links'], [{'from': 'app.py', 'to': 'helper.py'}])
        self.assertEqual(code['files'][0]['symbols'], [{'name': 'old', 'status': 'changed'}])
        row['code_evidence'] = code
        lens = build_change_lens(row)
        self.assertIn('-->|imports|', lens['mermaid'])
        self.assertIn('old', lens['markdown'])
        self.assertNotIn('changed files', lens['mermaid'])
        self.assertNotIn('return help_me()', lens['markdown'])

    def test_new_edit_invalidates_preview_and_creates_distinct_receipt(self):
        first = self.review()
        (self.repo / 'app.py').write_text('def old():\n    return 3\n')
        second = self.review()
        self.assertNotEqual(first['receipt_id'], second['receipt_id'])
        self.assertFalse(build_code_evidence(str(self.repo), first)['available'])

    def test_no_links_produces_no_diagram_and_symlinks_not_read(self):
        (self.repo / 'notes.py').symlink_to(self.root / 'outside.py')
        (self.root / 'outside.py').write_text('def secret(): pass')
        row = self.review()
        code = build_code_evidence(str(self.repo), row)
        self.assertEqual(code['files'][0]['analysis'], 'Link omitted')
        row['code_evidence'] = code
        self.assertEqual(build_change_lens(row)['mermaid'], '')

    def test_edit_during_analysis_discards_entire_preview(self):
        (self.repo / 'app.py').write_text('def old():\n    return 5\n')
        row = self.review()
        state = verification_git_fingerprint(str(self.repo))
        with patch('aiwatcher_cli.change_code.verification_git_fingerprint',
                   side_effect=[state, {**state, 'dirty_fingerprint': 'changed'}]):
            code = build_code_evidence(str(self.repo), row)
        self.assertFalse(code['available'])
        self.assertNotIn('files', code)

    def test_changed_functions_ignore_formatting_and_deleted_function_is_visible(self):
        (self.repo / 'app.py').write_text('def old( ):\n  return 1\n')
        self.assertEqual(build_code_evidence(str(self.repo), self.review())['files'][0]['symbols'], [])
        (self.repo / 'app.py').unlink()
        row = build_code_evidence(str(self.repo), self.review())['files'][0]
        self.assertEqual(row['status'], 'removed')
        self.assertEqual(row['symbols'], [{'name': 'old', 'status': 'removed'}])
