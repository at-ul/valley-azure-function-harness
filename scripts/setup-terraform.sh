#!/usr/bin/env bash
set -euo pipefail

version=1.13.5
target="$PWD/run/bin"
mkdir -p "$target"
if [ ! -x "$target/terraform" ]; then
  archive="terraform_${version}_linux_amd64.zip"
  checksum="terraform_${version}_SHA256SUMS"
  distribution="https://releases.hashicorp.com/terraform/$version"
  work=$(mktemp -d)
  trap 'rm -rf "$work"' EXIT
  curl -fsSL --retry 3 "$distribution/$archive" -o "$work/$archive"
  curl -fsSL --retry 3 "$distribution/$checksum" -o "$work/$checksum"
  (cd "$work" && grep -E "  ${archive//./\\.}$" "$checksum" | sha256sum -c -)
  unzip -q "$work/$archive" terraform -d "$target"
fi
"$target/terraform" version
