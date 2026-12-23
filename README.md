# Azure Function IDP workflow

This dev-only proof of concept takes a Harness IDP request, discovers existing application resources live from Azure, generates one Terraform file named with the Harness request ID, and publishes it through a request branch and pull request to `dev`.

## Run sequence

1. The form queries the Azure Function through Harness Backend Proxy for a tagged app, subscription, resource group, compatible Function App network pair, host storage, Application Insights, and optional Blob or Cosmos access.
2. The pipeline revalidates the selected ARM resource IDs against the same live Function endpoint.
3. Harness `CookieCutter` renders the request-specific Terraform file. `DirectPush` pushes it to `idp/dev/<request-id>`; the native Harness HTTP step opens and merges a pull request into `dev`.
4. The native `TerraformCloudRun` Plan step runs workspace `Ahead/valley-functions-dev` with `planType: Apply`.
5. A native Harness Approval pauses the execution. Its message includes the Terraform Cloud run link.
6. After approval, the native `TerraformCloudRun` Apply step uses the same project-scoped provisioner identifier to apply the approved plan.

The TFC workspace is VCS-connected to `at-ul/valley-azure-function-resources`, branch `dev`, working directory `terraform/tfc-dev`, with auto-apply disabled. Terraform Cloud has the Azure workload identity settings for the dev subscription. Keep approvals in Harness; do not approve the TFC run separately.

## Harness setup

- Project: `Valley_Bank/ValleyBankInfra`.
- Git connector: `Valley_GitHub_At_Ul`, with write access to the harness and resources repos.
- Terraform Cloud connector: `AHEAD_TFC`, using Harness Platform connectivity and the existing `ahead-tfc` secret.
- Secrets: `ValleyTfcGitHubToken` for the resources repository and `account.Valley_Azure_Function_Picker_Key` for direct pipeline revalidation. The IDP form uses the Harness Auth Token field to start the pipeline.
- Backend Proxy route: `valley-azure-tag-inventory`, forwarding to the Function App with the key from Harness Secret Manager.
- Approval group: project users, one approval, with the pipeline executor disallowed.

## Azure inventory Function

The source in `azure-inventory/` uses the Function App managed identity and live Azure Resource Manager inventory queries in explicitly allowlisted resource groups. It does not use a static resource inventory. Give that identity Reader only on the allowlisted groups. The Harness picker key stays in Secret Manager and is never stored in this repository.

## Run behavior

Plan and approval are exercised before any apply. The feature branch is merged before Terraform Cloud plans, so the generated request file is present in the workspace's configured `dev` branch. TFC VCS runs triggered by that merge do not auto-apply; Harness then starts its own native Plan run and gates Apply on Harness approval.
