#!/usr/bin/env python3
"""Turn validated Harness inputs into a Cardinal-style Terraform root."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

from jinja2 import Environment, FileSystemLoader, StrictUndefined

ROOT = Path(__file__).resolve().parents[1]
MODULE_URL = "https://github.com/at-ul/terraform-azurerm-functionapp.git"
BASE_FIELDS = (
    "application", "dept", "apmnum", "owner", "os_type", "service_plan",
    "network_profile", "host_storage", "monitoring_profile",
    "subscription_id", "resource_group", "blob_access", "cosmos_access", "mode",
)
OPTIONAL_FIELDS = ("environment", "request_id", "workload_type")
FIELDS = BASE_FIELDS + OPTIONAL_FIELDS
ENVIRONMENTS = ("dev", "stage", "prod")
RESOURCE_TEMPLATE = "resource.tf.j2"


def read_json(path):
    return json.loads(path.read_text())


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")


def hcl_string(value):
    return json.dumps(value, ensure_ascii=False).replace("${", "$${").replace("%{", "%%{")


def match(value, pattern, field):
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError(f"Invalid {field}. Use the format defined on the form.")
    return value


def select(value, choices, field):
    if value not in choices:
        raise ValueError(f"Invalid {field}. Choose an approved option.")
    return value


def normalize(inputs, inventory):
    if set(inputs) - set(FIELDS) or set(BASE_FIELDS) - set(inputs):
        raise ValueError("Request is missing required fields or contains fields outside the form contract.")
    app = match(inputs["application"], r"[a-z][a-z0-9-]{1,18}[a-z0-9]", "application")
    dept = match(inputs["dept"], r"[a-z][a-z0-9-]{1,22}[a-z0-9]", "dept")
    apmnum = match(inputs["apmnum"], r"APM[0-9]{5,12}", "apmnum")
    owner = match(inputs["owner"], r"[a-zA-Z][a-zA-Z0-9_@.:-]{2,80}", "owner")
    mode = select(inputs["mode"], ("validate", "plan", "apply"), "mode")
    target = select(inputs.get("environment", "dev"), ENVIRONMENTS, "environment")
    if inventory.get("environment") != target:
        raise ValueError(f"Azure inventory for {target} is unavailable or belongs to another environment.")
    subscription_id = select(inputs["subscription_id"], (inventory["subscription_id"],), "Azure subscription")
    resource_group = select(inputs["resource_group"], (inventory["resource_group_name"],), "Azure resource group")
    app_service = inventory.get("app_service")
    if not app_service:
        raise ValueError(f"App Service inventory for {target} has not been onboarded.")
    os_type = select(inputs["os_type"], ("Linux", "Windows"), "operating system")
    network_profile = select(inputs["network_profile"], (app_service["network_profile"],), "network profile")
    host_storage = select(inputs["host_storage"], (inventory["host_storage"],), "host storage")
    monitoring_profile = select(inputs["monitoring_profile"], (app_service["monitoring_profile"],), "monitoring profile")
    workload_type = select(
        inputs.get("workload_type", "unspecified"), ("http", "timer", "event", "unspecified"), "workload_type"
    )
    service_plans = {
        f"new:{sku}": {"mode": "New", "sku": sku}
        for sku in app_service["new_plan_skus"]
    }
    plan_id_pattern = rf"(?i)/subscriptions/{re.escape(subscription_id)}/resourceGroups/[^/]+/providers/Microsoft\.Web/serverFarms/[a-z0-9_-]+"
    for alias, existing in app_service.get("existing_plans", {}).items():
        if (
            existing["os_type"] == os_type
            and existing["location"] == inventory["location"]
            and re.fullmatch(plan_id_pattern, existing["id"])
        ):
            service_plans[f"existing:{alias}"] = {
                "mode": "Existing", "sku": existing["sku"], "id": existing["id"],
            }
    plan = service_plans[select(inputs["service_plan"], service_plans, "App Service plan")]
    rg_id = f"/subscriptions/{subscription_id}/resourceGroups/{resource_group}"
    network = f"{rg_id}/providers/Microsoft.Network"
    storage = f"{rg_id}/providers/Microsoft.Storage/storageAccounts"
    db = inventory["cosmos"]
    blob = inventory["blob"]
    blob_scope = f"{storage}/{blob['account']}/blobServices/default/containers/{blob['container']}"
    cosmos_account = f"{rg_id}/providers/Microsoft.DocumentDB/databaseAccounts/{db['account']}"
    cosmos_scope = f"{cosmos_account}/dbs/{db['database']}/colls/{db['container']}"
    blob_access = select(inputs["blob_access"], ("none", f"{blob['alias']}:read", f"{blob['alias']}:write"), "blob_access")
    cosmos_access = select(inputs["cosmos_access"], ("none", f"{db['alias']}:read", f"{db['alias']}:write"), "cosmos_access")
    suffix = hashlib.sha256(f"{subscription_id}/{target}/{app}".encode()).hexdigest()[:9]
    insights_id = f"{rg_id}/providers/Microsoft.Insights/components/{inventory['insights_name']}"
    workspace_id = f"{rg_id}/providers/Microsoft.OperationalInsights/workspaces/{app_service['log_analytics_workspace']}"
    values = {
        "schemaVersion": "2.0",
        "requestType": "create",
        "workflow": "azure-functions",
        "mode": mode,
        "environment": target,
        "azure": {"subscriptionId": subscription_id, "resourceGroup": resource_group},
        "application": {"name": app, "owner": owner},
        "tags": {"dept": dept, "apmnum": apmnum, "app": app, "environment": target, "managed-by": "harness-idp"},
        "compute": {
            "name": f"vb-{app}-{target}-{suffix}",
            "osType": os_type,
            "runtime": "dotnet-isolated",
            "runtimeVersion": "10.0",
            "hostingPlan": plan,
            "workloadType": workload_type,
            "hostStorage": {"name": host_storage, "resourceId": f"{storage}/{host_storage}"},
        },
        "services": {
            "applicationInsights": {
                "enabled": True,
                "profile": monitoring_profile,
                "resourceId": insights_id,
                "workspaceId": workspace_id,
            },
            "blob": {"enabled": blob_access != "none"},
            "cosmos": {"enabled": cosmos_access != "none"},
        },
    }
    platform = {
        "resource_group_id": rg_id,
        "resource_group_name": resource_group,
        "location": inventory["location"],
        "insights_name": inventory["insights_name"],
        "integration_subnet_id": f"{network}/virtualNetworks/{inventory['vnet_name']}/subnets/{app_service['outbound_subnet']}",
        "endpoint_subnet_id": f"{network}/virtualNetworks/{inventory['vnet_name']}/subnets/{inventory['endpoint_subnet']}",
        "app_dns_zone_id": f"{network}/privateDnsZones/privatelink.azurewebsites.net",
    }
    values["network"] = {
        "profile": network_profile,
        "region": platform["location"],
        "resourceGroupId": platform["resource_group_id"],
        "ingress": {
            "mode": "private-endpoint",
            "publicNetworkAccess": "Disabled",
            "subnetId": platform["endpoint_subnet_id"],
            "privateDnsZoneId": platform["app_dns_zone_id"],
        },
        "egress": {
            "mode": "vnet-integration", "subnetId": platform["integration_subnet_id"],
            "routeAll": True,
        },
    }
    connections = {}
    if blob_access != "none":
        access = blob_access.rsplit(":", 1)[1]
        values["services"]["blob"].update({"resourceId": blob_scope, "access": access})
        connections["blob"] = {
            "scope": blob_scope,
            "role_definition_name": f"Storage Blob Data {'Contributor' if access == 'write' else 'Reader'}",
        }
    if cosmos_access != "none":
        access = cosmos_access.rsplit(":", 1)[1]
        values["services"]["cosmos"].update({"resourceId": cosmos_scope, "access": access})
        role = {"read": "00000000-0000-0000-0000-000000000001", "write": "00000000-0000-0000-0000-000000000002"}[access]
        connections["cosmos"] = {
            "account_name": db["account"],
            "resource_group": resource_group,
            "scope": cosmos_scope,
            "role_definition_id": f"{cosmos_account}/sqlRoleDefinitions/{role}",
        }
    state = {
        "resource_group": resource_group,
        "account": inventory["state_storage"],
        "container": inventory["state_container"],
        "key": f"azure-functions/{target}/{app}.tfstate",
    }
    return values, platform, connections, state


def render(args):
    if args.input:
        inputs = read_json(args.input)
    else:
        inputs = {field: os.environ.get(field.upper()) for field in BASE_FIELDS}
        inputs.update({field: value for field in OPTIONAL_FIELDS if (value := os.environ.get(field.upper()))})
    target = select(inputs.get("environment", "dev"), ENVIRONMENTS, "environment")
    request_id = match(inputs.get("request_id"), r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", "Harness request ID")
    inventory_path = args.resources / "azure" / f"{target}.json"
    if not inventory_path.is_file():
        raise ValueError(f"Azure inventory for {target} has not been onboarded.")
    inventory = read_json(inventory_path)
    values, platform, connections, state = normalize(inputs, inventory)
    module_sha = subprocess.check_output(["git", "-C", str(args.module), "rev-parse", "HEAD"], text=True).strip()
    match(module_sha, r"[a-f0-9]{40}", "module revision")
    pinned_file = ROOT / "module-revision.txt"
    if pinned_file.read_text().strip() != module_sha:
        raise ValueError("Cloned module revision does not match module-revision.txt.")
    module_source = f"git::{MODULE_URL}?ref={module_sha}"
    args.output.mkdir(parents=True, exist_ok=True)
    args.evidence.mkdir(parents=True, exist_ok=True)
    values["requestId"] = request_id
    values["terraformFile"] = f"{request_id}.tf"
    write_json(args.evidence / "request.json", values)
    write_json(args.evidence / "manifest.json", {
        "moduleSource": module_source,
        "moduleRepository": MODULE_URL,
        "moduleRevision": module_sha,
        "subscriptionId": values["azure"]["subscriptionId"],
        "tenantId": inventory["tenant_id"],
        "state": state,
    })

    print("Harness form input")
    print(json.dumps(inputs, indent=2, sort_keys=True))
    print("Accepted request")
    print((args.evidence / "request.json").read_text(), end="")

    environment = Environment(
        loader=FileSystemLoader(ROOT / "templates"),
        undefined=StrictUndefined,
        autoescape=False,
        keep_trailing_newline=True,
        trim_blocks=True,
        lstrip_blocks=True,
    )
    environment.filters["hcl_string"] = hcl_string
    output = args.output / values["terraformFile"]
    output.write_text(environment.get_template(RESOURCE_TEMPLATE).render(
        values=values,
        module_source=module_source,
        platform=platform,
        connections=connections,
    ))
    print(f"\nJinja template {RESOURCE_TEMPLATE}")
    print((ROOT / "templates" / RESOURCE_TEMPLATE).read_text(), end="")
    print(f"\nGenerated {output.name}")
    print(output.read_text(), end="")

    print(f"\nModule revision {module_sha}")
    for path in sorted(args.module.glob("*.tf")):
        print(f"\nModule source {path.name}")
        print(path.read_text(), end="")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--resources", required=True, type=Path)
    parser.add_argument("--module", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--evidence", required=True, type=Path)
    parser.add_argument("--input", type=Path)
    args = parser.parse_args()
    try:
        render(args)
    except (ValueError, OSError) as exc:
        parser.exit(1, f"Request rejected: {exc}\n")


if __name__ == "__main__":
    main()
