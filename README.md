<p align="center">
  <img src="assets/tiktok-live-studio-ubuntu.svg" alt="TikTok LIVE Studio Ubuntu Icon" width="112" />
</p>

<h1 align="center">TikTok LIVE Studio — Ubuntu Compatibility Layer</h1>

<p align="center">
  Run <strong>TikTok LIVE Studio</strong> natively on <strong>Ubuntu 24.04 &amp; 26.04 LTS (Wayland / X11)</strong> with a modern <strong>GTK 4 + Libadwaita Control Center</strong>, automatic runtime &amp; DLL configuration, PipeWire audio, and native Wayland Display Capture.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Ubuntu-24.04%20%7C%2026.04%20LTS-E95420?logo=ubuntu&logoColor=white" alt="Ubuntu 24.04 | 26.04 LTS" />
  <img src="https://img.shields.io/badge/UI-GTK%204%20%2B%20Libadwaita-4A86CF?logo=gnome&logoColor=white" alt="GTK 4 + Libadwaita" />
  <img src="https://img.shields.io/badge/Runtime-GE--Proton%20%2B%20umu-1E1E2E" alt="GE-Proton + umu" />
  <img src="https://img.shields.io/badge/License-MIT-2ec27e" alt="MIT License" />
  <a href="https://snapcraft.io/live-studio-for-tiktok"><img src="https://img.shields.io/badge/Snap%20Store-live--studio--for--tiktok-82BEA0?logo=snapcraft&logoColor=white" alt="Snap Store" /></a>
</p>

> **Disclaimer:** Unofficial open-source compatibility layer. Not affiliated with TikTok or ByteDance. No TikTok binaries are bundled or redistributed; the app downloads the official Windows installer directly from TikTok's CDN and verifies its MD5 checksum.

---

## Screenshots

| Control Center Dashboard | Wayland Capture & PipeWire Audio |
|---|---|
| ![Dashboard](screenshots/dashboard.png) | ![Capture & Audio](screenshots/capture-audio.png) |

| Runtime, Prefix & Settings | Live Logs & Built-In App Debugger |
|---|---|
| ![Runtime & Settings](screenshots/runtime-settings.png) | ![Logs & Debugger](screenshots/logs-debugger.png) |

---

## Key Features

- **1-Click Self-Configuring Setup:** Automatically downloads and configures `umu-launcher`, ABI-matched `GE-Proton11-11` (SHA-512 verified), patched `mmdevapi.dll`, patched `winex11.so`, and TikTok LIVE Studio's official Windows installer (installed silently with `/S` to bypass the black-screen NSIS GUI).
- **Working PipeWire Microphones & Speakers (`mmdevapi.dll`):** Automatically installs the Wine 11 `IDeviceTopology`/`IConnector`/`IPart` fix into the isolated prefix (never modifying your Steam Proton files), so TikTok's `MediaSDK_Server.exe` enumerates all PipeWire mics, headsets, and outputs.
- **Native Wayland Display Capture (`winex11.so` + `/dev/shm`):** Hooks TikTok LIVE Studio's built-in **Add source → Display capture** into Ubuntu's native `org.freedesktop.portal.ScreenCast` share dialog and streams 60 FPS `BGRx` frames through RAM `/dev/shm` — letting you share any monitor or window on Wayland and switch live without restarting TikTok.
- **Native Ubuntu Desktop Integration:** Ships a GTK 4 + Libadwaita Control Center GUI, GNOME Software AppStream metadata, multi-size PNG + SVG icons, right-click launcher actions, and a trusted Ubuntu Desktop shortcut.
- **Go LIVE CNG RC4 Fix (`bcrypt.dll`, v1.2.0):** Includes a clean open-source MIT-licensed Windows CNG RC4 proxy (`packaging/bcrypt_rc4/bcrypt_rc4.c` → `assets/bcrypt_rc4.dll`) that implements `BCRYPT_RC4_ALGORITHM` (`L"RC4"`) while forwarding every other CNG call directly to GE-Proton's unmodified `bcrypt.dll` (`bcrypt_wine.dll`). This fixes the upstream `metasecml.dll` `0xC0000005` crash ~1–2s after clicking **Go LIVE** on **latest TikTok LIVE Studio 1.42.4+** with **no downgrade required**.
- **H.264 Media Foundation Encoder MFT & NVIDIA NVENC Fix (`mfh264enc.dll`, v1.3.0):** Replaces GE-Proton11's stub `mfh264enc.dll` (`CMSH264EncoderMFT`) with a self-contained open-source MFT (`packaging/mfh264enc/mfh264enc.cpp` → `assets/mfh264enc.dll`, statically linked with Cisco OpenH264) and enables `PROTON_NVIDIA_LIBS=1` (`NVENC` + `NVCUDA`) on NVIDIA GPUs — fixing the `h264_mf` `MF_E_TRANSFORM_TYPE_NOT_SET` / *"Codec is not available"* error that stopped live streams during background clip/highlight recording.
- **Built-In Diagnostics & Crash Debugger:** Live `doctor` system probe + `debug` internal TikTok Electron/MediaSDK log & Windows `.dmp` minidump analyzer.

---

## Quick Install (Ubuntu 24.04 / 26.04 LTS)

### Option 1: Install the `.deb` Release Package (Recommended)

1. Download the latest `.deb` from [**Releases**](https://github.com/Grouvya/TikTokLiveStudio-Ubuntu/releases) and install it:
   ```bash
   sudo apt install ./tiktok-live-studio-ubuntu_1.3.0_all.deb
   ```
2. Open **TikTok LIVE Studio (Ubuntu)** from your Ubuntu Applications menu, Desktop icon, or terminal:
   ```bash
   tiktok-live-studio-ubuntu gui
   ```
3. Click **Auto-Setup Everything** (or click **Launch Studio** directly — missing runtimes, DLLs, and the official app are downloaded and configured automatically).

### Option 2: Install via Snap (`live-studio-for-tiktok`)

```bash
# Once classic confinement is approved on Snap Store:
sudo snap install live-studio-for-tiktok --classic

# Or install the .snap directly from GitHub Releases:
sudo snap install --classic --dangerous ./live-studio-for-tiktok_1.3.0_amd64.snap
```

### Option 3: Build & Run from Source

```bash
git clone https://github.com/Grouvya/TikTokLiveStudio-Ubuntu.git
cd TikTokLiveStudio-Ubuntu

# Install Ubuntu system dependencies (GStreamer PipeWire, v4l2loopback, etc.)
sudo ./scripts/install_ubuntu_deps.sh

# Build & install the .deb package (registers GNOME Software, app menu, and Desktop icon)
./scripts/build_deb.sh
sudo apt install ./dist/tiktok-live-studio-ubuntu_1.3.0_all.deb

# Launch the Control Center GUI
tiktok-live-studio-ubuntu gui
```

---

## How Wayland Display Capture Works

1. Click **Launch Studio** in the Control Center GUI (this starts the `/dev/shm` Wayland Display Capture daemon automatically).
2. Inside TikTok LIVE Studio, choose **Add source → Display capture**.
3. Ubuntu's native **Screen / Window Share** dialog opens — select your monitor or application window and click **Share**.
4. **Important:** In TikTok LIVE Studio's left **Sources** list, make sure **`Display capture` is above the opaque `Image` background layer** (or click the eye icon to hide `Image`).
5. To switch windows or monitors while live without restarting TikTok, click **Pick Wayland Screen/Window** in the Control Center GUI (or run `tiktok-live-studio-ubuntu capture switch`).

---

## Architecture Overview

| Layer | Implementation |
|---|---|
| **Proton & Launcher** | `umu-launcher` (system, Lutris, or auto-installed portable zipapp) + ABI-matched `GE-Proton11-11` hardlinked overlay (`~/.local/share/tiktok-live-studio-ubuntu/proton-capture`) |
| **Installer & Updater** | Queries TikTok's official settings endpoint, resumable download + MD5 verification, silent install (`/S`), semver check against `launcher_config.json` (never downgrades in-app updates) |
| **Audio Bridge** | Auto-downloaded Wine 11 patched `mmdevapi.dll` (`WINEDLLOVERRIDES=mmdevapi=n,b`) + optional PipeWire virtual audio mix (`TikTok_Studio_Audio_Mix` sink & `TikTok_Studio_Virtual_Mic` source) |
| **Wayland Capture** | Patched `winex11.so` (`WINE_SCREEN_CAPTURE_SHM`) + host-side `org.freedesktop.portal.ScreenCast` → GStreamer (`pipewiresrc ! videorate ! videoflip ! videoconvert ! appsink`) → `/dev/shm` lock-free `TLSC` frame buffer, plus optional `v4l2loopback` virtual camera mode |
| **Desktop & Packaging** | GTK 4 + Libadwaita GUI (`ttls_ubuntu/gui.py`), AppStream `.metainfo.xml`, `.desktop` actions, trusted Desktop shortcut, and reproducible `.deb` builder (`scripts/build_deb.sh`) |

---

## CLI Reference

| Command | Description |
|---|---|
| `tiktok-live-studio-ubuntu gui` | Open the GTK 4 + Libadwaita Control Center (also default when run with no args) |
| `tiktok-live-studio-ubuntu setup` | Auto-download & configure `umu`, `GE-Proton11-11`, `mmdevapi.dll`, `winex11.so`, and TikTok LIVE Studio |
| `tiktok-live-studio-ubuntu launch` | Launch TikTok LIVE Studio (auto-bootstraps missing components & Wayland capture daemon) |
| `tiktok-live-studio-ubuntu doctor [--json]` | Run full Ubuntu OS, GPU/Vulkan, Proton, `umu`, PipeWire, DLL, and Wayland diagnostics |
| `tiktok-live-studio-ubuntu debug [--json]` | Analyze TikTok LIVE Studio's internal Electron & MediaSDK logs |
| `tiktok-live-studio-ubuntu capture {start\|switch\|stop\|status\|install-winex11}` | Control native Wayland Display Capture (`--v4l2` for virtual camera mode) |
| `tiktok-live-studio-ubuntu audio {status\|setup-mix\|teardown-mix\|auto-install-mmdevapi\|remove-mmdevapi}` | Manage PipeWire audio mix and `mmdevapi.dll` override |
| `tiktok-live-studio-ubuntu runtime {status\|install-umu\|install-proton}` | Inspect or install `umu-launcher` and GE-Proton |
| `tiktok-live-studio-ubuntu prefix {status\|winecfg\|winetricks\|shell\|reset}` | Maintain the isolated Wine prefix |
| `tiktok-live-studio-ubuntu desktop-icon [--remove]` | Create or remove the trusted Ubuntu Desktop icon |

---

## Troubleshooting

- **Display capture looks dark/missing:** Check TikTok LIVE Studio's **Sources** stack and drag **Display capture** above the default **`Image`** background layer (or hide `Image`).
- **Audio devices not listed:** Verify **Audio Topology Fix (`mmdevapi`)** is `OK` in the Dashboard (or run `tiktok-live-studio-ubuntu audio auto-install-mmdevapi`) and restart TikTok LIVE Studio. You can also build `mmdevapi.dll` locally from Wine source with `./scripts/build_mmdevapi.sh`.
- **GPU / blank preview issues:** Try enabling **Software GL Fallback** (passes Chromium `--disable-gpu --disable-gpu-compositing` without breaking NVIDIA GLX under `steamrt4`).
- **Logs:** All launcher, capture daemon, and TikTok internal logs are accessible in the GUI's **Logs** tab (`~/.local/share/tiktok-live-studio-ubuntu/logs/`).

---

## Credits & Acknowledgments

- [Open-Wine-Components/umu-launcher](https://github.com/Open-Wine-Components/umu-launcher) & [GloriousEggroll/proton-ge-custom](https://github.com/GloriousEggroll/proton-ge-custom) for the Wine/Proton Linux runtime stack.
- [Helminth117/tiktok-live-studio-linux](https://github.com/Helminth117/tiktok-live-studio-linux) for pioneering the Wine `mmdevapi` `IDeviceTopology` and `winex11` `WINE_SCREEN_CAPTURE_SHM` patches for Linux.

## License

MIT License — see [LICENSE](LICENSE).
