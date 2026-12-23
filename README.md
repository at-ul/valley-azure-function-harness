# Azure Function IDP workflow

This dev-only proof of concept takes a Harness IDP request, discovers existing application resources live from Azure, generates one Terraform file named with the Harness request ID, and publishes it through a request branch and pull request to `dev`.

## Run sequence

1. The form queries the Azure Function through Harness Backend Proxy for a tagged app, subscription, resource group, compatible Function App network pair, host storage, Application Insights, and optional Blob or Cosmos access.
2. The pipeline revalidates the selected ARM resource IDs against the same live Function endpoint.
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
- Approval group: project users, one approval, with the pipeline executor disallowed.

## Azure inventory Function

The source in `azure-inventory/` uses the Function App managed identity and live Azure Resource Manager inventory queries in explicitly allowlisted resource groups. It does not use a static resource inventory. Give that identity Reader only on the allowlisted groups. The Harness picker key stays in Secret Manager and is never stored in this repository.

## Run behavior

This branch is a draft. The pipeline requires the IDP execution UUID before it can run. The form must supply it from a supported Harness execution context. The live IDP probe returned an empty value for `context.task.id` and the other tested context fields. Do not substitute the pipeline execution ID or a generated UUID.

The OAuth connector has been verified for clone and branch push. Native HTTP steps also created and merged a pull request between isolated test branches using the connector’s backing OAuth secret. They do not need the old PAT. The draft remains blocked on the actual IDP request-ID handoff. Before rollout, also verify that retries reuse the same request branch and PR and that the inventory service revalidates optional data grants on the server. Form dropdowns are not an authorization boundary.

The native Plan step queues a workspace run after merge. A VCS event can also queue a run, and a VCS configuration version may arrive late. Verify the workspace trigger settings and pending queue before the end-to-end run. The commit verification stage must fail before approval if the native plan picks up a different revision. An authorized reviewer must approve the verified plan in Harness before the matching native Apply step can proceed.
