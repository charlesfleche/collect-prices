#!/bin/sh
# Build what the Ansible role installs, on the owner's machine (the server has no
# uv and cannot read the private repository):
#   dist/collect_prices-<version>-py3-none-any.whl  the application
#   dist/requirements.txt                           its dependencies, pinned by
#                                                   uv.lock, with hashes
# Run it from any directory: deploy/build.sh
set -eu

repo=$(cd "$(dirname "$0")/.." && pwd)
cd "$repo"
rm -rf dist
uv build --wheel --out-dir dist
# All extras: the server exports to xlsx and to the Google Sheet.
uv export --frozen --format requirements-txt --no-dev --all-extras --no-emit-project \
    --output-file dist/requirements.txt >/dev/null
ls -l dist
