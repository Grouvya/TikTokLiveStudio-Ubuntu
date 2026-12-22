#!/usr/bin/env bash
set -euo pipefail

# Build the open-source 64-bit Windows CNG RC4 proxy bcrypt.dll for Wine/Proton.
# Requires: sudo apt install gcc-mingw-w64-x86-64

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC_C="$ROOT_DIR/packaging/bcrypt_rc4/bcrypt_rc4.c"
DEF_FILE="$ROOT_DIR/packaging/bcrypt_rc4/bcrypt.def"
OUT_DLL="${1:-$ROOT_DIR/assets/bcrypt_rc4.dll}"

if ! command -v x86_64-w64-mingw32-gcc >/dev/null 2>&1; then
  echo "Error: x86_64-w64-mingw32-gcc not found. Install with: sudo apt install gcc-mingw-w64-x86-64" >&2
  exit 1
fi

mkdir -p "$(dirname "$OUT_DLL")"
x86_64-w64-mingw32-gcc -shared -O2 -s -Wall -Wextra \
  "$SRC_C" "$DEF_FILE" -o "$OUT_DLL"

echo "[bcrypt_rc4] Built $(basename "$OUT_DLL") -> $OUT_DLL ($(stat -c%s "$OUT_DLL") bytes)"
