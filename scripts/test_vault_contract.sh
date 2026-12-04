#!/bin/bash
# Harbor's encrypted vault against real hdiutil images in a scratch folder.
# Synthetic files and a stand-in key store only: never the Keychain, never ~/.moe.
set -euo pipefail
project_root=$(cd "$(dirname "$0")/.." && pwd)
vault_scratch=$(mktemp -d "${TMPDIR:-/tmp}/harbor-vault-contract.XXXXXX")
vault_scratch=$(cd "$vault_scratch" && pwd -P)   # the kernel's spelling, for the mount check below
cleanup() {
    # Detach anything a failed run left mounted under the scratch folder, then remove it.
    /sbin/mount | awk -v root="$vault_scratch" 'index($3, root) == 1 { print $3 }' |
        while read -r mounted; do /usr/bin/hdiutil detach -quiet -force "$mounted" || true; done
    rm -rf "$vault_scratch"
}
trap cleanup EXIT
export HARBOR_VAULT_SCRATCH="$vault_scratch"
swiftc -parse-as-library -swift-version 5 -module-cache-path "$vault_scratch/module-cache" \
    "$project_root/app/Sources/HarborApp/HarborVault.swift" \
    "$project_root/tests/HarborVaultChecks.swift" \
    -o "$vault_scratch/harbor-vault-checks"
"$vault_scratch/harbor-vault-checks"
