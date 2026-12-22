#!/usr/bin/env bash
set -euo pipefail

# Helper script to build a patched 64-bit Wine mmdevapi.dll implementing
# IDeviceTopology / IConnector / IPart so TikTok LIVE Studio's MediaSDK_Server.exe
# enumerates PipeWire microphones and audio outputs cleanly.
#
# Usage:
#   ./scripts/build_mmdevapi.sh [--wine-ref wine-11.0] [--patch PATH] [--out ./dist/mmdevapi.dll]
#
# Prerequisites on Ubuntu 26.04:
#   sudo apt install git build-essential flex bison mingw-w64 pkg-config

WINE_REF="wine-11.0"
OUT_DLL=""
PATCH_FILE=""
WORK_DIR="${XDG_CACHE_HOME:-$HOME/.cache}/tiktok-live-studio-ubuntu/mmdevapi-build"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --wine-ref) WINE_REF="$2"; shift 2 ;;
        --patch) PATCH_FILE="$2"; shift 2 ;;
        --out) OUT_DLL="$2"; shift 2 ;;
        --workdir) WORK_DIR="$2"; shift 2 ;;
        -h|--help)
            sed -n '3,12p' "$0"
            exit 0
            ;;
        *) echo "Unknown arg: $1" >&2; exit 1 ;;
    esac
done

OUT_DLL="${OUT_DLL:-$PWD/mmdevapi.dll}"

for bin in git make flex bison x86_64-w64-mingw32-gcc; do
    if ! command -v "$bin" >/dev/null 2>&1; then
        echo "Missing required build tool: $bin" >&2
        echo "Install with: sudo apt install git build-essential flex bison mingw-w64" >&2
        exit 1
    fi
done

mkdir -p "$WORK_DIR"

if [[ -z "$PATCH_FILE" ]]; then
    PATCH_FILE="$WORK_DIR/mmdevapi-device-topology.patch"
    echo "[mmdevapi] Downloading community IDeviceTopology patch..."
    curl -fsSL \
        "https://raw.githubusercontent.com/Helminth117/tiktok-live-studio-linux/main/mmdevapi-device-topology.patch" \
        -o "$PATCH_FILE"
fi

SRC_DIR="$WORK_DIR/wine-src"
BUILD_DIR="$WORK_DIR/wine-build"

if [[ ! -d "$SRC_DIR/.git" ]]; then
    echo "[mmdevapi] Cloning Wine ($WINE_REF, shallow)..."
    git clone --depth 1 --branch "$WINE_REF" https://gitlab.winehq.org/wine/wine.git "$SRC_DIR"
else
    echo "[mmdevapi] Reusing existing Wine source at $SRC_DIR"
    git -C "$SRC_DIR" checkout -- dlls/mmdevapi/devenum.c
fi

echo "[mmdevapi] Applying IDeviceTopology patch ($PATCH_FILE)..."
git -C "$SRC_DIR" apply --check "$PATCH_FILE"
git -C "$SRC_DIR" apply "$PATCH_FILE"

mkdir -p "$BUILD_DIR"
pushd "$BUILD_DIR" >/dev/null
if [[ ! -f Makefile ]]; then
    "$SRC_DIR/configure" \
        --enable-win64 \
        --without-x \
        --without-freetype \
        --without-wayland \
        --without-vulkan \
        --without-alsa \
        --without-pulse \
        --without-gstreamer
fi

echo "[mmdevapi] Building dlls/mmdevapi/x86_64-windows/mmdevapi.dll..."
make -j"$(nproc)" tools/widl/widl tools/winebuild/winebuild tools/winegcc/winegcc
make -j"$(nproc)" dlls/mmdevapi/x86_64-windows/mmdevapi.dll
popd >/dev/null

BUILT="$BUILD_DIR/dlls/mmdevapi/x86_64-windows/mmdevapi.dll"
cp "$BUILT" "$OUT_DLL"
echo "[mmdevapi] Built patched DLL -> $OUT_DLL"
echo "[mmdevapi] Install into your prefix with:"
echo "  tiktok-live-studio-ubuntu audio install-mmdevapi --dll '$OUT_DLL'"
