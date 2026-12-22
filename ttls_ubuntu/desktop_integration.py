"""Ubuntu GNOME Desktop icon & user application menu shortcut helpers."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any

DESKTOP_SHORTCUT_FILENAME = "TikTok LIVE Studio (Ubuntu).desktop"
APP_DESKTOP_ID = "io.github.tiktok_live_studio_ubuntu.desktop"


def get_desktop_dir(env: dict[str, str] | None = None) -> Path:
    e = env if env is not None else os.environ
    if env is None and shutil.which("xdg-user-dir"):
        proc = subprocess.run(
            ["xdg-user-dir", "DESKTOP"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            check=False,
        )
        out = proc.stdout.strip()
        if proc.returncode == 0 and out:
            return Path(out)
    home = Path(e.get("HOME", str(Path.home())))
    return home / "Desktop"


def _resolve_icon_value() -> str:
    for candidate in (
        Path("/usr/share/icons/hicolor/256x256/apps/tiktok-live-studio-ubuntu.png"),
        Path("/usr/share/icons/hicolor/scalable/apps/tiktok-live-studio-ubuntu.svg"),
        Path(__file__).resolve().parent.parent / "assets" / "tiktok-live-studio-ubuntu.svg",
    ):
        if candidate.is_file():
            # Use icon theme name if installed system-wide, else absolute path
            if str(candidate).startswith("/usr/share/icons/"):
                return "tiktok-live-studio-ubuntu"
            return str(candidate)
    return "tiktok-live-studio-ubuntu"


def _resolve_exec_command() -> str:
    if os.environ.get("SNAP_NAME") == "live-studio-for-tiktok" or shutil.which("live-studio-for-tiktok"):
        return "live-studio-for-tiktok gui"
    if shutil.which("tiktok-live-studio-ubuntu"):
        return "tiktok-live-studio-ubuntu gui"
    pkg_parent = Path(__file__).resolve().parent.parent
    return f'env PYTHONPATH="{pkg_parent}" python3 -m ttls_ubuntu gui'


def build_desktop_shortcut_content() -> str:
    icon = _resolve_icon_value()
    exec_cmd = _resolve_exec_command()
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=TikTok LIVE Studio (Ubuntu)\n"
        "GenericName=Live Streaming Studio Configurator\n"
        "Comment=Configure and run TikTok LIVE Studio on Ubuntu\n"
        f"Exec={exec_cmd}\n"
        f"Icon={icon}\n"
        "Terminal=false\n"
        "Categories=AudioVideo;Video;Recorder;\n"
        "StartupNotify=true\n"
        "StartupWMClass=io.github.tiktok_live_studio_ubuntu\n"
    )


def install_desktop_shortcut(desktop_dir: Path | None = None) -> Path:
    """Create a trusted Ubuntu GNOME Desktop icon for TikTok LIVE Studio (Ubuntu)."""
    target_dir = desktop_dir if desktop_dir is not None else get_desktop_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    shortcut = target_dir / DESKTOP_SHORTCUT_FILENAME
    shortcut.write_text(build_desktop_shortcut_content(), encoding="utf-8")
    shortcut.chmod(shortcut.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    # Mark trusted for Ubuntu GNOME Desktop Icons NG (DING) so it renders icon & launches on double-click
    if shutil.which("gio"):
        subprocess.run(
            ["gio", "set", "-t", "string", str(shortcut), "metadata::trusted", "true"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    return shortcut


def remove_desktop_shortcut(desktop_dir: Path | None = None) -> bool:
    target_dir = desktop_dir if desktop_dir is not None else get_desktop_dir()
    shortcut = target_dir / DESKTOP_SHORTCUT_FILENAME
    if shortcut.exists():
        shortcut.unlink()
        return True
    return False


def desktop_shortcut_status(desktop_dir: Path | None = None) -> dict[str, Any]:
    target_dir = desktop_dir if desktop_dir is not None else get_desktop_dir()
    shortcut = target_dir / DESKTOP_SHORTCUT_FILENAME
    return {
        "desktop_dir": str(target_dir),
        "shortcut_path": str(shortcut),
        "exists": shortcut.is_file(),
    }
