"""Wine Media Foundation H.264 encoder MFT fix (mfh264enc.dll) for TikTok LIVE Studio.

GE-Proton11 / Wine's winedmo.dll currently implements only decoding and leaves
CLSID_MSH264EncoderMFT (mfh264enc.dll) as a stub that succeeds on avcodec_open2("h264_mf")
and then fails on the first video frame with MF_E_TRANSFORM_TYPE_NOT_SET.

TikTok LIVE Studio's MediaSDK_Server.exe uses FFmpeg's h264_mf encoder for background
clip/highlight recording (and whenever software recording mode is active). When h264_mf
fails, TikTok opens the "Encoder problem / Codec not available" dialog and stops the
live stream (STOP_CODE_ERROR).

This module installs an open-source MIT-licensed mfh264enc.dll backed by statically
linked Cisco OpenH264 (BSD-2-Clause) into the isolated Wine prefix's system32 directory
without modifying GE-Proton's shared files.
"""

from __future__ import annotations

import os
import re
import shutil
import struct
from pathlib import Path
from typing import Any

from . import __app_name__
from .config import AppConfig, AppPaths

MFH264ENC_MARKER = b"TTLS_MFH264ENC_OPENH264_V1"


def find_bundled_mfh264enc_dll() -> Path | None:
    """Locate the bundled prebuilt mfh264enc.dll inside the repo, .deb, or Snap package."""
    candidates = [
        Path(__file__).resolve().parent.parent / "assets" / "mfh264enc.dll",
        Path(f"/usr/share/{__app_name__}/assets/mfh264enc.dll"),
    ]
    for path in candidates:
        if path.is_file():
            return path
    return None


def validate_mfh264enc_dll(dll_path: Path) -> None:
    """Verify dll_path is a valid 64-bit Windows PE DLL containing our OpenH264 MFT marker."""
    if not dll_path.is_file():
        raise FileNotFoundError(f"mfh264enc.dll not found: {dll_path}")
    data = dll_path.read_bytes()
    if len(data) < 32768 or data[:2] != b"MZ":
        raise ValueError(f"{dll_path} is not a valid Windows PE DLL (missing MZ header).")
    pe_offset = struct.unpack_from("<I", data, 0x3C)[0]
    if pe_offset + 6 > len(data) or data[pe_offset : pe_offset + 4] != b"PE\x00\x00":
        raise ValueError(f"{dll_path} is not a valid Windows PE DLL (missing PE signature).")
    machine = struct.unpack_from("<H", data, pe_offset + 4)[0]
    if machine != 0x8664:
        raise ValueError(f"{dll_path} is not a 64-bit x86_64 DLL (machine=0x{machine:04x}).")
    if MFH264ENC_MARKER not in data:
        raise ValueError(f"{dll_path} is missing the expected OpenH264 mfh264enc marker.")


def _replace_prefix_file_safely(src: Path, target: Path, backup_orig: bool = True) -> None:
    """Replace a prefix system32 file/symlink without ever mutating Proton's shared files."""
    target.parent.mkdir(parents=True, exist_ok=True)
    backup = target.with_suffix(target.suffix + ".orig")

    if backup_orig and (target.is_symlink() or target.exists()) and not backup.exists() and not backup.is_symlink():
        if target.is_symlink():
            backup.symlink_to(os.readlink(target))
        else:
            shutil.copy2(target, backup)

    if target.is_symlink() or target.exists():
        target.unlink()

    shutil.copyfile(src, target)
    target.chmod(0o644)


def _set_user_reg_dll_override(prefix: Path, dll_name: str, value: str | None) -> None:
    """Ensure [Software\\Wine\\DllOverrides] in user.reg has (or removes) an entry for dll_name."""
    user_reg = prefix / "user.reg"
    if not user_reg.is_file():
        return
    try:
        text = user_reg.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return

    sec_re = re.compile(r"^\[Software\\\\Wine\\\\DllOverrides\][^\n]*$", re.MULTILINE)
    entry_re = re.compile(rf'^"{re.escape(dll_name)}"="[^"]*"\r?\n?', re.MULTILINE)
    m = sec_re.search(text)
    if not m:
        if value is None:
            return
        addition = f'\n[Software\\\\Wine\\\\DllOverrides]\n"{dll_name}"="{value}"\n'
        user_reg.write_text(text + addition, encoding="utf-8")
        return

    sec_start = m.end()
    next_sec = re.search(r"^\[", text[sec_start:], re.MULTILINE)
    sec_end = sec_start + next_sec.start() if next_sec else len(text)
    body = text[sec_start:sec_end]

    if value is None:
        new_body = entry_re.sub("", body)
    elif entry_re.search(body):
        new_body = entry_re.sub(f'"{dll_name}"="{value}"\n', body)
    else:
        sep = "" if (not body or body.endswith("\n")) else "\n"
        new_body = body + sep + f'"{dll_name}"="{value}"\n'

    if new_body != body:
        user_reg.write_text(text[:sec_start] + new_body + text[sec_end:], encoding="utf-8")


def install_mfh264enc_override(
    paths: AppPaths,
    cfg: AppConfig,
    source_dll: Path | None = None,
) -> Path:
    """Install the OpenH264-backed mfh264enc.dll into the isolated Wine prefix."""
    dll_src = source_dll or find_bundled_mfh264enc_dll()
    if dll_src is None:
        raise FileNotFoundError(
            "Bundled assets/mfh264enc.dll not found. Rebuild with `./scripts/build_mfh264enc.sh`."
        )
    validate_mfh264enc_dll(dll_src)

    prefix = cfg.effective_prefix(paths)
    sys32 = prefix / "drive_c" / "windows" / "system32"
    target = sys32 / "mfh264enc.dll"
    marker = prefix / ".ttls_mfh264enc_patched"

    _replace_prefix_file_safely(dll_src, target, backup_orig=True)
    _set_user_reg_dll_override(prefix, "mfh264enc", "native,builtin")
    marker.write_text(f"{dll_src}\n", encoding="utf-8")
    return target


def remove_mfh264enc_override(paths: AppPaths, cfg: AppConfig) -> bool:
    """Restore original Wine mfh264enc.dll symlink/file and remove override marker."""
    prefix = cfg.effective_prefix(paths)
    sys32 = prefix / "drive_c" / "windows" / "system32"
    target = sys32 / "mfh264enc.dll"
    backup = target.with_suffix(".dll.orig")
    marker = prefix / ".ttls_mfh264enc_patched"

    changed = False
    if backup.is_symlink() or backup.exists():
        if target.is_symlink() or target.exists():
            target.unlink()
        if backup.is_symlink():
            target.symlink_to(os.readlink(backup))
            backup.unlink()
        else:
            backup.replace(target)
        changed = True
    if marker.exists():
        marker.unlink()
        changed = True
    _set_user_reg_dll_override(prefix, "mfh264enc", None)
    return changed


def mfh264enc_status(paths: AppPaths, cfg: AppConfig) -> dict[str, Any]:
    prefix = cfg.effective_prefix(paths)
    sys32 = prefix / "drive_c" / "windows" / "system32"
    target = sys32 / "mfh264enc.dll"
    marker = prefix / ".ttls_mfh264enc_patched"
    bundled = find_bundled_mfh264enc_dll()
    active = marker.exists() and target.is_file()
    return {
        "active": active,
        "target_path": str(target),
        "bundled_dll": str(bundled) if bundled else "",
    }
