# ValleyBankInfra Azure Functions in Harness

Request a private Azure Function App in the Harness IDP form. The form offers
development-only Blob Storage and Cosmos DB for NoSQL access with explicit
read or read/write selections.

This repository contains the Harness workflow, pipeline, rendering templates,
and lifecycle scripts. The [Azure resources repository](https://github.com/congr-atul-ations/valley-azure-function-resources)
contains the dev inventory, bootstrap scripts, and generated resource records.
The [Terraform module repository](https://github.com/congr-atul-ations/valley-azure-function-module)
contains the reusable Azure Function module.

## Execution

1. Harness clones this repository, the Azure resources repository, and the
   module revision pinned in `module-revision.txt` through the project GitHub
   connector. The generator reads the platform inventory from the Azure
   resources checkout.
2. The form inputs become a versioned `request.json`. Jinja renders the
   Terraform backend, providers, and module call as native `.tf` files. The
   Generate step prints the request, templates, rendered files and exact
   Terraform module source.
3. Validate initializes the provider and module dependencies and validates
   the generated Terraform root. Plan and Provision modes use the dedicated
   Azure runner VM managed identity and Entra-authenticated Blob state.
4. The Plan step lists Terraform actions and resource addresses in the run
   logs. In Provision mode the pipeline publishes the generated configurations
   and `plan-summary.json` to the Azure resources repository, then checks the
   saved plan's hash and applies that same plan.
5. The workflow verifies ARM configuration, the private endpoint and the
   selected role assignments. It publishes `provision-result.json` and
   `catalog-info.yaml` under `resources/dev/<application>/`.

The catalog descriptor records infrastructure ownership. The module creates
the Function App hosting resource. Function code deployment and application
runtime data-plane testing are separate from provisioning.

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
dev resource group, state container, and approved storage scopes. The workflow
also requires write access to the Azure resources repository for publication.
The delegate's registration token stays on the VM.

## Team inputs and platform defaults

Teams choose the runtime, workload intent, approved network profile, instance
memory, on-demand scale ceiling, and optional Blob or Cosmos container access.
The dev profile is West US 3 and resolves to an inbound private endpoint,
a separate Flex-delegated outbound subnet, and the platform private DNS zone.
The request log records the resolved IDs and the Azure plan uses those values.
Workload intent is catalog metadata. Teams configure the actual triggers,
bindings, and HTTP authentication when deploying the application code.

The platform defines the approved network inventory, host and deployment
storage, telemetry target, state backend, and managed identity conventions.
The PoC uses one shared dev host storage account. A production profile needs
approved landing-zone inventory, dedicated per-app host storage, an
authenticated HTTP ingress policy, and a deployment runner that can reach
the private endpoint. Each application uses zero always-ready instances in
this profile.
