#!/usr/bin/env bash
# Install the version-controlled git hooks. Run this once after cloning.
# It points git at .githooks/ instead of the hidden .git/hooks/ directory.
set -euo pipefail

REPO_ROOT="$(git rev-parse --show-toplevel)"
cd "$REPO_ROOT"

git config core.hooksPath .githooks
chmod +x .githooks/post-commit scripts/pipeline.py

echo "Installed: core.hooksPath -> .githooks"
echo "The pipeline now runs on any commit that changes features/*.feature."
