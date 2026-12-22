"""One-command automatic setup & self-configuration engine for Ubuntu."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

from . import __app_name__
from .audio_bridge import download_and_install_mmdevapi, sync_mmdevapi_override
from .bcrypt_fix import install_bcrypt_rc4_override
from .mfh264_fix import install_mfh264enc_override
from .capture_bridge import find_virtual_camera_device
from .config import GOLIVE_COMPAT_VERSION, WINEX11_MATCHED_PROTON_TAG, AppConfig, AppPaths, save_config
from .display_capture_shm import (
    download_and_install_winex11,
    find_winex11_matched_proton,
    prepare_patched_proton,
)
from .installer import (
    apply_golive_version_pin,
    detect_installed_version,
    download_official_installer,
    fetch_latest_release,
    find_studio_executable,
    find_version_executable,
    get_golive_compatible_release,
    is_newer_version,
    run_silent_install,
)
from .runtime import (
    discover_umu_run,
    install_ge_proton,
    install_umu_zipapp,
    select_proton,
)


def find_ubuntu_deps_script() -> Path | None:
    candidates = [
        Path(__file__).resolve().parent.parent / "scripts" / "install_ubuntu_deps.sh",
        Path(f"/usr/share/{__app_name__}/scripts/install_ubuntu_deps.sh"),
    ]
    for path in candidates:
        if path.is_file():
            return path
    return None


def install_system_deps_elevated() -> bool:
    """Invoke install_ubuntu_deps.sh via pkexec (graphical) or sudo (terminal) when needed."""
    script = find_ubuntu_deps_script()
    if not script:
        raise FileNotFoundError("Could not locate install_ubuntu_deps.sh helper script.")

    if shutil.which("pkexec"):
        cmd = ["pkexec", "bash", str(script)]
    elif shutil.which("sudo"):
        cmd = ["sudo", "bash", str(script)]
    else:
        raise RuntimeError("Neither pkexec nor sudo is available to install Ubuntu system packages.")

    print(f"[deps] Running elevated Ubuntu dependency setup: {' '.join(cmd)}")
    proc = subprocess.run(cmd, check=False)
    return proc.returncode == 0


def run_full_auto_setup(
    paths: AppPaths,
    cfg: AppConfig,
    *,
    proton_tag: str | None = None,
    skip_download: bool = False,
    skip_install: bool = False,
    skip_mmdevapi: bool = False,
    install_sys_deps: bool = False,
) -> dict[str, Any]:
    """Download and configure every component needed to run TikTok LIVE Studio on Ubuntu."""
    paths.ensure_dirs()
    summary: dict[str, Any] = {}

    # 1. Optional Ubuntu system packages & v4l2loopback kernel module
    vcam = find_virtual_camera_device(cfg.capture_device, cfg.capture_label)
    if install_sys_deps and not vcam:
        print("[1/5] Installing Ubuntu system dependencies & v4l2loopback...")
        ok = install_system_deps_elevated()
        summary["system_deps_installed"] = ok
        vcam = find_virtual_camera_device(cfg.capture_device, cfg.capture_label)
    else:
        print(f"[1/5] Virtual camera check: {vcam or 'not active yet (enable via install_ubuntu_deps.sh)'}")
    summary["virtual_camera"] = vcam or ""

    # 2. Ensure umu-launcher
    umu = discover_umu_run(paths, cfg)
    if umu:
        print(f"[2/5] umu-launcher ready: {umu}")
    elif skip_download:
        print("[2/5] umu-launcher missing (--skip-download set)")
    else:
        print("[2/5] Downloading portable umu-launcher zipapp...")
        umu = install_umu_zipapp(paths)
        cfg.umu_run_path = str(umu)
        save_config(paths, cfg)
        print(f"      Installed umu-run -> {umu}")
    summary["umu_run"] = str(umu) if umu else ""

    # 3. Ensure GE-Proton (prefer ABI-matched GE-Proton11-11 when Display Capture winex11.so is enabled)
    if cfg.auto_install_winex11 and not proton_tag:
        proton = find_winex11_matched_proton(paths, cfg)
        if proton:
            print(f"[3/6] ABI-matched GE-Proton ready for Display Capture: {proton.name} ({proton})")
        elif skip_download:
            proton = select_proton(paths, cfg)
            print(f"[3/6] {WINEX11_MATCHED_PROTON_TAG} missing (--skip-download set); fallback: {proton}")
        else:
            print(f"[3/6] Downloading ABI-matched {WINEX11_MATCHED_PROTON_TAG} (required by patched winex11.so)...")
            proton = install_ge_proton(paths, tag=WINEX11_MATCHED_PROTON_TAG)
            cfg.proton_path = str(proton)
            save_config(paths, cfg)
            print(f"      Installed {proton.name} -> {proton}")
    else:
        proton = select_proton(paths, cfg)
        if proton:
            print(f"[3/6] GE-Proton ready: {proton.name} ({proton})")
        elif skip_download:
            print("[3/6] GE-Proton missing (--skip-download set)")
        else:
            print("[3/6] Downloading & verifying GE-Proton...")
            proton = install_ge_proton(paths, tag=proton_tag)
            cfg.proton_path = str(proton)
            save_config(paths, cfg)
            print(f"      Installed GE-Proton -> {proton}")
    summary["proton"] = str(proton) if proton else ""

    # 4. Ensure TikTok LIVE Studio is installed (prefer Go LIVE-compatible v1.40.2 when pinned)
    prefix = cfg.effective_prefix(paths)
    exe = (
        find_version_executable(prefix, GOLIVE_COMPAT_VERSION)
        if cfg.pin_golive_compatible_version
        else find_studio_executable(prefix)
    )
    cur_ver = detect_installed_version(prefix, paths)
    if skip_install:
        print(f"[4/6] Skipping TikTok LIVE Studio install (--skip-install). Current: {cur_ver or 'none'}")
    elif cfg.pin_golive_compatible_version:
        if exe is None:
            print(
                f"[4/6] Downloading & silently installing Go LIVE-compatible official TikTok LIVE Studio v{GOLIVE_COMPAT_VERSION}..."
            )
            release = get_golive_compatible_release()
            installer = download_official_installer(paths, release)
            exe = run_silent_install(paths, cfg, installer, version=release.version)
        else:
            print(f"[4/6] Go LIVE-compatible TikTok LIVE Studio v{GOLIVE_COMPAT_VERSION} ready: {exe}")
        apply_golive_version_pin(prefix, GOLIVE_COMPAT_VERSION)
        cur_ver = GOLIVE_COMPAT_VERSION
    elif exe is None:
        print("[4/6] Downloading & silently installing official TikTok LIVE Studio...")
        release = fetch_latest_release()
        installer = download_official_installer(paths, release)
        exe = run_silent_install(paths, cfg, installer, version=release.version)
        cur_ver = detect_installed_version(prefix, paths) or release.version
        print(f"      Installed TikTok LIVE Studio v{cur_ver} -> {exe}")
    else:
        print(f"[4/6] TikTok LIVE Studio already installed (v{cur_ver or 'unknown'}): {exe}")
        try:
            release = fetch_latest_release(timeout=8.0)
            if cur_ver and is_newer_version(release.version, cur_ver):
                print(f"      Newer version v{release.version} available; updating silently...")
                installer = download_official_installer(paths, release)
                exe = run_silent_install(paths, cfg, installer, version=release.version)
                cur_ver = detect_installed_version(prefix, paths) or release.version
        except Exception as exc:
            print(f"      Update check skipped ({exc}).")
    summary["app_executable"] = str(exe) if exe else ""
    summary["app_version"] = cur_ver

    # 5. Automatically download & install patched mmdevapi.dll (Audio) + winex11.so (Display Capture)
    if skip_mmdevapi:
        print("[5/6] Skipping mmdevapi.dll download (--skip-mmdevapi set).")
    else:
        mm_marker = prefix / ".ttls_mmdevapi_patched"
        mm_target = prefix / "drive_c" / "windows" / "system32" / "mmdevapi.dll"
        if mm_marker.exists() and mm_target.exists():
            print(f"[5/6] Patched mmdevapi.dll already active in prefix: {mm_target}")
            summary["mmdevapi"] = str(mm_target)
        elif cfg.mmdevapi_dll_path and Path(cfg.mmdevapi_dll_path).expanduser().is_file():
            sync_mmdevapi_override(paths, cfg)
            print(f"[5/6] Synced configured mmdevapi.dll into prefix: {mm_target}")
            summary["mmdevapi"] = str(mm_target)
        elif not skip_download:
            target = download_and_install_mmdevapi(paths, cfg)
            print(f"[5/6] Downloaded & installed patched mmdevapi.dll -> {target}")
            summary["mmdevapi"] = str(target)
        else:
            print("[5/6] mmdevapi.dll not configured (--skip-download set).")

    # 6. Automatically download & configure patched winex11.so for native Wayland Display Capture
    winex11_path = Path(cfg.winex11_so_path).expanduser() if cfg.winex11_so_path else paths.overrides_dir / "winex11.so"
    if winex11_path.is_file():
        print(f"[6/6] Patched winex11.so ready: {winex11_path}")
        summary["winex11"] = str(winex11_path)
    elif not skip_download:
        winex11_path = download_and_install_winex11(paths, cfg)
        print(f"[6/6] Downloaded & installed patched winex11.so -> {winex11_path}")
        summary["winex11"] = str(winex11_path)
    else:
        print("[6/6] winex11.so not configured (--skip-download set).")

    if proton and winex11_path.is_file():
        matched = find_winex11_matched_proton(paths, cfg)
        if matched:
            overlay = prepare_patched_proton(paths, matched, winex11_path)
            print(f"      Prepared ABI-matched Proton Display Capture overlay -> {overlay}")
            summary["patched_proton"] = str(overlay)
        else:
            print(f"      Skipping winex11.so overlay ({WINEX11_MATCHED_PROTON_TAG} not installed).")

    # 7. Install Wine CNG RC4 bcrypt.dll fix (prevents Go LIVE metasecml.dll crash on >= 1.41.2)
    if cfg.auto_install_bcrypt_rc4 and proton:
        try:
            bc_target = install_bcrypt_rc4_override(paths, cfg, proton_path=proton)
            print(f"[7/8] Installed Wine CNG RC4 fix (bcrypt.dll) -> {bc_target}")
            summary["bcrypt_rc4"] = str(bc_target)
        except Exception as exc:
            print(f"[7/8] Warning: could not install bcrypt.dll RC4 fix ({exc}).")

    # 8. Install OpenH264-backed mfh264enc.dll fix (prevents h264_mf 'Codec not available' error on Go LIVE)
    if cfg.auto_install_mfh264enc:
        try:
            mf_target = install_mfh264enc_override(paths, cfg)
            print(f"[8/8] Installed Media Foundation H.264 encoder MFT (mfh264enc.dll) -> {mf_target}")
            summary["mfh264enc"] = str(mf_target)
        except Exception as exc:
            print(f"[8/8] Warning: could not install mfh264enc.dll fix ({exc}).")

    save_config(paths, cfg)
    return summary
