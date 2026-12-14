#!/usr/bin/env python3
"""Order the Harness Request item and gate the saved plan on its exact approval."""

import argparse
import json
import os
from pathlib import Path
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener


INSTANCE = "https://ahead3.service-now.com"
CATALOG_ITEM = "f210e7153b099b10b2b3801f23e45a2b"
ITEM_TABLE = "/api/now/table/sc_req_item"
APPROVAL_TABLE = "/api/now/table/sysapproval_approver"
APPROVAL_SECONDS = 4 * 60 * 60
COMMENT_SIZE = 3500
SYS_ID = r"[0-9a-f]{32}"
EMAIL = r"[A-Za-z0-9_.+-]+@[A-Za-z0-9.-]+"
RITM = r"RITM[0-9]+"
GITHUB = "https://github.com/at-ul/valley-azure-function-resources"
HARNESS = (
    "https://app.harness.io/ng/account/0Z0vv0uwRoax_oZ62jBFfg/all/orgs/Valley_Bank/"
    "projects/ValleyBankInfra/pipelines/Provision_Azure_Function_ServiceNow/executions"
)


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class ServiceNow:
    def __init__(self):
        self.opener = build_opener(NoRedirects())
        self.token = None
        self.expires = 0
        self.refresh_token = os.environ["SN_REFRESH_TOKEN"]
        self.client_id = os.environ["SN_CLIENT_ID"]
        self.client_secret = os.environ["SN_CLIENT_SECRET"]
        if not all((self.refresh_token, self.client_id, self.client_secret)):
            raise ValueError("ServiceNow OAuth credentials are unavailable.")

    def send(self, method, path, body=None, headers=None):
        request = Request(INSTANCE + path, data=body, headers=headers or {}, method=method)
        try:
            with self.opener.open(request, timeout=30) as response:
                return json.load(response)
        except HTTPError as exc:
            raise RuntimeError(f"ServiceNow {method} failed with HTTP {exc.code}.") from None
        except (URLError, TimeoutError):
            raise RuntimeError(f"ServiceNow {method} did not return a response.") from None

    def auth(self):
        if time.monotonic() < self.expires:
            return self.token
        data = urlencode({
            "grant_type": "refresh_token",
            "client_id": self.client_id,
            "client_secret": self.client_secret,
            "refresh_token": self.refresh_token,
        }).encode()
        response = self.send("POST", "/oauth_token.do", data, {
            "Accept": "application/json",
            "Content-Type": "application/x-www-form-urlencoded",
        })
        self.token = response["access_token"]
        self.refresh_token = response.get("refresh_token") or self.refresh_token
        self.expires = time.monotonic() + max(0, int(response.get("expires_in", 300)) - 30)
        return self.token

    def call(self, method, path, payload=None, **query):
        if query:
            path += "?" + urlencode(query)
        body = json.dumps(payload).encode() if payload is not None else None
        return self.send(method, path, body, {
            "Authorization": f"Bearer {self.auth()}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        })["result"]

    def comment(self, ticket, message):
        self.call("PATCH", f"{ITEM_TABLE}/{ticket['sys_id']}", {"comments": message})


def checked(value, pattern, label):
    if not isinstance(value, str) or not re.fullmatch(pattern, value):
        raise ValueError(f"Invalid or missing {label}.")
    return value


def exact_record(records, label):
    if not isinstance(records, list) or len(records) != 1:
        raise ValueError(f"Expected exactly one matching {label}.")
    return records[0]


def reference(record, field):
    value = record.get(field)
    return value.get("value") if isinstance(value, dict) else value


def write(path, data):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(data) + "\n", encoding="utf-8")
    temporary.replace(path)


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def lookup_approver(snow):
    approver = os.environ.get("SN_APPROVER", "").strip()
    if re.fullmatch(SYS_ID, approver):
        field = "sys_id"
    else:
        checked(approver, EMAIL, "project variable ValleyAzureFunctionServiceNowApprover")
        field = "email"
    record = exact_record(snow.call(
        "GET", "/api/now/table/sys_user", sysparm_query=f"{field}={approver}^active=true",
        sysparm_fields="sys_id,email,active", sysparm_limit=2,
    ), "active ServiceNow approver")
    requester_email = checked(os.environ.get("REQUESTER_EMAIL"), EMAIL, "Harness requester email")
    if record.get("email", "").casefold() == requester_email.casefold():
        raise ValueError("The ServiceNow approver must be someone other than the requester.")
    return checked(record.get("sys_id"), SYS_ID, "ServiceNow approver ID")


def create(snow, evidence):
    ticket_file = evidence / "snow-ticket.json"
    if ticket_file.exists():
        print(f"Reusing {load(ticket_file)['number']} for this execution.")
        return
    request_file = evidence / "snow-order.json"
    app = checked(os.environ.get("APPLICATION"), r"[a-z][a-z0-9-]{1,18}[a-z0-9]", "Function App name")
    execution = checked(os.environ.get("PIPELINE_EXECUTION_ID"), r"[A-Za-z0-9_-]{1,64}", "Harness execution ID")
    if os.environ.get("ENVIRONMENT") != "dev":
        raise ValueError("Azure discovery and ServiceNow provisioning are enabled for dev.")
    if request_file.exists():
        order = load(request_file)
    else:
        approver = lookup_approver(snow)
        requester = checked(os.environ.get("REQUESTER_EMAIL"), EMAIL, "Harness requester email")
        # Ordering is not idempotent. Keep this marker even if the POST response is lost.
        marker = evidence / "snow-order-started"
        with marker.open("x", encoding="utf-8") as stream:
            stream.write(execution)
        response = snow.call("POST", f"/api/sn_sc/servicecatalog/items/{CATALOG_ITEM}/order_now", {
            "sysparm_quantity": "1",
            "sysparm_variables": {
                "request_description": (
                    f"Provision Azure Function {app} in Development.\n"
                    f"Harness requester: {requester}\nHarness execution: {HARNESS}/{execution}/pipeline"
                ),
            },
        })
        order = {
            "request": checked(response.get("request_id"), SYS_ID, "ServiceNow REQ ID"),
            "approver": approver, "execution": execution,
        }
        write(request_file, order)

    for _ in range(12):
        records = snow.call(
            "GET", ITEM_TABLE, sysparm_query=f"request={order['request']}",
            sysparm_fields="sys_id,number,cat_item", sysparm_limit=2,
        )
        if records:
            item = exact_record(records, "requested item")
            if reference(item, "cat_item") != CATALOG_ITEM:
                raise ValueError("ServiceNow returned a different catalog item.")
            number = checked(item.get("number"), RITM, "RITM number")
            sys_id = checked(item.get("sys_id"), SYS_ID, "RITM ID")
            write(ticket_file, {**order, "number": number, "sys_id": sys_id})
            print(f"Created {number}. {INSTANCE}/sc_req_item.do?sys_id={sys_id}")
            return
        time.sleep(5)
    raise ValueError("ServiceNow created the request, but its RITM is not visible to the integration.")


def plan_comments(plan):
    sections = []
    chunk = ""
    for line in plan.splitlines(keepends=True):
        if len(chunk) + len(line) > COMMENT_SIZE and chunk:
            sections.append(chunk)
            chunk = ""
        while len(line) > COMMENT_SIZE:
            sections.append(line[:COMMENT_SIZE])
            line = line[COMMENT_SIZE:]
        chunk += line
    if chunk:
        sections.append(chunk)
    return sections


def request_approval(snow, evidence):
    ticket = load(evidence / "snow-ticket.json")
    approval_file = evidence / "snow-approval.json"
    plan = load(evidence / "plan-summary.json")
    digest = checked(plan.get("sha256"), r"[a-f0-9]{64}", "saved plan digest")
    if not plan["applyable"] or not plan["changes"]:
        raise ValueError("Terraform did not produce an applyable plan.")
    if approval_file.exists():
        if load(approval_file)["digest"] != digest:
            raise ValueError("The plan changed after the ServiceNow approval was requested.")
        return
    branch = f"idp/dev/{ticket['number']}"
    lines = plan_comments((evidence / "plan.txt").read_text(encoding="utf-8"))
    if not lines:
        raise ValueError("The plain-text Terraform plan is empty.")
    for index, section in enumerate(lines, 1):
        snow.comment(ticket, (
            f"Terraform plan {index}/{len(lines)} for {ticket['number']}\n"
            f"Branch: {GITHUB}/tree/{branch}\n"
            f"Saved plan SHA-256: {digest}\n\n{section}"
        ))
    # Keep an execution-local marker to make an ambiguous write fail closed on step retry.
    with (evidence / "snow-approval-started").open("x", encoding="utf-8") as stream:
        stream.write(digest)
    result = snow.call("POST", APPROVAL_TABLE, {
        "sysapproval": ticket["sys_id"], "approver": ticket["approver"], "state": "requested",
    })
    approval_id = checked(result.get("sys_id"), SYS_ID, "ServiceNow approval ID")
    write(approval_file, {"id": approval_id, "digest": digest})
    if approval_state(snow, ticket, load(approval_file)) != "requested":
        raise ValueError("ServiceNow did not create an approval in Requested state.")
    print(f"Posted the Terraform plan on {ticket['number']} and requested approval in ServiceNow.")


def approval_state(snow, ticket, approval):
    record = snow.call(
        "GET", f"{APPROVAL_TABLE}/{approval['id']}", sysparm_fields="sysapproval,approver,state",
    )
    if reference(record, "sysapproval") != ticket["sys_id"] or reference(record, "approver") != ticket["approver"]:
        raise ValueError("The ServiceNow approval no longer matches this RITM and approver.")
    return record.get("state")


def wait_for_approval(snow, evidence):
    ticket = load(evidence / "snow-ticket.json")
    approval = load(evidence / "snow-approval.json")
    deadline = time.monotonic() + APPROVAL_SECONDS
    print(f"Waiting for ServiceNow approval on {ticket['number']}.", flush=True)
    while time.monotonic() < deadline:
        state = approval_state(snow, ticket, approval)
        if state == "approved":
            print(f"ServiceNow approved {ticket['number']}.")
            return
        if state != "requested":
            raise ValueError(f"ServiceNow approval for {ticket['number']} ended without approval.")
        time.sleep(30)
    raise ValueError(f"ServiceNow approval for {ticket['number']} timed out.")


def verify_approval(snow, evidence):
    ticket = load(evidence / "snow-ticket.json")
    approval = load(evidence / "snow-approval.json")
    if approval["digest"] != load(evidence / "plan-summary.json")["sha256"]:
        raise ValueError("The saved plan does not match the plan submitted to ServiceNow.")
    if approval_state(snow, ticket, approval) != "approved":
        raise ValueError(f"ServiceNow approval is no longer approved for {ticket['number']}.")


def notify(snow, evidence, outcome):
    ticket_file = evidence / "snow-ticket.json"
    if not ticket_file.exists():
        return
    ticket = load(ticket_file)
    provisioned = evidence / "provision-result.json"
    if outcome == "success":
        result = load(provisioned)
        message = f"Terraform apply and verification succeeded. Function App: {result['functionHostname']}."
    elif provisioned.exists():
        message = "Terraform apply and Azure verification succeeded, but the pipeline failed after verification."
    else:
        message = "The pipeline ended before successful apply and verification. Check the Harness execution for status."
    snow.comment(ticket, f"{message}\nHarness execution: {HARNESS}/{ticket['execution']}/pipeline")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("create", "request-approval", "wait", "verify", "success", "failure"))
    parser.add_argument("evidence", type=Path)
    args = parser.parse_args()
    args.evidence.mkdir(parents=True, exist_ok=True)
    actions = {
        "create": create, "request-approval": request_approval, "wait": wait_for_approval, "verify": verify_approval,
    }
    try:
        snow = ServiceNow()
        if args.action in actions:
            actions[args.action](snow, args.evidence)
        else:
            notify(snow, args.evidence, args.action)
    except (OSError, RuntimeError, ValueError, KeyError) as exc:
        parser.exit(1, f"ServiceNow integration stopped: {exc}\n")


if __name__ == "__main__":
    main()
