#!/usr/bin/env bash
# Manual developer deployment. SSH prompts for authentication and remote sudo.
set -euo pipefail
cd "$(dirname "$0")/.."

deploy_usage() {
    echo "Usage: scripts/deploy.sh [user@hostname] [--copy-only]" >&2
    exit 1
}

target=""
copy_only=0
for arg in "$@"; do
    case "$arg" in
        --copy-only)
            (( copy_only == 0 )) || deploy_usage
            copy_only=1
            ;;
        *)
            [[ -z "$target" && "$arg" =~ ^[A-Za-z0-9_][A-Za-z0-9_.@-]*$ ]] || deploy_usage
            target="$arg"
            ;;
    esac
done
target="${target:-deck@steamdeck.local}"
version=$(node -p "require('./package.json').version")
[[ "$version" =~ ^[0-9][A-Za-z0-9._-]*$ ]]
archive="decky-voxtype-v$version.zip"
if [[ ! -f "dist-pkg/$archive" ]]; then
    echo "Run 'pnpm run package' first." >&2
    exit 1
fi

scp "dist-pkg/$archive" "$target:$archive"
if (( copy_only )); then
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
