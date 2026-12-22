"""GE-Proton and umu-launcher discovery, installation, and runtime environment setup."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import urllib.request
from pathlib import Path
from typing import Any

from .config import (
    GE_PROTON_RELEASES_API,
    MIN_PROTON_MAJOR,
    UMU_RELEASES_API,
    AppConfig,
    AppPaths,
)

PROTON_DIR_RE = re.compile(r"GE-Proton(\d+)-(\d+)")


def extract_proton_major(name: str) -> int | None:
    match = PROTON_DIR_RE.search(name)
    if match:
        return int(match.group(1))
    generic = re.search(r"Proton[^\d]*(\d+)", name, re.I)
    if generic:
        return int(generic.group(1))
    return None


def _proton_sort_key(path: Path) -> tuple[int, int, int, str]:
    match = PROTON_DIR_RE.search(path.name)
    if match:
        return (2, int(match.group(1)), int(match.group(2)), path.name)
    major = extract_proton_major(path.name) or 0
    return (1, major, 0, path.name)


def is_valid_proton_dir(path: Path) -> bool:
    return path.is_dir() and (
        (path / "toolmanifest.vdf").exists()
        or (path / "proton").exists()
        or (path / "files" / "bin" / "wine").exists()
    )


def discover_umu_run(paths: AppPaths, cfg: AppConfig, env: dict[str, str] | None = None) -> Path | None:
    """Locate an executable umu-run binary across config, PATH, managed dir, and Lutris."""
    e = env if env is not None else os.environ
    home = Path(e.get("HOME", str(Path.home())))

    candidates: list[Path] = []
    if cfg.umu_run_path:
        candidates.append(Path(cfg.umu_run_path).expanduser())

    which_umu = shutil.which("umu-run")
    if which_umu:
        candidates.append(Path(which_umu))

    candidates.extend(
        [
            paths.managed_umu_dir / "umu-run",
            home / ".local" / "bin" / "umu-run",
            home / ".local" / "share" / "lutris" / "runtime" / "umu" / "umu-run",
            Path("/usr/bin/umu-run"),
            Path("/usr/local/bin/umu-run"),
        ]
    )

    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


def discover_proton_installations(
    paths: AppPaths, cfg: AppConfig, env: dict[str, str] | None = None
) -> list[Path]:
    """Return discovered Proton / GE-Proton directories sorted newest-first."""
    e = env if env is not None else os.environ
    home = Path(e.get("HOME", str(Path.home())))
    found: list[Path] = []
    seen: set[Path] = set()

    def _add(p: Path) -> None:
        resolved = p.expanduser().resolve()
        if resolved not in seen and is_valid_proton_dir(resolved):
            seen.add(resolved)
            found.append(resolved)

    if cfg.proton_path:
        _add(Path(cfg.proton_path))

    env_proton = e.get("PROTONPATH")
    if env_proton:
        _add(Path(env_proton))

    search_roots = [
        paths.managed_proton_dir,
        home / ".local" / "share" / "Steam" / "compatibilitytools.d",
        home / ".steam" / "root" / "compatibilitytools.d",
        home / ".steam" / "steam" / "compatibilitytools.d",
        Path("/usr/share/steam/compatibilitytools.d"),
    ]

    for root in search_roots:
        if not root.is_dir():
            continue
        for child in root.iterdir():
            if is_valid_proton_dir(child):
                _add(child)

    found.sort(key=_proton_sort_key, reverse=True)
    return found


def select_proton(paths: AppPaths, cfg: AppConfig, env: dict[str, str] | None = None) -> Path | None:
    installs = discover_proton_installations(paths, cfg, env=env)
    if not installs:
        return None
    for path in installs:
        major = extract_proton_major(path.name)
        if major is not None and major >= MIN_PROTON_MAJOR:
            return path
    return installs[0]


def _fetch_json(url: str, timeout: float = 20.0) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "tiktok-live-studio-ubuntu/1.0",
            "Accept": "application/vnd.github+json",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def download_file_resumable(url: str, dest: Path, label: str = "") -> Path:
    """Download a file with resume support using curl if available, else urllib."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_suffix(dest.suffix + ".part")

    curl = shutil.which("curl")
    if curl:
        cmd = [
            curl,
            "-fL",
            "--retry",
            "5",
            "--retry-delay",
            "3",
            "--retry-all-errors",
            "-C",
            "-",
            "-o",
            str(part),
            url,
        ]
        if label:
            print(f"[download] {label} -> {dest.name}")
        proc = subprocess.run(cmd, check=False)
        if proc.returncode != 0:
            raise RuntimeError(f"curl failed downloading {url} (exit {proc.returncode})")
        part.replace(dest)
        return dest

    # Fallback: urllib download
    if label:
        print(f"[download] {label} -> {dest.name}")
    req = urllib.request.Request(url, headers={"User-Agent": "tiktok-live-studio-ubuntu/1.0"})
    with urllib.request.urlopen(req, timeout=60) as resp, part.open("wb") as out:
        shutil.copyfileobj(resp, out, length=1024 * 256)
    part.replace(dest)
    return dest


def sha512_file(path: Path) -> str:
    h = hashlib.sha512()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def install_umu_zipapp(paths: AppPaths) -> Path:
    """Download and install the portable umu-launcher zipapp into managed_umu_dir (no sudo needed)."""
    paths.ensure_dirs()
    release = _fetch_json(UMU_RELEASES_API)
    tag = release.get("tag_name", "latest")
    assets = release.get("assets", [])
    zipapp_asset = next((a for a in assets if "zipapp" in a["name"] and a["name"].endswith(".tar")), None)
    if not zipapp_asset:
        raise RuntimeError(f"Could not find zipapp asset in umu-launcher release {tag}")

    tar_path = paths.downloads_dir / zipapp_asset["name"]
    download_file_resumable(zipapp_asset["browser_download_url"], tar_path, label=f"umu-launcher {tag}")

    with tempfile.TemporaryDirectory(prefix="umu-extract-") as tmpdir:
        tmp_path = Path(tmpdir)
        with tarfile.open(tar_path, "r:*") as tf:
            tf.extractall(tmp_path, filter="data")
        extracted_bin = next(tmp_path.rglob("umu-run"), None)
        if not extracted_bin:
            raise RuntimeError("Extracted umu-launcher archive did not contain umu-run")
        target = paths.managed_umu_dir / "umu-run"
        shutil.copy2(extracted_bin, target)
        target.chmod(target.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        return target


def install_ge_proton(paths: AppPaths, tag: str | None = None) -> Path:
    """Download, verify SHA-512, and install GE-Proton into Steam compatibilitytools.d or managed dir."""
    paths.ensure_dirs()
    if tag:
        api_url = f"https://api.github.com/repos/GloriousEggroll/proton-ge-custom/releases/tags/{tag}"
    else:
        api_url = GE_PROTON_RELEASES_API

    release = _fetch_json(api_url)
    rel_tag = release.get("tag_name", tag or "unknown")
    assets = release.get("assets", [])

    tar_asset = next(
        (
            a
            for a in assets
            if a["name"].endswith(".tar.gz")
            and ("x86_64" in a["name"] or "aarch64" not in a["name"])
        ),
        None,
    )
    sha_asset = next(
        (
            a
            for a in assets
            if a["name"].endswith(".sha512sum")
            and ("x86_64" in a["name"] or "aarch64" not in a["name"])
        ),
        None,
    )
    if not tar_asset:
        raise RuntimeError(f"Could not locate x86_64 GE-Proton tarball in release {rel_tag}")

    tar_path = paths.downloads_dir / tar_asset["name"]
    download_file_resumable(tar_asset["browser_download_url"], tar_path, label=rel_tag)

    if sha_asset:
        sha_path = paths.downloads_dir / sha_asset["name"]
        download_file_resumable(sha_asset["browser_download_url"], sha_path, label=f"{rel_tag} SHA-512")
        expected = sha_path.read_text(encoding="utf-8").strip().split()[0].lower()
        actual = sha512_file(tar_path).lower()
        if expected != actual:
            tar_path.unlink(missing_ok=True)
            raise RuntimeError(f"SHA-512 mismatch for {tar_asset['name']}: expected {expected}, got {actual}")

    dest_root = paths.managed_proton_dir
    dest_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest_root, prefix=".proton-extract-") as tmpdir:
        tmp_path = Path(tmpdir)
        with tarfile.open(tar_path, "r:gz") as tf:
            tf.extractall(tmp_path, filter="data")
        extracted_dirs = [p for p in tmp_path.iterdir() if is_valid_proton_dir(p)]
        if not extracted_dirs:
            raise RuntimeError(f"No valid GE-Proton directory found inside {tar_asset['name']}")
        src_dir = extracted_dirs[0]
        final_dir = dest_root / src_dir.name
        if final_dir.exists():
            shutil.rmtree(final_dir)
        shutil.move(str(src_dir), str(final_dir))
        return final_dir


def build_proton_env(
    paths: AppPaths,
    cfg: AppConfig,
    proton_path: Path,
    *,
    base_env: dict[str, str] | None = None,
    software_gl_override: bool | None = None,
    shm_capture_base: Path | None = None,
) -> dict[str, str]:
    """Build the full environment dictionary for launching TikTok LIVE Studio under umu-run."""
    env = dict(os.environ if base_env is None else base_env)
    prefix = cfg.effective_prefix(paths)
    prefix.mkdir(parents=True, exist_ok=True)

    env["WINEPREFIX"] = str(prefix)
    env["PROTONPATH"] = str(proton_path)
    env["GAMEID"] = "umu-default"
    env["WINEARCH"] = "win64"

    # Keep Electron/CEF rendering predictable under Wayland/XWayland
    if not cfg.use_wayland_driver:
        env.pop("PROTON_ENABLE_WAYLAND", None)
    else:
        env["PROTON_ENABLE_WAYLAND"] = "1"

    # NVIDIA hardware hints (NVAPI + CUDA + NVENC for hardware H.264/HEVC encoding)
    if cfg.enable_nvapi:
        env.setdefault("PROTON_ENABLE_NVAPI", "1")
        env.setdefault("PROTON_HIDE_NVIDIA_GPU", "0")
        env.setdefault("PROTON_NVIDIA_LIBS", "1")
        env.setdefault("PROTON_NVIDIA_NVENC", "1")
        env.setdefault("PROTON_NVIDIA_NVCUDA", "1")

    # Software / Safe GPU fallback: avoid LIBGL_ALWAYS_SOFTWARE=1 (deadlocks NVIDIA under steamrt4);
    # instead signal Electron's Chromium flags via launcher.py and mark env cleanly.
    use_sw = cfg.software_gl if software_gl_override is None else software_gl_override
    if use_sw:
        env["TTLS_SOFTWARE_RENDER"] = "1"

    # Build WINEDLLOVERRIDES
    overrides: list[str] = []
    existing_overrides = env.get("WINEDLLOVERRIDES", "").strip()
    if existing_overrides:
        overrides.append(existing_overrides)

    mmdevapi_marker = prefix / ".ttls_mmdevapi_patched"
    mmdevapi_sys32 = prefix / "drive_c" / "windows" / "system32" / "mmdevapi.dll"
    if (mmdevapi_marker.exists() and mmdevapi_sys32.exists()) or (
        cfg.mmdevapi_dll_path and Path(cfg.mmdevapi_dll_path).expanduser().exists()
    ):
        overrides.append("mmdevapi=n,b")

    bcrypt_marker = prefix / ".ttls_bcrypt_rc4_patched"
    bcrypt_sys32 = prefix / "drive_c" / "windows" / "system32" / "bcrypt.dll"
    bcrypt_wine_sys32 = prefix / "drive_c" / "windows" / "system32" / "bcrypt_wine.dll"
    if bcrypt_marker.exists() and bcrypt_sys32.exists() and bcrypt_wine_sys32.exists():
        overrides.append("bcrypt=n,b")

    mfh264_marker = prefix / ".ttls_mfh264enc_patched"
    mfh264_sys32 = prefix / "drive_c" / "windows" / "system32" / "mfh264enc.dll"
    if mfh264_marker.exists() and mfh264_sys32.exists():
        overrides.append("mfh264enc=n,b")

    if cfg.extra_winedlloverrides:
        overrides.append(cfg.extra_winedlloverrides.strip())

    if overrides:
        env["WINEDLLOVERRIDES"] = ";".join(o.strip(";") for o in overrides if o.strip(";"))

    # Native Wayland Display Capture via patched winex11.so shared memory
    if shm_capture_base is not None:
        env["WINE_SCREEN_CAPTURE_SHM"] = str(shm_capture_base)

    # Apply user custom environment variables last
    if cfg.extra_env:
        for k, v in cfg.extra_env.items():
            env[str(k)] = str(v)

    return env
