import unittest

from scripts.plan_summary import summarize


def resource(address, actions, **extra):
    return {"mode": "managed", "address": address, "change": {"actions": actions}, **extra}


class SummaryTests(unittest.TestCase):
    def test_resource_changes_and_secret_omission(self):
        plan = {"format_version": "1.2", "resource_changes": [
            resource("module.app.function", ["create"]),
            resource("storage.existing", ["update"]),
            resource("endpoint.existing", ["delete", "create"]),
            resource("obsolete.item", ["delete"]),
            {"mode": "data", "address": "data.secret", "change": {"actions": ["read"], "after": {"password": "never-print"}}},
        ]}
        result = summarize(plan)
        self.assertIn("Create: 1 | Update: 1 | Replace: 1 | Delete: 1", result)
        self.assertIn("UPDATE storage.existing", result)
        self.assertNotIn("never-print", result)
        self.assertNotIn("data.secret", result)

    def test_moves_and_imports_are_visible(self):
        move = resource("new.address", ["no-op"], previous_address="old.address")
        imported = resource("imported.address", ["no-op"])
        imported["change"]["importing"] = {"id": "secret-id"}
        result = summarize({"format_version": "1.2", "resource_changes": [move, imported]})
        self.assertIn("MOVE old.address -> new.address", result)
        self.assertIn("IMPORT imported.address", result)
        self.assertNotIn("secret-id", result)

    def test_unknown_action_and_invalid_plan_fail_closed(self):
        with self.assertRaises(ValueError):
            summarize({"format_version": "1.2", "resource_changes": [resource("x", ["unknown"])]})
        with self.assertRaises(ValueError):
            summarize({})
        with self.assertRaises(ValueError):
            summarize({"format_version": "1.2", "complete": False})
        with self.assertRaises(ValueError):
            summarize({"format_version": "1.2", "resource_changes": [None]})


if __name__ == "__main__":
    unittest.main()
