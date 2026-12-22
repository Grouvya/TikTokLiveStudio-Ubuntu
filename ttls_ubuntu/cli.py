"""Command-line interface for TikTok LIVE Studio Ubuntu compatibility layer."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from . import __app_name__, __version__
from .audio_bridge import (
    audio_status,
    download_and_install_mmdevapi,
    install_mmdevapi_override,
    remove_mmdevapi_override,
    setup_audio_mix,
    teardown_audio_mix,
)
from .bcrypt_fix import (
    bcrypt_rc4_status,
    install_bcrypt_rc4_override,
    remove_bcrypt_rc4_override,
)
from .mfh264_fix import (
    install_mfh264enc_override,
    mfh264enc_status,
    remove_mfh264enc_override,
)
from .capture_bridge import (
    CaptureOptions,
    find_virtual_camera_device,
    read_capture_status,
    run_capture_foreground,
    run_standby_foreground,
    setup_v4l2loopback_commands,
    spawn_capture_background,
    spawn_standby_background,
    stop_capture_bridge,
)
from .config import GOLIVE_COMPAT_VERSION, AppConfig, AppPaths, load_config, save_config
from .desktop_integration import (
    desktop_shortcut_status,
    install_desktop_shortcut,
    remove_desktop_shortcut,
)
from .display_capture_shm import (
    download_and_install_winex11,
    read_display_daemon_status,
    request_display_capture_switch,
    run_display_capture_daemon,
    spawn_display_daemon_background,
    stop_display_daemon,
)
from .installer import (
    apply_golive_version_pin,
    detect_installed_version,
    download_official_installer,
    fetch_latest_release,
    find_studio_executable,
    get_golive_compatible_release,
    is_newer_version,
    read_installed_meta,
    release_golive_version_pin,
    run_silent_install,
)
from .launcher import inspect_app_debug_summary, launch_studio
from .runtime import (
    build_proton_env,
    discover_proton_installations,
    discover_umu_run,
    install_ge_proton,
    install_umu_zipapp,
    select_proton,
)
from .setup_manager import run_full_auto_setup
from .system_probe import run_doctor

STATUS_BADGE = {"ok": "[ OK ]", "warn": "[WARN]", "fail": "[FAIL]"}


def _print_json(data: Any) -> None:
    print(json.dumps(data, indent=2, sort_keys=True))


def cmd_debug(args: argparse.Namespace, paths: AppPaths, cfg: AppConfig) -> int:
    summary = inspect_app_debug_summary(paths, cfg)
    if args.json:
        _print_json(summary)
        return 0
    print(f"TikTok LIVE Studio App Debugger (installed: v{summary.get('installed_version') or 'unknown'})")
    print("=" * 74)
    print(f"Internal logs : {summary.get('roaming_logs_dir')}")
    print(f"Cameras seen  : {summary.get('detected_cameras') or 'none'}")
    if summary.get("webgpu_adapter"):
        print(f"WebGPU        : {summary.get('webgpu_adapter')}")
    if summary.get("latest_crash"):
        lc = summary["latest_crash"]
        if isinstance(lc, dict):
            fault = (
                f"{lc.get('fault_module')}+{lc.get('fault_offset')}"
                if lc.get("fault_module")
                else lc.get("exception_address")
            )
            print(f"Latest crash  : {lc.get('dump_file')} ({lc.get('exception_code')} at {fault})")
    print("-" * 74)
    has_fail = False
    for finding in summary.get("findings", []):  # type: ignore[union-attr]
        sev = str(finding.get("severity", "info"))
        if sev == "fail":
            has_fail = True
        badge = STATUS_BADGE.get(sev, "[INFO]")
        print(f"{badge} {finding.get('area')}: {finding.get('detail')}")
        if finding.get("fix"):
            print(f"       -> {finding.get('fix')}")
    print("=" * 74)
    return 1 if has_fail else 0


def cmd_doctor(args: argparse.Namespace, paths: AppPaths, cfg: AppConfig) -> int:
    report = run_doctor(paths, cfg)
    if args.json:
        _print_json(report.to_dict())
        return 0 if all(c.status != "fail" for c in report.checks) else 1

    print(f"TikTok LIVE Studio Ubuntu Compatibility Layer v{__version__} — System Doctor")
    print("=" * 74)
    has_fail = False
    for check in report.checks:
        if check.status == "fail":
            has_fail = True
        badge = STATUS_BADGE.get(check.status, "[INFO]")
        print(f"{badge} {check.name}: {check.summary}")
        if check.hint:
            print(f"       -> {check.hint}")
    print("=" * 74)
    if has_fail:
        print("One or more required components are missing. Run `setup` or follow hints above.")
        return 1
    print("Core runtime checks passed.")
    return 0


def cmd_setup(args: argparse.Namespace, paths: AppPaths, cfg: AppConfig) -> int:
    print(f"Auto-configuring TikTok LIVE Studio Ubuntu Compatibility Layer v{__version__}...")
    run_full_auto_setup(
        paths,
        cfg,
        proton_tag=args.proton_tag,
        skip_download=args.skip_download,
        skip_install=args.skip_install,
        skip_mmdevapi=args.skip_mmdevapi,
        install_sys_deps=args.install_system_deps,
    )
    print("\nAll components configured! Launch anytime with: tiktok-live-studio-ubuntu gui  (or launch)")
    return 0


def cmd_install(args: argparse.Namespace, paths: AppPaths, cfg: AppConfig) -> int:
    use_compat = bool(getattr(args, "compat", False)) or (
        not args.exe and not getattr(args, "latest", False) and cfg.pin_golive_compatible_version
    )
    if args.exe:
        installer = Path(args.exe).expanduser().resolve()
        if not installer.is_file():
            print(f"Error: Installer not found: {installer}", file=sys.stderr)
            return 1
        version = args.version or "local-exe"
    elif use_compat:
        release = get_golive_compatible_release()
        print(f"Official Go LIVE-compatible release: v{release.version} (md5={release.md5})")
        if args.dry_run:
            _print_json(release.to_dict())
            return 0
        installer = download_official_installer(paths, release)
        version = release.version
    else:
        release = fetch_latest_release()
        print(f"Latest official Windows release: v{release.version} (md5={release.md5})")
        if args.dry_run:
            _print_json(release.to_dict())
            return 0
        installer = download_official_installer(paths, release)
        version = release.version

    exe = run_silent_install(paths, cfg, installer, version=version)
    prefix = cfg.effective_prefix(paths)
    if use_compat:
        apply_golive_version_pin(prefix, GOLIVE_COMPAT_VERSION)
        if not cfg.pin_golive_compatible_version:
            cfg.pin_golive_compatible_version = True
            save_config(paths, cfg)
    elif getattr(args, "latest", False):
        release_golive_version_pin(prefix)
    print(f"Installed successfully: {exe or '(check prefix drive_c)'}")
    return 0


def cmd_update(args: argparse.Namespace, paths: AppPaths, cfg: AppConfig) -> int:
    prefix = cfg.effective_prefix(paths)
    current = detect_installed_version(prefix, paths) or "none"
    if cfg.pin_golive_compatible_version and not args.force:
        print(
            f"Go LIVE compatibility pin is active (pinned to official v{GOLIVE_COMPAT_VERSION}; installed: {current})."
        )
        print(
            "TikTok LIVE Studio >= 1.41.2 hits an upstream metasecml.dll crash on Go LIVE under Wine.\n"
            "Run `tiktok-live-studio-ubuntu install --compat` to install/re-pin v1.40.2, or pass `--force` to override."
        )
        return 0
    release = fetch_latest_release()
    print(f"Installed version: {current}")
    print(f"Upstream version : {release.version}")
    if current != "none" and not is_newer_version(release.version, current) and not args.force:
        print("Installed build is already up to date (or newer via in-app update).")
        return 0
    if args.check_only:
        return 2
    installer = download_official_installer(paths, release)
    exe = run_silent_install(paths, cfg, installer, version=release.version)
    print(f"Updated to {release.version}: {exe}")
    return 0


def cmd_launch(args: argparse.Namespace, paths: AppPaths, cfg: AppConfig) -> int:
    return launch_studio(
        paths,
        cfg,
        check_updates=not args.no_update_check,
        software_gl=True if args.software_gl else None,
        with_capture=args.with_capture,
        with_audio_mix=args.with_audio_mix,
        extra_args=args.app_args,
    )


def cmd_capture(args: argparse.Namespace, paths: AppPaths, cfg: AppConfig) -> int:
    sub = args.capture_cmd
    if sub == "status":
        status = read_capture_status(paths, cfg)
        shm_status = read_display_daemon_status(paths, cfg)
        combined = {"display_shm": shm_status, "v4l2": status}
        if args.json:
            _print_json(combined)
        else:
            st = shm_status.get("state") or {}
            print(f"Native Display Capture : running={shm_status['running']} (pid={shm_status['pid']})")
            print(f"  winex11.so patched   : {shm_status['winex11_installed']} ({shm_status['winex11_path'] or 'not installed'})")
            if st:
                print(
                    f"  mode={st.get('mode')} streaming={st.get('streaming')} "
                    f"{st.get('width', 0)}x{st.get('height', 0)} frames={st.get('frames', 0)}"
                )
            print(f"v4l2loopback loaded    : {status['v4l2loopback_loaded']} (bridge running={status['running']})")
            for dev in status["v4l2_devices"]:
                print(f"  - {dev['device']}: {dev['label']}")
        return 0

    if sub == "install-winex11":
        target = download_and_install_winex11(paths, cfg)
        print(f"Downloaded & validated patched winex11.so -> {target}")
        return 0

    if sub == "daemon":
        if args.foreground:
            return run_display_capture_daemon(
                paths,
                cfg,
                pick_immediately=args.pick_now,
                include_cursor=not args.no_cursor,
            )
        proc = spawn_display_daemon_background(paths, pick_immediately=args.pick_now)
        print(f"Started Wayland SHM Display Capture daemon (pid={proc.pid}).")
        return 0

    if sub == "setup-v4l2":
        cmds = setup_v4l2loopback_commands(args.device or cfg.capture_device, cfg.capture_label)
        print("Run these commands to enable persistent v4l2loopback on Ubuntu:")
        for c in cmds:
            print(f"  {c}")
        if args.apply:
            for c in cmds:
                rc = subprocess.run(["bash", "-lc", c], check=False).returncode
                if rc != 0:
                    return rc
        return 0

    if sub == "stop":
        stopped_shm = stop_display_daemon(paths)
        stopped_v4l = stop_capture_bridge(paths)
        if stopped_shm or stopped_v4l:
            print("Stopped Wayland capture bridge(s).")
        else:
            print("Capture bridge was not running.")
        return 0

    if sub == "standby":
        stop_capture_bridge(paths)
        width = 1080 if args.portrait else (args.width or cfg.capture_width)
        height = 1920 if args.portrait else (args.height or cfg.capture_height)
        device = args.device or find_virtual_camera_device(cfg.capture_device, cfg.capture_label) or cfg.capture_device
        opts = CaptureOptions(device=device, width=width, height=height, fps=2)
        if args.foreground:
            return run_standby_foreground(paths, opts)
        proc = spawn_standby_background(paths, opts)
        print(f"Started standby feed (pid={proc.pid}) -> {opts.device} ({opts.width}x{opts.height}).")
        return 0

    if sub in ("start", "switch"):
        if args.v4l2:
            stop_capture_bridge(paths)
            width = 1080 if args.portrait else (args.width or cfg.capture_width)
            height = 1920 if args.portrait else (args.height or cfg.capture_height)
            device = args.device or find_virtual_camera_device(cfg.capture_device, cfg.capture_label) or cfg.capture_device
            opts = CaptureOptions(
                device=device,
                width=width,
                height=height,
                fps=args.fps or cfg.capture_fps,
                include_cursor=not args.no_cursor,
            )
            if args.foreground:
                return run_capture_foreground(paths, opts)
            proc = spawn_capture_background(paths, opts)
            print(
                f"Started v4l2loopback Wayland bridge (pid={proc.pid}) -> {opts.device} "
                f"({opts.width}x{opts.height}@{opts.fps}fps)."
            )
            return 0

        # Default: native TikTok Display Capture SHM bridge (winex11.so + Wayland ScreenCast Portal)
        shm_st = read_display_daemon_status(paths, cfg)
        if args.foreground:
            stop_display_daemon(paths)
            return run_display_capture_daemon(
                paths,
                cfg,
                pick_immediately=True,
                include_cursor=not args.no_cursor,
            )
        if shm_st["running"]:
            request_display_capture_switch(paths)
            print("Triggered Ubuntu Wayland screen/window picker for TikTok Display Capture.")
        else:
            proc = spawn_display_daemon_background(paths, pick_immediately=True)
            print(f"Started native Display Capture daemon (pid={proc.pid}) and opened Wayland picker.")
        return 0

    return 1


def cmd_audio(args: argparse.Namespace, paths: AppPaths, cfg: AppConfig) -> int:
    sub = args.audio_cmd
    if sub == "status":
        st = audio_status(paths, cfg)
        if args.json:
            _print_json(st)
        else:
            print(f"Audio Server           : {st['audio_server']}")
            print(f"Default Sink           : {st['default_sink']}")
            print(f"Default Source         : {st['default_source']}")
            print(f"Virtual Mix Active     : {st['virtual_mix_active']}")
            print(f"mmdevapi Override Set  : {st['mmdevapi_override_configured']}")
            print(f"mmdevapi Applied       : {st['mmdevapi_applied_in_prefix']}")
            if st["mmdevapi_dll_path"]:
                print(f"mmdevapi DLL Path      : {st['mmdevapi_dll_path']}")
        return 0

    if sub == "setup-mix":
        state = setup_audio_mix(paths, cfg, include_mic_loopback=not args.no_mic_loopback)
        print("PipeWire virtual audio mix created:")
        print(f"  Sink   : {state['sink_name']} (route desktop/game audio here in Ubuntu Sound/qpwgraph)")
        print(f"  Source : {state['source_name']} (select 'TikTok_Studio_Virtual_Mic' in TikTok LIVE Studio)")
        return 0

    if sub == "teardown-mix":
        unloaded = teardown_audio_mix(paths)
        print(f"Unloaded {len(unloaded)} PipeWire virtual mix module(s).")
        return 0

    if sub == "install-mmdevapi":
        target = install_mmdevapi_override(paths, cfg, Path(args.dll))
        print(f"Installed patched mmdevapi.dll -> {target}")
        return 0

    if sub == "auto-install-mmdevapi":
        target = download_and_install_mmdevapi(paths, cfg)
        print(f"Downloaded & installed patched mmdevapi.dll -> {target}")
        return 0

    if sub == "remove-mmdevapi":
        removed = remove_mmdevapi_override(paths, cfg)
        print("Restored original mmdevapi.dll." if removed else "No mmdevapi override was active.")
        return 0

    return 1


def cmd_runtime(args: argparse.Namespace, paths: AppPaths, cfg: AppConfig) -> int:
    sub = args.runtime_cmd
    if sub == "status":
        umu = discover_umu_run(paths, cfg)
        protons = discover_proton_installations(paths, cfg)
        data = {
            "umu_run": str(umu) if umu else "",
            "selected_proton": str(select_proton(paths, cfg) or ""),
            "discovered_protons": [str(p) for p in protons],
        }
        if args.json:
            _print_json(data)
        else:
            print(f"umu-run          : {data['umu_run'] or 'not found'}")
            print(f"Selected Proton  : {data['selected_proton'] or 'not found'}")
            for p in protons:
                print(f"  - {p}")
        return 0

    if sub == "install-umu":
        target = install_umu_zipapp(paths)
        cfg.umu_run_path = str(target)
        save_config(paths, cfg)
        print(f"Installed portable umu-run -> {target}")
        return 0

    if sub == "install-proton":
        target = install_ge_proton(paths, tag=args.tag)
        cfg.proton_path = str(target)
        save_config(paths, cfg)
        print(f"Installed GE-Proton -> {target}")
        return 0

    if sub == "install-bcrypt":
        proton = select_proton(paths, cfg)
        target = install_bcrypt_rc4_override(paths, cfg, proton_path=proton)
        print(f"Installed Wine CNG RC4 fix (bcrypt.dll) -> {target}")
        return 0

    if sub == "remove-bcrypt":
        removed = remove_bcrypt_rc4_override(paths, cfg)
        print("Restored original Wine bcrypt.dll." if removed else "No bcrypt RC4 fix was active.")
        return 0

    if sub == "install-mfh264":
        target = install_mfh264enc_override(paths, cfg)
        print(f"Installed OpenH264 Media Foundation H.264 encoder MFT (mfh264enc.dll) -> {target}")
        return 0

    if sub == "remove-mfh264":
        removed = remove_mfh264enc_override(paths, cfg)
        print("Restored original Wine mfh264enc.dll." if removed else "No mfh264enc fix was active.")
        return 0

    return 1


def cmd_prefix(args: argparse.Namespace, paths: AppPaths, cfg: AppConfig) -> int:
    sub = args.prefix_cmd
    prefix = cfg.effective_prefix(paths)
    if sub == "status":
        exe = find_studio_executable(prefix)
        meta = read_installed_meta(paths)
        data = {
            "prefix": str(prefix),
            "exists": prefix.is_dir(),
            "executable": str(exe) if exe else "",
            "installed_meta": meta,
        }
        if args.json:
            _print_json(data)
        else:
            print(f"Prefix     : {data['prefix']} (exists={data['exists']})")
            print(f"Executable : {data['executable'] or 'not installed'}")
            if meta:
                print(f"Version    : {meta.get('version', 'unknown')}")
        return 0

    if sub == "reset":
        if not args.yes:
            print(f"Refusing to delete {prefix} without --yes.", file=sys.stderr)
            return 1
        if prefix.exists():
            shutil.rmtree(prefix)
        paths.installed_meta_file.unlink(missing_ok=True)
        print(f"Deleted prefix {prefix}.")
        return 0

    umu = discover_umu_run(paths, cfg)
    proton = select_proton(paths, cfg)
    if not umu or not proton:
        print("Error: umu-run and GE-Proton must be available first.", file=sys.stderr)
        return 1
    env = build_proton_env(paths, cfg, proton)

    if sub == "winecfg":
        return subprocess.run([str(umu), "winecfg"], env=env, check=False).returncode

    if sub == "winetricks":
        wt = shutil.which("winetricks")
        if not wt:
            print("Error: winetricks is not installed (sudo apt install winetricks).", file=sys.stderr)
            return 1
        return subprocess.run([wt, *args.verbs], env=env, check=False).returncode

    if sub == "shell":
        shell_cmd = args.command or ["bash"]
        return subprocess.run(shell_cmd, env=env, check=False).returncode

    return 1


def cmd_config(args: argparse.Namespace, paths: AppPaths, cfg: AppConfig) -> int:
    sub = args.config_cmd
    if sub == "show":
        _print_json(cfg.to_dict())
        return 0
    if sub == "reset":
        fresh = AppConfig(extra_env={})
        save_config(paths, fresh)
        print(f"Reset configuration at {paths.config_file}")
        return 0
    if sub == "set":
        key = args.key
        val_raw = args.value
        data = cfg.to_dict()
        if key not in data:
            print(f"Unknown config key '{key}'. Valid keys: {', '.join(sorted(data))}", file=sys.stderr)
            return 1
        cur = data[key]
        if isinstance(cur, bool):
            val: Any = val_raw.lower() in ("1", "true", "yes", "on")
        elif isinstance(cur, int):
            val = int(val_raw)
        elif isinstance(cur, dict):
            val = json.loads(val_raw)
        else:
            val = val_raw
        data[key] = val
        updated = AppConfig.from_dict(data)
        save_config(paths, updated)
        print(f"Updated {key} = {val!r}")
        return 0
    return 1


def cmd_desktop_icon(args: argparse.Namespace, _paths: AppPaths, _cfg: AppConfig) -> int:
    if args.status:
        st = desktop_shortcut_status()
        if args.json:
            _print_json(st)
        else:
            print(f"Desktop shortcut: {st['shortcut_path']} (exists={st['exists']})")
        return 0
    if args.remove:
        removed = remove_desktop_shortcut()
        print("Removed Desktop shortcut." if removed else "Desktop shortcut was not present.")
        return 0
    shortcut = install_desktop_shortcut()
    print(f"Created trusted Ubuntu Desktop icon -> {shortcut}")
    return 0


def cmd_gui(args: argparse.Namespace, _paths: AppPaths, _cfg: AppConfig) -> int:
    from .gui import launch_gui

    return launch_gui([sys.argv[0]])


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=__app_name__,
        description="Ubuntu 24.04/26.04 compatibility layer for TikTok LIVE Studio (GE-Proton + umu-launcher + Wayland/PipeWire bridges).",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")

    sub = parser.add_subparsers(dest="command", required=False)

    # gui
    p_gui = sub.add_parser("gui", help="Open the native Ubuntu GTK 4 + Libadwaita Control Center GUI")
    p_gui.set_defaults(func=cmd_gui)

    # desktop-icon
    p_di = sub.add_parser("desktop-icon", help="Create or remove the Ubuntu Desktop launcher icon")
    p_di.add_argument("--remove", action="store_true", help="Remove the Desktop icon")
    p_di.add_argument("--status", action="store_true", help="Show Desktop icon status")
    p_di.add_argument("--json", action="store_true", help="Output JSON (with --status)")
    p_di.set_defaults(func=cmd_desktop_icon)

    # doctor
    p_doc = sub.add_parser("doctor", help="Inspect Ubuntu system, GPU, Proton, umu, PipeWire, and v4l2 status")
    p_doc.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    p_doc.set_defaults(func=cmd_doctor)

    # debug
    p_dbg = sub.add_parser("debug", help="Analyze TikTok LIVE Studio internal logs for audio, camera, and GPU issues")
    p_dbg.add_argument("--json", action="store_true", help="Output machine-readable JSON")
    p_dbg.set_defaults(func=cmd_debug)

    # setup
    p_setup = sub.add_parser(
        "setup",
        help="One-command auto-setup: umu-run, GE-Proton, patched mmdevapi.dll, prefix, and TikTok LIVE Studio",
    )
    p_setup.add_argument("--proton-tag", help="Pin a specific GE-Proton release tag (e.g. GE-Proton11-19)")
    p_setup.add_argument("--skip-download", action="store_true", help="Do not download missing runtime/DLLs")
    p_setup.add_argument("--skip-install", action="store_true", help="Do not download/install TikTok LIVE Studio yet")
    p_setup.add_argument("--skip-mmdevapi", action="store_true", help="Do not auto-download patched mmdevapi.dll")
    p_setup.add_argument(
        "--install-system-deps",
        action="store_true",
        help="Also install missing Ubuntu packages & v4l2loopback via pkexec/sudo",
    )
    p_setup.set_defaults(func=cmd_setup)

    # install
    p_inst = sub.add_parser("install", help="Download and silently install TikTok LIVE Studio")
    p_inst.add_argument("--exe", help="Use an already downloaded Windows installer .exe")
    p_inst.add_argument("--version", help="Version label when installing from --exe")
    p_inst.add_argument(
        "--compat",
        action="store_true",
        help=f"Install & pin official Go LIVE-compatible v{GOLIVE_COMPAT_VERSION} (avoids >= 1.41.2 metasecml.dll crash)",
    )
    p_inst.add_argument(
        "--latest",
        action="store_true",
        help="Install latest CDN build instead of the pinned Go LIVE-compatible release",
    )
    p_inst.add_argument("--dry-run", action="store_true", help="Query release metadata without downloading")
    p_inst.set_defaults(func=cmd_install)

    # update
    p_upd = sub.add_parser("update", help="Check TikTok's update endpoint and silently apply updates")
    p_upd.add_argument("--check-only", action="store_true", help="Only check for updates (exit 2 if available)")
    p_upd.add_argument("--force", action="store_true", help="Re-install even if version matches")
    p_upd.set_defaults(func=cmd_update)

    # launch
    p_launch = sub.add_parser("launch", help="Launch TikTok LIVE Studio")
    p_launch.add_argument("--no-update-check", action="store_true", help="Skip startup update check")
    p_launch.add_argument("--software-gl", action="store_true", help="Force software OpenGL/WineD3D fallback")
    p_launch.add_argument("--with-capture", action="store_true", help="Also start the Wayland -> v4l2 capture bridge")
    p_launch.add_argument("--with-audio-mix", action="store_true", help="Also start the PipeWire virtual audio mix")
    p_launch.add_argument("app_args", nargs="*", help="Extra arguments forwarded to TikTok LIVE Studio")
    p_launch.set_defaults(func=cmd_launch)

    # capture
    p_cap = sub.add_parser("capture", help="Native Wayland Display Capture (winex11.so SHM) & v4l2loopback bridge")
    cap_sub = p_cap.add_subparsers(dest="capture_cmd", required=True)
    p_cap_st = cap_sub.add_parser("status", help="Show native Display Capture and virtual camera status")
    p_cap_st.add_argument("--json", action="store_true")
    cap_sub.add_parser("install-winex11", help="Auto-download & validate patched winex11.so for Wayland Display Capture")
    p_cap_dm = cap_sub.add_parser("daemon", help="Run the host-side Wayland SHM Display Capture daemon")
    p_cap_dm.add_argument("--pick-now", action="store_true", help="Open Wayland screen/window picker immediately")
    p_cap_dm.add_argument("--no-cursor", action="store_true", help="Hide mouse cursor in capture")
    p_cap_dm.add_argument("--foreground", action="store_true", help="Run in foreground")
    p_cap_v4l = cap_sub.add_parser("setup-v4l2", help="Show or apply persistent v4l2loopback kernel module setup")
    p_cap_v4l.add_argument("--device", help="Target v4l2 device (default /dev/video10)")
    p_cap_v4l.add_argument("--apply", action="store_true", help="Execute setup commands (requires sudo)")
    for action_name, help_text in (
        ("start", "Open Wayland screen/window picker for TikTok Display Capture (or --v4l2 virtual camera)"),
        ("switch", "Switch the live Wayland screen/window streamed to TikTok Display Capture"),
    ):
        p_act = cap_sub.add_parser(action_name, help=help_text)
        p_act.add_argument("--v4l2", action="store_true", help="Stream to v4l2loopback virtual camera instead of native Display Capture SHM")
        p_act.add_argument("--device", help="Target v4l2loopback device (for --v4l2)")
        p_act.add_argument("--width", type=int, help="Output width (for --v4l2)")
        p_act.add_argument("--height", type=int, help="Output height (for --v4l2)")
        p_act.add_argument("--fps", type=int, help="Output FPS (for --v4l2)")
        p_act.add_argument("--portrait", action="store_true", help="Use 1080x1920 vertical 9:16 framing (for --v4l2)")
        p_act.add_argument("--no-cursor", action="store_true", help="Hide mouse cursor in capture")
        p_act.add_argument("--foreground", action="store_true", help="Run in foreground instead of background daemon")
    p_sb = cap_sub.add_parser("standby", help="Publish a low-CPU black standby feed so Wine detects /dev/video10")
    p_sb.add_argument("--device", help="Target v4l2loopback device (e.g. /dev/video10)")
    p_sb.add_argument("--width", type=int, help="Output width (default 1920)")
    p_sb.add_argument("--height", type=int, help="Output height (default 1080)")
    p_sb.add_argument("--portrait", action="store_true", help="Use 1080x1920 vertical 9:16 framing")
    p_sb.add_argument("--foreground", action="store_true", help="Run in foreground")
    cap_sub.add_parser("stop", help="Stop running capture bridge")
    p_cap.set_defaults(func=cmd_capture)

    # audio
    p_aud = sub.add_parser("audio", help="PipeWire audio mix routing and mmdevapi.dll topology fix")
    aud_sub = p_aud.add_subparsers(dest="audio_cmd", required=True)
    p_aud_st = aud_sub.add_parser("status", help="Inspect PipeWire and mmdevapi status")
    p_aud_st.add_argument("--json", action="store_true")
    p_aud_mix = aud_sub.add_parser("setup-mix", help="Create PipeWire virtual mix sink + virtual mic source")
    p_aud_mix.add_argument("--no-mic-loopback", action="store_true", help="Do not auto-loopback default mic into mix")
    aud_sub.add_parser("teardown-mix", help="Remove PipeWire virtual mix modules")
    p_aud_mm = aud_sub.add_parser("install-mmdevapi", help="Install a local patched mmdevapi.dll into prefix")
    p_aud_mm.add_argument("--dll", required=True, help="Path to patched 64-bit mmdevapi.dll")
    aud_sub.add_parser(
        "auto-install-mmdevapi",
        help="Automatically download, validate, and install the patched Wine 11 mmdevapi.dll",
    )
    aud_sub.add_parser("remove-mmdevapi", help="Restore original Wine mmdevapi.dll")
    p_aud.set_defaults(func=cmd_audio)

    # runtime
    p_rt = sub.add_parser("runtime", help="Manage umu-launcher and GE-Proton runtimes")
    rt_sub = p_rt.add_subparsers(dest="runtime_cmd", required=True)
    p_rt_st = rt_sub.add_parser("status", help="Show detected umu-run and GE-Proton installations")
    p_rt_st.add_argument("--json", action="store_true")
    rt_sub.add_parser("install-umu", help="Install portable umu-launcher zipapp (no sudo required)")
    p_rt_pr = rt_sub.add_parser("install-proton", help="Download and verify GE-Proton from GitHub")
    p_rt_pr.add_argument("--tag", help="Specific GE-Proton tag (defaults to latest)")
    rt_sub.add_parser(
        "install-bcrypt",
        help="Install Wine CNG RC4 bcrypt.dll proxy (fixes Go LIVE metasecml.dll crash on >= 1.41.2)",
    )
    rt_sub.add_parser("remove-bcrypt", help="Restore original Wine bcrypt.dll in prefix")
    rt_sub.add_parser(
        "install-mfh264",
        help="Install OpenH264-backed mfh264enc.dll MFT (fixes h264_mf 'Codec not available' error)",
    )
    rt_sub.add_parser("remove-mfh264", help="Restore original Wine mfh264enc.dll in prefix")
    p_rt.set_defaults(func=cmd_runtime)

    # prefix
    p_pfx = sub.add_parser("prefix", help="Maintain the isolated Wine/Proton prefix")
    pfx_sub = p_pfx.add_subparsers(dest="prefix_cmd", required=True)
    p_pfx_st = pfx_sub.add_parser("status", help="Show prefix path and installed app metadata")
    p_pfx_st.add_argument("--json", action="store_true")
    pfx_sub.add_parser("winecfg", help="Open winecfg inside the TikTok LIVE Studio prefix")
    p_wt = pfx_sub.add_parser("winetricks", help="Run winetricks verbs inside the prefix")
    p_wt.add_argument("verbs", nargs="+", help="Winetricks verbs (e.g. corefonts)")
    p_sh = pfx_sub.add_parser("shell", help="Run a command or interactive shell with prefix env set")
    p_sh.add_argument("command", nargs="*", help="Command to execute (default: bash)")
    p_rst = pfx_sub.add_parser("reset", help="Delete the Wine prefix and installed session data")
    p_rst.add_argument("--yes", action="store_true", help="Confirm prefix deletion")
    p_pfx.set_defaults(func=cmd_prefix)

    # config
    p_cfg = sub.add_parser("config", help="View or modify configuration")
    cfg_sub = p_cfg.add_subparsers(dest="config_cmd", required=True)
    cfg_sub.add_parser("show", help="Print current JSON configuration")
    p_cfg_set = cfg_sub.add_parser("set", help="Set a configuration value")
    p_cfg_set.add_argument("key")
    p_cfg_set.add_argument("value")
    cfg_sub.add_parser("reset", help="Reset configuration to defaults")
    p_cfg.set_defaults(func=cmd_config)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        if os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY"):
            from .gui import launch_gui

            return launch_gui([sys.argv[0]])
        parser.print_help()
        return 0
    paths = AppPaths.resolve()
    cfg = load_config(paths)
    try:
        return int(args.func(args, paths, cfg))
    except KeyboardInterrupt:
        print("\nInterrupted.", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
