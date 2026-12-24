#!/usr/bin/env python3
"""Render a compact, value-free summary of a Terraform show -json plan."""
import argparse
import json
from collections import Counter
from pathlib import Path


def summarize(plan):
    if not isinstance(plan, dict) or not isinstance(plan.get("format_version"), str):
        raise ValueError("Not a Terraform JSON plan: missing format_version")
    if plan["format_version"].split(".")[0] != "1":
        raise ValueError("Unsupported Terraform plan format version")
    if plan.get("errored") is True or plan.get("complete") is False or plan.get("deferred_changes"):
        raise ValueError("Plan is errored or incomplete and cannot be approved")
    changes = plan.get("resource_changes", [])
    if not isinstance(changes, list):
        raise ValueError("Invalid resource_changes")
    counts = Counter()
    lines = []
    for item in changes:
        if not isinstance(item, dict) or not isinstance(item.get("change"), dict):
            raise ValueError("Invalid resource change")
        if item.get("mode") != "managed":
            continue
        address = item.get("address")
        actions = item.get("change", {}).get("actions")
        if not isinstance(address, str) or not address or not isinstance(actions, list):
            raise ValueError("Invalid resource change")
        previous = item.get("previous_address")
        if previous is not None and not isinstance(previous, str):
            raise ValueError("Invalid previous resource address")
        if previous and previous != address:
            counts["MOVE"] += 1
            lines.append(f"MOVE {previous} -> {address}")
        if item.get("change", {}).get("importing") is not None:
            counts["IMPORT"] += 1
            lines.append(f"IMPORT {address}")
        if actions in (["no-op"], ["read"]):
            continue
        if actions == ["create"]:
            action = "CREATE"
        elif actions == ["update"]:
            action = "UPDATE"
        elif actions == ["delete"]:
            action = "DELETE"
        elif actions in (["delete", "create"], ["create", "delete"]):
            action = "REPLACE"
        else:
            raise ValueError(f"Unsupported actions for {address}")
        counts[action] += 1
        lines.append(f"{action} {address}")
    result = ["Terraform plan summary:",
              f"Create: {counts['CREATE']} | Update: {counts['UPDATE']} | "
              f"Replace: {counts['REPLACE']} | Delete: {counts['DELETE']} | "
              f"Import: {counts['IMPORT']} | Move: {counts['MOVE']}"]
    result.extend(sorted(lines) if lines else ["No managed resource changes."])
    result.append("Addresses are Terraform resource addresses; values and sensitive attributes are omitted.")
    return "\n".join(result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    args = parser.parse_args()
    try:
        print(summarize(json.loads(args.plan.read_text())))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        parser.exit(1, f"Cannot summarize plan: {exc}\n")


if __name__ == "__main__":
    main()
