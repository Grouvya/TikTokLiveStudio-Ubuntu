"""Official TikTok LIVE Studio metadata fetcher, downloader, and silent prefix installer."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import urllib.request
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .config import (
    GOLIVE_COMPAT_MD5,
    GOLIVE_COMPAT_URL,
    GOLIVE_COMPAT_VERSION,
    TIKTOK_SETTINGS_URL,
    AppConfig,
    AppPaths,
)
from .runtime import build_proton_env, discover_umu_run, download_file_resumable, select_proton

EXECUTABLE_NAMES = (
    "TikTok LIVE Studio Launcher.exe",
    "TikTok LIVE Studio.exe",
)


@dataclass
class ReleaseInfo:
    version: str
    url: str
    md5: str
    pack_size: int = 0
    release_name: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def parse_settings_release(payload: dict[str, Any]) -> ReleaseInfo:
    """Parse TikTok's webcast settings v3 JSON into a ReleaseInfo object."""
    settings = payload.get("data", {}).get("settings", {})
    win = settings.get("live_studio_downloader_windows")
    if not isinstance(win, dict):
        raise ValueError("TikTok settings response missing 'live_studio_downloader_windows'")

    url = str(win.get("url") or "").strip()
    version = str(win.get("version") or "").strip()
    md5 = str(win.get("md5") or "").strip().lower()
    if not url or not version:
        raise ValueError("TikTok settings response missing installer URL or version")

    return ReleaseInfo(
        version=version,
        url=url,
        md5=md5,
        pack_size=int(win.get("pack_size") or 0),
        release_name=str(win.get("release_name") or ""),
    )


def fetch_latest_release(timeout: float = 15.0) -> ReleaseInfo:
    req = urllib.request.Request(
        TIKTOK_SETTINGS_URL,
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return parse_settings_release(data)


def get_golive_compatible_release() -> ReleaseInfo:
    """Return metadata for the latest official unmodified TikTok LIVE Studio release verified for Go LIVE."""
    return ReleaseInfo(
        version=GOLIVE_COMPAT_VERSION,
        url=GOLIVE_COMPAT_URL,
        md5=GOLIVE_COMPAT_MD5,
        pack_size=818,
        release_name=f"TikTok LIVE Studio {GOLIVE_COMPAT_VERSION} (Go LIVE Compatible)",
    )


def is_golive_broken_version(version: str) -> bool:
    """Return True if a version is known to hit the >= 1.41.2 metasecml.dll Go LIVE crash on Wine."""
    parsed = parse_version(version)
    if not parsed:
        return False
    return parsed >= (1, 41, 0)


def find_studio_install_root(prefix: Path) -> Path:
    """Return the primary TikTok LIVE Studio installation root inside the Wine prefix."""
    drive_c = prefix / "drive_c"
    for root in (
        drive_c / "Program Files" / "TikTok LIVE Studio",
        drive_c / "Program Files (x86)" / "TikTok LIVE Studio",
        drive_c / "users" / "steamuser" / "AppData" / "Local" / "Programs" / "TikTok LIVE Studio",
    ):
        if root.is_dir():
            return root
    return drive_c / "Program Files" / "TikTok LIVE Studio"


def find_version_executable(prefix: Path, version: str) -> Path | None:
    """Locate the direct TikTok LIVE Studio.exe for a specific installed version folder (e.g. 1.40.2)."""
    drive_c = prefix / "drive_c"
    for root in (
        drive_c / "Program Files" / "TikTok LIVE Studio",
        drive_c / "Program Files (x86)" / "TikTok LIVE Studio",
        drive_c / "users" / "steamuser" / "AppData" / "Local" / "Programs" / "TikTok LIVE Studio",
    ):
        candidate = root / version / "TikTok LIVE Studio.exe"
        if candidate.is_file():
            return candidate
    return None


def _updater_cache_path(prefix: Path) -> Path:
    return prefix / "drive_c" / "users" / "steamuser" / "AppData" / "Local" / "app_shell_cache_8311"


def _readonly_system_dir_target() -> Path:
    """Return a guaranteed root-owned, non-writable system directory visible inside Wine/bwrap."""
    for candidate in (Path("/proc/bus"), Path("/usr/share/base-files"), Path("/proc")):
        if candidate.is_dir():
            return candidate
    return Path("/proc")


def apply_golive_version_pin(prefix: Path, version: str = GOLIVE_COMPAT_VERSION) -> dict[str, Any]:
    """Pin launcher_config.json to `version` and guard AppData/Local/app_shell_cache_8311 against silent auto-upgrade."""
    root = find_studio_install_root(prefix)
    cfg_file = root / "launcher_config.json"
    pinned_cfg = {
        "app_name": "TikTok LIVE Studio",
        "cur_path": version,
        "installer_path": "",
        "mid_path": "",
        "need_update": False,
        "new_mid_path": "",
        "new_path": "",
    }
    if root.is_dir():
        if cfg_file.exists():
            try:
                cfg_file.chmod(0o644)
            except OSError:
                pass
        cfg_file.write_text(json.dumps(pinned_cfg, separators=(",", ":")), encoding="utf-8")
        # Clean up any leftover backup file from earlier read-only attempts
        backup = root / "launcher_config.json.backup"
        if backup.exists():
            try:
                backup.chmod(0o644)
                backup.unlink()
            except OSError:
                pass

    # Point the background updater download folder (`app_shell_cache_8311`) at a root-owned
    # non-writable directory (e.g. /proc/bus) via symlink. Unlike a regular read-only file
    # (which Wine can unlink/recreate) or a user-owned 0555 folder (which Wine's
    # SetFileAttributesW can chmod back), a symlink to a root-owned directory appears as a
    # directory to CreateDirectoryW, cannot be chmod'd or written into, and causes TikTok's
    # silent updater to abort cleanly without launching an installer or restarting in a loop.
    cache_path = _updater_cache_path(prefix)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    target_dir = _readonly_system_dir_target()
    if cache_path.is_symlink():
        if os.readlink(cache_path) != str(target_dir):
            cache_path.unlink()
            cache_path.symlink_to(target_dir)
    else:
        if cache_path.is_dir():
            shutil.rmtree(cache_path, ignore_errors=True)
        elif cache_path.exists():
            try:
                cache_path.chmod(0o644)
            except OSError:
                pass
            cache_path.unlink(missing_ok=True)
        cache_path.symlink_to(target_dir)

    return {
        "version": version,
        "launcher_config": str(cfg_file),
        "updater_guard": str(cache_path),
        "updater_guard_target": str(target_dir),
    }


def release_golive_version_pin(prefix: Path) -> None:
    """Restore writable launcher_config.json and remove the in-app updater guard."""
    root = find_studio_install_root(prefix)
    cfg_file = root / "launcher_config.json"
    if cfg_file.is_file() and not cfg_file.is_symlink():
        try:
            cfg_file.chmod(0o644)
        except OSError:
            pass

    cache_path = _updater_cache_path(prefix)
    if cache_path.is_symlink():
        try:
            cache_path.unlink()
        except OSError:
            pass
    elif cache_path.is_file():
        try:
            cache_path.chmod(0o644)
            cache_path.unlink()
        except OSError:
            pass


def md5_file(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest().lower()


def download_official_installer(paths: AppPaths, release: ReleaseInfo) -> Path:
    """Download the official TikTok LIVE Studio Windows installer and verify MD5."""
    paths.ensure_dirs()
    filename = Path(release.url.split("?", 1)[0]).name or f"tiktok_live_studio-{release.version}-x64.exe"
    dest = paths.downloads_dir / filename

    if dest.exists() and release.md5:
        if md5_file(dest) == release.md5:
            print(f"[cache] Verified cached installer: {dest}")
            return dest
        print("[cache] Cached installer MD5 mismatch; re-downloading...")
        dest.unlink(missing_ok=True)

    download_file_resumable(release.url, dest, label=f"TikTok LIVE Studio {release.version}")

    if release.md5:
        actual = md5_file(dest)
        if actual != release.md5:
            dest.unlink(missing_ok=True)
            raise RuntimeError(
                f"Installer MD5 mismatch for {filename}: expected {release.md5}, got {actual}"
            )
    return dest


def find_studio_executable(prefix: Path) -> Path | None:
    """Locate the installed TikTok LIVE Studio executable inside a Wine prefix."""
    drive_c = prefix / "drive_c"
    if not drive_c.is_dir():
        return None

    # Check common installation paths first for speed
    common_roots = [
        drive_c / "Program Files" / "TikTok LIVE Studio",
        drive_c / "Program Files (x86)" / "TikTok LIVE Studio",
        drive_c / "users" / "steamuser" / "AppData" / "Local" / "Programs" / "TikTok LIVE Studio",
    ]
    for root in common_roots:
        if root.is_dir():
            for name in EXECUTABLE_NAMES:
                candidate = root / name
                if candidate.is_file():
                    return candidate

    # Fallback recursive search inside drive_c/Program Files* and users/*/AppData/Local
    search_dirs = [
        drive_c / "Program Files",
        drive_c / "Program Files (x86)",
        drive_c / "users",
    ]
    for base in search_dirs:
        if not base.is_dir():
            continue
        for name in EXECUTABLE_NAMES:
            for match in base.rglob(name):
                if match.is_file():
                    return match
    return None


def parse_version(ver: str) -> tuple[int, ...]:
    """Parse a dotted numeric version like '1.42.4' into a comparable tuple."""
    parts: list[int] = []
    for chunk in ver.strip().lstrip("vV").split("."):
        digits = "".join(ch for ch in chunk if ch.isdigit())
        if digits:
            parts.append(int(digits))
    return tuple(parts)


def is_newer_version(candidate: str, current: str) -> bool:
    """Return True only when candidate is strictly newer than current."""
    c_t = parse_version(candidate)
    cur_t = parse_version(current)
    if not c_t or not cur_t:
        return False
    return c_t > cur_t


def detect_installed_version(prefix: Path, paths: AppPaths) -> str:
    """Detect the real installed TikTok LIVE Studio version, preferring launcher_config.json."""
    drive_c = prefix / "drive_c"
    for root in (
        drive_c / "Program Files" / "TikTok LIVE Studio",
        drive_c / "Program Files (x86)" / "TikTok LIVE Studio",
    ):
        cfg_file = root / "launcher_config.json"
        if cfg_file.is_file():
            try:
                data = json.loads(cfg_file.read_text(encoding="utf-8"))
                cur_path = str(data.get("cur_path") or "").strip()
                if cur_path and parse_version(cur_path):
                    return cur_path
            except (OSError, json.JSONDecodeError):
                pass
    meta = read_installed_meta(paths)
    return str(meta.get("version") or "")


def read_installed_meta(paths: AppPaths) -> dict[str, Any]:
    if not paths.installed_meta_file.exists():
        return {}
    try:
        data = json.loads(paths.installed_meta_file.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def write_installed_meta(paths: AppPaths, version: str, installer_path: Path, exe_path: Path | None) -> None:
    paths.ensure_dirs()
    meta = {
        "version": version,
        "installer": str(installer_path),
        "executable": str(exe_path) if exe_path else "",
        "installed_at": datetime.now(timezone.utc).isoformat(),
    }
    paths.installed_meta_file.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")


def run_silent_install(
    paths: AppPaths,
    cfg: AppConfig,
    installer_exe: Path,
    version: str = "custom",
) -> Path | None:
    """Run the official TikTok LIVE Studio installer silently inside the Proton prefix."""
    umu = discover_umu_run(paths, cfg)
    if not umu:
        raise RuntimeError(
            "umu-run not found. Install it first via `tiktok-live-studio-ubuntu runtime install-umu`."
        )
    proton = select_proton(paths, cfg)
    if not proton:
        raise RuntimeError(
            "No GE-Proton installation found. Run `tiktok-live-studio-ubuntu runtime install-proton`."
        )

    env = build_proton_env(paths, cfg, proton)
    prefix = cfg.effective_prefix(paths)
    paths.ensure_dirs()

    # Ensure launcher_config.json is writable before running an official installer
    release_golive_version_pin(prefix)

    print(f"[install] Running silent installer inside {prefix} using {proton.name}...")
    # NSIS / Electron-builder silent flag '/S' bypasses the black-screen installer GUI under Proton.
    cmd = [str(umu), str(installer_exe), "/S"]
    proc = subprocess.run(cmd, env=env, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"Silent installer exited with status {proc.returncode}")

    exe = find_version_executable(prefix, version) or find_studio_executable(prefix)
    write_installed_meta(paths, version=version, installer_path=installer_exe, exe_path=exe)
    return exe
