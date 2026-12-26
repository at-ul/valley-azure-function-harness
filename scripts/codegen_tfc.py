#!/usr/bin/env python3
"""Render approved resource templates from a validated IDP request."""
import argparse
import json
import os
from pathlib import Path
import re
import uuid

from jinja2 import Environment, FileSystemLoader, StrictUndefined

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = {
    "azure_function": "tfc-function/{{cookiecutter._terraform_root}}/{{cookiecutter.request_id}}.tf",
}
FUNCTION_FIELDS = {
    "application", "department", "resource_group", "location", "owner", "workload_type",
    "source_application", "os_type", "plan_sku", "host_storage_id", "insights_id",
    "workspace_id", "outbound_subnet_id", "inbound_subnet_id", "private_dns_zone_id",
    "blob_access", "cosmos_access",
}


def generate(request):
    if not isinstance(request, dict) or set(request) != {"request_id", "environment", "resources"}:
        raise ValueError("Expected request_id, environment and resources")
    request_id = request["request_id"]
    if not isinstance(request_id, str) or not re.fullmatch(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", request_id):
        raise ValueError("Invalid request UUID")
    if request["environment"] != "dev":
        raise ValueError("Only the onboarded dev workspace is supported")
    resources = request["resources"]
    if not isinstance(resources, list) or not resources:
        raise ValueError("At least one resource is required")
    env = Environment(loader=FileSystemLoader(ROOT / "templates"), undefined=StrictUndefined,
                      autoescape=False, keep_trailing_newline=True)
    fragments, seen = [], set()
    for resource in resources:
        if not isinstance(resource, dict) or set(resource) != {"type", "inputs"}:
            raise ValueError("Each resource must contain exactly type and inputs")
        kind, inputs = resource["type"], resource["inputs"]
        if kind not in TEMPLATES:
            raise ValueError(f"Unsupported resource type: {kind}")
        if not isinstance(inputs, dict) or set(inputs) != FUNCTION_FIELDS:
            raise ValueError("Function inputs do not match the approved contract")
        if any(not isinstance(v, str) or not v or '\n' in v or '\r' in v for v in inputs.values()):
            raise ValueError("Function inputs must be nonempty single-line strings")
        name = inputs["application"]
        if not re.fullmatch(r"[a-z][a-z0-9-]{1,18}[a-z0-9]", name) or name in seen:
            raise ValueError("Invalid or duplicate Function App name")
        seen.add(name)
        if inputs["os_type"] not in ("Linux", "Windows") or inputs["plan_sku"] not in ("new:B1", "new:S1", "new:P1v3"):
            raise ValueError("Invalid operating system or hosting plan")
        if inputs["workload_type"] not in ("http", "timer", "event", "unspecified"):
            raise ValueError("Invalid workload type")
        for key in ("blob_access", "cosmos_access"):
            value = inputs[key]
            if value != "none" and (not value.startswith("/subscriptions/") or value.rsplit(":", 1)[-1] not in ("read", "write")):
                raise ValueError(f"Invalid {key}")
        # Unique Terraform labels per resource, stable across retries and ordering.
        resource_id = request_id if len(resources) == 1 else str(uuid.uuid5(uuid.UUID(request_id), f"{kind}/{name}"))
        context = dict(inputs, request_id=resource_id, parent_request_id=request_id)
        text = env.get_template(TEMPLATES[kind]).render(cookiecutter=context)
        fragments.append((kind, name, text))
    return "\n\n".join(fragment for _, _, fragment in sorted(fragments)) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--input", type=Path)
    source.add_argument("--function-from-env", action="store_true")
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    try:
        if args.function_from_env:
            request = {
                "request_id": os.environ["REQUEST_ID"],
                "environment": "dev",
                "resources": [{
                    "type": "azure_function",
                    "inputs": {field: os.environ[field.upper()] for field in FUNCTION_FIELDS},
                }],
            }
        else:
            request = json.loads(args.input.read_text())
        generated = generate(request)
        args.output_dir.mkdir(parents=True, exist_ok=True)
        target = args.output_dir / (request["request_id"] + ".tf")
        if target.exists() and target.read_text() != generated:
            raise ValueError("Request file already exists with different contents")
        target.write_text(generated)
        print(f"Generated {target.name} for {len(request['resources'])} resource(s)")
    except (KeyError, OSError, ValueError, TypeError) as exc:
        parser.exit(1, f"Request rejected: {exc}\n")


if __name__ == "__main__":
    main()
