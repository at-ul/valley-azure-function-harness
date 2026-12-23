# Azure Function IDP workflow

This dev-only proof of concept takes a Harness IDP request, discovers existing application resources live from Azure, generates one Terraform file named with the provisioning request UUID, and publishes it through a request branch and pull request to `dev`.

## Run sequence

1. The form queries the Azure Function through Harness Backend Proxy for a tagged app, subscription, resource group, compatible Function App network pair, host storage, Application Insights, and optional Blob or Cosmos access.
2. One HTTP step asks the inventory Function to validate all selected ARM resource IDs against a single live inventory scan. The Function resolves the selected network and the linked Log Analytics workspace before returning the values needed by code generation.
3. A separate branch stage clones `dev` and creates `idp/dev/<request-id>` through the existing GitHub OAuth connector. Harness `CookieCutter` renders the request-specific Terraform file in the next stage, then `DirectPush` publishes it to the request branch. The merge stage opens and merges a pull request into `dev`.
4. The native `TerraformCloudRun` Plan step runs workspace `Ahead/valley-functions-dev` with `planType: Apply`.
5. A read-only verification stage checks that the Terraform Cloud run used the exact GitHub merge commit. A native Harness Approval then pauses the execution and links to the verified run.
6. After approval, the native `TerraformCloudRun` Apply step uses the same project-scoped provisioner identifier to apply the approved plan.

The TFC workspace is VCS-connected to `at-ul/valley-azure-function-resources`, branch `dev`, working directory `terraform/tfc-dev`, with auto-apply disabled. Terraform Cloud has the Azure workload identity settings for the dev subscription. Keep approvals in Harness; do not approve the TFC run separately.

## Harness setup

- Project: `Valley_Bank/ValleyBankInfra`.
- Git connector: `Valley_GitHub_At_Ul`, with write access to the harness and resources repos.
- Terraform Cloud connector: `AHEAD_TFC`, using Harness Platform connectivity and the existing `ahead-tfc` secret.
- Secrets: the native GitHub HTTP steps reference the existing Harness-managed OAuth credential backing `Valley_GitHub_At_Ul`. The Git Clone and Direct Push steps use the connector directly. Live inventory revalidation uses `account.Valley_Azure_Function_Picker_Key`. The IDP form uses the Harness Auth Token field to start the pipeline.
- Backend Proxy route: `valley-azure-tag-inventory`, forwarding to the Function App with the key from Harness Secret Manager.
- Approval group: project users, one approval, including the pipeline executor.

## Azure inventory Function

The source in `azure-inventory/` uses the Function App managed identity and live Azure Resource Manager inventory queries in explicitly allowlisted resource groups. It does not use a static resource inventory. Give that identity Reader only on the allowlisted groups. The Harness picker key stays in Secret Manager and is never stored in this repository.

## Run behavior

The first stage derives a UUID from the Harness pipeline execution ID. Step retries within the same execution produce the same UUID. When restarting a request as a new execution, set `resume_request_id` to the UUID printed by the first run. A fresh IDP submission intentionally gets a new UUID. The UUID names both the request branch and the Terraform file.

Git Clone and Direct Push use the OAuth connector. The GitHub HTTP steps look up the request branch and create or reuse its pull request, then confirm the exact merge commit. The inventory Function independently validates optional grants before rendering.

The IDP stage uses Cookiecutter to render its Jinja template under `templates/tfc-function/`. The existing `scripts/codegen.py` and `templates/resource.tf.j2` support the older per-request backend and direct Git module flow. They are separate entry points and the Terraform Cloud pipeline does not invoke them.

The native Plan step queues a workspace run after merge. A VCS event can also queue a run, and a VCS configuration version may arrive late. Verify the workspace trigger settings and pending queue before the end-to-end run. The commit verification stage must fail before approval if the native plan picks up a different revision. An authorized project user, including the requester, must approve the verified plan in Harness before the matching native Apply step can proceed. The plan covers the shared dev workspace. Because the request PR is merged before approval, a rejected request must be reverted before another workspace plan is approved if that request should be excluded.
