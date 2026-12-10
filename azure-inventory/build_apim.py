"""Render the ARM template for the Valley dev inventory gateway and its API."""

import argparse
import json
from pathlib import Path
from xml.etree import ElementTree as xml


API_VERSION = "2024-05-01"
SERVICE = "Microsoft.ApiManagement/service"
API_NAME = "valley-azure-inventory"
API_PATH = "api/valley-inventory"


def picker_definitions(data):
    group = data["resource_group_name"]
    subscription = data["subscription_id"]
    base = f"/subscriptions/{subscription}/resourceGroups/{group}"
    network = f"Microsoft.Network/virtualNetworks/{data['vnet_name']}/subnets"
    app_service = data["app_service"]
    blob = data["blob"]
    cosmos = data["cosmos"]

    def resource(path, version):
        return f"https://management.azure.com{base}{path}?api-version={version}"

    group_url = resource("", "2021-04-01")
    no_access = ("none", "No access")
    return {
        "subscriptions": ([group_url], [], [(subscription, "Azure Lab Subscription")]),
        "resource-groups": ([group_url], [], [(group, group)]),
        "host-storage": (
            [resource(f"/providers/Microsoft.Storage/storageAccounts/{data['host_storage']}", "2023-05-01")],
            [],
            [(data["host_storage"], "Valley dev Functions host storage")],
        ),
        "network-profiles": (
            [
                resource(f"/providers/{network}/{subnet}", "2024-05-01")
                for subnet in (app_service["outbound_subnet"], data["endpoint_subnet"])
            ],
            [],
            [(app_service["network_profile"], "Valley development private App Service network")],
        ),
        "monitoring-profiles": (
            [
                resource(f"/providers/Microsoft.Insights/components/{data['insights_name']}", "2020-02-02"),
                resource(
                    f"/providers/Microsoft.OperationalInsights/workspaces/{app_service['log_analytics_workspace']}",
                    "2023-09-01",
                ),
            ],
            [],
            [(app_service["monitoring_profile"], "Valley dev Application Insights and Log Analytics")],
        ),
        "blob-access": (
            [
                resource(
                    f"/providers/Microsoft.Storage/storageAccounts/{blob['account']}"
                    f"/blobServices/default/containers/{blob['container']}",
                    "2023-05-01",
                )
            ],
            [no_access],
            [
                (f"{blob['alias']}:read", "Team data container (read)"),
                (f"{blob['alias']}:write", "Team data container (read and write)"),
            ],
        ),
        "cosmos-access": (
            [
                resource(
                    f"/providers/Microsoft.DocumentDB/databaseAccounts/{cosmos['account']}"
                    f"/sqlDatabases/{cosmos['database']}/containers/{cosmos['container']}",
                    "2024-05-15",
                )
            ],
            [no_access],
            [
                (f"{cosmos['alias']}:read", "Application items container (read)"),
                (f"{cosmos['alias']}:write", "Application items container (read and write)"),
            ],
        ),
    }


def items(options):
    return {"items": [{"value": value, "label": label} for value, label in options]}


def respond(parent, status, reason, body):
    response = xml.SubElement(parent, "return-response")
    xml.SubElement(response, "set-status", {"code": str(status), "reason": reason})
    for name, value in (("Content-Type", "application/json"), ("Cache-Control", "no-store")):
        header = xml.SubElement(response, "set-header", {"name": name, "exists-action": "override"})
        xml.SubElement(header, "value").text = value
    xml.SubElement(response, "set-body").text = json.dumps(body, separators=(",", ":"))


def when(parent, condition):
    return xml.SubElement(xml.SubElement(parent, "choose"), "when", {"condition": f"@({condition})"})


def operation_policy(kind, urls, fallback, approved, subscription, client_id):
    policy = xml.Element("policies")
    inbound = xml.SubElement(policy, "inbound")
    xml.SubElement(inbound, "base")
    outside_scope = 'context.Request.Url.Query.GetValueOrDefault("environment", "") != "dev"'
    if kind != "subscriptions":
        outside_scope += (
            f' || context.Request.Url.Query.GetValueOrDefault("subscription", "") != "{subscription}"'
        )
    respond(when(inbound, outside_scope), 200, "OK", items([]))

    for index, url in enumerate(urls):
        variable = f"resource{index}"
        request = xml.SubElement(
            inbound,
            "send-request",
            {"mode": "new", "response-variable-name": variable, "timeout": "5", "ignore-error": "true"},
        )
        xml.SubElement(request, "set-url").text = url
        xml.SubElement(request, "set-method").text = "GET"
        xml.SubElement(
            request, "authentication-managed-identity", {"resource": "https://management.azure.com/", "client-id": client_id}
        )
        status = f'((IResponse)context.Variables["{variable}"]).StatusCode'
        missing = f'context.Variables.ContainsKey("{variable}") && context.Variables["{variable}"] != null && {status} == 404'
        unavailable = f'!context.Variables.ContainsKey("{variable}") || context.Variables["{variable}"] == null || {status} != 200'
        respond(when(inbound, missing), 200, "OK", items(fallback))
        respond(when(inbound, unavailable), 503, "Service Unavailable", {"error": "Azure inventory is temporarily unavailable"})

    respond(inbound, 200, "OK", items(fallback + approved))
    for section in ("backend", "outbound", "on-error"):
        xml.SubElement(xml.SubElement(policy, section), "base")
    return xml.tostring(policy, encoding="unicode")


def arm_resource(resource_type, name, props, depends_on=()):
    return {
        "type": resource_type,
        "apiVersion": API_VERSION,
        "name": name,
        "dependsOn": list(depends_on),
        "properties": props,
    }


def deployment(inventory, args):
    namespace = f"{args.gateway}/{API_NAME}"
    service_id = f"[resourceId('{SERVICE}', '{args.gateway}')]"
    api_type = f"{SERVICE}/apis"
    api_id = f"[resourceId('{api_type}', '{args.gateway}', '{API_NAME}')]"
    identity_id = (
        f"/subscriptions/{inventory['subscription_id']}/resourceGroups/{inventory['resource_group_name']}"
        f"/providers/Microsoft.ManagedIdentity/userAssignedIdentities/{args.identity_name}"
    )
    gateway = arm_resource(
        SERVICE, args.gateway, {"publisherName": "Valley Bank", "publisherEmail": args.publisher_email}
    )
    gateway.update(
        location=args.location,
        sku={"name": "Consumption", "capacity": 0},
        identity={"type": "UserAssigned", "userAssignedIdentities": {identity_id: {}}},
        tags={"environment": "dev", "purpose": "idp-azure-inventory"},
    )
    api = arm_resource(
        api_type,
        namespace,
        {
            "displayName": "Valley Azure Dev Inventory",
            "path": API_PATH,
            "protocols": ["https"],
            "subscriptionRequired": True,
        },
        [service_id],
    )
    subscription = arm_resource(
        f"{SERVICE}/subscriptions",
        f"{args.gateway}/valley-idp",
        {"displayName": "Harness IDP Valley inventory", "scope": f"/apis/{API_NAME}", "state": "active", "allowTracing": False},
        [api_id],
    )
    resources = [gateway, api, subscription]
    for kind, (urls, fallback, options) in picker_definitions(inventory).items():
        operation = f"{namespace}/{kind}"
        operation_type = f"{api_type}/operations"
        resources.append(
            arm_resource(operation_type, operation, {"displayName": kind, "method": "GET", "urlTemplate": f"/{kind}"}, [api_id])
        )
        policy = operation_policy(kind, urls, fallback, options, inventory["subscription_id"], args.identity_client_id)
        resources.append(
            arm_resource(
                f"{operation_type}/policies",
                f"{operation}/policy",
                {"format": "rawxml", "value": policy},
                [f"[resourceId('{operation_type}', '{args.gateway}', '{API_NAME}', '{kind}')]"],
            )
        )
    return {
        "$schema": "https://schema.management.azure.com/schemas/2019-04-01/deploymentTemplate.json#",
        "contentVersion": "1.0.0.0",
        "resources": resources,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("inventory", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--gateway", required=True)
    parser.add_argument("--location", required=True)
    parser.add_argument("--publisher-email", required=True)
    parser.add_argument("--identity-name", required=True)
    parser.add_argument("--identity-client-id", required=True)
    args = parser.parse_args()
    inventory = json.loads(args.inventory.read_text(encoding="utf-8"))
    if inventory.get("environment") != "dev":
        parser.error("The inventory must be for dev.")
    args.output.write_text(json.dumps(deployment(inventory, args), indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
