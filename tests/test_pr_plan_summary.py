import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import pr_plan_summary as helper


class PrPlanTests(unittest.TestCase):
    sha = "a" * 40

    def run_and_ingress(self):
        return (
            {"data": {"attributes": {"plan-only": True, "status": "planned_and_finished"},
                      "relationships": {"workspace": {"data": {"id": helper.WORKSPACE}}}}},
            {"data": {"attributes": {"commit-sha": self.sha, "pull-request-number": 8,
                                     "identifier": helper.REPO, "is-pull-request": True}}},
        )

    def test_status_pins_expected_workspace_and_latest_status(self):
        good = {"context": helper.CONTEXT, "state": "success", "target_url":
                "https://app.terraform.io/app/Ahead/valley-functions-dev/runs/run-ABC123"}
        self.assertEqual(helper.run_id_from_status([good]), "run-ABC123")
        for bad in [dict(good, state="pending"), dict(good, target_url="https://evil.test/app/Ahead/valley-functions-dev/runs/run-ABC123")]:
            with self.assertRaises(ValueError):
                helper.run_id_from_status([bad, good])

    def test_mismatch_or_applicable_run_is_rejected(self):
        run, ingress = self.run_and_ingress()
        helper.validate_run(run, ingress, 8, self.sha)
        with self.assertRaises(ValueError):
            helper.validate_run(run, ingress, 9, self.sha)
        with self.assertRaises(ValueError):
            helper.validate_run(run, ingress, 8, "b" * 40)
        run["data"]["attributes"]["plan-only"] = False
        with self.assertRaises(ValueError):
            helper.validate_run(run, ingress, 8, self.sha)

    def test_fetch_uses_verified_plan_and_excludes_values(self):
        run, ingress = self.run_and_ingress()
        run["data"]["relationships"]["configuration-version"] = {"data": {"id": "cv-ABC"}}
        pr = {"state": "open", "base": {"ref": "dev"}, "head": {"sha": self.sha, "repo": {"full_name": helper.REPO}}}
        statuses = {"statuses": [{"context": helper.CONTEXT, "state": "success", "target_url":
                    "https://app.terraform.io/app/Ahead/valley-functions-dev/runs/run-ABC"}]}
        plan = {"format_version": "1.2", "resource_changes": [{"mode": "managed", "address": "module.a.resource.b", "change": {"actions": ["update"], "after": {"password": "secret"}}}]}
        with patch.object(helper, "get_json", side_effect=[pr, statuses, run, ingress]), patch.object(helper, "read_plan", return_value=plan):
            result = helper.fetch_summary(8, self.sha, "github", "tfc")
        self.assertIn("UPDATE module.a.resource.b", result)
        self.assertNotIn("secret", result)
        self.assertIn("run-ABC", result)

    def test_summary_survives_whitespace_delimited_output_capture(self):
        result = helper.compact_summary('PR #10 | commit abc\nCreate: 1\nCREATE module.example.resource["some name"]')
        self.assertFalse(any(char.isspace() for char in result['summary']))
        self.assertIn('CREATE·module.example.resource["some·name"]', result['summary'])
        self.assertEqual(len(result['fingerprint']), 64)


if __name__ == "__main__":
    unittest.main()
