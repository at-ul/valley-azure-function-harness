#!/usr/bin/env bash
# Source this inside a Harness Run step after the two Git Clone steps.
export PATH="$PWD/run/bin:$PATH"
export TF_IN_AUTOMATION=1
export GIT_CONFIG_COUNT=1
export GIT_CONFIG_KEY_0="url.file://$PWD/module-src/.insteadOf"
export GIT_CONFIG_VALUE_0=https://github.com/congr-atul-ations/valley-azure-function-module.git
export GIT_ALLOW_PROTOCOL=file:https
export ARM_USE_OIDC=false
export ARM_USE_MSI=true
export ARM_USE_CLI=false
