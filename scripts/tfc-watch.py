#!/usr/bin/env python3
"""Follow the HCP Terraform run associated with an exact GitHub dev commit."""

import argparse
import json
import os
import re
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener


API = "https://app.terraform.io/api/v2"
TRANSIENT = {429, 500, 502, 503, 504}
FAILED = {"canceled", "discarded", "errored", "force_canceled", "policy_soft_failed"}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, newurl):
        return None


def read_api(opener, token, path, deadline):
    request = Request(
        API + path,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.api+json"},
    )
    while time.monotonic() < deadline:
        try:
            with opener.open(request, timeout=min(20, max(1, deadline - time.monotonic()))) as response:
                return json.load(response)["data"]
        except HTTPError as exc:
            if exc.code not in TRANSIENT:
                raise RuntimeError(f"HCP Terraform API returned HTTP {exc.code} for {path.split('?')[0]}.") from None
        except (URLError, TimeoutError):
            pass
        wait(deadline, 10)
    raise TimeoutError("Timed out contacting HCP Terraform.")


def wait(deadline, interval):
    time.sleep(max(0, min(interval, deadline - time.monotonic())))


def relationship(resource, name):
    return (resource.get("relationships", {}).get(name, {}).get("data") or {}).get("id")


def watch(read, workspace, repo, branch, commit, deadline, interval):
    attributes = read(f"/workspaces/{workspace}")["attributes"]
    vcs = attributes.get("vcs-repo") or {}
    if vcs.get("identifier", "").lower() != repo.lower() or vcs.get("branch") != branch:
        raise RuntimeError("HCP Terraform workspace is connected to a different repository or branch.")
    query = urlencode({"search[commit]": commit, "filter[operation]": "plan_and_apply"})
    announced = None
    run_id = None
    while time.monotonic() < deadline:
        if run_id is None:
            matches = []
            for candidate in read(f"/workspaces/{workspace}/runs?{query}"):
                version = relationship(candidate, "configuration-version")
                if not version or not re.fullmatch(r"cv-[A-Za-z0-9]+", version):
                    continue
                ingress = read(f"/configuration-versions/{version}/ingress-attributes")["attributes"]
                if (ingress.get("commit-sha"), ingress.get("branch"),
                        ingress.get("identifier", "").lower(), ingress.get("is-pull-request")) == (
                        commit, branch, repo.lower(), False):
                    matches.append(candidate)
            if len(matches) > 1:
                raise RuntimeError("Multiple HCP Terraform runs match the published commit. Select the intended run.")
            if not matches:
                if announced is None:
                    print(f"Waiting for HCP Terraform to queue {repo}@{commit}.", flush=True)
                    announced = "waiting"
                wait(deadline, interval)
                continue
            run_id = matches[0]["id"]
            if not re.fullmatch(r"run-[A-Za-z0-9]+", run_id):
                raise RuntimeError("HCP Terraform returned an invalid run ID.")
        run = read(f"/runs/{run_id}")
        if relationship(run, "workspace") != workspace:
            raise RuntimeError("HCP Terraform returned a run from a different workspace.")
        status = run["attributes"]["status"]
        if status != announced:
            print(f"HCP Terraform {run_id}: {status}", flush=True)
            announced = status
        if status == "applied":
            return run_id
        if status in FAILED or status == "planned_and_finished":
            raise RuntimeError(f"HCP Terraform run {run_id} ended without a successful apply ({status}).")
        wait(deadline, interval)
    raise TimeoutError(f"Timed out waiting for HCP Terraform {run_id or 'to queue the published commit'}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--repo", required=True)
    parser.add_argument("--branch", choices=("dev", "stage", "prod"), required=True)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--timeout", type=int, default=1200)
    args = parser.parse_args()
    if not re.fullmatch(r"ws-[A-Za-z0-9]+", args.workspace):
        parser.error("A valid HCP Terraform workspace ID is required.")
    if not re.fullmatch(r"[0-9a-f]{40}", args.commit):
        parser.error("A full Git commit SHA is required.")
    if args.timeout <= 0:
        parser.error("The timeout must be positive.")
    token = os.environ.get("TFC_TOKEN")
    if not token:
        parser.error("TFC_TOKEN must be supplied through a Harness secret.")
    deadline = time.monotonic() + args.timeout
    opener = build_opener(NoRedirect())
    try:
        run = watch(lambda path: read_api(opener, token, path, deadline),
                    quote(args.workspace), args.repo, args.branch, args.commit, deadline, 10)
    except (RuntimeError, TimeoutError, ValueError, KeyError) as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(f"TFC_RUN_ID={run}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
