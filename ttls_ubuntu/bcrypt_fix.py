"""Wine bcrypt.dll CNG RC4 compatibility fix for TikTok LIVE Studio >= 1.41.2.

Wine's builtin bcrypt.dll (gnutls backend) returns STATUS_NOT_SUPPORTED (0xC00000BB)
for BCRYPT_RC4_ALGORITHM (L"RC4") in BCryptEncrypt / BCryptDecrypt. TikTok LIVE Studio
>= 1.41.2 (metasecml.dll) uses CNG RC4 during SDK initialization; when it fails,
MSFrameSign dereferences a NULL pointer (0xC0000005) ~1-2s after clicking Go LIVE.

This module installs a lightweight open-source MIT-licensed bcrypt.dll proxy into the
isolated Wine prefix's system32 directory alongside a copy of the active GE-Proton's
unmodified bcrypt.dll (named bcrypt_wine.dll), implementing standard RC4 while
forwarding every other CNG call directly to Wine's builtin bcrypt.
"""

from __future__ import annotations

import os
import shutil
import struct
from pathlib import Path
from typing import Any

from . import __app_name__
from .config import AppConfig, AppPaths

BCRYPT_RC4_MARKER = b"TTLS_BCRYPT_RC4_PROXY_V1"


def find_bundled_bcrypt_rc4_dll() -> Path | None:
    """Locate the bundled prebuilt bcrypt_rc4.dll inside the repo, .deb, or Snap package."""
    candidates = [
        Path(__file__).resolve().parent.parent / "assets" / "bcrypt_rc4.dll",
        Path(f"/usr/share/{__app_name__}/assets/bcrypt_rc4.dll"),
    ]
    for path in candidates:
        if path.is_file():
            return path
    return None


def validate_bcrypt_rc4_dll(dll_path: Path) -> None:
    """Verify dll_path is a valid 64-bit Windows PE DLL containing our RC4 proxy marker."""
    if not dll_path.is_file():
        raise FileNotFoundError(f"bcrypt_rc4.dll not found: {dll_path}")
    data = dll_path.read_bytes()
    if len(data) < 8192 or data[:2] != b"MZ":
        raise ValueError(f"{dll_path} is not a valid Windows PE DLL (missing MZ header).")
    pe_offset = struct.unpack_from("<I", data, 0x3C)[0]
    if pe_offset + 6 > len(data) or data[pe_offset : pe_offset + 4] != b"PE\x00\x00":
        raise ValueError(f"{dll_path} is not a valid Windows PE DLL (missing PE signature).")
    machine = struct.unpack_from("<H", data, pe_offset + 4)[0]
    if machine != 0x8664:
        raise ValueError(f"{dll_path} is not a 64-bit x86_64 DLL (machine=0x{machine:04x}).")
    if BCRYPT_RC4_MARKER not in data:
        raise ValueError(f"{dll_path} is missing the expected bcrypt RC4 proxy marker.")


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


def _find_proton_bcrypt_dll(proton_path: Path | None) -> Path | None:
    if not proton_path:
        return None
    for rel in (
        Path("files/lib/wine/x86_64-windows/bcrypt.dll"),
        Path("files/lib64/wine/x86_64-windows/bcrypt.dll"),
    ):
        cand = proton_path / rel
        if cand.is_file():
            return cand
    return None


def install_bcrypt_rc4_override(
    paths: AppPaths,
    cfg: AppConfig,
    proton_path: Path | None = None,
    source_dll: Path | None = None,
) -> Path:
    """Install the RC4-enabled bcrypt.dll proxy + Wine's bcrypt_wine.dll into the isolated prefix."""
    proxy_src = source_dll or find_bundled_bcrypt_rc4_dll()
    if proxy_src is None:
        raise FileNotFoundError(
            "Bundled assets/bcrypt_rc4.dll not found. Rebuild with `./scripts/build_bcrypt_rc4.sh`."
        )
    validate_bcrypt_rc4_dll(proxy_src)

    prefix = cfg.effective_prefix(paths)
    sys32 = prefix / "drive_c" / "windows" / "system32"
    target = sys32 / "bcrypt.dll"
    wine_copy = sys32 / "bcrypt_wine.dll"
    backup = target.with_suffix(".dll.orig")
    marker = prefix / ".ttls_bcrypt_rc4_patched"

    # Resolve the unmodified Wine builtin bcrypt.dll to install as bcrypt_wine.dll
    wine_bcrypt_src = _find_proton_bcrypt_dll(proton_path)
    if wine_bcrypt_src is None and backup.exists():
        wine_bcrypt_src = backup.resolve() if backup.is_symlink() else backup
    if wine_bcrypt_src is None and target.exists():
        # Only use existing target if it is NOT already our proxy
        try:
            if BCRYPT_RC4_MARKER not in target.read_bytes():
                wine_bcrypt_src = target.resolve() if target.is_symlink() else target
        except OSError:
            pass
    if wine_bcrypt_src is None or not wine_bcrypt_src.is_file():
        raise FileNotFoundError(
            "Could not locate GE-Proton's unmodified x86_64-windows/bcrypt.dll to pair as bcrypt_wine.dll."
        )

    _replace_prefix_file_safely(wine_bcrypt_src, wine_copy, backup_orig=False)
    _replace_prefix_file_safely(proxy_src, target, backup_orig=True)
    marker.write_text(f"{proxy_src}\n{wine_bcrypt_src}\n", encoding="utf-8")
    return target


def remove_bcrypt_rc4_override(paths: AppPaths, cfg: AppConfig) -> bool:
    """Restore original Wine bcrypt.dll symlink and remove bcrypt_wine.dll from the prefix."""
    prefix = cfg.effective_prefix(paths)
    sys32 = prefix / "drive_c" / "windows" / "system32"
    target = sys32 / "bcrypt.dll"
    wine_copy = sys32 / "bcrypt_wine.dll"
    backup = target.with_suffix(".dll.orig")
    marker = prefix / ".ttls_bcrypt_rc4_patched"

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
    if wine_copy.is_symlink() or wine_copy.exists():
        wine_copy.unlink()
        changed = True
    if marker.exists():
        marker.unlink()
        changed = True
    return changed


def bcrypt_rc4_status(paths: AppPaths, cfg: AppConfig) -> dict[str, Any]:
    prefix = cfg.effective_prefix(paths)
    sys32 = prefix / "drive_c" / "windows" / "system32"
    target = sys32 / "bcrypt.dll"
    wine_copy = sys32 / "bcrypt_wine.dll"
    marker = prefix / ".ttls_bcrypt_rc4_patched"
    bundled = find_bundled_bcrypt_rc4_dll()
    active = marker.exists() and target.is_file() and wine_copy.is_file()
    return {
        "active": active,
        "target_path": str(target),
        "wine_backend_path": str(wine_copy),
        "bundled_dll": str(bundled) if bundled else "",
    }
