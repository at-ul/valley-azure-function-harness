#!/usr/bin/env bash
# Source this inside a Harness Run step after the Generate step.
export PATH="$PWD/run/bin:$PATH"
export TF_IN_AUTOMATION=1
export GIT_CONFIG_COUNT=1
export GIT_CONFIG_KEY_0="url.file://$PWD/module-src/.insteadOf"
GIT_CONFIG_VALUE_0=$(jq -er '.moduleRepository' "$PWD/run/evidence/manifest.json") || return 1
export GIT_CONFIG_VALUE_0
export GIT_ALLOW_PROTOCOL=file:https
export ARM_USE_OIDC=false
export ARM_USE_MSI=true
export ARM_USE_CLI=false

ARM_SUBSCRIPTION_ID=$(jq -er '.subscriptionId' "$PWD/run/evidence/manifest.json") || return 1
ARM_TENANT_ID=$(jq -er '.tenantId' "$PWD/run/evidence/manifest.json") || return 1
export ARM_SUBSCRIPTION_ID ARM_TENANT_ID
