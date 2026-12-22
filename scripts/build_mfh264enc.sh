#!/usr/bin/env bash
set -euo pipefail

# Build self-contained 64-bit Windows Media Foundation H.264 Encoder MFT
# (mfh264enc.dll) backed by statically linked Cisco OpenH264 (BSD-2-Clause).
#
# Output defaults to assets/mfh264enc.dll.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
SRC_DIR="$REPO_ROOT/packaging/mfh264enc"
OUT_DLL="${1:-$REPO_ROOT/assets/mfh264enc.dll}"

OPENH264_VERSION="${OPENH264_VERSION:-2.6.0}"
OPENH264_CACHE="${OPENH264_CACHE:-${XDG_CACHE_HOME:-$HOME/.cache}/tiktok-live-studio-ubuntu/openh264-${OPENH264_VERSION}}"

command -v x86_64-w64-mingw32-g++ >/dev/null 2>&1 || {
    echo "Error: x86_64-w64-mingw32-g++ not found. Install g++-mingw-w64-x86-64." >&2
    exit 1
}
command -v make >/dev/null 2>&1 || {
    echo "Error: make not found. Install make." >&2
    exit 1
}

mkdir -p "$(dirname "$OUT_DLL")" "$OPENH264_CACHE"

OPENH264_SRC="$OPENH264_CACHE/openh264-${OPENH264_VERSION}"
if [[ ! -f "$OPENH264_SRC/libopenh264.a" ]]; then
    if [[ ! -d "$OPENH264_SRC" ]]; then
        TARBALL="$OPENH264_CACHE/openh264-${OPENH264_VERSION}.tar.gz"
        if [[ ! -f "$TARBALL" ]]; then
            echo "Downloading Cisco OpenH264 v${OPENH264_VERSION}..."
            curl -fL "https://github.com/cisco/openh264/archive/refs/tags/v${OPENH264_VERSION}.tar.gz" -o "$TARBALL"
        fi
        tar -xzf "$TARBALL" -C "$OPENH264_CACHE"
    fi
    echo "Building static OpenH264 v${OPENH264_VERSION} for x86_64-w64-mingw32..."
    make -C "$OPENH264_SRC" -j"$(nproc)" \
        OS=mingw_nt \
        ARCH=x86_64 \
        USE_ASM=No \
        CC=x86_64-w64-mingw32-gcc \
        CXX=x86_64-w64-mingw32-g++ \
        AR=x86_64-w64-mingw32-ar \
        RANLIB=x86_64-w64-mingw32-ranlib \
        CFLAGS="-O2" \
        CXXFLAGS="-O2" \
        libopenh264.a
fi

echo "Compiling mfh264enc.dll -> $OUT_DLL ..."
x86_64-w64-mingw32-g++ -shared -O2 -Wall -Wextra \
    -I"$OPENH264_SRC/codec/api/wels" \
    "$SRC_DIR/mfh264enc.cpp" \
    "$SRC_DIR/mfh264enc.def" \
    "$OPENH264_SRC/libopenh264.a" \
    -static-libgcc -static-libstdc++ \
    -Wl,-Bstatic -lwinpthread -Wl,-Bdynamic \
    -lmfplat -lmfuuid -lole32 -loleaut32 -luuid \
    -Wl,--enable-stdcall-fixup \
    -s \
    -o "$OUT_DLL"

echo "Built: $OUT_DLL ($(stat -c%s "$OUT_DLL") bytes)"
echo "DLL imports:"
x86_64-w64-mingw32-objdump -p "$OUT_DLL" | grep "DLL Name:"
echo "DLL exports:"
x86_64-w64-mingw32-objdump -p "$OUT_DLL" | grep -A 10 "\[Ordinal/Name Pointer\] Table"
