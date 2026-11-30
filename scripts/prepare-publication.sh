#!/usr/bin/env bash
set -euo pipefail

repo=$1
generated=$2
phase=$3
app=$(jq -er '.application.name | select(test("^[a-z][a-z0-9-]{1,18}[a-z0-9]$"))' "$generated/request.json")
destination="$repo/resources/dev/$app"

case "$phase" in
  plan)
    terraform_files=(backend.tf providers.tf resource.tf)
    files=(idp-input.json request.json manifest.json "${terraform_files[@]}" plan-summary.json .terraform.lock.hcl)
    ;;
  verified)
    files=(provision-result.json catalog-info.yaml)
    ;;
  *)
    printf 'Unknown publication phase: %s\n' "$phase" >&2
    exit 1
    ;;
esac

for file in "${files[@]}"; do
  if [[ ! -f "$generated/$file" ]]; then
    printf 'Missing generated file: %s\n' "$generated/$file" >&2
    exit 1
  fi
done

mkdir -p "$destination"
for file in "${files[@]}"; do
  cp -- "$generated/$file" "$destination/$file"
done

if [[ "$phase" == plan ]]; then
  for file in "${terraform_files[@]}"; do
    rm -f -- "$destination/$file.json"
  done
fi
