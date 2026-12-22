"""Configuration and XDG path management for TikTok LIVE Studio on Ubuntu."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

APP_ID = "tiktok-live-studio-ubuntu"
TIKTOK_SETTINGS_URL = (
    "https://webcast.tiktokv.com/service/settings/v3/"
    "?app=1&aid=8311&device_platform=win&from_aid=8311&version_code=0.0.0"
)
TIKTOK_DOWNLOAD_PAGE = "https://www.tiktok.com/studio/download"
UMU_RELEASES_API = "https://api.github.com/repos/Open-Wine-Components/umu-launcher/releases/latest"
GE_PROTON_RELEASES_API = "https://api.github.com/repos/GloriousEggroll/proton-ge-custom/releases/latest"
MMDEVAPI_PREBUILT_URL = (
    "https://raw.githubusercontent.com/Helminth117/tiktok-live-studio-linux/main/mmdevapi.dll"
)
WINEX11_PREBUILT_URL = (
    "https://raw.githubusercontent.com/Helminth117/tiktok-live-studio-linux/main/winex11.so"
)
WINEX11_MATCHED_PROTON_TAG = "GE-Proton11-11"
MIN_PROTON_MAJOR = 11  # Wine >= 10.15 required for IPHLPAPI.SetPerTcp6ConnectionEStats

# TikTok LIVE Studio >= 1.41.2 updated metasecml.dll (MSFrameSign), which currently hits an
# unhandled NULL dereference (0xC0000005) ~1-2s after clicking Go LIVE under Wine/Proton
# (tracked upstream: https://github.com/Helminth117/tiktok-live-studio-linux/issues/1).
# Official unmodified v1.40.2 is the newest release whose metasecml.dll runs cleanly on Go LIVE.
GOLIVE_COMPAT_VERSION = "1.40.2"
GOLIVE_COMPAT_URL = (
    "https://www.tiktok.com/tos-live-studio/releases/952958654/1.40.2/win32-x64/"
    "tiktok_live_studio-1.40.2-x64.exe"
)
GOLIVE_COMPAT_MD5 = "5b79fc2ce5f35a93025937b2859bb959"


@dataclass
class AppPaths:
    """Resolved XDG directories and key files for the compatibility layer."""

    config_dir: Path
    data_dir: Path
    cache_dir: Path
    runtime_dir: Path

    @classmethod
    def resolve(cls, env: dict[str, str] | None = None) -> "AppPaths":
        e = env if env is not None else os.environ
        home = Path(e.get("HOME", str(Path.home())))
        xdg_config = Path(e.get("XDG_CONFIG_HOME") or (home / ".config"))
        xdg_data = Path(e.get("XDG_DATA_HOME") or (home / ".local" / "share"))
        xdg_cache = Path(e.get("XDG_CACHE_HOME") or (home / ".cache"))
        xdg_runtime = Path(e.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")
        return cls(
            config_dir=xdg_config / APP_ID,
            data_dir=xdg_data / APP_ID,
            cache_dir=xdg_cache / APP_ID,
            runtime_dir=xdg_runtime / APP_ID,
        )

    @property
    def config_file(self) -> Path:
        return self.config_dir / "config.json"

    @property
    def installed_meta_file(self) -> Path:
        return self.data_dir / "installed.json"

    @property
    def default_prefix_dir(self) -> Path:
        return self.data_dir / "prefix"

    @property
    def managed_proton_dir(self) -> Path:
        return self.data_dir / "proton"

    @property
    def patched_proton_dir(self) -> Path:
        return self.data_dir / "proton-capture"

    @property
    def shm_capture_base(self) -> Path:
        # /dev/shm is tmpfs (RAM) and shared across steamrt4/bwrap for zero-stall 60fps capture.
        return Path(f"/dev/shm/tiktok-live-studio-ubuntu-capture-{os.getuid()}")

    @property
    def display_daemon_pid_file(self) -> Path:
        return self.runtime_dir / "display_capture.pid"

    @property
    def display_daemon_state_file(self) -> Path:
        return self.runtime_dir / "display_capture_state.json"

    @property
    def managed_umu_dir(self) -> Path:
        return self.data_dir / "umu"

    @property
    def overrides_dir(self) -> Path:
        return self.data_dir / "overrides"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def downloads_dir(self) -> Path:
        return self.cache_dir / "downloads"

    @property
    def capture_pid_file(self) -> Path:
        return self.runtime_dir / "capture.pid"

    @property
    def capture_state_file(self) -> Path:
        return self.runtime_dir / "capture_state.json"

    @property
    def audio_state_file(self) -> Path:
        return self.runtime_dir / "audio_state.json"

    def ensure_dirs(self) -> None:
        for directory in (
            self.config_dir,
            self.data_dir,
            self.cache_dir,
            self.logs_dir,
            self.downloads_dir,
            self.overrides_dir,
            self.managed_proton_dir,
            self.managed_umu_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)
        try:
            self.runtime_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass


@dataclass
class AppConfig:
    """User-configurable settings for the TikTok LIVE Studio compatibility layer."""

    prefix_path: str = ""
    proton_path: str = ""
    umu_run_path: str = ""
    auto_update: bool = True
    auto_install_bcrypt_rc4: bool = True  # Implements Wine CNG RC4 (fixes >=1.41.2 metasecml.dll Go LIVE crash)
    auto_install_mfh264enc: bool = True  # Implements Windows H.264 MFT via OpenH264 (fixes h264_mf codec error)
    pin_golive_compatible_version: bool = False  # Optional legacy v1.40.2 pin (not needed with bcrypt RC4 fix)
    auto_install_mmdevapi: bool = True
    auto_install_winex11: bool = True
    auto_standby_camera: bool = False
    software_gl: bool = False
    enable_nvapi: bool = True
    use_wayland_driver: bool = False  # XWayland is more stable for Electron/CEF under Wine
    mmdevapi_dll_path: str = ""
    winex11_so_path: str = ""
    capture_device: str = "/dev/video10"
    capture_label: str = "TikTok Studio Capture"
    capture_width: int = 1920
    capture_height: int = 1080
    capture_fps: int = 30
    audio_mix_sink_name: str = "tiktok_studio_mix"
    audio_mix_source_name: str = "tiktok_studio_mic"
    extra_winedlloverrides: str = ""
    extra_env: dict[str, str] | None = None

    def effective_prefix(self, paths: AppPaths) -> Path:
        if self.prefix_path:
            return Path(self.prefix_path).expanduser()
        return paths.default_prefix_dir

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        if data["extra_env"] is None:
            data["extra_env"] = {}
        return data

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "AppConfig":
        valid_fields = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in raw.items() if k in valid_fields}
        cfg = cls(**filtered)
        if cfg.extra_env is None:
            cfg.extra_env = {}
        return cfg


def load_config(paths: AppPaths) -> AppConfig:
    if not paths.config_file.exists():
        cfg = AppConfig(extra_env={})
        return cfg
    try:
        raw = json.loads(paths.config_file.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return AppConfig.from_dict(raw)
    except (OSError, json.JSONDecodeError):
        pass
    return AppConfig(extra_env={})


def save_config(paths: AppPaths, cfg: AppConfig) -> None:
    paths.config_dir.mkdir(parents=True, exist_ok=True)
    tmp = paths.config_file.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cfg.to_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(paths.config_file)
