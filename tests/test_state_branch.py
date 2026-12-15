import re
import unittest
from pathlib import Path

WF = Path(__file__).resolve().parents[1] / '.github' / 'workflows' / 'skan.yml'


class StateBranchIsolation(unittest.TestCase):
    def setUp(self):
        self.t = WF.read_text(encoding='utf-8')

    def test_restore_does_not_checkout_whole_state_tree(self):
        self.assertNotIn('git checkout FETCH_HEAD -- .', self.t)
        self.assertIn('STATE_RESTORE=', self.t)
        self.assertIn('settings\\.json', self.t)

    def test_save_clears_index_forcefully(self):
        self.assertIn('git rm -r -q -f --cached .', self.t)
        self.assertNotRegex(self.t, r'git rm -r -q --cached \.')

    def test_no_github_schedule(self):
        self.assertNotIn('\n  schedule:', self.t)


if __name__ == '__main__':
    unittest.main()
