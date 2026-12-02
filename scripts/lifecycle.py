#!/usr/bin/env python3
"""Inspect a saved plan or verify the Azure Function App after apply."""

import argparse
from ipaddress import ip_network
import hashlib
import json
import os
from pathlib import Path
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request

from codegen import read_json, write_json

AZURE = "https://management.azure.com"
NETWORK_API = "2025-05-01"


def terraform(root, *arguments):
    command = ["terraform", f"-chdir={root}", *arguments]
    return json.loads(subprocess.check_output(command))


def plan(root, evidence):
    saved_plan = root / "create.tfplan"
    raw = terraform(root, "show", "-json", saved_plan.name)
    changes = [
        {"address": item["address"], "actions": item["change"]["actions"]}
        for item in raw.get("resource_changes", [])
        if item["change"]["actions"] not in (["no-op"], ["read"])
    ]
    summary = {
        "applyable": raw.get("applyable", bool(changes)),
        "sha256": hashlib.sha256(saved_plan.read_bytes()).hexdigest(),
        "changes": changes,
    }
    write_json(evidence / "plan-summary.json", summary)
    print(f"Terraform plan has {len(changes)} resource changes.")
    for item in changes:
        print(f"  {', '.join(item['actions'])}  {item['address']}")
    if any(item["actions"] != ["create"] for item in changes):
        raise SystemExit("Create-only policy rejected a plan containing changes to existing resources.")


def azure_token():
    query = urllib.parse.urlencode({"api-version": "2018-02-01", "resource": AZURE + "/"})
    request = urllib.request.Request(
        f"http://169.254.169.254/metadata/identity/oauth2/token?{query}",
        headers={"Metadata": "true"},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=10) as response:
        return json.load(response)["access_token"]


def arm_read(token, resource_id, version):
    if not resource_id.startswith("/subscriptions/"):
        raise ValueError("Expected an Azure resource ID")
    url = f"{AZURE}{resource_id}?api-version={version}"
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    for attempt in range(5):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.load(response)
        except urllib.error.HTTPError as exc:
            if exc.code not in (404, 429, 500, 503) or attempt == 4:
                raise
            time.sleep(2 ** attempt)


def verify_network_inventory(evidence):
    network = read_json(evidence / "request.json")["network"]
    token = azure_token()
    ingress = network["ingress"]
    endpoint_subnet_id = ingress["subnetId"]
    integration_subnet_id = network["egress"]["subnetId"]
    if endpoint_subnet_id.casefold() == integration_subnet_id.casefold():
        raise RuntimeError("Private ingress and Flex outbound integration require separate subnets.")

    egress = arm_read(token, integration_subnet_id, NETWORK_API)["properties"]
    delegations = {item["properties"]["serviceName"] for item in egress.get("delegations", [])}
    if delegations != {"Microsoft.App/environments"}:
        raise RuntimeError("The Function App outbound subnet needs the Flex Microsoft.App/environments delegation.")
    prefixes = egress.get("addressPrefixes") or [egress["addressPrefix"]]
    if not any(ip_network(prefix).version == 4 and ip_network(prefix).prefixlen <= 27 for prefix in prefixes):
        raise RuntimeError("The Flex outbound subnet needs an IPv4 /27 or larger.")
    if arm_read(token, endpoint_subnet_id, NETWORK_API)["properties"].get("delegations"):
        raise RuntimeError("The Function App private endpoint subnet must be nondelegated.")

    zone_id = ingress["privateDnsZoneId"]
    vnet_id = integration_subnet_id.rsplit("/subnets/", 1)[0]
    links = arm_read(token, zone_id + "/virtualNetworkLinks", "2020-06-01")["value"]
    if not any(link["properties"]["virtualNetwork"]["id"].casefold() == vnet_id.casefold() for link in links):
        raise RuntimeError("The selected network has no link to the Function App private DNS zone.")
    print(f"Verified Azure managed identity and network inventory for {network['profile']}.")


def verify(root, evidence):
    values = read_json(evidence / "request.json")
    outputs = {key: item["value"] for key, item in terraform(root, "output", "-json").items()}
    arm_token = azure_token()
    app = arm_read(arm_token, outputs["function_id"], "2024-04-01")
    props = app["properties"]
    if props["publicNetworkAccess"] != "Disabled":
        raise RuntimeError("Function App public ingress is not disabled.")
    expected_egress = values.get("network", {}).get("egress", {}).get("subnetId")
    if expected_egress and props.get("virtualNetworkSubnetId", "").casefold() != expected_egress.casefold():
        raise RuntimeError("Function App outbound integration is attached to the wrong subnet.")
    identities = app["identity"]["userAssignedIdentities"]
    if outputs["runtime_identity_id"].casefold() not in {key.casefold() for key in identities}:
        raise RuntimeError("The expected managed identity is not attached to the Function App.")
    endpoint_ids = [
        item["properties"]["privateEndpoint"]["id"]
        for item in props.get("privateEndpointConnections", [])
        if item["properties"]["privateLinkServiceConnectionState"]["status"] == "Approved"
    ]
    if not endpoint_ids:
        raise RuntimeError("Azure has not approved the Function App private endpoint.")
    ingress = values.get("network", {}).get("ingress")
    if ingress:
        endpoint_id = ingress["subnetId"].split("/providers/", 1)[0]
        endpoint_id += "/providers/Microsoft.Network/privateEndpoints/" + values["compute"]["name"] + "-pe"
        if endpoint_id.casefold() not in {item.casefold() for item in endpoint_ids}:
            raise RuntimeError("The expected Function App private endpoint is missing.")
        endpoint = arm_read(arm_token, endpoint_id, NETWORK_API)["properties"]
        if endpoint["subnet"]["id"].casefold() != ingress["subnetId"].casefold():
            raise RuntimeError("The Function App private endpoint is on the wrong subnet.")
        dns_group = arm_read(arm_token, endpoint_id + "/privateDnsZoneGroups/sites", NETWORK_API)
        zones = {item["properties"]["privateDnsZoneId"].casefold() for item in dns_group["properties"]["privateDnsZoneConfigs"]}
        if ingress["privateDnsZoneId"].casefold() not in zones:
            raise RuntimeError("The Function App private endpoint is missing the expected private DNS zone.")
    for service, version in (("blob", "2022-04-01"), ("cosmos", "2024-11-15")):
        grant_id = outputs["connection_grants"][service]
        if values["services"][service]["enabled"] != bool(grant_id):
            raise RuntimeError(f"Missing or unexpected {service} grant.")
        if grant_id:
            grant = arm_read(arm_token, grant_id, version)
            if grant["properties"]["principalId"].casefold() != outputs["runtime_principal_id"].casefold():
                raise RuntimeError(f"{service} grant belongs to a different principal.")

    result = {
        "requestId": values.get("requestId"),
        "environment": values["environment"],
        "functionHostname": outputs["function_hostname"],
        "functionId": outputs["function_id"],
        "identityId": outputs["runtime_identity_id"],
        "ingress": "private",
        "verifiedGrants": outputs["connection_grants"],
        "executionId": os.environ.get("PIPELINE_EXECUTION_ID"),
    }
    write_json(evidence / "provision-result.json", result)
    print((evidence / "provision-result.json").read_text(), end="")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["network", "plan", "verify"])
    parser.add_argument("root", type=Path)
    parser.add_argument("evidence", type=Path)
    args = parser.parse_args()
    if args.action == "network":
        verify_network_inventory(args.evidence)
    else:
        {"plan": plan, "verify": verify}[args.action](args.root, args.evidence)


if __name__ == "__main__":
    main()
