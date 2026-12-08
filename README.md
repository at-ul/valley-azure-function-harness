# ValleyBankInfra Azure Functions in Harness

Request a private Azure Function App in the Harness IDP form. The form offers
development-only Blob Storage and Cosmos DB for NoSQL access with explicit
read or read/write selections.

This repository contains the Harness workflow, pipeline, rendering templates,
and lifecycle scripts. The [Azure resources repository](https://github.com/congr-atul-ations/valley-azure-function-resources)
contains the dev inventory, bootstrap scripts, and generated resource records.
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
   Azure VM identity and the selected environment's Azure inventory. State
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
stop when that environment's inventory is absent. Function code deployment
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

Teams choose the subscription, resource group, operating system, App Service
plan, network profile, host storage, monitoring profile, and optional Blob and
Cosmos access. Dev offers new dedicated plans. An existing plan must be
onboarded in the environment inventory and match the selected OS and region.

The dev network resolves to an inbound private endpoint and a separate outbound
subnet delegated to `Microsoft.Web/serverFarms`. Run
`bash azure/bootstrap-app-service.sh` from the resources checkout to onboard
that subnet in the existing dev virtual network. The generator resolves storage
and monitoring from inventory. Terraform reads the Application Insights
connection string at plan time and supplies it to the module.

The module grants the selected Blob role at the container scope. Terraform
assigns the Cosmos SQL data-plane role to the same managed identity. Teams
configure their triggers and connection settings when deploying application code.
