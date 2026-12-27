#!/usr/bin/env bash
# Manual developer deployment. SSH prompts for authentication and remote sudo.
set -euo pipefail
cd "$(dirname "$0")/.."

if (( $# > 2 )) || [[ $# -eq 2 && "${2:-}" != --copy-only ]]; then
    echo "Usage: scripts/deploy.sh [user@hostname] [--copy-only]" >&2
    exit 1
fi
target="${1:-deck@steamdeck.local}"
if [[ ! "$target" =~ ^[A-Za-z0-9_][A-Za-z0-9_.@-]*$ ]]; then
    echo "Expected an SSH alias or user@hostname" >&2
    exit 1
fi
version=$(node -p "require('./package.json').version")
[[ "$version" =~ ^[0-9][A-Za-z0-9._-]*$ ]]
archive="decky-voxtype-v$version.zip"
if [[ ! -f "dist-pkg/$archive" ]]; then
    echo "Run 'pnpm run package' first." >&2
    exit 1
fi

scp "dist-pkg/$archive" "$target:$archive"
if [[ "${2:-}" == "--copy-only" ]]; then
    exit 0
fi

# Extract as the user, then install only the plugin's files. Do not change
# ownership or permissions of the parent directory or other plugins.
ssh -t "$target" "archive='$archive';"'
    set -eu
    stage=$(mktemp -d)
    trap '\''rm -rf "$stage"'\'' EXIT
    unzip -q "$HOME/$archive" -d "$stage"
    dest="$HOME/homebrew/plugins/decky-voxtype"
    sudo mkdir -p "$dest"
    sudo cp -a "$stage/decky-voxtype/." "$dest/"
'
