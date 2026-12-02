#!/usr/bin/env bash
set -euo pipefail

repo=$1
config=$2
evidence=$3
phase=$4
attempt=$5
target=$(jq -er '.environment | select(. == "dev" or . == "stage" or . == "prod")' "$evidence/request.json")
app=$(jq -er '.application.name | select(test("^[a-z][a-z0-9-]{1,18}[a-z0-9]$"))' "$evidence/request.json")
request=$(jq -er '.requestId | select(test("^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$"))' "$evidence/request.json")
[[ "$attempt" =~ ^[A-Za-z0-9_-]{1,64}$ ]]
feature="idp/$target/$request"
if [[ "$request" != "$attempt" ]]; then
  feature="$feature-$attempt"
fi
filename="$request.tf"
destination="resources/$target/$app/requests/$request/$filename"

case "$phase" in
  name)
    printf '%s\n' "$feature"
    ;;
  path)
    printf '%s\n' "$destination"
    ;;
  feature)
    base=$(git -C "$repo" rev-parse --verify HEAD)
    printf '%s\n' "$base" > "$evidence/base-commit"
    git -C "$repo" switch --create "$feature"
    mkdir -p "$repo/${destination%/*}"
    cp -- "$config/$filename" "$repo/$destination"
    printf '%s\n' "$feature"
    ;;
  merge)
    base=$(cat "$evidence/base-commit")
    feature_sha=$(git -C "$repo" rev-parse --verify "refs/heads/$feature^{commit}")
    files=$(git -C "$repo" diff --name-only "$base" "$feature_sha")
    if [[ "$files" != "$destination" ]] || ! git -C "$repo" merge-base --is-ancestor "$base" "$feature_sha"; then
      printf 'The published feature must descend from the selected branch and change only %s.\n' "$destination" >&2
      exit 1
    fi
    git -C "$repo" show "$feature_sha:$destination" | cmp - "$config/$filename"
    git -C "$repo" switch -C "$target" "$base"
    # Direct Push commits the staged files. Leave MERGE_HEAD in place so its
    # commit records both the environment tip and the published feature.
    git -C "$repo" -c user.name='ValleyBankInfra Harness' \
      -c user.email='valleybankinfra-harness@users.noreply.github.com' \
      merge --no-ff --no-commit "$feature_sha"
    git -C "$repo" diff --cached --quiet -- . ":(exclude)$destination"
    ;;
  *)
    printf 'Unknown publication phase: %s\n' "$phase" >&2
    exit 1
    ;;
esac
