import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from scripts.codegen_tfc import generate


def inputs(name):
    return dict(application=name, department="engineering", resource_group="rg-dev", location="eastus",
                owner="team@example.com", workload_type="http", source_application="orders", os_type="Linux",
                plan_sku="new:S1", host_storage_id="/subscriptions/s/resourceGroups/rg-dev/providers/Microsoft.Storage/storageAccounts/host",
                insights_id="/subscriptions/s/resourceGroups/rg-dev/providers/Microsoft.Insights/components/insights",
                workspace_id="/subscriptions/s/resourceGroups/rg-dev/providers/Microsoft.OperationalInsights/workspaces/logs",
                outbound_subnet_id="/subscriptions/s/resourceGroups/rg-dev/providers/Microsoft.Network/virtualNetworks/v/subnets/out",
                inbound_subnet_id="/subscriptions/s/resourceGroups/rg-dev/providers/Microsoft.Network/virtualNetworks/v/subnets/in",
                private_dns_zone_id="/subscriptions/s/resourceGroups/rg-dev/providers/Microsoft.Network/privateDnsZones/private",
                blob_access="none", cosmos_access="none")


class GeneratorTests(unittest.TestCase):
    def setUp(self):
        self.request = {"request_id": "feb4cb6e-0c9f-82f4-acb3-b104ba3669f3", "environment": "dev",
                        "resources": [{"type": "azure_function", "inputs": inputs("orders")},
                                      {"type": "azure_function", "inputs": inputs("billing")}]}

    def test_multiple_modules_are_stable_and_share_request_tag(self):
        output = generate(self.request)
        self.assertEqual(output.count('source  = "app.terraform.io/Ahead/valley-functionapp/azurerm"'), 2)
        self.assertEqual(output.count('request-id         = "feb4cb6e-0c9f-82f4-acb3-b104ba3669f3"'), 2)
        reversed_request = copy.deepcopy(self.request)
        reversed_request["resources"].reverse()
        self.assertEqual(output, generate(reversed_request))

    def test_unknown_type_and_duplicate_names_rejected(self):
        invalid = copy.deepcopy(self.request)
        invalid["resources"][0]["type"] = "unknown"
        with self.assertRaises(ValueError): generate(invalid)
        invalid = copy.deepcopy(self.request)
        invalid["resources"][1]["inputs"]["application"] = "orders"
        with self.assertRaises(ValueError): generate(invalid)

    def test_template_interpolation_is_escaped(self):
        request = copy.deepcopy(self.request)
        request["resources"][0]["inputs"]["owner"] = '${var.untrusted}'
        self.assertIn('$${var.untrusted}', generate(request))

    def test_cli_retries_preserve_existing_request(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            request_path = root / "request.json"
            request_path.write_text(json.dumps(self.request))
            cmd = [sys.executable, "scripts/codegen_tfc.py", "--input", str(request_path), "--output-dir", str(root)]
            self.assertEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
            self.assertEqual(subprocess.run(cmd, capture_output=True).returncode, 0)
            self.request["resources"][0]["inputs"]["owner"] = "different@example.com"
            request_path.write_text(json.dumps(self.request))
            self.assertNotEqual(subprocess.run(cmd, capture_output=True).returncode, 0)


if __name__ == "__main__":
    unittest.main()
