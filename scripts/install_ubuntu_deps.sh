#!/usr/bin/env bash
set -euo pipefail

# Installs Ubuntu 24.04 (Noble) / 26.04 (Resolute) runtime dependencies
# for the TikTok LIVE Studio Ubuntu compatibility layer.

if [[ $EUID -ne 0 ]]; then
    echo "Please run as root (e.g. sudo $0)" >&2
    exit 1
fi

CODENAME="$(. /etc/os-release && echo "${VERSION_CODENAME:-}")"
echo "[deps] Detected Ubuntu codename: ${CODENAME:-unknown}"

apt-get update
apt-get install -y \
    curl \
    ca-certificates \
    python3 \
    python3-gi \
    python3-dbus \
    gir1.2-gstreamer-1.0 \
    gstreamer1.0-tools \
    gstreamer1.0-pipewire \
    gstreamer1.0-plugins-base \
    gstreamer1.0-plugins-good \
    gstreamer1.0-plugins-bad \
    v4l2loopback-dkms \
    v4l2loopback-utils \
    pulseaudio-utils \
    vulkan-tools \
    cabextract \
    p7zip-full \
    zenity

# Configure persistent v4l2loopback virtual camera (/dev/video10)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
if [[ -f "$ROOT_DIR/packaging/v4l2loopback/tiktok-studio-v4l2.modules.conf" ]]; then
    install -m 0644 \
        "$ROOT_DIR/packaging/v4l2loopback/tiktok-studio-v4l2.modules.conf" \
        /etc/modules-load.d/tiktok-studio-v4l2.conf
    install -m 0644 \
        "$ROOT_DIR/packaging/v4l2loopback/tiktok-studio-v4l2.modprobe.conf" \
        /etc/modprobe.d/tiktok-studio-v4l2.conf
fi

if ! lsmod | grep -q '^v4l2loopback '; then
    echo "[deps] Loading v4l2loopback kernel module (/dev/video10)..."
    modprobe v4l2loopback devices=1 video_nr=10 card_label="TikTok Studio Capture" exclusive_caps=1 || \
        echo "[warn] Could not load v4l2loopback immediately (Secure Boot MOK signing or reboot may be required)."
fi

# Optionally install official umu-launcher .deb for Ubuntu Noble or Resolute
if ! command -v umu-run >/dev/null 2>&1; then
    if [[ "$CODENAME" == "resolute" || "$CODENAME" == "noble" ]]; then
        echo "[deps] Checking latest Open-Wine-Components/umu-launcher .deb for ubuntu-${CODENAME}..."
        TMP_DIR="$(mktemp -d)"
        trap 'rm -rf "$TMP_DIR"' EXIT
        mapfile -t DEB_URLS < <(
            curl -fsSL "https://api.github.com/repos/Open-Wine-Components/umu-launcher/releases/latest" \
            | python3 -c "
import json, sys
codename = sys.argv[1]
data = json.load(sys.stdin)
for a in data.get('assets', []):
    n = a['name']
    if n.endswith(f'ubuntu-{codename}.deb') and ('_all_' in n or '_amd64_' in n):
        print(a['browser_download_url'])
" "$CODENAME"
        )
        if [[ ${#DEB_URLS[@]} -gt 0 ]]; then
            for u in "${DEB_URLS[@]}"; do
                echo "[deps] Downloading $(basename "$u")..."
                curl -fL -o "$TMP_DIR/$(basename "$u")" "$u"
            done
            apt-get install -y "$TMP_DIR"/*.deb || apt-get -f install -y
        else
            echo "[deps] No matching ubuntu-${CODENAME} .deb found; you can install portable umu-run with: tiktok-live-studio-ubuntu runtime install-umu"
        fi
    fi
fi

echo "[deps] Done! Run 'tiktok-live-studio-ubuntu doctor' as your normal user to verify."
