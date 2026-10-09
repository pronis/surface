#!/bin/sh
# Rebuilds cockpit/vendor/matrix/{matrix-sdk.mjs,pkg/*.wasm} from pinned npm
# releases. Run from anywhere; it writes only into this directory.
#
# What: a single browser ES-module bundle of matrix-js-sdk plus its Rust
# crypto (@matrix-org/matrix-sdk-crypto-wasm), vendored like xterm.js and
# gridstack-all.js beside it — the cockpit has no build step and no
# node_modules, so the build happens once, here, and the output is what ships.
#
# How: npm install the three pinned packages into a scratch directory (never
# this repo — no package.json, lockfile or node_modules may enter hai-surface,
# D.73), bundle with esbuild, and copy out exactly two files: the JS bundle
# and the .wasm it loads at runtime via `new URL("./pkg/...wasm",
# import.meta.url)`. esbuild does not rewrite that expression (confirmed
# against 0.28.2 with a minimal repro — it is not the webpack5 asset-module
# syntax it resembles), so the wasm is copied to the same *relative* path the
# bundled code expects next to it, unmodified by the build, rather than
# chasing an esbuild loader flag that does not apply here.
#
# Why these versions: matrix-js-sdk and @matrix-org/matrix-sdk-crypto-wasm are
# npm's `latest` as of 2026-10-09 (43.0.0 / 18.9.0); esbuild 0.28.2 likewise.
# Pinned exactly so a re-run reproduces the same bytes rather than drifting
# with upstream.
#
#   ./build.sh
set -eu
cd "$(dirname "$0")"

MATRIX_JS_SDK_VERSION=43.0.0
MATRIX_CRYPTO_WASM_VERSION=18.9.0
ESBUILD_VERSION=0.28.2

scratch=$(mktemp -d "${TMPDIR:-/tmp}/matrix-vendor-build.XXXXXX")
trap 'rm -rf "$scratch"' EXIT
export npm_config_cache="$scratch/npm-cache"

echo "building in $scratch (never inside hai-surface)"
cd "$scratch"
cat > package.json <<EOF
{ "name": "matrix-vendor-build", "private": true, "version": "0.0.0" }
EOF
npm install --no-save --no-audit --no-fund \
  "matrix-js-sdk@${MATRIX_JS_SDK_VERSION}" \
  "@matrix-org/matrix-sdk-crypto-wasm@${MATRIX_CRYPTO_WASM_VERSION}" \
  "esbuild@${ESBUILD_VERSION}"

cat > entry.mjs <<'EOF'
// The cockpit's whole surface onto both packages: matrix-js-sdk for the
// client, matrix-sdk-crypto-wasm for the audited Rust crypto underneath it.
// chat.js dynamic-imports this bundle and calls rustCryptoWasm.initAsync()
// itself (slice 1 has no client to call client.initRustCrypto() through yet).
import * as matrixcs from "matrix-js-sdk";
import * as rustCryptoWasm from "@matrix-org/matrix-sdk-crypto-wasm";
export { matrixcs, rustCryptoWasm };
EOF

node_modules/.bin/esbuild entry.mjs --bundle --format=esm --platform=browser --minify \
  --outfile=dist/matrix-sdk.mjs

mkdir -p dist/pkg
cp node_modules/@matrix-org/matrix-sdk-crypto-wasm/pkg/matrix_sdk_crypto_wasm_bg.wasm dist/pkg/
cp node_modules/matrix-js-sdk/LICENSE "$OLDPWD/LICENSE-matrix-js-sdk"
cp node_modules/@matrix-org/matrix-sdk-crypto-wasm/LICENSE "$OLDPWD/LICENSE-matrix-sdk-crypto-wasm"

cd "$OLDPWD"
cp "$scratch/dist/matrix-sdk.mjs" matrix-sdk.mjs
mkdir -p pkg
cp "$scratch/dist/pkg/matrix_sdk_crypto_wasm_bg.wasm" pkg/matrix_sdk_crypto_wasm_bg.wasm

echo "--- sizes ---"
wc -c matrix-sdk.mjs pkg/matrix_sdk_crypto_wasm_bg.wasm
