#!/usr/bin/env bash
# Build a Linux/amd64 Lambda zip with pycognito (local helper; CI packages inline).
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SRC="$ROOT/lambda/companion"
BUILD="$SRC/build"
rm -rf "$BUILD"
mkdir -p "$BUILD/pkg"
if command -v podman >/dev/null 2>&1; then
  podman run --rm \
    --platform linux/amd64 \
    -v "$SRC:/src:Z" \
    -v "$BUILD/pkg:/out:Z" \
    docker.io/library/python:3.12-slim \
    bash -lc 'pip install --no-cache-dir -r /src/requirements.txt -t /out && cp /src/handler.py /out/'
else
  python3 -m pip install --no-cache-dir -r "$SRC/requirements.txt" -t "$BUILD/pkg"
  cp "$SRC/handler.py" "$BUILD/pkg/"
fi
( cd "$BUILD/pkg" && zip -qr "$BUILD/function.zip" . )
echo "wrote $BUILD/function.zip ($(wc -c < "$BUILD/function.zip") bytes)"
