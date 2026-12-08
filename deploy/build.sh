#!/bin/sh
# Build what the Ansible role installs, on the owner's machine (the server has no
# uv and cannot read the private repository):
#   dist/collect_prices-<version>-py3-none-any.whl  the application
#   dist/requirements.txt                           its dependencies, pinned by
#                                                   uv.lock, with hashes, and the
#                                                   wheel itself with its hash
# Run it from any directory: deploy/build.sh
set -eu

repo=$(cd "$(dirname "$0")/.." && pwd)
cd "$repo"
rm -rf dist
uv build --wheel --out-dir dist
# The extras of the server: curl_cffi for Metro and Super C, and the xlsx export.
uv export --frozen --format requirements-txt --no-dev --extra curl --extra xlsx \
    --no-emit-project --output-file dist/requirements.txt >/dev/null
# The wheel, at the path where the Ansible role copies it, so one
# `pip install --require-hashes` installs exactly this set (review si-role S1).
wheel=$(cd dist && ls collect_prices-*.whl)
hash=$(sha256sum "dist/$wheel" | cut -d' ' -f1)
printf 'collect-prices @ file:///opt/collect-prices/dist/%s \\\n    --hash=sha256:%s\n' \
    "$wheel" "$hash" >>dist/requirements.txt
ls -l dist
