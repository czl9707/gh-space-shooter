#!/usr/bin/env bash
# Assemble the static site from the page and an already built runtime.
#
# Usage: CONTRIBUTIONS_API_URL=https://... web/build.sh <runtime-dir> <site-dir>
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)
RUNTIME=${1:?runtime directory}
SITE=${2:?site directory}
API=${CONTRIBUTIONS_API_URL:?Set this to the address of the Cloudflare Worker}
API=${API%/}
if [[ ! $API =~ ^https?://[A-Za-z0-9.:-]+$ ]]; then
  echo "CONTRIBUTIONS_API_URL must look like https://name.example.workers.dev" >&2
  exit 1
fi

mkdir -p "$SITE"
cp "$HERE"/public/* "$HERE"/src/{index.html,app.js,python.js,worker.js} "$RUNTIME"/{runtime.mjs,rare.wasm} "$SITE/"
gzip -9nc "$RUNTIME/runtime.wasm" >"$SITE/runtime.wasm.gz"
gzip -9nc "$RUNTIME/app.bin" >"$SITE/app.bin.gz"

# A new version gets new addresses, so browsers never mix old and new files.
VERSION=$(cat "$SITE"/{app.js,python.js,worker.js,runtime.mjs,runtime.wasm.gz,rare.wasm,app.bin.gz} | sha256sum | cut -c1-12)
sed -i "s|__CONTRIBUTIONS_API_URL__|$API|; s|\"worker.js\"|\"worker.js?v=$VERSION\"|" "$SITE/app.js"
sed -i "s|__VERSION__|$VERSION|g" "$SITE/worker.js"
sed -i "s|src=\"app.js\"|src=\"app.js?v=$VERSION\"|" "$SITE/index.html"
