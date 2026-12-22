#!/usr/bin/env bash
set -euo pipefail

# Builds an Ubuntu/Debian .deb package for tiktok-live-studio-ubuntu.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
PKG_NAME="tiktok-live-studio-ubuntu"
VERSION="$(python3 -c "import sys; sys.path.insert(0, '$ROOT_DIR'); import ttls_ubuntu; print(ttls_ubuntu.__version__)")"
ARCH="all"

DIST_DIR="$ROOT_DIR/dist"
mkdir -p "$DIST_DIR"
TMP_BUILD="$(mktemp -d)"
trap 'rm -rf "$TMP_BUILD"' EXIT
STAGE_DIR="$TMP_BUILD/${PKG_NAME}_${VERSION}_${ARCH}"
DEB_PATH="$DIST_DIR/${PKG_NAME}_${VERSION}_${ARCH}.deb"

mkdir -p \
    "$STAGE_DIR/DEBIAN" \
    "$STAGE_DIR/usr/lib/$PKG_NAME" \
    "$STAGE_DIR/usr/bin" \
    "$STAGE_DIR/usr/share/applications" \
    "$STAGE_DIR/usr/share/metainfo" \
    "$STAGE_DIR/usr/share/icons/hicolor/scalable/apps" \
    "$STAGE_DIR/usr/share/icons/hicolor/48x48/apps" \
    "$STAGE_DIR/usr/share/icons/hicolor/128x128/apps" \
    "$STAGE_DIR/usr/share/icons/hicolor/256x256/apps" \
    "$STAGE_DIR/usr/share/pixmaps" \
    "$STAGE_DIR/usr/share/doc/$PKG_NAME" \
    "$STAGE_DIR/usr/share/$PKG_NAME/assets" \
    "$STAGE_DIR/usr/share/$PKG_NAME/scripts" \
    "$STAGE_DIR/usr/share/$PKG_NAME/v4l2loopback"
chmod 0755 "$STAGE_DIR" "$STAGE_DIR/DEBIAN"

# Copy Python package (excluding __pycache__) with normalized POSIX permissions
cp -r "$ROOT_DIR/ttls_ubuntu" "$STAGE_DIR/usr/lib/$PKG_NAME/"
find "$STAGE_DIR/usr/lib/$PKG_NAME" -type d -name "__pycache__" -exec rm -rf {} +
find "$STAGE_DIR/usr/lib/$PKG_NAME" -type d -exec chmod 0755 {} +
find "$STAGE_DIR/usr/lib/$PKG_NAME" -type f -exec chmod 0644 {} +

# CLI wrapper scripts
cat > "$STAGE_DIR/usr/bin/$PKG_NAME" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
export PYTHONPATH="/usr/lib/tiktok-live-studio-ubuntu${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m ttls_ubuntu.cli "$@"
EOF
chmod 0755 "$STAGE_DIR/usr/bin/$PKG_NAME"
ln -sf "$PKG_NAME" "$STAGE_DIR/usr/bin/ttls-ubuntu"

cat > "$STAGE_DIR/usr/bin/${PKG_NAME}-gui" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
export PYTHONPATH="/usr/lib/tiktok-live-studio-ubuntu${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m ttls_ubuntu.cli gui "$@"
EOF
chmod 0755 "$STAGE_DIR/usr/bin/${PKG_NAME}-gui"

# Desktop entries, AppStream metainfo (for GNOME Software), multi-size icons, helper scripts, and docs
install -m 0644 "$ROOT_DIR/packaging/desktop/io.github.tiktok_live_studio_ubuntu.desktop" \
    "$STAGE_DIR/usr/share/applications/io.github.tiktok_live_studio_ubuntu.desktop"
install -m 0644 "$ROOT_DIR/packaging/desktop/tiktok-live-studio-ubuntu-capture.desktop" \
    "$STAGE_DIR/usr/share/applications/tiktok-live-studio-ubuntu-capture.desktop"
install -m 0644 "$ROOT_DIR/packaging/metainfo/io.github.tiktok_live_studio_ubuntu.metainfo.xml" \
    "$STAGE_DIR/usr/share/metainfo/io.github.tiktok_live_studio_ubuntu.metainfo.xml"
install -m 0644 "$ROOT_DIR/assets/tiktok-live-studio-ubuntu.svg" \
    "$STAGE_DIR/usr/share/icons/hicolor/scalable/apps/tiktok-live-studio-ubuntu.svg"
install -m 0644 "$ROOT_DIR/assets/tiktok-live-studio-ubuntu.svg" \
    "$STAGE_DIR/usr/share/pixmaps/tiktok-live-studio-ubuntu.svg"

# Render multi-size PNG icons (48, 128, 256) so GNOME Software, Dash, and Desktop icons always show crisp art
python3 - "$ROOT_DIR/assets/tiktok-live-studio-ubuntu.svg" "$STAGE_DIR" <<'PYEOF'
import sys
from pathlib import Path
svg_path, stage_dir = sys.argv[1], Path(sys.argv[2])
try:
    import gi
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf
    for size in (48, 128, 256):
        pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(svg_path, size, size, True)
        out = stage_dir / f"usr/share/icons/hicolor/{size}x{size}/apps/tiktok-live-studio-ubuntu.png"
        pb.savev(str(out), "png", [], [])
        if size == 256:
            pb.savev(str(stage_dir / "usr/share/pixmaps/tiktok-live-studio-ubuntu.png"), "png", [], [])
except Exception as exc:
    print(f"[warn] Could not pre-render PNG icons from SVG ({exc}); SVG icon still included.", file=sys.stderr)
PYEOF
install -m 0644 "$ROOT_DIR/assets/bcrypt_rc4.dll" \
    "$STAGE_DIR/usr/share/$PKG_NAME/assets/bcrypt_rc4.dll"
install -m 0644 "$ROOT_DIR/assets/mfh264enc.dll" \
    "$STAGE_DIR/usr/share/$PKG_NAME/assets/mfh264enc.dll"
install -m 0755 "$ROOT_DIR/scripts/build_bcrypt_rc4.sh" \
    "$STAGE_DIR/usr/share/$PKG_NAME/scripts/build_bcrypt_rc4.sh"
install -m 0755 "$ROOT_DIR/scripts/build_mfh264enc.sh" \
    "$STAGE_DIR/usr/share/$PKG_NAME/scripts/build_mfh264enc.sh"
install -m 0755 "$ROOT_DIR/scripts/install_ubuntu_deps.sh" \
    "$STAGE_DIR/usr/share/$PKG_NAME/scripts/install_ubuntu_deps.sh"
install -m 0755 "$ROOT_DIR/scripts/build_mmdevapi.sh" \
    "$STAGE_DIR/usr/share/$PKG_NAME/scripts/build_mmdevapi.sh"
install -m 0644 "$ROOT_DIR/packaging/v4l2loopback/tiktok-studio-v4l2.modules.conf" \
    "$STAGE_DIR/usr/share/$PKG_NAME/v4l2loopback/tiktok-studio-v4l2.modules.conf"
install -m 0644 "$ROOT_DIR/packaging/v4l2loopback/tiktok-studio-v4l2.modprobe.conf" \
    "$STAGE_DIR/usr/share/$PKG_NAME/v4l2loopback/tiktok-studio-v4l2.modprobe.conf"
install -m 0644 "$ROOT_DIR/README.md" "$STAGE_DIR/usr/share/doc/$PKG_NAME/README.md"
install -m 0644 "$ROOT_DIR/LICENSE" "$STAGE_DIR/usr/share/doc/$PKG_NAME/copyright"

INSTALLED_SIZE="$(du -sk "$STAGE_DIR" | cut -f1)"

cat > "$STAGE_DIR/DEBIAN/control" <<EOF
Package: ${PKG_NAME}
Version: ${VERSION}
Section: video
Priority: optional
Architecture: ${ARCH}
Installed-Size: ${INSTALLED_SIZE}
Maintainer: TikTokLiveStudio-Ubuntu Contributors <maintainers@local>
Depends: python3 (>= 3.11), curl, ca-certificates, python3-gi, python3-dbus, gir1.2-gtk-4.0, gir1.2-adw-1, gir1.2-gstreamer-1.0, gir1.2-gst-plugins-base-1.0, gstreamer1.0-pipewire, gstreamer1.0-plugins-base, gstreamer1.0-plugins-good, pulseaudio-utils
Recommends: v4l2loopback-dkms, v4l2loopback-utils, gstreamer1.0-plugins-bad, gstreamer1.0-tools, vulkan-tools, zenity, cabextract
Description: Ubuntu compatibility layer for TikTok LIVE Studio
 Provides an isolated GE-Proton + umu-launcher compatibility layer for running
 TikTok LIVE Studio on Ubuntu 24.04/26.04 LTS, including:
  - Official installer fetcher with resumable download, MD5 verification, and silent install
  - Wayland XDG ScreenCast Portal -> PipeWire -> v4l2loopback virtual camera capture bridge
  - PipeWire virtual audio mix bus and mmdevapi.dll topology override management
  - Desktop launcher integration and system diagnostics CLI
EOF

cat > "$STAGE_DIR/DEBIAN/postinst" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
# Remove legacy desktop filename if upgrading from earlier build
rm -f /usr/share/applications/tiktok-live-studio-ubuntu.desktop
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database -q /usr/share/applications || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor || true
fi
if command -v appstreamcli >/dev/null 2>&1; then
    appstreamcli refresh-cache --force >/dev/null 2>&1 || true
fi
# Automatically create trusted Desktop shortcut for the installing user
if [[ -n "${SUDO_USER:-}" && "${SUDO_USER}" != "root" ]]; then
    USER_HOME="$(getent passwd "${SUDO_USER}" | cut -d: -f6 || true)"
    if [[ -n "$USER_HOME" && -d "$USER_HOME/Desktop" ]]; then
        su - "${SUDO_USER}" -c "tiktok-live-studio-ubuntu desktop-icon" >/dev/null 2>&1 || true
    fi
fi
echo ""
echo "TikTok LIVE Studio Ubuntu Compatibility Layer installed."
echo "Next steps:"
echo "  1. Open from Ubuntu Applications menu, Desktop icon, or run: tiktok-live-studio-ubuntu gui"
echo "  2. Or via CLI: tiktok-live-studio-ubuntu doctor && tiktok-live-studio-ubuntu setup"
echo ""
EOF
chmod 0755 "$STAGE_DIR/DEBIAN/postinst"

cat > "$STAGE_DIR/DEBIAN/prerm" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database -q /usr/share/applications || true
fi
EOF
chmod 0755 "$STAGE_DIR/DEBIAN/prerm"

dpkg-deb --root-owner-group --build "$STAGE_DIR" "$DEB_PATH"
echo "[deb] Built package: $DEB_PATH"
dpkg-deb --info "$DEB_PATH"
