#!/bin/sh
# static/dist/ is bundled here from the module entries of the pages with the
# standalone esbuild binary (no Node.js needed), as in the js-stage of the
# Dockerfile:
#
#   scripts/build_js.sh            # one minified build
#   scripts/build_js.sh --watch    # rebuild on changes under static/js
#
# Output (gitignored): ES modules with code splitting, content-hashed file
# names, source maps, and esbuild's metafile as static/dist/manifest.json.
# The templates find the entry files through it (src/utils/js_bundle.py).
# Without static/dist/manifest.json, or with SPEAKR_JS_BUNDLE=false, the
# pages load the source modules under static/js as before.
#
# The binary is downloaded once into .cache/esbuild/ (gitignored) from the
# npm registry, and the SHA-256 of the package is verified. The version and
# checksums are the same as in the js-stage of the Dockerfile; when the pin
# is changed, both places are updated together. ESBUILD_BIN names a binary
# that is already verified (the Dockerfile uses it).
set -eu

ESBUILD_VERSION=0.28.2
ESBUILD_SHA256_x64=9573bb2233aab0f9ea7647d5cca9726113cc1768de61d66b17267f4db84488f6
ESBUILD_SHA256_arm64=a96dbfa41d3ef5dbd1ef22b1c10d5187be9267e86093a870f06402a7ec931596

# The module entries of the pages, under static/js. A template names one
# with js_module_url('<path under static/js>').
ENTRIES="
static/js/app.modular.js
static/js/csrf-core.js
static/js/global-header.js
static/js/share-page.js
static/js/inquire/main.js
static/js/group-admin/main.js
static/js/account/main.js
static/js/admin/main.js
static/js/modules/admin/jobs.js
static/js/modules/admin/audit-log.js
"

ROOT=$(cd "$(dirname "$0")/.." && pwd)
cd "$ROOT"

if [ -n "${ESBUILD_BIN:-}" ]; then
    CLI=$ESBUILD_BIN
else
    case "$(uname -s)-$(uname -m)" in
        Linux-x86_64)  PKG=linux-x64;   SHA256=$ESBUILD_SHA256_x64 ;;
        Linux-aarch64|Linux-arm64) PKG=linux-arm64; SHA256=$ESBUILD_SHA256_arm64 ;;
        *) echo "build_js.sh: unsupported platform $(uname -s)-$(uname -m); Linux x64 and arm64 are supported" >&2; exit 1 ;;
    esac
    CACHE="$ROOT/.cache/esbuild/$ESBUILD_VERSION"
    CLI="$CACHE/esbuild-$PKG"
    if [ ! -x "$CLI" ]; then
        mkdir -p "$CACHE"
        URL="https://registry.npmjs.org/@esbuild/$PKG/-/$PKG-$ESBUILD_VERSION.tgz"
        echo "Downloading $URL"
        if command -v curl >/dev/null 2>&1; then
            curl -fsSL "$URL" -o "$CACHE/$PKG.tgz"
        else
            wget -q "$URL" -O "$CACHE/$PKG.tgz"
        fi
        echo "$SHA256  $CACHE/$PKG.tgz" | sha256sum -c - >/dev/null || {
            echo "build_js.sh: checksum mismatch for @esbuild/$PKG $ESBUILD_VERSION" >&2
            rm -f "$CACHE/$PKG.tgz"
            exit 1
        }
        tar -xzf "$CACHE/$PKG.tgz" -C "$CACHE" package/bin/esbuild
        mv "$CACHE/package/bin/esbuild" "$CLI.tmp"
        rm -rf "$CACHE/package" "$CACHE/$PKG.tgz"
        chmod +x "$CLI.tmp"
        mv "$CLI.tmp" "$CLI"
    fi
fi

# A one-time build starts from an empty directory, so no file of an earlier
# build is left in it (or in an image).
rm -rf static/dist

# shellcheck disable=SC2086
exec "$CLI" $ENTRIES \
    --bundle --format=esm --splitting --target=es2022 \
    --minify --sourcemap --charset=utf8 --log-level=warning \
    --outdir=static/dist --outbase=static/js \
    --entry-names='[dir]/[name]-[hash]' --chunk-names='chunks/[name]-[hash]' \
    --metafile=static/dist/manifest.json "$@"
