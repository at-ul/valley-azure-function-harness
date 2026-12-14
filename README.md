# ValleyBankInfra Azure Functions in Harness

## ServiceNow comment approval workflow

The copied workflow `Valley_Azure_Function_ServiceNow` runs
`Provision_Azure_Function_ServiceNow`. It creates a RITM and
`idp/dev/<RITM>`, posts a summary of resource names and actions using Harness
ServiceNow Update, and prompts the
designated ServiceNow approver to post `approved` as an Additional comment on
the RITM. Harness checks the RITM journal every 30 seconds for up to four
hours. It accepts the designated approver's comment if it was posted after
the approval prompt. The run then generates a fresh plan, applies that plan,
verifies the Function App, pushes the merge to `dev`, and posts the result
using ServiceNow Update. The full Terraform plan stays in the Harness log.

The ServiceNow integration user needs read access to the RITM comment journal
and the designated approver's ServiceNow username.

### Webhook alternative

The previous webhook pilot used a RITM JSON attachment to carry the request
and published commit to its separate apply run.

ServiceNow sends the approval record sys_id to the Harness trigger
`ServiceNowAzureFunctionApproved`. The separate
`Apply_Azure_Function_ServiceNow` pipeline verifies the RITM and approver,
plans from the recorded feature commit, applies its fresh plan, verifies the
Function App, pushes the merge to `dev`, and comments on the RITM.

To configure ServiceNow, use the v3 webhook URL from the Harness trigger for
the outbound REST Message named `ValleyBankInfra Azure Function approval`.
Give it a POST method named `Post` with an `application/json` content type.
Keep the generated URL in that ServiceNow REST Message. If the account
enforces authorization for custom webhooks, configure a Harness API token
with execute permission on the apply pipeline only.

Add an active advanced Business Rule on `sysapproval_approver`, with
**After** and **Update** selected, using
`scripts/servicenow-approval-business-rule.js`. The rule checks the transition
to Approved and the RITM's catalog item, title, and integration creator before
sending the webhook. A pilot RITM from before this setup lacks the metadata
attachment and cannot trigger apply.

Request a private Azure Function App in the Harness IDP form. The form offers
development-only Blob Storage and Cosmos DB for NoSQL access with explicit
read or read/write selections.

This repository contains the Harness workflow, pipeline, rendering templates,
and lifecycle scripts. The [Azure resources repository](https://github.com/at-ul/valley-azure-function-resources)
contains the Terraform backend settings, bootstrap scripts, and generated resource records.
The [Terraform module fork](https://github.com/at-ul/terraform-azurerm-functionapp)
provides Linux and Windows Function Apps running .NET 10 isolated on Dedicated
App Service. The pipeline pins the module commit in `module-revision.txt`.

## Execution

1. Harness checks out the GitOps resources branch selected in the form
   (`dev`, `stage`, or `prod`), the workflow tooling, and the pinned module.
2. The Generate step logs the request, Jinja template, rendered `<request-id>.tf`,
   and module source. Terraform uses the existing `terraform/backend.tf`,
   `terraform/providers.tf`, and `terraform/ahead/outputs.tf` from that branch.
3. Terraform validates the app workspace and prints its plain-text plan in the
   Harness step log. Plan and Provision use the dedicated
   Azure VM identity and the resources resolved live for the selected application. State
   remains keyed by environment and application.
4. During Provision, after the create-only plan passes, the pipeline publishes
   `resources/<environment>/<application>/requests/<request-id>/<request-id>.tf` to
   `idp/<environment>/<request-id>-<attempt-id>` and merges into the same
   environment branch. The connector uses ordinary non-force pushes, so a
   concurrent target update causes the request to stop and replan on retry.
   When Harness does not pass the IDP task ID, the pipeline execution ID
   supplies the identifier for both the branch and filename. Each request
   has its own directory, and Terraform runs with the file for that request.
5. After Git publication, Terraform applies the exact saved plan and verifies
   the resulting app, private endpoint, and grants. Request, plan, and
   verification evidence is available in the pipeline step logs.

The Azure lab currently onboards only `dev`. Requests for `stage` or `prod`
stop when that environment has no authorized Azure discovery scope. Function code deployment
and runtime data-plane testing are separate from infrastructure provisioning.

## Files

- `.harness/workflow.yaml` defines the native Harness IDP form and trigger.
- `.harness/pipeline.yaml` is the source for the project pipeline.
- `example/form-input.json` is a non-provisioning example.

## Azure runner

The Developer Portal stage uses the project-scoped Docker delegate and runner
on `vm-valley-idp-runner` in the Azure lab. The Run steps use the VM's
system-assigned identity through Azure Instance Metadata Service.

Run `azure/authorize-provisioner.sh <principal-object-id>` from the Azure
resources checkout as the sandbox owner to authorize the VM identity on the
dev resource group, state container, and approved storage scopes. The module
uses three host-storage data roles and Monitoring Metrics Publisher on
Application Insights. The runner needs permission to assign those roles at
their individual resource scopes before the first apply.

The repository-scoped GitHub App connector authenticates the module checkout.
The existing resources-repository connector publishes the generated configuration.
The delegate's registration token stays on the VM.

## Team inputs and platform defaults

Teams select an existing Azure application, then choose its subscription,
resource group, network, storage, monitoring and optional data access. They
also choose the OS and a new dedicated App Service plan for the new Function App.

Each resource dropdown uses the Harness Backend Proxy and the existing APIM
API. APIM's read-only managed identity queries Azure Resource Manager for every
lookup. The picker identifies applications from Azure Function App tags
(`app`, `apmnum`, and `environment`). It reads outbound VNet integration and the
approved inbound private endpoint from Azure, including the delegated subnet
and attached private DNS zone. Host storage and Application Insights come from
the existing app identity's Azure role assignments. Application Insights points
to the Log Analytics workspace. Blob and Cosmos options use container-scoped
Azure RBAC and Cosmos SQL role assignments, respectively. A read-only source
grant offers read access. The Validate run rechecks the chosen resource IDs and
permissions against the same APIM API before rendering Terraform.

The API is scoped to the dev resource group and omits unavailable or ambiguous
required associations. A legacy Function using a subnet delegated to a different
hosting model has no App Service network choice. The backend settings in
`azure/<environment>.json` are used for Terraform state. APIM and the form
do not read that file. Terraform reads the selected Application Insights
connection string at plan time and supplies it to the module.

To update the APIM operations, run `azure-inventory/build_live_apim.py` with the
existing gateway name, subscription, resource group and managed identity client
ID, then apply the generated ARM template as an incremental deployment to the
existing gateway resource group.

The module grants the selected Blob role at the container scope. Terraform
assigns the Cosmos SQL data-plane role to the same managed identity. Teams
configure their triggers and connection settings when deploying application code.
