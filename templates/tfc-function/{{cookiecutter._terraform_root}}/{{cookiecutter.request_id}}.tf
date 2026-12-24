{%- macro hcl(value) -%}
{{ value | tojson | replace('${', '$${') | replace('%{', '%%{') }}
{%- endmacro -%}
{%- set request = cookiecutter.request_id | lower -%}
{%- set request_label = request | replace('-', '_') -%}
{%- set request_suffix = request.replace('-', '').replace('_', '')[:12] -%}
{%- set app = "vb-" ~ cookiecutter.application ~ "-dev-" ~ request_suffix -%}
data "azurerm_application_insights" "app_{{ request_label }}" {
  name                = {{ hcl(cookiecutter.insights_id.split('/')[-1]) }}
  resource_group_name = {{ hcl(cookiecutter.insights_id.split('/')[4]) }}
}

module "app_{{ request_label }}" {
  source  = "app.terraform.io/Ahead/valley-functionapp/azurerm"
  version = "1.0.0"

  function_app_name   = {{ hcl(app) }}
  os_type             = {{ hcl(cookiecutter.os_type) }}
  resource_group_name = {{ hcl(cookiecutter.resource_group) }}
  location            = {{ hcl(cookiecutter.location | replace(' ', '') | lower) }}
  plan_mode           = "New"
  plan_sku            = {{ hcl(cookiecutter.plan_sku.split(':')[-1]) }}

  storage_account_name                   = {{ hcl(cookiecutter.host_storage_id.split('/')[-1]) }}
  storage_account_id                     = {{ hcl(cookiecutter.host_storage_id) }}
  application_insights_id                = data.azurerm_application_insights.app_{{ request_label }}.id
  application_insights_connection_string = data.azurerm_application_insights.app_{{ request_label }}.connection_string
  log_analytics_workspace_id             = {{ hcl(cookiecutter.workspace_id) }}

  inbound_subnet_id                 = {{ hcl(cookiecutter.inbound_subnet_id) }}
  outbound_subnet_id                = {{ hcl(cookiecutter.outbound_subnet_id) }}
  function_app_private_dns_zone_ids = [{{ hcl(cookiecutter.private_dns_zone_id) }}]
  public_network_access_enabled     = false
  https_only                        = true
  minimum_tls_version               = "1.2"
  vnet_route_all_enabled            = true
{%- if cookiecutter.blob_access != 'none' %}
{%- set blob = cookiecutter.blob_access.rsplit(':', 1) %}

  service_role_assignments = {
    blob = {
      scope                = {{ hcl(blob[0]) }}
      role_definition_name = "Storage Blob Data {{ 'Contributor' if blob[1] == 'write' else 'Reader' }}"
    }
  }
{%- endif %}

  tags = {
    app                = {{ hcl(cookiecutter.source_application) }}
    dept               = {{ hcl(cookiecutter.department) }}
    environment        = "dev"
    managed-by         = "harness-idp"
    owner              = {{ hcl(cookiecutter.owner | trim) }}
    request-id         = {{ hcl(cookiecutter.parent_request_id | default(cookiecutter.request_id)) }}
    source-application = {{ hcl(cookiecutter.source_application) }}
    workload-type      = {{ hcl(cookiecutter.workload_type) }}
  }
}
{%- if cookiecutter.cosmos_access != 'none' %}
{%- set choice = cookiecutter.cosmos_access.rsplit(':', 1) %}
{%- set segments = choice[0].split('/') %}
{%- set account_id = segments[0:9] | join('/') %}
{%- set role_suffix = '002' if choice[1] == 'write' else '001' %}

resource "azurerm_cosmosdb_sql_role_assignment" "app_{{ request_label }}" {
  resource_group_name = {{ hcl(segments[4]) }}
  account_name        = {{ hcl(segments[8]) }}
  scope               = {{ hcl(account_id ~ '/dbs/' ~ segments[10] ~ '/colls/' ~ segments[12]) }}
  role_definition_id  = {{ hcl(account_id ~ '/sqlRoleDefinitions/00000000-0000-0000-0000-000000000' ~ role_suffix) }}
  principal_id        = module.app_{{ request_label }}.managed_identity_principal_id
}
{%- endif %}
