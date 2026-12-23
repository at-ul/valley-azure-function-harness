# Azure Function IDP workflow

This dev-only proof of concept takes a Harness IDP request, discovers existing application resources live from Azure, generates one Terraform file named with the provisioning request UUID, and publishes it through a request branch and pull request to `dev`.

## Run sequence

1. The form queries the Azure Function through Harness Backend Proxy for a tagged app, subscription, resource group, compatible Function App network pair, host storage, Application Insights, and optional Blob or Cosmos access.
2. One HTTP step asks the inventory Function to validate all selected ARM resource IDs against a single live inventory scan. The Function resolves the selected network and the linked Log Analytics workspace before returning the values needed by code generation.
3. Native Git steps create the UUID branch and publish one Terraform file rendered by Cookiecutter.
4. The plan stage pins the request commit and checks that it adds only the requested file on top of current `dev`. Native Terraform Plan saves a plan in the existing HCP Terraform workspace through the Terraform CLI integration. Harness writes the plan text to the execution log.
5. Native Harness Approval pauses execution. Project approvers, including the requester, can approve the saved plan.
6. The apply stage verifies that `dev` still points to the planned base, then uses native Terraform Apply in Inherit From Plan mode.
7. After apply succeeds, the GitHub stage creates or reuses the request PR and merges only the approved head commit.

The workspace `Ahead/valley-functions-dev` uses remote execution with the cloud block in `terraform/tfc-dev/cloud.tf`. Its workspace VCS link must be disconnected for saved CLI plans and to prevent GitHub from queuing duplicate runs. The existing GitHub App publishes the private registry module independently. The workspace retains its state, Terraform version, Azure OIDC variables, and manual apply setting.

## Harness setup

- Project: `Valley_Bank/ValleyBankInfra`.
- Git connector: `Valley_GitHub_At_Ul`, with write access to the harness and resources repos.
- Terraform Cloud authentication: native Terraform steps use the existing `ahead-tfc` secret as `TF_TOKEN_app_terraform_io`. The scoped Azure delegate requires Terraform CLI 1.17.3 on its PATH. The saved plan reference is stored through Harness Secret Manager.
- Secrets: the native GitHub HTTP steps reference the existing Harness-managed OAuth credential backing `Valley_GitHub_At_Ul`. The Git Clone and Direct Push steps use the connector directly. Live inventory revalidation uses `account.Valley_Azure_Function_Picker_Key`. The IDP form uses the Harness Auth Token field to start the pipeline.
- Backend Proxy route: `valley-azure-tag-inventory`, forwarding to the Function App with the key from Harness Secret Manager.
- Approval group: project users, one approval, including the pipeline executor.

## Azure inventory Function

The source in `azure-inventory/` uses the Function App managed identity and live Azure Resource Manager inventory queries in explicitly allowlisted resource groups. It does not use a static resource inventory. Give that identity Reader only on the allowlisted groups. The Harness picker key stays in Secret Manager and is never stored in this repository.

## Run behavior

The first stage derives a UUID from the Harness pipeline execution ID. Step retries within the same execution produce the same UUID. When restarting a request as a new execution, set `resume_request_id` to the UUID printed by the first run. A fresh IDP submission intentionally gets a new UUID. The UUID names both the request branch and the Terraform file.

Git Clone and Direct Push use the OAuth connector. The GitHub HTTP steps look up the request branch and create or reuse its pull request, then confirm the exact merge commit. The inventory Function independently validates optional grants before rendering.

The IDP stage uses Cookiecutter to render its Jinja template under `templates/tfc-function/`. The existing `scripts/codegen.py` and `templates/resource.tf.j2` support the older per-request backend and direct Git module flow. They are separate entry points and the Terraform Cloud pipeline does not invoke them.

A rejection or approval timeout leaves the feature branch available for inspection and records no Git merge. HCP Terraform can discard stale saved plans if another run changes the state. If apply succeeds and the final PR publication fails, investigate the approved execution and retry its merge stage so the applied commit is preserved.
