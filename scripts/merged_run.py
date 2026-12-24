#!/usr/bin/env python3
"""Locate the single VCS run for the approved merge and compare its plan."""
import hashlib
import json
import os
import re
import sys
import time
from urllib.parse import urlencode

from plan_summary import summarize
from pr_plan_summary import get_json, read_plan, TFC, WORKSPACE, REPO

TERMINAL_FAILURE = {"errored", "canceled", "discarded", "force_canceled", "policy_soft_failed"}


def relationship(document, name):
    return (document.get("relationships", {}).get(name, {}).get("data") or {}).get("id")


def main():
    try:
        commit = os.environ["MERGE_SHA"]
        expected = os.environ["APPROVED_FINGERPRINT"]
        token = os.environ["TFC_TOKEN"]
        if not re.fullmatch(r"[0-9a-f]{40}", commit) or not re.fullmatch(r"[0-9a-f]{64}", expected):
            raise ValueError("Invalid approved commit or fingerprint")
        workspace = get_json(f"{TFC}/api/v2/workspaces/{WORKSPACE}", token)["data"]
        attrs = workspace["attributes"]
        vcs = attrs.get("vcs-repo") or {}
        if attrs.get("auto-apply") is not False or vcs.get("identifier", "").lower() != REPO.lower() or vcs.get("branch") != "dev":
            raise ValueError("Workspace must use manual apply and the expected dev repository")
        deadline = time.monotonic() + 1800
        run_id = None
        while time.monotonic() < deadline:
            if run_id is None:
                query = urlencode({"search[commit]": commit, "filter[operation]": "plan_and_apply", "page[size]": 100})
                url = f"{TFC}/api/v2/workspaces/{WORKSPACE}/runs?{query}"
                matches = []
                while url:
                    page = get_json(url, token)
                    for candidate in page["data"]:
                        cv = relationship(candidate, "configuration-version")
                        if not cv or not re.fullmatch(r"cv-[A-Za-z0-9]+", cv):
                            continue
                        origin = get_json(f"{TFC}/api/v2/configuration-versions/{cv}/ingress-attributes", token)["data"]["attributes"]
                        if (origin.get("commit-sha"), origin.get("branch"), origin.get("identifier", "").lower(), origin.get("is-pull-request")) == (commit, "dev", REPO.lower(), False):
                            matches.append(candidate)
                    url = page.get("links", {}).get("next")
                    if url and not url.startswith(TFC + "/api/v2/"):
                        raise ValueError("Unexpected pagination host")
                if len(matches) > 1:
                    raise ValueError("Multiple VCS runs match the merge commit")
                if matches:
                    run_id = matches[0]["id"]
                    if not re.fullmatch(r"run-[A-Za-z0-9]+", run_id):
                        raise ValueError("Invalid run ID")
            if run_id:
                run = get_json(f"{TFC}/api/v2/runs/{run_id}", token)["data"]
                if relationship(run, "workspace") != WORKSPACE or run["attributes"].get("plan-only") is not False:
                    raise ValueError("Unexpected workspace or speculative run")
                status = run["attributes"]["status"]
                if status in TERMINAL_FAILURE:
                    raise ValueError(f"TFC run failed: {status}")
                if run["attributes"].get("actions", {}).get("is-confirmable"):
                    summary = summarize(read_plan(run_id, token))
                    actual = hashlib.sha256(summary.encode()).hexdigest()
                    if actual != expected:
                        raise ValueError("The post-merge plan differs from the approved resource-level plan")
                    print(json.dumps({"run_id": run_id, "summary": " | ".join(summary.splitlines())}))
                    return 0
                if status in {"applied", "applying", "planned_and_finished"}:
                    raise ValueError(f"Run unexpectedly advanced to {status}")
            time.sleep(10)
        raise TimeoutError("Timed out waiting for the merge-triggered plan")
    except (KeyError, ValueError, OSError, TimeoutError) as exc:
        print(f"Cannot safely select the merge-triggered run: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
