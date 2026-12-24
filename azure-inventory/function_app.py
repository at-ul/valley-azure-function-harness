import json
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote, urlsplit
from urllib.request import Request, urlopen

import azure.functions as func
from azure.identity import ManagedIdentityCredential

app = func.FunctionApp(http_auth_level=func.AuthLevel.FUNCTION)
credential = ManagedIdentityCredential()
subscription = os.environ["INVENTORY_SUBSCRIPTION_ID"]
resource_groups = tuple(dict.fromkeys(
    name.strip()
    for name in os.getenv("INVENTORY_RESOURCE_GROUPS", os.getenv("INVENTORY_RESOURCE_GROUP", "")).split(",")
    if name.strip()
))
if not resource_groups:
    raise ValueError("Configure at least one inventory resource group")

# A process-local snapshot is shared only for the configured subscription and
# resource groups. Validation bypasses it. A lock prevents simultaneous
# dropdown requests from each performing the same ARM enumeration.
INVENTORY_SNAPSHOT_SECONDS = 30
_inventory_lock = threading.Lock()
_inventory_snapshot = None
_inventory_expires = 0.0


def response(status, payload):
    return func.HttpResponse(
        json.dumps(payload),
        status_code=status,
        mimetype="application/json",
        headers={"Cache-Control": "no-store"},
    )


def arm_get(url, token):
    address = urlsplit(url)
    if address.scheme != "https" or address.netloc != "management.azure.com":
        raise ValueError("Unexpected ARM endpoint")
    request = Request(url, headers={"Authorization": f"Bearer {token}"})
    with urlopen(request, timeout=10) as result:
        return json.load(result)


def _inventory_live(token):
    def read_group(group):
        found = []
        url = (
            f"https://management.azure.com/subscriptions/{quote(subscription, safe='')}"
            f"/resourceGroups/{quote(group, safe='')}/resources"
            "?api-version=2021-04-01"
        )
        while url:
            page = arm_get(url, token)
            for resource in page["value"]:
                tags = resource.get("tags") or {}
                if tags.get("app") and tags.get("environment"):
                    found.append(resource)
            url = page.get("nextLink")
        return found

    # Each group is independent. Bound fan-out and preserve pagination.
    with ThreadPoolExecutor(max_workers=min(len(resource_groups), 4)) as pool:
        for resources in pool.map(read_group, resource_groups):
            yield from resources


def inventory(token, *, fresh=False):
    global _inventory_snapshot, _inventory_expires
    if fresh:
        return tuple(_inventory_live(token))

    with _inventory_lock:
        if _inventory_snapshot is not None and time.monotonic() < _inventory_expires:
            return _inventory_snapshot
        # Calculate expiry from before the first ARM read, so a slow refresh
        # cannot extend the age of the oldest entries. Never serve stale data
        # when a refresh fails.
        started = time.monotonic()
        snapshot = tuple(_inventory_live(token))
        _inventory_snapshot = snapshot
        _inventory_expires = started + INVENTORY_SNAPSHOT_SECONDS
        return snapshot


def function_network(matches, selected_id, token):
    known = {resource["id"].lower(): resource for resource in matches}
    site = known.get(selected_id.lower())
    if not site or site["type"].lower() != "microsoft.web/sites":
        return []
    site_uri = quote(site["id"], safe="/")
    details = arm_get(
        f"https://management.azure.com{site_uri}?api-version=2024-04-01", token
    )
    if "functionapp" not in (details.get("kind") or "").lower().split(","):
        return []
    detail = details["properties"]
    egress = detail.get("virtualNetworkSubnetId")
    if not egress:
        return []
    items = []
    for connection in detail.get("privateEndpointConnections") or []:
        props = connection["properties"]
        if props.get("privateLinkServiceConnectionState", {}).get("status") != "Approved":
            continue
        endpoint = known.get((props.get("privateEndpoint", {}).get("id") or "").lower())
        if not endpoint or endpoint["type"].lower() != "microsoft.network/privateendpoints":
            continue
        endpoint_uri = quote(endpoint["id"], safe="/")
        with ThreadPoolExecutor(max_workers=2) as pool:
            endpoint_future = pool.submit(arm_get, f"https://management.azure.com{endpoint_uri}?api-version=2024-05-01", token)
            dns_future = pool.submit(arm_get, f"https://management.azure.com{endpoint_uri}/privateDnsZoneGroups?api-version=2024-05-01", token)
            ingress = endpoint_future.result()["properties"]["subnet"]["id"]
            zone_groups = dns_future.result().get("value", [])
        zone_ids = sorted({
            zone["properties"]["privateDnsZoneId"]
            for group in zone_groups
            for zone in group.get("properties", {}).get("privateDnsZoneConfigs", [])
            if re.fullmatch(
                r"/subscriptions/[^/]+/resourceGroups/[^/]+/providers/Microsoft\.Network/privateDnsZones/[^/]+",
                zone.get("properties", {}).get("privateDnsZoneId") or "",
                re.IGNORECASE,
            )
        })
        if len(zone_ids) != 1:
            continue
        items.append({
            "value": endpoint["id"],
            "label": f"{ingress.rsplit('/', 1)[-1]} (ingress) / {egress.rsplit('/', 1)[-1]} (egress)",
            "ingressSubnetId": ingress,
            "egressSubnetId": egress,
            "privateDnsZoneId": zone_ids[0],
        })
    return sorted(items, key=lambda item: item["label"])


def options(values):
    return [{"value": value, "label": value} for value in sorted(set(values))]


@app.route(route="validate-function-request", methods=["POST"])
def validate_function_request(req: func.HttpRequest) -> func.HttpResponse:
    expected_types = {
        "networkTarget": "microsoft.web/sites",
        "storage": "microsoft.storage/storageaccounts",
        "monitoring": "microsoft.insights/components",
    }
    access_types = {
        "blobAccess": "microsoft.storage/storageaccounts/blobservices/containers",
        "cosmosAccess": "microsoft.documentdb/databaseaccounts/sqldatabases/containers",
    }
    fields = {"app", "environment", "subscription", "resourceGroup", "network",
              *expected_types, *access_types}
    try:
        request = req.get_json()
    except ValueError:
        return response(400, {"error": "Invalid JSON"})
    if (
        not isinstance(request, dict)
        or set(request) != fields
        or any(not isinstance(value, str) or not value or len(value) > 2048 for value in request.values())
    ):
        return response(400, {"error": "Invalid request fields"})
    if request["environment"] != "dev" or request["subscription"].lower() != subscription.lower():
        return response(422, {"error": "Unapproved deployment environment or subscription"})

    try:
        token = credential.get_token("https://management.azure.com/.default").token
        matches = [
            resource for resource in inventory(token, fresh=True)
            if resource["tags"]["app"] == request["app"]
            and resource["tags"]["environment"] == request["environment"]
        ]
        resources = {resource["id"].lower(): resource for resource in matches}
        for field, resource_type in expected_types.items():
            selected = resources.get(request[field].lower(), {})
            if selected.get("type", "").lower() != resource_type:
                return response(422, {"error": f"Invalid {field} selection"})
        site = resources[request["networkTarget"].lower()]
        site_group = site["id"].split("/")[4]
        if site_group.lower() != request["resourceGroup"].lower() or not site.get("location"):
            return response(422, {"error": "Invalid Function App placement"})

        for field, resource_type in access_types.items():
            if request[field] == "none":
                continue
            scope, _, mode = request[field].rpartition(":")
            selected = resources.get(scope.lower(), {})
            if mode not in {"read", "write"} or selected.get("type", "").lower() != resource_type:
                return response(422, {"error": f"Invalid {field} selection"})

        networks = [
            network for network in function_network(matches, site["id"], token)
            if network["value"].lower() == request["network"].lower()
        ]
        if len(networks) != 1:
            return response(422, {"error": "Invalid Function App network selection"})
        insights = resources[request["monitoring"].lower()]
        detail = arm_get(
            f"https://management.azure.com{quote(insights['id'], safe='/')}?api-version=2020-02-02",
            token,
        )
        workspace = detail.get("properties", {}).get("WorkspaceResourceId")
        if not workspace:
            return response(422, {"error": "Application Insights has no linked Log Analytics workspace"})
        return response(200, {
            "location": site["location"],
            "network": networks[0],
            "workspaceId": workspace,
        })
    except Exception:
        logging.exception("Azure Function request validation failed")
        return response(502, {"error": "Azure Function request validation failed"})


@app.route(route="inventory/{kind}", methods=["GET"])
def discover(req: func.HttpRequest) -> func.HttpResponse:
    kind = req.route_params.get("kind")
    required = {
        "applications": (),
        "function-applications": ("environment",),
        "environments": ("app",),
        "types": ("app", "environment"),
        "resources": ("app", "environment", "type"),
        "function-network": ("app", "environment", "resource"),
        "subscriptions": ("app", "environment"),
        "resource-groups": ("app", "environment"),
        "access": ("app", "environment", "type"),
    }.get(kind)
    if required is None:
        return response(404, {"error": "Unknown route"})
    if any(not req.params.get(name) or "{{" in req.params[name] for name in required):
        return response(200, {"items": []})
    if any(len(req.params[name]) > (2048 if name == "resource" else 256) for name in required):
        return response(400, {"error": "Invalid query parameter"})

    application = req.params.get("app") if "app" in required else None
    environment = req.params.get("environment") if "environment" in required else None
    resource_type = req.params.get("type") if "type" in required else None
    selected_access = req.params.get("selection") if kind == "access" else None
    if selected_access is not None and (not selected_access or len(selected_access) > 2048):
        return response(400, {"error": "Invalid access selection"})
    start = time.perf_counter()
    try:
        token = credential.get_token("https://management.azure.com/.default").token
        matches = [
            resource for resource in inventory(token)
            if (application is None or resource["tags"]["app"] == application)
            and (environment is None or resource["tags"]["environment"] == environment)
            and (resource_type is None or resource["type"].lower() == resource_type.lower())
        ]
        if kind == "applications":
            items = options(resource["tags"]["app"] for resource in matches)
        elif kind == "function-applications":
            apps = set()
            sites = [
                resource for resource in matches
                if resource["type"].lower() == "microsoft.web/sites"
            ]
            if sites:
                with ThreadPoolExecutor(max_workers=min(len(sites), 4)) as pool:
                    networks = pool.map(lambda site: function_network(matches, site["id"], token), sites)
                    for site, network in zip(sites, networks):
                        if network:
                            apps.add(site["tags"]["app"])
            items = options(apps)
        elif kind == "environments":
            items = options(resource["tags"]["environment"] for resource in matches)
        elif kind == "types":
            items = options(resource["type"] for resource in matches)
        elif kind == "subscriptions":
            items = [{"value": subscription, "label": "Azure Lab"}] if matches else []
        elif kind == "resource-groups":
            items = options(
                resource["id"].split("/")[4]
                for resource in matches
                if resource["type"].lower() == "microsoft.web/sites"
            )
        elif kind == "function-network":
            items = function_network(matches, req.params["resource"], token)
            selected_network = req.params.get("network")
            if selected_network:
                items = [item for item in items if item["value"].lower() == selected_network.lower()]
        elif kind == "access":
            items = [{"value": "none", "label": "No access"}]
            for resource in sorted(matches, key=lambda resource: resource["id"]):
                if resource["type"].lower() not in {
                    "microsoft.storage/storageaccounts/blobservices/containers",
                    "microsoft.documentdb/databaseaccounts/sqldatabases/containers",
                }:
                    continue
                items.extend([
                    {"value": f"{resource['id']}:read", "label": f"{resource['name']} (read)"},
                    {"value": f"{resource['id']}:write", "label": f"{resource['name']} (read/write)"},
                ])
            if selected_access is not None:
                items = [item for item in items if item["value"] == selected_access]
        else:
            items = []
            for resource in sorted(matches, key=lambda resource: resource["id"]):
                if req.params.get("resource") and resource["id"].lower() != req.params["resource"].lower():
                    continue
                item = {
                    "value": resource["id"],
                    "label": resource["name"],
                    "location": resource.get("location"),
                    "resourceGroup": resource["id"].split("/")[4],
                }
                if resource["type"].lower() == "microsoft.insights/components":
                    detail = arm_get(
                        f"https://management.azure.com{quote(resource['id'], safe='/')}"
                        "?api-version=2020-02-02",
                        token,
                    )
                    item["workspaceId"] = detail.get("properties", {}).get("WorkspaceResourceId", "")
                items.append(item)
        logging.info(json.dumps({
            "event": "live_azure_tag_lookup", "kind": kind,
            "app": application, "environment": environment, "type": resource_type,
            "matched_resources": len(matches), "items": len(items),
            "arm_ms": round((time.perf_counter() - start) * 1000, 1),
        }))
        return response(200, {"items": items})
    except Exception:
        logging.exception("Azure inventory lookup failed")
        return response(502, {"error": "Azure inventory lookup failed"})
