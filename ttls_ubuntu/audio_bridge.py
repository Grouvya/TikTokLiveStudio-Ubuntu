"""PipeWire audio mix bridge and mmdevapi.dll topology override manager."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .config import MMDEVAPI_PREBUILT_URL, AppConfig, AppPaths, save_config
from .runtime import download_file_resumable


def _run_pactl(args: list[str]) -> tuple[int, str]:
    pactl = shutil.which("pactl")
    if not pactl:
        return 127, "pactl not found (install pulseaudio-utils or pipewire-pulse)"
    proc = subprocess.run(
        [pactl, *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        check=False,
    )
    return proc.returncode, proc.stdout.strip()


def build_virtual_mix_commands(
    sink_name: str, source_name: str, include_mic_loopback: bool = True
) -> list[list[str]]:
    """Construct pactl argument lists to create a PipeWire virtual audio mix bus."""
    cmds = [
        [
            "load-module",
            "module-null-sink",
            f"sink_name={sink_name}",
            "sink_properties=device.description=TikTok_Studio_Audio_Mix",
        ],
        [
            "load-module",
            "module-remap-source",
            f"master={sink_name}.monitor",
            f"source_name={source_name}",
            "source_properties=device.description=TikTok_Studio_Virtual_Mic",
        ],
    ]
    if include_mic_loopback:
        cmds.append(
            [
                "load-module",
                "module-loopback",
                f"sink={sink_name}",
                "latency_msec=20",
            ]
        )
    return cmds


def setup_audio_mix(
    paths: AppPaths, cfg: AppConfig, include_mic_loopback: bool = True
) -> dict[str, Any]:
    """Create a PipeWire/PulseAudio virtual mix sink + virtual mic source."""
    paths.ensure_dirs()
    teardown_audio_mix(paths)

    module_ids: list[int] = []
    cmds = build_virtual_mix_commands(
        cfg.audio_mix_sink_name,
        cfg.audio_mix_source_name,
        include_mic_loopback=include_mic_loopback,
    )

    for args in cmds:
        rc, out = _run_pactl(args)
        if rc != 0:
            # Roll back partially created modules
            for mid in reversed(module_ids):
                _run_pactl(["unload-module", str(mid)])
            raise RuntimeError(f"pactl {' '.join(args)} failed: {out}")
        try:
            module_ids.append(int(out.strip().splitlines()[-1]))
        except ValueError:
            pass

    state = {
        "sink_name": cfg.audio_mix_sink_name,
        "source_name": cfg.audio_mix_source_name,
        "module_ids": module_ids,
        "include_mic_loopback": include_mic_loopback,
    }
    paths.audio_state_file.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    return state


def teardown_audio_mix(paths: AppPaths) -> list[int]:
    """Unload any PipeWire virtual mix modules previously created by setup_audio_mix."""
    if not paths.audio_state_file.exists():
        return []
    try:
        state = json.loads(paths.audio_state_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        paths.audio_state_file.unlink(missing_ok=True)
        return []

    unloaded: list[int] = []
    for mid in reversed(state.get("module_ids", [])):
        rc, _ = _run_pactl(["unload-module", str(mid)])
        if rc == 0:
            unloaded.append(int(mid))
    paths.audio_state_file.unlink(missing_ok=True)
    return unloaded


def validate_patched_mmdevapi_dll(path: Path) -> None:
    """Verify that a file is a valid 64-bit Windows PE DLL containing the IDeviceTopology patch."""
    if not path.is_file():
        raise FileNotFoundError(f"mmdevapi.dll not found at {path}")
    data = path.read_bytes()
    if len(data) < 65536 or data[:2] != b"MZ":
        raise ValueError(f"{path.name} is not a valid Windows PE DLL (invalid header or size)")
    pe_offset = int.from_bytes(data[0x3C:0x40], "little")
    if pe_offset + 6 > len(data) or data[pe_offset : pe_offset + 4] != b"PE\x00\x00":
        raise ValueError(f"{path.name} is missing a valid PE signature")
    machine = int.from_bytes(data[pe_offset + 4 : pe_offset + 6], "little")
    if machine != 0x8664:
        raise ValueError(f"{path.name} is not an x86-64 DLL (machine=0x{machine:04x})")
    marker_utf16 = "root#media".encode("utf-16-le")
    if marker_utf16 not in data:
        raise ValueError(
            f"{path.name} does not contain the IDeviceTopology virtual adapter patch marker"
        )


def download_and_install_mmdevapi(
    paths: AppPaths,
    cfg: AppConfig,
    url: str = MMDEVAPI_PREBUILT_URL,
) -> Path:
    """Automatically download, validate, and install the patched mmdevapi.dll into the prefix."""
    paths.ensure_dirs()
    cached_dll = paths.downloads_dir / "mmdevapi-patched.dll"
    if cached_dll.is_file():
        try:
            validate_patched_mmdevapi_dll(cached_dll)
            print(f"[audio] Using verified cached patched mmdevapi.dll: {cached_dll}")
        except ValueError:
            cached_dll.unlink(missing_ok=True)

    if not cached_dll.is_file():
        print("[audio] Downloading prebuilt Wine 11 patched mmdevapi.dll (IDeviceTopology fix)...")
        download_file_resumable(url, cached_dll, label="patched mmdevapi.dll")
        try:
            validate_patched_mmdevapi_dll(cached_dll)
        except Exception:
            cached_dll.unlink(missing_ok=True)
            raise

    return install_mmdevapi_override(paths, cfg, cached_dll)


def _replace_prefix_dll_safely(src: Path, target: Path, backup: Path, marker: Path) -> None:
    """Safely replace a Wine/Proton system32 DLL even if target is a read-only file or symlink."""
    # Never write through a symlink into GE-Proton's shared files!
    if target.is_symlink():
        if not backup.exists() and not backup.is_symlink() and not marker.exists():
            link_target = os.readlink(target)
            backup.symlink_to(link_target)
        target.unlink()
    elif target.exists():
        if not backup.exists() and not backup.is_symlink() and not marker.exists():
            shutil.copy2(target, backup)
        target.unlink()

    tmp = target.with_suffix(".dll.tmp")
    shutil.copy2(src, tmp)
    tmp.chmod(0o644)
    tmp.replace(target)
    marker.write_text(f"source={src}\n", encoding="utf-8")


def install_mmdevapi_override(paths: AppPaths, cfg: AppConfig, dll_source: Path) -> Path:
    """Install a patched mmdevapi.dll into the TikTok LIVE Studio prefix."""
    src = dll_source.expanduser().resolve()
    if not src.is_file():
        raise FileNotFoundError(f"mmdevapi.dll not found at {src}")

    paths.ensure_dirs()
    stored_copy = paths.overrides_dir / "mmdevapi.dll"
    if src != stored_copy:
        tmp_store = stored_copy.with_suffix(".dll.tmp")
        shutil.copy2(src, tmp_store)
        tmp_store.chmod(0o644)
        tmp_store.replace(stored_copy)

    prefix = cfg.effective_prefix(paths)
    sys32 = prefix / "drive_c" / "windows" / "system32"
    sys32.mkdir(parents=True, exist_ok=True)
    target = sys32 / "mmdevapi.dll"
    backup = sys32 / "mmdevapi.dll.orig"
    marker = prefix / ".ttls_mmdevapi_patched"

    _replace_prefix_dll_safely(stored_copy, target, backup, marker)

    cfg.mmdevapi_dll_path = str(stored_copy)
    save_config(paths, cfg)
    return target


def sync_mmdevapi_override(paths: AppPaths, cfg: AppConfig) -> bool:
    """Ensure configured mmdevapi.dll override is present inside the prefix before launch."""
    if not cfg.mmdevapi_dll_path:
        return False
    src = Path(cfg.mmdevapi_dll_path).expanduser()
    if not src.is_file():
        return False
    prefix = cfg.effective_prefix(paths)
    sys32 = prefix / "drive_c" / "windows" / "system32"
    if not sys32.is_dir():
        return False
    target = sys32 / "mmdevapi.dll"
    backup = sys32 / "mmdevapi.dll.orig"
    marker = prefix / ".ttls_mmdevapi_patched"

    _replace_prefix_dll_safely(src, target, backup, marker)
    return True


def remove_mmdevapi_override(paths: AppPaths, cfg: AppConfig) -> bool:
    """Restore original Wine mmdevapi.dll and remove the override."""
    prefix = cfg.effective_prefix(paths)
    sys32 = prefix / "drive_c" / "windows" / "system32"
    target = sys32 / "mmdevapi.dll"
    backup = sys32 / "mmdevapi.dll.orig"
    marker = prefix / ".ttls_mmdevapi_patched"

    removed = False
    if backup.is_symlink() or backup.exists():
        if target.is_symlink() or target.exists():
            target.unlink()
        if backup.is_symlink():
            link_target = os.readlink(backup)
            target.symlink_to(link_target)
            backup.unlink()
        else:
            shutil.move(str(backup), str(target))
        removed = True
    elif marker.exists() and (target.is_symlink() or target.exists()):
        target.unlink(missing_ok=True)
        removed = True

    marker.unlink(missing_ok=True)
    cfg.mmdevapi_dll_path = ""
    save_config(paths, cfg)
    return removed


def _run_cmd(binary: str, args: list[str]) -> tuple[int, str]:
    path = shutil.which(binary)
    if not path:
        return 127, f"{binary} not found"
    proc = subprocess.run(
        [path, *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        check=False,
    )
    return proc.returncode, proc.stdout.strip()


def _detect_wpctl_defaults() -> tuple[str, str]:
    """Fallback using WirePlumber's wpctl on stock Ubuntu 26.04 when pactl is absent."""
    default_sink = ""
    default_source = ""
    rc, out = _run_cmd("wpctl", ["inspect", "@DEFAULT_AUDIO_SINK@"])
    if rc == 0:
        for line in out.splitlines():
            if "node.description" in line or "node.name" in line:
                val = line.split("=", 1)[1].strip().strip('"')
                if not default_sink or "node.description" in line:
                    default_sink = val
    rc, out = _run_cmd("wpctl", ["inspect", "@DEFAULT_AUDIO_SOURCE@"])
    if rc == 0:
        for line in out.splitlines():
            if "node.description" in line or "node.name" in line:
                val = line.split("=", 1)[1].strip().strip('"')
                if not default_source or "node.description" in line:
                    default_source = val
    return default_sink, default_source


def audio_status(paths: AppPaths, cfg: AppConfig) -> dict[str, Any]:
    rc_info, info_out = _run_pactl(["info"])
    server = ""
    default_sink = ""
    default_source = ""
    if rc_info == 0:
        for line in info_out.splitlines():
            if line.startswith("Server Name:"):
                server = line.split(":", 1)[1].strip()
            elif line.startswith("Default Sink:"):
                default_sink = line.split(":", 1)[1].strip()
            elif line.startswith("Default Source:"):
                default_source = line.split(":", 1)[1].strip()
    else:
        rc_pw, pw_out = _run_cmd("pw-cli", ["info", "0"])
        if rc_pw == 0 and pw_out:
            server = "PipeWire (install pulseaudio-utils for pactl virtual-mix controls)"
            default_sink, default_source = _detect_wpctl_defaults()

    mix_state: dict[str, Any] = {}
    if paths.audio_state_file.exists():
        try:
            mix_state = json.loads(paths.audio_state_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            mix_state = {}

    prefix = cfg.effective_prefix(paths)
    marker = prefix / ".ttls_mmdevapi_patched"
    sys32_dll = prefix / "drive_c" / "windows" / "system32" / "mmdevapi.dll"

    return {
        "audio_server": server or "unavailable",
        "default_sink": default_sink,
        "default_source": default_source,
        "virtual_mix_active": bool(mix_state.get("module_ids")),
        "virtual_mix": mix_state,
        "mmdevapi_override_configured": bool(cfg.mmdevapi_dll_path),
        "mmdevapi_dll_path": cfg.mmdevapi_dll_path,
        "mmdevapi_applied_in_prefix": marker.exists() and sys32_dll.exists(),
    }
