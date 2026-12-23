# Live Azure inventory Function

This Python Function App serves Harness IDP dropdown options from live Azure Resource Manager queries. It uses the Function App managed identity to read resources in the configured subscription and allowlisted resource groups. It does not read a JSON inventory file or use API Management.

Required Function App settings:

- `INVENTORY_SUBSCRIPTION_ID`: the Azure Lab subscription ID.
- `INVENTORY_RESOURCE_GROUPS`: comma-separated, explicitly approved resource groups.

Grant the Function App managed identity Reader on each allowlisted resource group. The Function App key named `harness-picker` is held in Harness Secret Manager and forwarded by the Harness backend proxy; never place its value in source control.

The `function-network` option returns only approved private endpoints for a selected tagged Function App, including its ingress subnet, egress integration subnet, and linked private DNS zone. The pipeline re-queries Azure before code generation and fails if any selected resource no longer matches.
