"""Render operations for live discovery on the existing Valley APIM API."""

import argparse
import json
from pathlib import Path
import re
from uuid import UUID
from xml.etree import ElementTree as xml



API_VERSION = "2024-05-01"
SERVICE = "Microsoft.ApiManagement/service"
API_NAME = "valley-azure-inventory"
ARM = "https://management.azure.com"
COLLECTIONS = {
    "applications": None,
    "subscriptions": None,
    "resource-groups": None,
    "network-profiles": "network",
    "host-storage": "host",
    "monitoring-profiles": "insights",
    "blob-access": "blob",
    "cosmos-access": "cosmos",
    "app-metadata": None,
}
DATA_PROVIDERS = ("blob", "cosmos")
BLOB_READER = "2a2b9908-6ea1-4ae2-8e65-a410df84e7d1"
BLOB_WRITER = "ba92f5b4-2d11-453d-a403-e96b0029c9fe"
BLOB_OWNER = "b7e6dc6d-f1e8-4753-8033-0f276bb0955b"
MONITORING_PUBLISHER = "3913510d-42f4-4e42-8a64-420c390055eb"
COSMOS_READER = "00000000-0000-0000-0000-000000000001"
COSMOS_WRITER = "00000000-0000-0000-0000-000000000002"
MAX_CANDIDATES = 10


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


def arm_resource(resource_type, name, props, depends_on=()):
    return {
        "type": resource_type,
        "apiVersion": API_VERSION,
        "name": name,
        "dependsOn": list(depends_on),
        "properties": props,
    }


def variable(parent, name, expression):
    xml.SubElement(parent, "set-variable", {"name": name, "value": expression})


def field(name):
    return f'(string)context.Variables["{name}"]'


def document(name):
    return f'((IResponse)context.Variables["{name}"]).Body.As<JObject>(preserveContent: true)'


def arm_get(parent, name, url, client_id, optional=False, collection=False):
    request = xml.SubElement(
        parent, "send-request",
        {"mode": "new", "response-variable-name": name, "timeout": "8", "ignore-error": "true"},
    )
    xml.SubElement(request, "set-url").text = url
    xml.SubElement(request, "set-method").text = "GET"
    xml.SubElement(request, "authentication-managed-identity", {"resource": ARM + "/", "client-id": client_id})
    response = f'((IResponse)context.Variables["{name}"])'
    bad_status = f"{response}.StatusCode != 200"
    if optional:
        bad_status += f" && {response}.StatusCode != 404"
    unavailable = f'!context.Variables.ContainsKey("{name}") || {response} == null || ({bad_status})'
    if collection:
        unavailable += f' || !string.IsNullOrEmpty((string){document(name)}["nextLink"])'
    respond(when(parent, unavailable), 503, "Service Unavailable", {"error": "Azure discovery is unavailable"})
    return document(name)


def ok_expression(parent, expression):
    respond(parent, 200, "OK", {})
    parent[-1].find("set-body").text = expression


def read_resource(parent, name, api_version, client_id):
    variable(parent, name, '@("")')
    resource_id = field(f"{name}Id")
    selected = when(parent, f'!string.IsNullOrEmpty({resource_id})')
    payload = arm_get(
        selected, name + "Response", f'@("{ARM}" + {resource_id} + "?api-version={api_version}")',
        client_id, optional=True,
    )
    found = when(selected, f'((IResponse)context.Variables["{name}Response"]).StatusCode == 200')
    variable(found, name, f'@({payload}.ToString())')


def principal(parent):
    variable(parent, "principal", f'''@{{
        var site = JObject.Parse({field("site")});
        var identity = site["identity"] as JObject;
        var assigned = identity?["userAssignedIdentities"] as JObject;
        var principal = (string)identity?["principalId"] ?? "";
        if (assigned != null && assigned.Count == 1) {{
            principal = (string)assigned.Properties().First().Value["principalId"] ?? "";
        }}
        return Regex.IsMatch(principal, "^[0-9a-fA-F-]{{36}}$") ? principal : "";
    }}''')
    respond(when(parent, f'string.IsNullOrEmpty({field("principal")})'), 200, "OK", items([]))


def azure_roles(parent, scope, client_id):
    url = f'''@("{ARM}{scope}/providers/Microsoft.Authorization/roleAssignments?api-version=2022-04-01" +
        "&%24filter=principalId%20eq%20%27" + {field("principal")} + "%27")'''
    return arm_get(parent, "roleAssignments", url, client_id, collection=True)


def assigned_resources(parent, name, roles, scope, id_pattern, allowed):
    checks = ", ".join(f'"{role}"' for role in allowed)
    variable(parent, name, f'''@{{
        var accepted = new [] {{ {checks} }};
        return new JArray((({roles}["value"] as JArray) ?? new JArray())
            .Select(item => item["properties"])
            .Where(properties => properties != null &&
                string.Equals((string)properties["principalId"], {field("principal")}, StringComparison.OrdinalIgnoreCase) &&
                Regex.IsMatch((string)properties["scope"] ?? "", "(?i)^{scope}/providers/{id_pattern}$") &&
                accepted.Contains(((string)properties["roleDefinitionId"] ?? "").Split('/').Last().ToLowerInvariant()))
            .Select(properties => new JObject {{
                ["id"] = (string)properties["scope"],
                ["role"] = ((string)properties["roleDefinitionId"]).Split('/').Last().ToLowerInvariant()
            }})).ToString();
    }}''')


def single_assignment(parent, resource):
    variable(parent, resource + "Id", f'''@{{
        var ids = JArray.Parse({field(resource + "Assignments")}).Select(assignment => (string)assignment["id"])
            .Distinct(StringComparer.OrdinalIgnoreCase).Take(2).ToArray();
        return ids.Length == 1 ? ids[0] : "";
    }}''')


def for_candidate(parent, collection, index):
    variable(parent, index, '@(0)')
    count = f'JArray.Parse({field(collection)}).Count'
    respond(when(parent, f'{count} > {MAX_CANDIDATES}'), 503, "Service Unavailable",
            {"error": "Azure discovery exceeded the configured query limit"})
    has_candidates = when(parent, f"{count} > 0")
    return xml.SubElement(has_candidates, "retry", {
        "condition": f'@((int)context.Variables["{index}"] < {count})',
        "count": str(MAX_CANDIDATES - 1), "interval": "1", "first-fast-retry": "true",
    })


def validate_data(parent, resource, version, write_role, client_id):
    candidates = resource + "Assignments"
    index = resource + "Index"
    variable(parent, resource, '@("[]")')
    each = for_candidate(parent, candidates, index)
    assignment = f'JArray.Parse({field(candidates)})[(int)context.Variables["{index}"]]'
    variable(each, resource + "ContainerId", f'@((string){assignment}["id"])')
    read_resource(each, resource + "Container", version, client_id)
    # The assignment ID names the container used for the ARM GET.
    found = when(each, f'!string.IsNullOrEmpty({field(resource + "Container")})')
    variable(found, resource, f'''@{{
        var data = JArray.Parse({field(resource)});
        var id = (string)JObject.Parse({field(resource + "Container")})["id"];
        var existing = data.FirstOrDefault(item => string.Equals((string)item["id"], id, StringComparison.OrdinalIgnoreCase));
        var write = (string){assignment}["role"] == "{write_role}";
        if (existing != null) {{
            existing["write"] = (bool)existing["write"] || write;
        }} else {{
            data.Add(new JObject {{ ["id"] = id, ["write"] = write }});
        }}
        return data.ToString();
    }}''')
    variable(each, index, f'@((int)context.Variables["{index}"] + 1)')


def cosmos_assignments(parent, scope, client_id):
    accounts = arm_get(parent, "accounts", f"{ARM}{scope}/providers/Microsoft.DocumentDB/databaseAccounts?api-version=2024-05-15",
                       client_id, collection=True)
    variable(parent, "cosmosAssignments", '@("[]")')
    variable(parent, "accountIds", f'''@(new JArray((({accounts}["value"] as JArray) ?? new JArray())
        .Select(account => (string)account["id"] ?? "")
        .Where(id => Regex.IsMatch(id, "(?i)^{scope}/providers/Microsoft[.]DocumentDB/databaseAccounts/[a-z0-9-]+$")))
        .ToString())''')
    each = for_candidate(parent, "accountIds", "accountIndex")
    variable(each, "account", f'@((string)JArray.Parse({field("accountIds")})[(int)context.Variables["accountIndex"]])')
    url = f'@("{ARM}" + {field("account")} + "/sqlRoleAssignments?api-version=2024-05-15")'
    roles = arm_get(each, "cosmosRoleAssignments", url, client_id, optional=True)
    returned = when(each, '((IResponse)context.Variables["cosmosRoleAssignments"]).StatusCode == 200')
    respond(when(returned, f'!string.IsNullOrEmpty((string){roles}["nextLink"])'), 503, "Service Unavailable",
            {"error": "Azure discovery exceeded the configured query limit"})
    variable(returned, "cosmosAssignments", f'''@{{
        var candidates = JArray.Parse({field("cosmosAssignments")});
        var prefix = {field("account")};
        foreach (var item in ({roles}["value"] as JArray) ?? new JArray()) {{
            var props = item["properties"];
            if (!string.Equals((string)props?["principalId"], {field("principal")}, StringComparison.OrdinalIgnoreCase)) {{
                continue;
            }}
            var role = ((string)props["roleDefinitionId"] ?? "").Split('/').Last();
            if (role != "{COSMOS_READER}" && role != "{COSMOS_WRITER}") {{ continue; }}
            var scope = (string)props["scope"] ?? "";
            if (!scope.StartsWith(prefix + "/", StringComparison.OrdinalIgnoreCase)) {{ continue; }}
            var path = Regex.Match(scope.Substring(prefix.Length), "^/dbs/([a-zA-Z0-9_.-]+)/colls/([a-zA-Z0-9_.-]+)$");
            if (!path.Success) {{ continue; }}
            var id = prefix + "/sqlDatabases/" + path.Groups[1].Value + "/containers/" + path.Groups[2].Value;
            candidates.Add(new JObject {{ ["id"] = id, ["role"] = role }});
        }}
        return candidates.ToString();
    }}''')
    variable(each, "accountIndex", '@((int)context.Variables["accountIndex"] + 1)')


def policy(subscription, group, client_id, kind):
    definition = xml.Element("policies")
    inbound = xml.SubElement(definition, "inbound")
    xml.SubElement(inbound, "base")
    scope = f"/subscriptions/{subscription}/resourceGroups/{group}"
    base = f"{ARM}{scope}"
    for name in ("environment", "app", "subscription", "group"):
        variable(inbound, name, f'@(context.Request.Url.Query.GetValueOrDefault("{name}", ""))')
    outside = f'{field("environment")} != "dev"'
    if kind != "applications":
        outside += f' || !Regex.IsMatch({field("app")}, "^[a-z][a-z0-9-]{{1,62}}$")'
    if kind not in ("applications", "subscriptions"):
        outside += f' || !string.Equals({field("subscription")}, "{subscription}", StringComparison.OrdinalIgnoreCase)'
    if kind not in ("applications", "subscriptions", "resource-groups"):
        outside += f' || !string.Equals({field("group")}, "{group}", StringComparison.OrdinalIgnoreCase)'
    respond(when(inbound, outside), 200, "OK", items([]))

    sites = arm_get(
        inbound, "sites", f"{base}/providers/Microsoft.Web/sites?api-version=2024-04-01", client_id, collection=True,
    )
    matches = f'''(({sites}["value"] as JArray) ?? new JArray()).OfType<JObject>().Where(site =>
        ((string)site["kind"] ?? "").Split(',').Contains("functionapp") &&
        (string)site["tags"]?["environment"] == {field("environment")} &&
        Regex.IsMatch((string)site["tags"]?["app"] ?? "", "^[a-z][a-z0-9-]{{1,62}}$") &&
        Regex.IsMatch((string)site["tags"]?["apmnum"] ?? "", "^APM[0-9]{{5,12}}$"))'''
    if kind == "applications":
        ok_expression(inbound, f'''@{{
            var sites = {matches}.ToArray();
            var apps = new JArray();
            foreach (var site in sites.OrderBy(site => (string)site["tags"]["app"])) {{
                var app = (string)site["tags"]["app"];
                if (sites.Count(other => (string)other["tags"]["app"] == app) == 1) {{
                    apps.Add(new JObject {{
                        ["value"] = app, ["label"] = app + " (" + (string)site["tags"]["apmnum"] + ")"
                    }});
                }}
            }}
            return new JObject {{ ["items"] = apps }}.ToString();
        }}''')
    else:
        variable(inbound, "site", f'''@{{
            var sites = {matches}.Where(site => (string)site["tags"]["app"] == {field("app")}).Take(2).ToArray();
            return sites.Length == 1 ? sites[0].ToString() : "";
        }}''')
        respond(when(inbound, f'string.IsNullOrEmpty({field("site")})'), 200, "OK", items([]))
        if kind in ("subscriptions", "resource-groups"):
            rg = arm_get(inbound, "resourceGroup", f"{base}?api-version=2021-04-01", client_id)
            if kind == "subscriptions":
                value = f'((string){rg}["id"]).Split(\'/\')[2]'
                label = '"Azure Lab Subscription (" + value + ")"'
            else:
                value = f'(string){rg}["name"]'
                label = "value"
            ok_expression(inbound, f'''@{{
                var value = {value};
                return new JObject {{ ["items"] = new JArray(new JObject {{
                    ["value"] = value, ["label"] = {label}
                }}) }}.ToString();
            }}''')
        elif kind == "app-metadata":
            ok_expression(inbound, f'''@{{
                var site = JObject.Parse({field("site")});
                var id = ((string)site["id"]).Split('/');
                return new JObject {{
                    ["app"] = site["tags"]["app"], ["apmnum"] = site["tags"]["apmnum"],
                    ["environment"] = site["tags"]["environment"],
                    ["subscriptionId"] = id[2], ["resourceGroup"] = id[4], ["location"] = site["location"]
                }}.ToString();
            }}''')
        else:
            configure(parent=inbound, kind=kind, scope=scope, client_id=client_id)
    for section in ("backend", "outbound", "on-error"):
        xml.SubElement(xml.SubElement(definition, section), "base")
    policy_xml = xml.tostring(definition, encoding="unicode")
    policy_xml = "\n".join(line.strip() for line in policy_xml.splitlines())
    if len(policy_xml.encode()) > 16_384:
        raise ValueError(f"APIM policy for {kind} exceeds 16 KiB.")
    return policy_xml


def network(parent, scope, client_id):
    variable(parent, "network", '@("")')
    variable(parent, "outbound", f'''@{{
        var subnet = (string)JObject.Parse({field("site")})["properties"]?["virtualNetworkSubnetId"] ?? "";
        return Regex.IsMatch(subnet, "(?i)^{scope}/providers/Microsoft[.]Network/virtualNetworks/[a-z0-9_.-]+/subnets/[a-z0-9_.-]+$") ? subnet : "";
    }}''')
    has_outbound = when(parent, f'!string.IsNullOrEmpty({field("outbound")})')
    variable(has_outbound, "outboundSubnetId", f"@({field('outbound')})")
    read_resource(has_outbound, "outboundSubnet", "2024-05-01", client_id)
    delegated = when(has_outbound, f'''!string.IsNullOrEmpty({field("outboundSubnet")}) &&
        ((JObject.Parse({field("outboundSubnet")})["properties"]?["delegations"] as JArray) ?? new JArray())
        .Any(d => (string)d["properties"]?["serviceName"] == "Microsoft.Web/serverFarms")''')
    endpoints = arm_get(
        delegated, "endpoints", f"{ARM}{scope}/providers/Microsoft.Network/privateEndpoints?api-version=2024-05-01",
        client_id, collection=True,
    )
    variable(delegated, "endpoint", f'''@{{
        var site = (string)JObject.Parse({field("site")})["id"];
        var linked = (({endpoints}["value"] as JArray) ?? new JArray()).Where(ep =>
            ((ep["properties"]?["privateLinkServiceConnections"] as JArray) ?? new JArray()).Any(connection =>
                string.Equals((string)connection["properties"]?["privateLinkServiceId"], site, StringComparison.OrdinalIgnoreCase) &&
                (string)connection["properties"]?["privateLinkServiceConnectionState"]?["status"] == "Approved" &&
                ((connection["properties"]?["groupIds"] as JArray) ?? new JArray()).Any(group => (string)group == "sites")))
            .OrderBy(ep => (string)ep["id"]).FirstOrDefault();
        return linked == null ? "" : linked.ToString();
    }}''')
    endpoint_found = when(delegated, f'!string.IsNullOrEmpty({field("endpoint")})')
    variable(endpoint_found, "inboundSubnetId", f'''@{{
        var subnet = (string)JObject.Parse({field("endpoint")})["properties"]?["subnet"]?["id"] ?? "";
        return Regex.IsMatch(subnet, "(?i)^{scope}/providers/Microsoft[.]Network/virtualNetworks/[a-z0-9_.-]+/subnets/[a-z0-9_.-]+$") ? subnet : "";
    }}''')
    read_resource(endpoint_found, "inboundSubnet", "2024-05-01", client_id)
    valid_network = when(endpoint_found, f'!string.IsNullOrEmpty({field("inboundSubnet")})')
    dns_groups = arm_get(valid_network, "privateDnsGroups", f'''@("{ARM}" +
        (string)JObject.Parse({field("endpoint")})["id"] + "/privateDnsZoneGroups?api-version=2024-05-01")''',
                         client_id, collection=True)
    variable(valid_network, "zoneId", f'''@{{
        return (({dns_groups}["value"] as JArray) ?? new JArray())
            .SelectMany(group => (group["properties"]?["privateDnsZoneConfigs"] as JArray) ?? new JArray())
            .Select(config => (string)config["properties"]?["privateDnsZoneId"] ?? "")
            .FirstOrDefault(id => string.Equals(id, "{scope}/providers/Microsoft.Network/privateDnsZones/privatelink.azurewebsites.net",
                StringComparison.OrdinalIgnoreCase)) ?? "";
    }}''')
    read_resource(valid_network, "zone", "2020-06-01", client_id)
    ready = when(valid_network, f'!string.IsNullOrEmpty({field("zone")})')
    variable(ready, "network", f'''@(new JObject {{
        ["id"] = {field("outboundSubnetId")}, ["privateEndpointSubnetId"] = {field("inboundSubnetId")},
        ["privateDnsZoneId"] = {field("zoneId")}
    }}.ToString())''')


def configure(parent, kind, scope, client_id):
    resource = COLLECTIONS[kind]
    if resource == "network":
        network(parent, scope, client_id)
    if resource != "network":
        principal(parent)
    if resource in ("host", "insights", "blob"):
        roles = azure_roles(parent, scope, client_id)
    if resource == "host":
        assigned_resources(parent, "hostAssignments", roles, scope, "Microsoft[.]Storage/storageAccounts/[a-z0-9]+", [BLOB_OWNER])
        single_assignment(parent, "host")
        read_resource(parent, "host", "2023-05-01", client_id)
    if resource == "insights":
        assigned_resources(parent, "insightsAssignments", roles, scope, "Microsoft[.]Insights/components/[a-z0-9_.-]+", [MONITORING_PUBLISHER])
        single_assignment(parent, "insights")
        read_resource(parent, "insights", "2020-02-02", client_id)
        has_insights = when(parent, f'!string.IsNullOrEmpty({field("insights")})')
        variable(has_insights, "workspaceId", f'''@{{
            var workspace = (string)JObject.Parse({field("insights")})["properties"]?["WorkspaceResourceId"] ?? "";
            return Regex.IsMatch(workspace, "(?i)^{scope}/providers/Microsoft[.]OperationalInsights/workspaces/[a-z0-9_.-]+$")
                ? workspace : "";
        }}''')
        read_resource(has_insights, "workspace", "2023-09-01", client_id)
        variable(when(has_insights, f'string.IsNullOrEmpty({field("workspace")})'), "insights", '@("")')
    if resource == "blob":
        assigned_resources(parent, "blobAssignments", roles, scope,
                           "Microsoft[.]Storage/storageAccounts/[a-z0-9]+/blobServices/default/containers/[a-z0-9-]+",
                           [BLOB_READER, BLOB_WRITER])
        validate_data(parent, "blob", "2023-05-01", BLOB_WRITER, client_id)
    if resource == "cosmos":
        cosmos_assignments(parent, scope, client_id)
        validate_data(parent, "cosmos", "2024-05-15", COSMOS_WRITER, client_id)

    if resource in DATA_PROVIDERS:
        ok_expression(parent, f'''@{{
            var results = new JArray(new JObject {{ ["value"] = "none", ["label"] = "No access" }});
            foreach (var candidate in JArray.Parse({field(resource)}).OrderBy(item => (string)item["id"])) {{
                var id = (string)candidate["id"];
                var name = string.Join("/", id.Split('/').Skip(8).Where((part, index) =>
                    index == 0 || (index % 2 == 0 && part != "default")));
                results.Add(new JObject {{ ["value"] = id + ":read", ["label"] = name + " (read)" }});
                if ((bool)candidate["write"]) {{
                    results.Add(new JObject {{ ["value"] = id + ":write", ["label"] = name + " (read and write)" }});
                }}
            }}
            return new JObject {{ ["items"] = results }}.ToString();
        }}''')
        return
    labels = {
        "network": 'name + " (private endpoint: " + ((string)resource["privateEndpointSubnetId"]).Split(\'/\').Last() + ")"',
        "insights": f'name + " / " + (string)JObject.Parse({field("workspace")})["name"]',
    }
    label = labels.get(resource, "name")
    extras = {
        "network": ', ["details"] = resource',
        "insights": f', ["workspaceId"] = (string)JObject.Parse({field("workspace")})["id"]',
    }.get(resource, "")
    ok_expression(parent, f'''@{{
        var results = new JArray();
        if (!string.IsNullOrEmpty({field(resource)})) {{
            var resource = JObject.Parse({field(resource)});
            var id = (string)resource["id"];
            var name = id.Split('/').Last();
            results.Add(new JObject {{ ["value"] = id, ["label"] = {label}{extras} }});
        }}
        return new JObject {{ ["items"] = results }}.ToString();
    }}''')


def deployment(args):
    operation_type = f"{SERVICE}/apis/operations"
    resources = []
    for kind in COLLECTIONS:
        name = f"live-{kind}"
        operation = f"{args.gateway}/{API_NAME}/{name}"
        resources.append(arm_resource(
            operation_type, operation, {"displayName": name, "method": "GET", "urlTemplate": f"/{name}"},
        ))
        resources.append(arm_resource(
            f"{operation_type}/policies", f"{operation}/policy",
            {"format": "rawxml", "value": policy(args.subscription, args.group, args.client_id, kind)},
            [f"[resourceId('{operation_type}', '{args.gateway}', '{API_NAME}', '{name}')]"],
        ))
    return {
        "$schema": "https://schema.management.azure.com/schemas/2019-04-01/deploymentTemplate.json#",
        "contentVersion": "1.0.0.0",
        "resources": resources,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--gateway", required=True)
    parser.add_argument("--subscription", type=lambda value: str(UUID(value)), required=True)
    parser.add_argument("--group", required=True)
    parser.add_argument("--client-id", type=lambda value: str(UUID(value)), required=True)
    args = parser.parse_args()
    if not re.fullmatch(r"[a-z0-9-]+", args.group):
        parser.error("Invalid resource group name.")
    args.output.write_text(json.dumps(deployment(args), separators=(",", ":")) + "\n")


if __name__ == "__main__":
    main()
