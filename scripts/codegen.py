#!/usr/bin/env python3
"""Turn validated Harness inputs into a Cardinal-style Terraform root."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from jinja2 import Environment, FileSystemLoader, StrictUndefined

ROOT = Path(__file__).resolve().parents[1]
MODULE_URL = "https://github.com/at-ul/terraform-azurerm-functionapp.git"
DISCOVERY_URL = "https://apim-valley-idp-dev-8ae72343.azure-api.net/api/valley-inventory"
NEW_PLAN_SKUS = ("B1", "S1", "P1v3")
BASE_FIELDS = (
    "application", "dept", "source_application", "owner", "os_type", "service_plan",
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


def discover(inputs):
    query = urlencode({
        "app": match(inputs["source_application"], r"[a-z][a-z0-9-]{1,62}", "source application"),
        "environment": select(inputs.get("environment", "dev"), ENVIRONMENTS, "environment"),
        "subscription": match(inputs["subscription_id"], r"[a-fA-F0-9-]{36}", "subscription ID"),
        "group": match(inputs["resource_group"], r"[a-zA-Z0-9_.-]{1,90}", "resource group"),
    })
    key = os.environ.get("VALLEY_DISCOVERY_KEY")
    if not key:
        raise ValueError("The live discovery secret is unavailable to the pipeline.")

    def request(kind):
        request = Request(f"{DISCOVERY_URL}/live-{kind}?{query}", headers={"Ocp-Apim-Subscription-Key": key})
        try:
            with urlopen(request, timeout=25) as response:
                result = json.load(response)
        except HTTPError as exc:
            raise ValueError(f"Azure discovery for {kind} returned HTTP {exc.code}.") from exc
        except (URLError, TimeoutError, ValueError) as exc:
            raise ValueError(f"Azure discovery returned no usable response for {kind}.") from exc
        if not isinstance(result, dict):
            raise ValueError(f"Azure discovery returned an invalid document for {kind}.")
        return result

    profile = request("app-metadata")
    if profile.get("app") != inputs["source_application"]:
        raise ValueError("Azure returned no matching application in the selected environment.")
    endpoints = ("network-profiles", "host-storage", "monitoring-profiles", "blob-access", "cosmos-access")
    with ThreadPoolExecutor(max_workers=len(endpoints)) as executor:
        network, host, monitor, blob, cosmos = (result["items"] for result in executor.map(request, endpoints))
    if len(network) != 1 or len(host) != 1 or len(monitor) != 1:
        raise ValueError("Azure returned incomplete or ambiguous hosting, monitoring or network associations.")
    profile.update(
        network=network[0]["details"], host=host[0]["value"], insights=monitor[0]["value"],
        workspace=monitor[0]["workspaceId"], blob=blob, cosmos=cosmos,
    )
    return profile


def resource_id(value, group_id, resource_path, label):
    return match(value, rf"(?i){re.escape(group_id)}/providers/{resource_path}", label)


def selected_access(value, candidates, field):
    if value == "none":
        return None, None
    for candidate in candidates:
        if value == candidate["value"]:
            candidate_id, _, access = value.rpartition(":")
            return candidate_id, select(access, ("read", "write"), field)
    raise ValueError(f"Invalid {field}. Choose a resource and access level allowed for the selected application.")


def normalize(inputs, profile, backend):
    app = match(inputs["application"], r"[a-z][a-z0-9-]{1,18}[a-z0-9]", "application")
    dept = match(inputs["dept"], r"[a-z][a-z0-9-]{1,22}[a-z0-9]", "dept")
    apmnum = match(profile.get("apmnum"), r"APM[0-9]{5,12}", "apmnum")
    owner = match(inputs["owner"], r"[a-zA-Z][a-zA-Z0-9_@.:-]{2,80}", "owner")
    mode = select(inputs["mode"], ("validate", "plan", "apply"), "mode")
    target = select(inputs.get("environment", "dev"), ENVIRONMENTS, "environment")
    if profile.get("environment") != target or backend.get("environment") != target:
        raise ValueError(f"{target} has no onboarded Terraform backend and Azure application.")
    subscription_id = select(inputs["subscription_id"], (profile.get("subscriptionId"),), "Azure subscription")
    resource_group = select(inputs["resource_group"], (profile.get("resourceGroup"),), "Azure resource group")
    # Keep the existing Terraform backend scoped to its onboarded subscription and group.
    if subscription_id.casefold() != backend["subscription_id"].casefold() or resource_group.casefold() != backend["resource_group_name"].casefold():
        raise ValueError("The Terraform backend is not onboarded for the selected Azure scope.")
    rg_id = f"/subscriptions/{subscription_id}/resourceGroups/{resource_group}"
    os_type = select(inputs["os_type"], ("Linux", "Windows"), "operating system")
    workload_type = select(
        inputs.get("workload_type", "unspecified"), ("http", "timer", "event", "unspecified"), "workload_type"
    )
    sku = select(inputs["service_plan"], tuple(f"new:{sku}" for sku in NEW_PLAN_SKUS), "App Service plan").split(":")[1]
    plan = {"mode": "New", "sku": sku}
    network = profile.get("network", {})
    subnet_path = r"Microsoft[.]Network/virtualNetworks/[a-z0-9_.-]+/subnets/[a-z0-9_.-]+"
    network_profile = select(inputs["network_profile"], (network.get("id"),), "network profile")
    integration_id = resource_id(network_profile, rg_id, subnet_path, "integration subnet")
    endpoint_id = resource_id(network.get("privateEndpointSubnetId"), rg_id, subnet_path, "private endpoint subnet")
    dns_id = resource_id(network.get("privateDnsZoneId"), rg_id,
                         r"Microsoft[.]Network/privateDnsZones/privatelink[.]azurewebsites[.]net", "private DNS zone")
    host_storage = select(inputs["host_storage"], (profile.get("host"),), "host storage")
    host_storage_id = resource_id(host_storage, rg_id, r"Microsoft[.]Storage/storageAccounts/[a-z0-9]+", "host storage")
    monitoring_profile = select(inputs["monitoring_profile"], (profile.get("insights"),), "monitoring profile")
    insights_id = resource_id(monitoring_profile, rg_id, r"Microsoft[.]Insights/components/[a-z0-9_.-]+", "Application Insights")
    workspace_id = resource_id(profile.get("workspace"), rg_id, r"Microsoft[.]OperationalInsights/workspaces/[a-z0-9_.-]+", "Log Analytics workspace")
    blob_scope, blob_access = selected_access(inputs["blob_access"], profile["blob"], "Blob access")
    cosmos_container, cosmos_access = selected_access(inputs["cosmos_access"], profile["cosmos"], "Cosmos DB access")
    suffix = hashlib.sha256(f"{subscription_id}/{target}/{app}".encode()).hexdigest()[:9]
    values = {
        "schemaVersion": "2.0",
        "requestType": "create",
        "workflow": "azure-functions",
        "mode": mode,
        "environment": target,
        "azure": {"subscriptionId": subscription_id, "resourceGroup": resource_group},
        "application": {"name": app, "owner": owner, "sourceApplication": profile["app"]},
        "tags": {"dept": dept, "apmnum": apmnum, "app": app, "environment": target, "managed-by": "harness-idp"},
        "compute": {
            "name": f"vb-{app}-{target}-{suffix}",
            "osType": os_type,
            "runtime": "dotnet-isolated",
            "runtimeVersion": "10.0",
            "hostingPlan": plan,
            "workloadType": workload_type,
            "hostStorage": {"name": host_storage_id.rsplit("/", 1)[1], "resourceId": host_storage_id},
        },
        "services": {
            "applicationInsights": {
                "enabled": True,
                "profile": monitoring_profile,
                "resourceId": insights_id,
                "workspaceId": workspace_id,
            },
            "blob": {"enabled": blob_access is not None},
            "cosmos": {"enabled": cosmos_access is not None},
        },
    }
    location = match(profile.get("location"), r"[a-zA-Z0-9]+(?: [a-zA-Z0-9]+)*", "Azure region")
    platform = {
        "resource_group_id": rg_id,
        "resource_group_name": resource_group,
        "location": location.replace(" ", "").lower(),
        "insights_name": insights_id.rsplit("/", 1)[1],
        "integration_subnet_id": integration_id,
        "endpoint_subnet_id": endpoint_id,
        "app_dns_zone_id": dns_id,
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
    if blob_access is not None:
        blob_scope = resource_id(blob_scope, rg_id,
            r"Microsoft[.]Storage/storageAccounts/[a-z0-9]+/blobServices/default/containers/[a-z0-9-]+", "Blob container")
        values["services"]["blob"].update({"resourceId": blob_scope, "access": blob_access})
        connections["blob"] = {
            "scope": blob_scope,
            "role_definition_name": f"Storage Blob Data {'Contributor' if blob_access == 'write' else 'Reader'}",
        }
    if cosmos_access is not None:
        cosmos_container = resource_id(cosmos_container, rg_id,
            r"Microsoft[.]DocumentDB/databaseAccounts/[a-z0-9-]+/sqlDatabases/[a-z0-9_.-]+/containers/[a-z0-9_.-]+", "Cosmos DB container")
        cosmos_account, sql_path = re.split(r"/sqlDatabases/", cosmos_container, maxsplit=1, flags=re.IGNORECASE)
        database, container = re.split(r"/containers/", sql_path, maxsplit=1, flags=re.IGNORECASE)
        cosmos_scope = f"{cosmos_account}/dbs/{database}/colls/{container}"
        values["services"]["cosmos"].update({"resourceId": cosmos_scope, "access": cosmos_access})
        role = {"read": "00000000-0000-0000-0000-000000000001", "write": "00000000-0000-0000-0000-000000000002"}[cosmos_access]
        connections["cosmos"] = {
            "account_name": cosmos_account.rsplit("/", 1)[1],
            "resource_group": resource_group,
            "scope": cosmos_scope,
            "role_definition_id": f"{cosmos_account}/sqlRoleDefinitions/{role}",
        }
    state = {
        "resource_group": resource_group,
        "account": backend["state_storage"],
        "container": backend["state_container"],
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
    if set(inputs) - set(FIELDS) or any(not isinstance(inputs.get(field), str) or not inputs[field] for field in BASE_FIELDS):
        raise ValueError("Request is missing required fields or contains fields outside the form contract.")
    backend_path = args.resources / "azure" / f"{target}.json"
    if not backend_path.is_file():
        raise ValueError(f"Terraform state for {target} has not been onboarded.")
    backend = read_json(backend_path)
    profile = discover(inputs)
    values, platform, connections, state = normalize(inputs, profile, backend)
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
        "tenantId": backend["tenant_id"],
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
