#!/usr/bin/env bash
# Keep the original entry point for CI and local builds.
set -euo pipefail
cd "$(dirname "$0")/.."
exec python3 scripts/pack.py "$@"
