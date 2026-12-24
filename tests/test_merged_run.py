import hashlib
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import merged_run


class MergeRunTests(unittest.TestCase):
    def test_run_is_selected_by_exact_vcs_commit_and_plan(self):
        sha = 'a' * 40
        plan = {'format_version': '1.2', 'resource_changes': []}
        fingerprint = hashlib.sha256(merged_run.summarize(plan).encode()).hexdigest()
        workspace = {'data': {'attributes': {'auto-apply': False, 'vcs-repo': {'identifier': merged_run.REPO, 'branch': 'dev'}}}}
        listing = {'data': [{'id': 'run-ABC', 'relationships': {'configuration-version': {'data': {'id': 'cv-ABC'}}}}]}
        ingress = {'data': {'attributes': {'commit-sha': sha, 'branch': 'dev', 'identifier': merged_run.REPO, 'is-pull-request': False}}}
        run = {'data': {'attributes': {'plan-only': False, 'status': 'planned', 'actions': {'is-confirmable': True}}, 'relationships': {'workspace': {'data': {'id': merged_run.WORKSPACE}}}}}
        with patch.dict(os.environ, {'MERGE_SHA': sha, 'APPROVED_FINGERPRINT': fingerprint, 'TFC_TOKEN': 'dummy'}), \
             patch.object(merged_run, 'get_json', side_effect=[workspace, listing, ingress, run]), \
             patch.object(merged_run, 'read_plan', return_value=plan):
            self.assertEqual(merged_run.main(), 0)

    def test_refuses_auto_apply(self):
        workspace = {'data': {'attributes': {'auto-apply': True, 'vcs-repo': {'identifier': merged_run.REPO, 'branch': 'dev'}}}}
        with patch.dict(os.environ, {'MERGE_SHA': 'a' * 40, 'APPROVED_FINGERPRINT': 'b' * 64, 'TFC_TOKEN': 'dummy'}), \
             patch.object(merged_run, 'get_json', return_value=workspace), \
             patch.object(merged_run, 'read_plan') as read:
            self.assertEqual(merged_run.main(), 1)
            read.assert_not_called()


if __name__ == '__main__':
    unittest.main()
