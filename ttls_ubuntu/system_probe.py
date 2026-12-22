"""System diagnostics and Ubuntu 26.04 environment probing."""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .config import AppConfig, AppPaths


@dataclass
class CheckResult:
    name: str
    status: str  # "ok", "warn", "fail"
    summary: str
    hint: str = ""


@dataclass
class SystemReport:
    os_name: str = ""
    os_codename: str = ""
    kernel: str = ""
    session_type: str = ""
    gpus: list[str] = field(default_factory=list)
    nvidia_driver: str = ""
    umu_run: str = ""
    proton_paths: list[str] = field(default_factory=list)
    v4l2_devices: list[dict[str, str]] = field(default_factory=list)
    v4l2loopback_loaded: bool = False
    pipewire_running: bool = False
    gstreamer_plugins: dict[str, bool] = field(default_factory=dict)
    checks: list[CheckResult] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _run_quick(cmd: list[str], timeout: float = 4.0) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return 127, ""


def parse_os_release(content: str) -> tuple[str, str]:
    name = ""
    codename = ""
    for line in content.splitlines():
        line = line.strip()
        if line.startswith("PRETTY_NAME="):
            name = line.split("=", 1)[1].strip().strip('"')
        elif line.startswith("VERSION_CODENAME="):
            codename = line.split("=", 1)[1].strip().strip('"')
    return name, codename


def detect_os_release() -> tuple[str, str]:
    os_release = Path("/etc/os-release")
    if os_release.exists():
        try:
            return parse_os_release(os_release.read_text(encoding="utf-8"))
        except OSError:
            pass
    return platform.platform(), ""


def detect_gpus() -> tuple[list[str], str]:
    gpus: list[str] = []
    if shutil.which("lspci"):
        rc, out = _run_quick(["lspci"])
        if rc == 0:
            for line in out.splitlines():
                if re.search(r"\b(VGA compatible controller|3D controller|Display controller)\b", line, re.I):
                    parts = line.split(": ", 1)
                    gpus.append(parts[1].strip() if len(parts) > 1 else line.strip())

    nvidia_driver = ""
    if shutil.which("nvidia-smi"):
        rc, out = _run_quick(
            ["nvidia-smi", "--query-gpu=name,driver_version", "--format=csv,noheader"]
        )
        if rc == 0 and out:
            nvidia_driver = out.splitlines()[0].strip()

    return gpus, nvidia_driver


def list_v4l2_devices() -> list[dict[str, str]]:
    devices: list[dict[str, str]] = []
    sys_video = Path("/sys/class/video4linux")
    if not sys_video.exists():
        return devices
    for entry in sorted(sys_video.iterdir(), key=lambda p: p.name):
        dev_path = f"/dev/{entry.name}"
        name_file = entry / "name"
        label = ""
        if name_file.exists():
            try:
                label = name_file.read_text(encoding="utf-8").strip()
            except OSError:
                label = ""
        devices.append({"device": dev_path, "label": label})
    return devices


def is_v4l2loopback_loaded() -> bool:
    modules_file = Path("/proc/modules")
    if not modules_file.exists():
        return False
    try:
        text = modules_file.read_text(encoding="utf-8")
        return any(line.startswith("v4l2loopback ") for line in text.splitlines())
    except OSError:
        return False


def check_gstreamer_elements(elements: list[str]) -> dict[str, bool]:
    results = {el: False for el in elements}
    gst_inspect = shutil.which("gst-inspect-1.0")
    if not gst_inspect:
        return results
    for el in elements:
        rc, _ = _run_quick([gst_inspect, el], timeout=3.0)
        results[el] = rc == 0
    return results


def detect_pipewire() -> bool:
    if shutil.which("pw-cli"):
        rc, out = _run_quick(["pw-cli", "info", "0"], timeout=3.0)
        if rc == 0 and out:
            return True
    if shutil.which("pactl"):
        rc, out = _run_quick(["pactl", "info"], timeout=3.0)
        if rc == 0 and "PipeWire" in out:
            return True
    return False


def run_doctor(paths: AppPaths, cfg: AppConfig) -> SystemReport:
    from .runtime import discover_proton_installations, discover_umu_run, extract_proton_major

    report = SystemReport()
    report.os_name, report.os_codename = detect_os_release()
    report.kernel = platform.release()
    report.session_type = os.environ.get("XDG_SESSION_TYPE", "unknown")
    report.gpus, report.nvidia_driver = detect_gpus()
    report.v4l2_devices = list_v4l2_devices()
    report.v4l2loopback_loaded = is_v4l2loopback_loaded()
    report.pipewire_running = detect_pipewire()
    report.gstreamer_plugins = check_gstreamer_elements(
        ["pipewiresrc", "videoconvert", "videoscale", "videorate", "v4l2sink"]
    )

    umu = discover_umu_run(paths, cfg)
    report.umu_run = str(umu) if umu else ""

    protons = discover_proton_installations(paths, cfg)
    report.proton_paths = [str(p) for p in protons]

    checks: list[CheckResult] = []

    # 1. OS & Session
    if "ubuntu" in report.os_name.lower():
        checks.append(
            CheckResult(
                name="Ubuntu OS",
                status="ok",
                summary=f"{report.os_name} (kernel {report.kernel}, session={report.session_type})",
            )
        )
    else:
        checks.append(
            CheckResult(
                name="Operating System",
                status="warn",
                summary=f"{report.os_name or 'Unknown Linux'} (session={report.session_type})",
                hint="This toolkit is tuned for Ubuntu 24.04/26.04 LTS.",
            )
        )

    # 2. GPU & Vulkan
    vulkan_ok = shutil.which("vulkaninfo") is not None
    if report.gpus:
        gpu_summary = "; ".join(report.gpus)
        if report.nvidia_driver:
            gpu_summary += f" | NVIDIA: {report.nvidia_driver}"
        checks.append(
            CheckResult(
                name="Graphics & Vulkan",
                status="ok" if vulkan_ok else "warn",
                summary=gpu_summary,
                hint="" if vulkan_ok else "Install vulkan-tools to verify Vulkan/DXVK support.",
            )
        )
    else:
        checks.append(
            CheckResult(
                name="Graphics & Vulkan",
                status="warn",
                summary="Could not enumerate GPUs via lspci",
            )
        )

    # 3. umu-launcher
    if umu:
        checks.append(CheckResult(name="umu-launcher", status="ok", summary=f"Found: {umu}"))
    else:
        checks.append(
            CheckResult(
                name="umu-launcher",
                status="fail",
                summary="umu-run not found",
                hint="Run `tiktok-live-studio-ubuntu runtime install-umu` to install umu-launcher.",
            )
        )

    # 4. GE-Proton 11+
    if protons:
        top = protons[0]
        major = extract_proton_major(top.name)
        if major is not None and major >= 11:
            checks.append(
                CheckResult(
                    name="GE-Proton Runtime",
                    status="ok",
                    summary=f"Found compatible runtime: {top.name} ({top})",
                )
            )
        else:
            checks.append(
                CheckResult(
                    name="GE-Proton Runtime",
                    status="warn",
                    summary=f"Found {top.name}, but GE-Proton 11+ (Wine >= 10.15) is recommended",
                    hint="Run `tiktok-live-studio-ubuntu runtime install-proton` to fetch latest GE-Proton11+.",
                )
            )
    else:
        checks.append(
            CheckResult(
                name="GE-Proton Runtime",
                status="fail",
                summary="No GE-Proton installation found",
                hint="Run `tiktok-live-studio-ubuntu runtime install-proton` to download GE-Proton.",
            )
        )

    # 5. PipeWire & Audio
    if report.pipewire_running:
        checks.append(
            CheckResult(
                name="PipeWire Audio",
                status="ok",
                summary="PipeWire audio server is running",
            )
        )
    else:
        checks.append(
            CheckResult(
                name="PipeWire Audio",
                status="warn",
                summary="PipeWire not detected via pw-cli/pactl",
                hint="Ensure PipeWire & pipewire-pulse are active for audio routing.",
            )
        )

    # 6. mmdevapi audio topology override
    prefix = cfg.effective_prefix(paths)
    mmdevapi_target = prefix / "drive_c" / "windows" / "system32" / "mmdevapi.dll"
    mmdevapi_marker = prefix / ".ttls_mmdevapi_patched"
    if mmdevapi_marker.exists() and mmdevapi_target.exists():
        checks.append(
            CheckResult(
                name="Audio Topology Fix (mmdevapi)",
                status="ok",
                summary=f"Patched mmdevapi.dll active in prefix ({mmdevapi_target})",
            )
        )
    elif cfg.mmdevapi_dll_path and Path(cfg.mmdevapi_dll_path).expanduser().exists():
        checks.append(
            CheckResult(
                name="Audio Topology Fix (mmdevapi)",
                status="ok",
                summary=f"Configured mmdevapi.dll override: {cfg.mmdevapi_dll_path}",
            )
        )
    else:
        checks.append(
            CheckResult(
                name="Audio Topology Fix (mmdevapi)",
                status="warn",
                summary="No patched mmdevapi.dll configured yet (TikTok MediaSDK may show 'No audio found')",
                hint="Run `tiktok-live-studio-ubuntu audio auto-install-mmdevapi` (or click Auto-Setup Everything in the GUI).",
            )
        )

    # 6b. Native Wayland Display Capture hook (winex11.so)
    winex11_path = (
        Path(cfg.winex11_so_path).expanduser()
        if cfg.winex11_so_path
        else paths.overrides_dir / "winex11.so"
    )
    if winex11_path.is_file():
        checks.append(
            CheckResult(
                name="Display Capture Hook (winex11.so)",
                status="ok",
                summary=f"Patched winex11.so ready ({winex11_path}) for native TikTok Display Capture on Wayland",
            )
        )
    else:
        checks.append(
            CheckResult(
                name="Display Capture Hook (winex11.so)",
                status="warn",
                summary="Patched winex11.so not downloaded yet (TikTok Display Capture will be black on Wayland)",
                hint="Run `tiktok-live-studio-ubuntu capture install-winex11` (or click Auto-Setup Everything in the GUI).",
            )
        )

    # 7. Wayland Capture Bridge (GStreamer + D-Bus + v4l2loopback)
    missing_gst = [k for k, ok in report.gstreamer_plugins.items() if not ok]
    dbus_gi_ok = True
    try:
        import gi  # type: ignore  # noqa: F401
        import dbus  # type: ignore  # noqa: F401
    except ImportError:
        dbus_gi_ok = False

    if not missing_gst and dbus_gi_ok:
        checks.append(
            CheckResult(
                name="Wayland ScreenCast Pipeline",
                status="ok",
                summary="GStreamer (pipewiresrc/v4l2sink) + python3-gi + python3-dbus ready",
            )
        )
    else:
        issues = []
        if missing_gst:
            issues.append(f"missing GStreamer elements: {', '.join(missing_gst)}")
        if not dbus_gi_ok:
            issues.append("missing python3-gi or python3-dbus")
        checks.append(
            CheckResult(
                name="Wayland ScreenCast Pipeline",
                status="warn",
                summary="; ".join(issues),
                hint="Run `sudo ./scripts/install_ubuntu_deps.sh` to install GStreamer and portal deps.",
            )
        )

    # 8. v4l2loopback virtual camera
    if report.v4l2loopback_loaded:
        v4l_labels = ", ".join(f"{d['device']} ({d['label']})" for d in report.v4l2_devices)
        checks.append(
            CheckResult(
                name="Virtual Camera (v4l2loopback)",
                status="ok",
                summary=f"v4l2loopback loaded. Devices: {v4l_labels or 'none'}",
            )
        )
    else:
        checks.append(
            CheckResult(
                name="Virtual Camera (v4l2loopback)",
                status="warn",
                summary="v4l2loopback kernel module not loaded",
                hint="Install `v4l2loopback-dkms` and run `tiktok-live-studio-ubuntu capture setup-v4l2`.",
            )
        )

    # 6c. Go LIVE Crypto Fix (Wine CNG RC4 bcrypt.dll)
    from .bcrypt_fix import bcrypt_rc4_status
    from .mfh264_fix import mfh264enc_status

    bc_st = bcrypt_rc4_status(paths, cfg)
    if bc_st["active"]:
        checks.append(
            CheckResult(
                name="Go LIVE Crypto Fix (bcrypt RC4)",
                status="ok",
                summary=f"Wine CNG RC4 bcrypt.dll proxy active in prefix ({bc_st['target_path']})",
            )
        )
    else:
        checks.append(
            CheckResult(
                name="Go LIVE Crypto Fix (bcrypt RC4)",
                status="warn",
                summary="Wine CNG RC4 fix not yet applied to prefix (auto-applies on launch; prevents >=1.41.2 Go LIVE crash)",
                hint="Run `tiktok-live-studio-ubuntu runtime install-bcrypt` or click Launch Studio.",
            )
        )

    # 6d. Video Encoder MFT Fix (OpenH264 mfh264enc.dll for h264_mf)
    mf_st = mfh264enc_status(paths, cfg)
    if mf_st["active"]:
        checks.append(
            CheckResult(
                name="Video Encoder Fix (mfh264enc / H.264 MFT)",
                status="ok",
                summary=f"OpenH264-backed mfh264enc.dll active in prefix ({mf_st['target_path']})",
            )
        )
    else:
        checks.append(
            CheckResult(
                name="Video Encoder Fix (mfh264enc / H.264 MFT)",
                status="warn",
                summary="OpenH264 mfh264enc.dll not yet applied to prefix (auto-applies on launch; fixes 'Codec not available' error)",
                hint="Run `tiktok-live-studio-ubuntu runtime install-mfh264` or click Launch Studio.",
            )
        )

    # 9. TikTok LIVE Studio installation status
    from .config import GOLIVE_COMPAT_VERSION
    from .installer import (
        detect_installed_version,
        find_studio_executable,
        find_version_executable,
        is_golive_broken_version,
    )

    compat_exe = find_version_executable(prefix, GOLIVE_COMPAT_VERSION)
    exe = compat_exe if (cfg.pin_golive_compatible_version and compat_exe) else find_studio_executable(prefix)
    installed_ver = detect_installed_version(prefix, paths)
    if exe:
        if installed_ver and is_golive_broken_version(installed_ver) and not bc_st["active"] and not cfg.auto_install_bcrypt_rc4:
            checks.append(
                CheckResult(
                    name="TikTok LIVE Studio App",
                    status="warn",
                    summary=f"v{installed_ver} installed without Wine CNG RC4 fix (Go LIVE will crash in metasecml.dll)",
                    hint="Enable Wine RC4 Crypto Fix or run `tiktok-live-studio-ubuntu runtime install-bcrypt`.",
                )
            )
        else:
            checks.append(
                CheckResult(
                    name="TikTok LIVE Studio App",
                    status="ok",
                    summary=f"v{installed_ver or 'unknown'} at {exe}",
                )
            )
    else:
        checks.append(
            CheckResult(
                name="TikTok LIVE Studio App",
                status="warn",
                summary=f"Not installed yet in prefix {prefix}",
                hint="Run `tiktok-live-studio-ubuntu install` to download and silently install.",
            )
        )

    report.checks = checks
    return report
