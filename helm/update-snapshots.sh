#!/bin/bash
# Renders every test in tests.yaml into snapshots/. --check-diff-only fails on drift.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export SCRIPT_DIR

"$SCRIPT_DIR/../fugit/scripts/helm-update-snapshots.sh" "$@"
