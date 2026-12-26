#!/usr/bin/env python3
"""Read and summarize the HCP speculative plan for one exact GitHub PR commit.

Credentials are read from the environment. Raw plans and signed download URLs
are never written to stdout or disk. This helper does not approve or merge.
"""
import json
import os
import re
import sys
import time
from urllib.error import HTTPError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

from plan_summary import summarize

GH = "https://api.github.com"
TFC = "https://app.terraform.io"
REPO = "at-ul/valley-azure-function-resources"
WORKSPACE = "ws-QGv7486XWB52gpvY"
CONTEXT = "Terraform Cloud/Ahead/valley-functions-dev"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def get_json(url, token=None, opener=urlopen):
    headers = {"Accept": "application/json", "User-Agent": "valley-idp-plan-summary"}
    if token:
        headers["Authorization"] = "Bearer " + token
    with opener(Request(url, headers=headers), timeout=30) as response:
        return json.load(response)


def run_id_from_status(statuses):
    matches = [s for s in statuses if s.get("context") == CONTEXT]
    if not matches or matches[0].get("state") != "success":
        raise ValueError("HCP status is missing or is not successful")
    target = urlparse(matches[0].get("target_url", ""))
    match = re.fullmatch(r"/app/Ahead/(?:workspaces/)?valley-functions-dev/runs/(run-[A-Za-z0-9]+)", target.path)
    if target.scheme != "https" or target.netloc != "app.terraform.io" or not match or target.query or target.fragment:
        raise ValueError("Unexpected HCP status target")
    return match.group(1)


def validate_run(run, ingress, pr, sha):
    data = run["data"]
    attrs, relations = data["attributes"], data["relationships"]
    if relations["workspace"]["data"]["id"] != WORKSPACE or attrs.get("plan-only") is not True:
        raise ValueError("Run is not a speculative plan in the expected workspace")
    if attrs.get("status") != "planned_and_finished":
        raise ValueError("Speculative run has not successfully finished")
    origin = ingress["data"]["attributes"]
    if (origin.get("commit-sha") != sha or origin.get("pull-request-number") != pr
            or origin.get("identifier") != REPO or origin.get("is-pull-request") is not True):
        raise ValueError("HCP run does not match the requested PR and commit")


def read_plan(run_id, token):
    request = Request(TFC + "/api/v2/runs/" + run_id + "/plan/json-output", headers={"Authorization": "Bearer " + token})
    try:
        with build_opener(NoRedirect).open(request, timeout=30):
            raise ValueError("Unexpected HCP plan response")
    except HTTPError as exc:
        if exc.code not in (302, 303, 307):
            raise ValueError("Unable to retrieve the HCP plan") from None
        location = exc.headers.get("Location", "")
    parsed = urlparse(location)
    if parsed.scheme != "https" or parsed.hostname != "archivist.terraform.io" or parsed.username or parsed.password:
        raise ValueError("Invalid HCP plan download URL")
    return get_json(location)  # Signed URL: deliberately do not forward the HCP token.


def fetch_summary(pr, sha, github_token, tfc_token):
    pr_doc = get_json(f"{GH}/repos/{REPO}/pulls/{pr}", github_token)
    if (pr_doc.get("state") != "open" or pr_doc["base"]["ref"] != "dev"
            or pr_doc["head"]["sha"] != sha or pr_doc["head"]["repo"]["full_name"] != REPO):
        raise ValueError("PR is not open against dev at the requested commit")
    statuses = get_json(f"{GH}/repos/{REPO}/commits/{sha}/status", github_token)["statuses"]
    run_id = run_id_from_status(statuses)
    run = get_json(f"{TFC}/api/v2/runs/{run_id}", tfc_token)
    cv = run["data"]["relationships"]["configuration-version"]["data"]["id"]
    if not re.fullmatch(r"cv-[A-Za-z0-9]+", cv):
        raise ValueError("Invalid HCP configuration version")
    ingress = get_json(f"{TFC}/api/v2/configuration-versions/{cv}/ingress-attributes", tfc_token)
    validate_run(run, ingress, pr, sha)
    plan = read_plan(run_id, tfc_token)
    return f"PR {pr} | commit {sha} | HCP run {run_id}\n" + summarize(plan)


def compact_summary(result):
    header, summary = result.split("\n", 1)
    # Harness captures Run outputs as dotenv values. Avoid whitespace and
    # comment, string, and escape delimiters until the approval renders them.
    encoded = (header + " | " + " ¦ ".join(summary.splitlines())).translate(
        str.maketrans({"#": "＃", '"': "＂", "'": "＇", "\\": "＼", "$": "＄", "=": "＝"})
    )
    compact = re.sub(r"\s+", "·", encoded)
    if len(compact) > 12000:
        raise ValueError("Plan summary exceeds the approval display limit")
    return compact


def main():
    try:
        pr = int(os.environ["PR_NUMBER"])
        sha = os.environ["PR_SHA"]
        if pr < 1 or not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise ValueError("Invalid PR number or SHA")
        deadline = time.monotonic() + 900
        while True:
            try:
                result = fetch_summary(pr, sha, os.environ["GITHUB_TOKEN"], os.environ["TFC_TOKEN"])
                break
            except ValueError as exc:
                if str(exc) != "HCP status is missing or is not successful" or time.monotonic() >= deadline:
                    raise
                time.sleep(10)
        compact = compact_summary(result)
        print(result, file=sys.stderr)
        print(compact)
    except (KeyError, ValueError, TypeError, HTTPError, OSError):
        print("Unable to verify and summarize the exact PR plan; approval must not proceed.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
