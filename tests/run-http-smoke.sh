#!/usr/bin/env bash
set -euo pipefail
repo_dir="$(cd "$(dirname "$0")/.." && pwd)"
test_python="${NEAR_TEST_PYTHON:-$repo_dir/.venv/bin/python}"
exec "$test_python" "$repo_dir/scripts/run-local.py" --smoke
