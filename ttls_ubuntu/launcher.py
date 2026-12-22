"""Unified TikTok LIVE Studio launcher coordinating runtime, updates, audio, and capture."""

from __future__ import annotations

import struct
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from .audio_bridge import (
    download_and_install_mmdevapi,
    setup_audio_mix,
    sync_mmdevapi_override,
    teardown_audio_mix,
)
from .bcrypt_fix import bcrypt_rc4_status, install_bcrypt_rc4_override
from .mfh264_fix import install_mfh264enc_override, mfh264enc_status
from .capture_bridge import (
    CaptureOptions,
    check_v4l2_capture_ready,
    find_virtual_camera_device,
    read_capture_status,
    spawn_capture_background,
    spawn_standby_background,
    stop_capture_bridge,
)
from .config import GOLIVE_COMPAT_VERSION, WINEX11_MATCHED_PROTON_TAG, AppConfig, AppPaths
from .display_capture_shm import (
    download_and_install_winex11,
    find_winex11_matched_proton,
    is_proton_compatible_with_winex11,
    prepare_patched_proton,
    read_display_daemon_status,
    request_display_capture_switch,
    spawn_display_daemon_background,
    stop_display_daemon,
)
from .installer import (
    apply_golive_version_pin,
    detect_installed_version,
    download_official_installer,
    fetch_latest_release,
    find_studio_executable,
    find_version_executable,
    get_golive_compatible_release,
    is_golive_broken_version,
    is_newer_version,
    release_golive_version_pin,
    run_silent_install,
)
from .runtime import (
    build_proton_env,
    discover_umu_run,
    install_ge_proton,
    install_umu_zipapp,
    select_proton,
)


def ensure_installed_or_updated(
    paths: AppPaths,
    cfg: AppConfig,
    *,
    check_updates: bool = True,
) -> Path:
    """Ensure TikTok LIVE Studio is installed and optionally up to date before launch."""
    prefix = cfg.effective_prefix(paths)
    installed_version = detect_installed_version(prefix, paths)

    if cfg.pin_golive_compatible_version:
        compat_exe = find_version_executable(prefix, GOLIVE_COMPAT_VERSION)
        if compat_exe is None:
            if installed_version and is_golive_broken_version(installed_version):
                print(
                    f"[golive-fix] Detected TikTok LIVE Studio v{installed_version} which crashes ~1-2s after "
                    f"Go LIVE in metasecml.dll under Wine. Installing official Go LIVE-compatible v{GOLIVE_COMPAT_VERSION}..."
                )
            else:
                print(
                    f"[launch] Installing official Go LIVE-compatible TikTok LIVE Studio v{GOLIVE_COMPAT_VERSION}..."
                )
            release = get_golive_compatible_release()
            installer = download_official_installer(paths, release)
            run_silent_install(paths, cfg, installer, version=release.version)
            compat_exe = find_version_executable(prefix, GOLIVE_COMPAT_VERSION) or find_studio_executable(prefix)
            if compat_exe is None:
                raise RuntimeError(
                    f"Installer completed, but TikTok LIVE Studio v{GOLIVE_COMPAT_VERSION} was not found in {prefix}."
                )
        apply_golive_version_pin(prefix, GOLIVE_COMPAT_VERSION)
        return compat_exe

    release_golive_version_pin(prefix)
    exe = find_studio_executable(prefix)

    if exe is None:
        print("[launch] TikTok LIVE Studio is not installed yet. Fetching latest official release...")
        release = fetch_latest_release()
        installer = download_official_installer(paths, release)
        exe = run_silent_install(paths, cfg, installer, version=release.version)
        if exe is None:
            raise RuntimeError(
                f"Installer completed, but TikTok LIVE Studio executable was not found in {prefix}."
            )
        return exe

    if check_updates and cfg.auto_update:
        try:
            release = fetch_latest_release(timeout=8.0)
            if installed_version and is_newer_version(release.version, installed_version):
                print(
                    f"[update] Server offers newer TikTok LIVE Studio {release.version} "
                    f"(installed: {installed_version}). Updating silently..."
                )
                installer = download_official_installer(paths, release)
                updated_exe = run_silent_install(paths, cfg, installer, version=release.version)
                if updated_exe:
                    exe = updated_exe
        except Exception as exc:
            print(f"[update] Skipping update check ({exc}); launching installed build.")

    return exe


def start_studio_process(
    paths: AppPaths,
    cfg: AppConfig,
    *,
    check_updates: bool = True,
    software_gl: bool | None = None,
    with_capture: bool = False,
    with_audio_mix: bool = False,
    extra_args: list[str] | None = None,
) -> tuple[subprocess.Popen[bytes], Path, bool, bool]:
    """Start TikTok LIVE Studio asynchronously and return (proc, log_path, started_capture, started_audio)."""
    paths.ensure_dirs()
    umu = discover_umu_run(paths, cfg)
    if not umu:
        print("[launch] umu-run not found; auto-installing portable umu-launcher...")
        umu = install_umu_zipapp(paths)
    proton = select_proton(paths, cfg)
    if not proton:
        print("[launch] No GE-Proton found; auto-downloading latest GE-Proton...")
        proton = install_ge_proton(paths)

    exe = ensure_installed_or_updated(paths, cfg, check_updates=check_updates)

    # Auto-install & sync patched mmdevapi.dll so microphones & speakers work out of the box
    if sync_mmdevapi_override(paths, cfg):
        print("[audio] Synced patched mmdevapi.dll into prefix.")
    elif cfg.auto_install_mmdevapi:
        try:
            target = download_and_install_mmdevapi(paths, cfg)
            print(f"[audio] Auto-downloaded & installed patched mmdevapi.dll -> {target}")
        except Exception as exc:
            print(f"[audio] Warning: could not auto-download mmdevapi.dll ({exc}); continuing with stock Wine audio.")

    # Auto-install & configure patched winex11.so ONLY on its exact ABI-matched GE-Proton (GE-Proton11-11)
    effective_proton = proton
    shm_base: Path | None = None
    winex11_path = Path(cfg.winex11_so_path).expanduser() if cfg.winex11_so_path else paths.overrides_dir / "winex11.so"
    if not winex11_path.is_file() and cfg.auto_install_winex11:
        try:
            winex11_path = download_and_install_winex11(paths, cfg)
            print(f"[display] Auto-downloaded patched winex11.so -> {winex11_path}")
        except Exception as exc:
            print(f"[display] Warning: could not auto-download winex11.so ({exc}); Display Capture may be black on Wayland.")

    started_capture = False
    started_audio = False

    if cfg.auto_install_winex11 and winex11_path.is_file():
        matched_proton = proton if is_proton_compatible_with_winex11(proton) else find_winex11_matched_proton(paths, cfg)
        if matched_proton is None:
            try:
                print(
                    f"[display] Downloading ABI-matched {WINEX11_MATCHED_PROTON_TAG} "
                    f"(required so winex11.so matches Wine's X11 driver ABI cleanly)..."
                )
                matched_proton = install_ge_proton(paths, tag=WINEX11_MATCHED_PROTON_TAG)
            except Exception as exc:
                print(f"[display] Warning: could not download {WINEX11_MATCHED_PROTON_TAG} ({exc}); launching unmodified {proton.name}.")
        if matched_proton is not None:
            try:
                effective_proton = prepare_patched_proton(paths, matched_proton, winex11_path)
                shm_base = paths.shm_capture_base
                daemon_status = read_display_daemon_status(paths, cfg)
                if not daemon_status["running"]:
                    print("[display] Starting native Wayland SHM Display Capture daemon...")
                    spawn_display_daemon_background(paths, pick_immediately=with_capture)
                    started_capture = True
                    time.sleep(0.3)
                elif with_capture:
                    request_display_capture_switch(paths)
            except Exception as exc:
                print(f"[display] Warning: could not prepare Display Capture overlay ({exc}); launching unmodified {proton.name}.")

    if with_audio_mix:
        print("[audio] Starting PipeWire virtual audio mix...")
        setup_audio_mix(paths, cfg, include_mic_loopback=True)
        started_audio = True

    if cfg.auto_standby_camera:
        vcam = find_virtual_camera_device(cfg.capture_device, cfg.capture_label)
        cap_status = read_capture_status(paths, cfg)
        if vcam and not cap_status["running"]:
            ready, _ = check_v4l2_capture_ready(vcam)
            if not ready:
                print(f"[capture] Activating standby virtual camera on {vcam}...")
                opts = CaptureOptions(
                    device=vcam,
                    width=cfg.capture_width,
                    height=cfg.capture_height,
                    fps=2,
                )
                spawn_standby_background(paths, opts)

    # Auto-install Wine CNG RC4 proxy bcrypt.dll (fixes Go LIVE metasecml.dll 0xC0000005 crash on >= 1.41.2)
    if cfg.auto_install_bcrypt_rc4:
        try:
            bc_target = install_bcrypt_rc4_override(paths, cfg, proton_path=effective_proton)
            print(f"[crypto] Synced Wine CNG RC4 fix (bcrypt.dll) -> {bc_target}")
        except Exception as exc:
            print(f"[crypto] Warning: could not sync bcrypt.dll RC4 fix ({exc}); Go LIVE may crash on >= 1.41.2.")

    # Auto-install OpenH264-backed mfh264enc.dll (fixes h264_mf MF_E_TRANSFORM_TYPE_NOT_SET codec error on Go LIVE)
    if cfg.auto_install_mfh264enc:
        try:
            mf_target = install_mfh264enc_override(paths, cfg)
            print(f"[codec] Synced Media Foundation H.264 encoder MFT (mfh264enc.dll) -> {mf_target}")
        except Exception as exc:
            print(f"[codec] Warning: could not sync mfh264enc.dll fix ({exc}); clip/highlight recording may trigger codec error.")

    env = build_proton_env(
        paths,
        cfg,
        effective_proton,
        software_gl_override=software_gl,
        shm_capture_base=shm_base,
    )
    use_sw = cfg.software_gl if software_gl is None else software_gl
    launch_args = list(extra_args or [])
    if use_sw:
        for flag in ("--disable-gpu", "--disable-gpu-compositing"):
            if flag not in launch_args:
                launch_args.append(flag)
    cmd = [str(umu), str(exe), *launch_args]

    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    log_path = paths.logs_dir / f"launch-{ts}.log"
    print(f"[launch] Runtime : {proton.name} (display-capture={'ON' if shm_base else 'OFF'}) via {umu}")
    print(f"[launch] Prefix  : {env['WINEPREFIX']}")
    print(f"[launch] App     : {exe}")
    print(f"[launch] Log     : {log_path}")

    log_f = log_path.open("w", encoding="utf-8")
    try:
        proc = subprocess.Popen(cmd, env=env, stdout=log_f, stderr=subprocess.STDOUT)
    finally:
        log_f.close()
    return proc, log_path, started_capture, started_audio


def launch_studio(
    paths: AppPaths,
    cfg: AppConfig,
    *,
    check_updates: bool = True,
    software_gl: bool | None = None,
    with_capture: bool = False,
    with_audio_mix: bool = False,
    extra_args: list[str] | None = None,
) -> int:
    """Launch TikTok LIVE Studio and wait for it to exit."""
    proc, _log_path, started_capture, started_audio = start_studio_process(
        paths,
        cfg,
        check_updates=check_updates,
        software_gl=software_gl,
        with_capture=with_capture,
        with_audio_mix=with_audio_mix,
        extra_args=extra_args,
    )
    try:
        return proc.wait()
    finally:
        if started_capture:
            stop_display_daemon(paths)
            stop_capture_bridge(paths)
        if started_audio:
            teardown_audio_mix(paths)


def parse_minidump_fault(dump_path: Path) -> dict[str, object] | None:
    """Parse a Windows MDMP minidump to extract the exception code and faulting module+offset."""
    try:
        data = dump_path.read_bytes()
    except OSError:
        return None
    if len(data) < 32 or data[:4] != b"MDMP":
        return None
    try:
        _sig, _ver, num_streams, stream_dir_rva = struct.unpack_from("<4sIII", data, 0)
        streams: dict[int, tuple[int, int]] = {}
        for i in range(num_streams):
            stype, dsize, rva = struct.unpack_from("<III", data, stream_dir_rva + i * 12)
            streams[stype] = (dsize, rva)
        if 6 not in streams:
            return None

        modules: list[tuple[int, int, str]] = []
        if 4 in streams:
            _, mrva = streams[4]
            count = struct.unpack_from("<I", data, mrva)[0]
            off = mrva + 4
            for _ in range(count):
                base_addr, img_size, _csum, _ts, name_rva = struct.unpack_from("<QIIII", data, off)
                nlen = struct.unpack_from("<I", data, name_rva)[0]
                raw_name = data[name_rva + 4 : name_rva + 4 + nlen].decode("utf-16le", errors="replace")
                short = raw_name.split("\\")[-1]
                modules.append((base_addr, base_addr + img_size, short))
                off += 108

        _, erva = streams[6]
        tid, _align, exc_code, _flags, _rec, exc_addr, _nparams = struct.unpack_from("<IIIIQQI", data, erva)
        fault_module = ""
        fault_offset = 0
        for b, e, name in modules:
            if b <= exc_addr < e:
                fault_module = name
                fault_offset = exc_addr - b
                break
        return {
            "dump_file": dump_path.name,
            "mtime": dump_path.stat().st_mtime,
            "thread_id": tid,
            "exception_code": f"0x{exc_code:08x}",
            "exception_address": f"0x{exc_addr:x}",
            "fault_module": fault_module,
            "fault_offset": f"0x{fault_offset:x}" if fault_module else "",
        }
    except (struct.error, IndexError, OSError):
        return None


def inspect_latest_crash_dump(prefix: Path) -> dict[str, object] | None:
    """Return parsed fault metadata for the newest crash dump inside the Wine prefix, if any."""
    dump_dir = (
        prefix / "drive_c" / "users" / "steamuser" / "AppData" / "Roaming" / "TikTok LIVE Studio" / "crash_dump"
    )
    if not dump_dir.is_dir():
        return None
    dumps = sorted(dump_dir.glob("*.dmp"), key=lambda p: p.stat().st_mtime, reverse=True)
    for dmp in dumps[:3]:
        parsed = parse_minidump_fault(dmp)
        if parsed:
            return parsed
    return None


def inspect_app_debug_summary(paths: AppPaths, cfg: AppConfig) -> dict[str, object]:
    """Analyze TikTok LIVE Studio internal logs inside the Wine prefix for known compatibility issues."""
    import re
    from .capture_bridge import check_v4l2_capture_ready

    prefix = cfg.effective_prefix(paths)
    roaming_logs = (
        prefix / "drive_c" / "users" / "steamuser" / "AppData" / "Roaming" / "TikTok LIVE Studio" / "logs"
    )
    version = detect_installed_version(prefix, paths)
    findings: list[dict[str, str]] = []
    detected_cameras: list[str] = []
    detected_audio_devices: list[str] = []
    webgpu_info = ""
    audio_devices_empty = False
    wasapi_prop_error = False
    shared_texture_resize_error = False
    h264_mf_codec_error = False
    latest_main_mtime = 0.0

    if roaming_logs.is_dir():
        main_logs = sorted(roaming_logs.glob("LS-main.*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
        if main_logs:
            latest_main_mtime = main_logs[0].stat().st_mtime
            text = main_logs[0].read_text(encoding="utf-8", errors="replace")
            # Inspect ONLY the latest EnumCaptureAudio response (daily logs append across sessions)
            audio_matches = list(
                re.finditer(r"ls_audio\.EnumCaptureAudio\.Request.*?audioDevices:\s*\[(.*?)\]", text, re.S)
            )
            if audio_matches:
                last_audio_block = audio_matches[-1].group(1).strip()
                if not last_audio_block:
                    audio_devices_empty = True
                else:
                    for am in re.finditer(r"name:\s*'([^']+)'", last_audio_block):
                        if am.group(1) not in detected_audio_devices:
                            detected_audio_devices.append(am.group(1))

            cam_matches = list(
                re.finditer(r"ls_camera\.EnumInputs\.Request.*?devices:\s*\[(.*?)\]", text, re.S)
            )
            if cam_matches:
                for name_m in re.finditer(r"name:\s*'([^']+)'", cam_matches[-1].group(1)):
                    cam = name_m.group(1)
                    if cam not in detected_cameras:
                        detected_cameras.append(cam)

        rend_logs = sorted(roaming_logs.glob("LS-renderer.*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
        if rend_logs:
            rtext = rend_logs[0].read_text(encoding="utf-8", errors="replace")
            wgpu_m = re.findall(r"WebGPU Adapter Info:,(\{[^\n]+\})", rtext)
            if wgpu_m:
                webgpu_info = wgpu_m[-1]
            if "SharedTexture_STDisplay_ _resizeInternal failed" in rtext:
                shared_texture_resize_error = True

        sdk_logs = sorted(roaming_logs.glob("*-server_sdkv2.txt"), key=lambda p: p.stat().st_mtime, reverse=True)
        if sdk_logs:
            stext = sdk_logs[0].read_text(encoding="utf-8", errors="replace")
            if "wasapi_device_info.cc" in stext and "IPropertyStore::GetValue failed" in stext:
                wasapi_prop_error = True
            if "MF_E_TRANSFORM_TYPE_NOT_SET" in stext or "avcodec_send_frame(video) failed" in stext:
                h264_mf_codec_error = True
        if main_logs and not h264_mf_codec_error:
            if "avcodec_send_frame(video) failed" in text or "STOP_CODE_ERROR" in text:
                h264_mf_codec_error = True

    mm_marker = prefix / ".ttls_mmdevapi_patched"
    mm_installed_after_last_run = (
        mm_marker.exists() and latest_main_mtime > 0 and mm_marker.stat().st_mtime > latest_main_mtime
    )

    if mm_installed_after_last_run:
        findings.append(
            {
                "severity": "ok",
                "area": "Audio Devices (WASAPI / mmdevapi)",
                "detail": "Patched mmdevapi.dll was installed AFTER your last TikTok run.",
                "fix": "Relaunch TikTok LIVE Studio now to pick up your PipeWire microphones & speakers.",
            }
        )
    elif detected_audio_devices:
        findings.append(
            {
                "severity": "ok",
                "area": "Audio Devices (WASAPI / mmdevapi)",
                "detail": f"TikTok detected {len(detected_audio_devices)} PipeWire audio device(s): {', '.join(detected_audio_devices[:4])}",
                "fix": "",
            }
        )
    elif mm_marker.exists() and not audio_devices_empty:
        findings.append(
            {
                "severity": "ok",
                "area": "Audio Devices (WASAPI / mmdevapi)",
                "detail": "Patched mmdevapi.dll is active in prefix (no empty audio enumeration detected).",
                "fix": "",
            }
        )
    elif audio_devices_empty or wasapi_prop_error:
        findings.append(
            {
                "severity": "fail",
                "area": "Audio Devices (WASAPI / mmdevapi)",
                "detail": "MediaSDK_Server returned 0 audio devices (ls_audio.EnumCaptureAudio=[]). Stock Wine mmdevapi.dll stubs IDeviceTopology.",
                "fix": "Run `tiktok-live-studio-ubuntu audio auto-install-mmdevapi` (or click Auto-Download DLL in the GUI) and restart TikTok.",
            }
        )
    else:
        findings.append(
            {
                "severity": "ok",
                "area": "Audio Devices (WASAPI / mmdevapi)",
                "detail": "No empty WASAPI device enumeration detected in latest logs.",
                "fix": "",
            }
        )

    shm_st = read_display_daemon_status(paths, cfg)
    if shm_st["winex11_installed"]:
        st = shm_st.get("state") or {}
        if shm_st["running"] and st.get("streaming"):
            d_detail = f"Streaming {st.get('width', 0)}x{st.get('height', 0)} ({st.get('frames', 0)} frames) via /dev/shm into winex11.so."
        else:
            d_detail = f"Patched winex11.so ready ({shm_st['winex11_path']}); daemon auto-starts with TikTok."
        findings.append(
            {
                "severity": "ok",
                "area": "Native Display Capture (winex11.so + Wayland SHM)",
                "detail": d_detail,
                "fix": "",
            }
        )
    else:
        findings.append(
            {
                "severity": "warn",
                "area": "Native Display Capture (winex11.so + Wayland SHM)",
                "detail": "Patched winex11.so is not installed yet.",
                "fix": "Run `tiktok-live-studio-ubuntu capture install-winex11` or click Auto-Setup Everything.",
            }
        )

    v4l_ready, v4l_detail = check_v4l2_capture_ready(cfg.capture_device)
    if not v4l_ready:
        findings.append(
            {
                "severity": "warn",
                "area": "Virtual Camera Visibility (v4l2loopback)",
                "detail": f"{v4l_detail} (TikTok currently sees cameras: {detected_cameras or ['none']}).",
                "fix": "Start capture (or `tiktok-live-studio-ubuntu capture standby`) BEFORE launching TikTok LIVE Studio so exclusive_caps=1 advertises Video Capture to Wine DirectShow.",
            }
        )
    else:
        findings.append(
            {
                "severity": "ok",
                "area": "Virtual Camera Visibility (v4l2loopback)",
                "detail": f"{v4l_detail} (TikTok sees cameras: {detected_cameras or ['none']}).",
                "fix": "",
            }
        )

    if webgpu_info:
        findings.append(
            {
                "severity": "warn" if shared_texture_resize_error else "ok",
                "area": "GPU / WebGPU Preview",
                "detail": f"Adapter: {webgpu_info}"
                + (" (non-fatal SharedTexture resize warning logged)" if shared_texture_resize_error else ""),
                "fix": "If canvas preview is black, test `--software-gl` fallback.",
            }
        )

    bc_st = bcrypt_rc4_status(paths, cfg)
    latest_crash = inspect_latest_crash_dump(prefix)
    if latest_crash:
        fault_mod = str(latest_crash.get("fault_module") or "")
        fault_off = str(latest_crash.get("fault_offset") or "")
        exc_code = str(latest_crash.get("exception_code") or "")
        if fault_mod.lower() == "metasecml.dll" and exc_code.lower() == "0xc0000005":
            bc_marker = prefix / ".ttls_bcrypt_rc4_patched"
            bc_newer = (
                bc_st["active"]
                and bc_marker.exists()
                and float(latest_crash.get("mtime") or 0.0) < bc_marker.stat().st_mtime
            )
            if bc_st["active"] and (bc_newer or cfg.auto_install_bcrypt_rc4):
                findings.append(
                    {
                        "severity": "ok",
                        "area": "Go LIVE Crypto Fix (bcrypt RC4 / metasecml.dll)",
                        "detail": (
                            f"Previous crash dump ({latest_crash['dump_file']}: {exc_code} in {fault_mod}+{fault_off}) "
                            "occurred before the Wine CNG RC4 bcrypt.dll fix was applied. RC4 fix is now active."
                        ),
                        "fix": "Relaunch TikTok LIVE Studio to go live with CNG RC4 active.",
                    }
                )
            else:
                findings.append(
                    {
                        "severity": "fail",
                        "area": "Go LIVE Crash (metasecml.dll / Wine RC4)",
                        "detail": (
                            f"Latest crash dump ({latest_crash['dump_file']}) hit {exc_code} in {fault_mod}+{fault_off} "
                            "because stock Wine bcrypt.dll returns STATUS_NOT_SUPPORTED for L\"RC4\"."
                        ),
                        "fix": (
                            "Run `tiktok-live-studio-ubuntu runtime install-bcrypt` (or enable 'Wine RC4 Crypto Fix' in Runtime & Settings) and relaunch."
                        ),
                    }
                )
        else:
            findings.append(
                {
                    "severity": "warn",
                    "area": "Recent Crash Dump",
                    "detail": (
                        f"{latest_crash['dump_file']}: {exc_code} in "
                        f"{fault_mod + '+' + fault_off if fault_mod else latest_crash['exception_address']}"
                    ),
                    "fix": "Inspect the full logs in the Logs folder if crashes recur.",
                }
            )
    elif bc_st["active"]:
        findings.append(
            {
                "severity": "ok",
                "area": "Go LIVE Crypto Fix (bcrypt RC4 / metasecml.dll)",
                "detail": f"Wine CNG RC4 bcrypt.dll proxy is active ({bc_st['target_path']}).",
                "fix": "",
            }
        )
    elif version and is_golive_broken_version(version):
        findings.append(
            {
                "severity": "warn",
                "area": "Go LIVE Crypto Fix (bcrypt RC4 / metasecml.dll)",
                "detail": (
                    f"TikTok LIVE Studio v{version} requires Wine CNG RC4 support in bcrypt.dll "
                    "or Go LIVE will crash ~1-2s after starting."
                ),
                "fix": "Run `tiktok-live-studio-ubuntu runtime install-bcrypt` or launch via v1.2.0+.",
            }
        )

    mf_st = mfh264enc_status(paths, cfg)
    mf_marker = prefix / ".ttls_mfh264enc_patched"
    mf_newer = (
        mf_st["active"]
        and mf_marker.exists()
        and latest_main_mtime > 0
        and mf_marker.stat().st_mtime > latest_main_mtime
    )
    if mf_st["active"] and (mf_newer or not h264_mf_codec_error):
        findings.append(
            {
                "severity": "ok",
                "area": "Video Encoder MFT Fix (mfh264enc / h264_mf)",
                "detail": (
                    "OpenH264-backed mfh264enc.dll was installed after the previous codec error. Relaunch TikTok to apply."
                    if (mf_newer and h264_mf_codec_error)
                    else f"OpenH264-backed mfh264enc.dll active ({mf_st['target_path']}); NVENC/CUDA enabled when NVAPI is on."
                ),
                "fix": "Relaunch TikTok LIVE Studio." if (mf_newer and h264_mf_codec_error) else "",
            }
        )
    elif h264_mf_codec_error:
        findings.append(
            {
                "severity": "fail",
                "area": "Video Encoder Error (h264_mf / MF_E_TRANSFORM_TYPE_NOT_SET)",
                "detail": (
                    "TikTok MediaSDK logged h264_mf / avcodec_send_frame(video) failure because GE-Proton11's "
                    "built-in mfh264enc.dll is a stub, triggering 'Codec not available' and stopping the stream."
                ),
                "fix": "Run `tiktok-live-studio-ubuntu runtime install-mfh264` (or launch via v1.3.0+) to install OpenH264 mfh264enc.dll.",
            }
        )
    else:
        findings.append(
            {
                "severity": "warn",
                "area": "Video Encoder MFT Fix (mfh264enc / h264_mf)",
                "detail": "OpenH264-backed mfh264enc.dll not yet applied to prefix (auto-applies on launch).",
                "fix": "Run `tiktok-live-studio-ubuntu runtime install-mfh264` or click Launch Studio.",
            }
        )

    return {
        "installed_version": version,
        "roaming_logs_dir": str(roaming_logs),
        "roaming_logs_exist": roaming_logs.is_dir(),
        "detected_cameras": detected_cameras,
        "webgpu_adapter": webgpu_info,
        "latest_crash": latest_crash,
        "findings": findings,
    }
