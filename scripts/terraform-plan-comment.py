#!/usr/bin/env python3
"""Summarize the resource changes in Terraform's saved plan for ServiceNow."""

import json
import re
import sys


ACTION_GROUPS = {
    ("create",): "Create",
    ("update",): "Update",
    ("delete",): "Delete",
    ("delete", "create"): "Replace",
    ("create", "delete"): "Replace",
}
VISIBLE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._:/()-]{0,179}")


def resource_name(change, side):
    values = change.get(side) or {}
    sensitive = change.get(f"{side}_sensitive") or {}
    for field in ("name", "display_name", "role_definition_name"):
        if isinstance(sensitive, dict) and not sensitive.get(field):
            value = values.get(field)
            if isinstance(value, str) and VISIBLE_NAME.fullmatch(value):
                return value
    return None


def summarize(plan):
    groups = {action: [] for action in ("Create", "Update", "Delete", "Replace")}
    for resource in plan.get("resource_changes", []):
        change = resource["change"]
        action = ACTION_GROUPS.get(tuple(change["actions"]))
        if action is None or resource.get("mode") == "data":
            continue
        before = resource_name(change, "before")
        after = resource_name(change, "after")
        name = f"{before} -> {after}" if before and after and before != after else after or before
        label = resource["type"].removeprefix("azurerm_").replace("_", " ")
        groups[action].append(f"{label} {name}" if name else f"{label} ({resource['address']})")
    return {action.lower(): sorted(resources) for action, resources in groups.items()}


if __name__ == "__main__":
    json.dump(summarize(json.load(sys.stdin)), sys.stdout)
