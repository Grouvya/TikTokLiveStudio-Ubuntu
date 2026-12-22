"""Wayland ScreenCast Portal -> PipeWire -> v4l2loopback virtual camera bridge.

On Ubuntu Wayland, Windows process-injection capture inside Wine cannot see
native Linux windows. This module opens Ubuntu's standard XDG Desktop Portal
ScreenCast picker, receives the PipeWire stream, and writes it to a v4l2loopback
virtual camera device so TikTok LIVE Studio can add it via Add Source -> Camera.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from .config import AppConfig, AppPaths
from .system_probe import is_v4l2loopback_loaded, list_v4l2_devices


@dataclass
class CaptureOptions:
    device: str = "/dev/video10"
    width: int = 1920
    height: int = 1080
    fps: int = 30
    include_cursor: bool = True
    allow_windows: bool = True
    allow_monitors: bool = True
    pixel_format: str = "YUY2"


def build_gst_pipeline_description(pw_fd: int, node_id: int, opts: CaptureOptions) -> str:
    """Build a GStreamer launch pipeline feeding a PipeWire ScreenCast node into v4l2loopback."""
    caps = (
        f"video/x-raw,format={opts.pixel_format},"
        f"width={opts.width},height={opts.height},framerate={opts.fps}/1"
    )
    return (
        f"pipewiresrc fd={pw_fd} path={node_id} do-timestamp=true keepalive-time=1000 "
        f"resend-last=true ! "
        f"videoconvert ! "
        f"videoscale add-borders=true ! "
        f"videorate ! "
        f"{caps} ! "
        f"v4l2sink device={opts.device} sync=false"
    )


def find_virtual_camera_device(preferred: str = "/dev/video10", label_hint: str = "TikTok") -> str | None:
    """Find an existing v4l2loopback virtual camera device."""
    devices = list_v4l2_devices()
    if preferred and any(d["device"] == preferred for d in devices):
        return preferred
    for d in devices:
        label = d.get("label", "").lower()
        if label_hint.lower() in label or "virtual" in label or "loopback" in label:
            return d["device"]
    return None


def check_v4l2_capture_ready(device: str) -> tuple[bool, str]:
    """Check whether a v4l2 device currently advertises Video Capture capability to Wine/DirectShow."""
    import shutil

    if not Path(device).exists():
        return False, f"{device} does not exist (v4l2loopback not loaded)"
    v4l2_ctl = shutil.which("v4l2-ctl")
    if not v4l2_ctl:
        return True, f"{device} exists (install v4l2-utils to inspect live capabilities)"
    proc = subprocess.run(
        [v4l2_ctl, "-d", device, "--all"],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        check=False,
    )
    out = proc.stdout or ""
    if "Video Capture" in out:
        return True, f"{device} is advertising Video Capture (visible to Wine/TikTok LIVE Studio)"
    if "Video Output" in out:
        return (
            False,
            f"{device} is idle (exclusive_caps=1 hides Video Capture until a stream or standby feed is active)",
        )
    return False, f"Could not verify Video Capture capability on {device}"


def build_standby_gst_pipeline(opts: CaptureOptions) -> str:
    """Low-CPU black placeholder stream so exclusive_caps=1 v4l2loopback becomes visible to Wine."""
    return (
        f"videotestsrc is-live=true pattern=black ! "
        f"video/x-raw,format={opts.pixel_format},width={opts.width},height={opts.height},framerate=2/1 ! "
        f"v4l2sink device={opts.device} sync=false"
    )


def run_standby_foreground(paths: AppPaths, opts: CaptureOptions) -> int:
    """Publish a lightweight 2 FPS black standby feed so Wine DirectShow enumerates the virtual camera."""
    if not Path(opts.device).exists():
        raise RuntimeError(f"Virtual camera device {opts.device} does not exist.")
    _dbus, _loop_cls, GLib, Gst = _ensure_portal_and_gst()
    Gst.init(None)

    paths.ensure_dirs()
    paths.capture_pid_file.write_text(f"{os.getpid()}\n", encoding="utf-8")
    loop = GLib.MainLoop()
    desc = build_standby_gst_pipeline(opts)
    pipeline = Gst.parse_launch(desc)

    def _stop(_sig: int, _frame: Any) -> None:
        loop.quit()

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)

    if pipeline.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
        paths.capture_pid_file.unlink(missing_ok=True)
        raise RuntimeError(f"Failed to start standby stream on {opts.device}")

    paths.capture_state_file.write_text(
        json.dumps({"pid": os.getpid(), "mode": "standby", "options": asdict(opts)}, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"[capture] Standby feed active on {opts.device} ({opts.width}x{opts.height}, 2fps black)")
    try:
        loop.run()
    finally:
        pipeline.set_state(Gst.State.NULL)
        paths.capture_pid_file.unlink(missing_ok=True)
        paths.capture_state_file.unlink(missing_ok=True)
    return 0


def _subprocess_env_with_pkg() -> dict[str, str]:
    env = dict(os.environ)
    pkg_parent = str(Path(__file__).resolve().parent.parent)
    existing = env.get("PYTHONPATH", "")
    parts = [p for p in existing.split(os.pathsep) if p]
    if pkg_parent not in parts:
        parts.insert(0, pkg_parent)
    env["PYTHONPATH"] = os.pathsep.join(parts)
    return env


def spawn_standby_background(paths: AppPaths, opts: CaptureOptions) -> subprocess.Popen[Any]:
    paths.ensure_dirs()
    log_file = (paths.logs_dir / "capture-bridge.log").open("a", encoding="utf-8")
    cmd = [
        sys.executable,
        "-m",
        "ttls_ubuntu.cli",
        "capture",
        "standby",
        "--foreground",
        "--device",
        opts.device,
        "--width",
        str(opts.width),
        "--height",
        str(opts.height),
    ]
    return subprocess.Popen(
        cmd,
        env=_subprocess_env_with_pkg(),
        stdout=log_file,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )


def generate_v4l2_modprobe_configs(
    video_nr: int = 10, label: str = "TikTok Studio Capture"
) -> tuple[str, str]:
    """Return (modules-load.d content, modprobe.d content) for persistent v4l2loopback."""
    modules_load = "# Auto-load v4l2loopback for TikTok LIVE Studio Ubuntu capture bridge\nv4l2loopback\n"
    modprobe_conf = (
        "# Persistent virtual camera for TikTok LIVE Studio on Ubuntu\n"
        f'options v4l2loopback devices=1 video_nr={video_nr} card_label="{label}" exclusive_caps=1\n'
    )
    return modules_load, modprobe_conf


def extract_video_nr(device: str) -> int:
    suffix = device.replace("/dev/video", "")
    return int(suffix) if suffix.isdigit() else 10


def setup_v4l2loopback_commands(device: str, label: str) -> list[str]:
    """Return shell commands to load and persist v4l2loopback on Ubuntu."""
    nr = extract_video_nr(device)
    return [
        "sudo apt-get update && sudo apt-get install -y v4l2loopback-dkms v4l2loopback-utils",
        f'sudo modprobe v4l2loopback devices=1 video_nr={nr} card_label="{label}" exclusive_caps=1',
        "echo 'v4l2loopback' | sudo tee /etc/modules-load.d/tiktok-studio-v4l2.conf >/dev/null",
        (
            f'echo \'options v4l2loopback devices=1 video_nr={nr} '
            f'card_label="{label}" exclusive_caps=1\' '
            "| sudo tee /etc/modprobe.d/tiktok-studio-v4l2.conf >/dev/null"
        ),
    ]


def _is_pid_running(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def read_capture_status(paths: AppPaths, cfg: AppConfig) -> dict[str, Any]:
    pid = None
    running = False
    state: dict[str, Any] = {}

    if paths.capture_pid_file.exists():
        try:
            pid = int(paths.capture_pid_file.read_text(encoding="utf-8").strip())
            running = _is_pid_running(pid)
        except (OSError, ValueError):
            pid = None
            running = False

    if paths.capture_state_file.exists():
        try:
            state = json.loads(paths.capture_state_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            state = {}

    if not running and paths.capture_pid_file.exists():
        paths.capture_pid_file.unlink(missing_ok=True)

    return {
        "running": running,
        "pid": pid if running else None,
        "v4l2loopback_loaded": is_v4l2loopback_loaded(),
        "configured_device": cfg.capture_device,
        "detected_virtual_camera": find_virtual_camera_device(cfg.capture_device, cfg.capture_label),
        "v4l2_devices": list_v4l2_devices(),
        "state": state if running else {},
    }


def stop_capture_bridge(paths: AppPaths, timeout: float = 5.0) -> bool:
    """Stop a running capture bridge daemon cleanly."""
    if not paths.capture_pid_file.exists():
        return False
    try:
        pid = int(paths.capture_pid_file.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        paths.capture_pid_file.unlink(missing_ok=True)
        return False

    if not _is_pid_running(pid):
        paths.capture_pid_file.unlink(missing_ok=True)
        paths.capture_state_file.unlink(missing_ok=True)
        return False

    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return False

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _is_pid_running(pid):
            break
        time.sleep(0.1)

    if _is_pid_running(pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass

    paths.capture_pid_file.unlink(missing_ok=True)
    paths.capture_state_file.unlink(missing_ok=True)
    return True


def _ensure_portal_and_gst() -> tuple[Any, Any, Any, Any]:
    try:
        import dbus  # type: ignore
        from dbus.mainloop.glib import DBusGMainLoop  # type: ignore
        import gi  # type: ignore

        gi.require_version("Gst", "1.0")
        from gi.repository import GLib, Gst  # type: ignore
    except Exception as exc:
        raise RuntimeError(
            "Wayland capture bridge requires python3-dbus, python3-gi, and GStreamer 1.0 "
            f"(gstreamer1.0-pipewire, gstreamer1.0-plugins-good, gstreamer1.0-plugins-base). Detail: {exc}"
        ) from exc

    return dbus, DBusGMainLoop, GLib, Gst


def run_capture_foreground(paths: AppPaths, opts: CaptureOptions) -> int:
    """Open Wayland ScreenCast portal picker and stream frames to v4l2loopback until interrupted."""
    if not Path(opts.device).exists():
        raise RuntimeError(
            f"Virtual camera device {opts.device} does not exist. "
            "Load v4l2loopback first (see `tiktok-live-studio-ubuntu capture setup-v4l2`)."
        )

    dbus, DBusGMainLoop, GLib, Gst = _ensure_portal_and_gst()
    DBusGMainLoop(set_as_default=True)
    Gst.init(None)

    paths.ensure_dirs()
    paths.capture_pid_file.write_text(f"{os.getpid()}\n", encoding="utf-8")

    bus = dbus.SessionBus()
    sender_name = bus.get_unique_name()[1:].replace(".", "_")
    portal = bus.get_object("org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop")
    screencast = dbus.Interface(portal, "org.freedesktop.portal.ScreenCast")
    loop = GLib.MainLoop()

    pipeline = None
    pw_fd: int | None = None
    session_path: str | None = None
    error_holder: list[str] = []

    def _new_request_token() -> tuple[str, str]:
        token = f"ttls_{uuid.uuid4().hex[:12]}"
        req_path = f"/org/freedesktop/portal/desktop/request/{sender_name}/{token}"
        return token, req_path

    def _portal_call(call_fn: Any, on_ok: Any) -> None:
        token, req_path = _new_request_token()

        def _on_response(response: int, results: dict[str, Any]) -> None:
            bus.remove_signal_receiver(
                _on_response,
                signal_name="Response",
                dbus_interface="org.freedesktop.portal.Request",
                path=req_path,
            )
            if int(response) != 0:
                error_holder.append(
                    "Wayland ScreenCast picker was cancelled or denied by the user."
                    if int(response) == 1
                    else f"Wayland ScreenCast portal failed with response code {int(response)}."
                )
                loop.quit()
                return
            on_ok(results)

        bus.add_signal_receiver(
            _on_response,
            signal_name="Response",
            dbus_interface="org.freedesktop.portal.Request",
            path=req_path,
        )
        call_fn(token)

    def _start_pipeline(node_id: int) -> None:
        nonlocal pipeline, pw_fd
        unix_fd = screencast.OpenPipeWireRemote(session_path, dbus.Dictionary({}, signature="sv"))
        pw_fd = unix_fd.take()
        desc = build_gst_pipeline_description(pw_fd, node_id, opts)
        print(f"[capture] Streaming PipeWire node {node_id} -> {opts.device} ({opts.width}x{opts.height}@{opts.fps}fps)")
        pipeline = Gst.parse_launch(desc)

        gst_bus = pipeline.get_bus()
        gst_bus.add_signal_watch()

        def _on_gst_msg(_bus: Any, msg: Any) -> None:
            if msg.type == Gst.MessageType.ERROR:
                err, debug = msg.parse_error()
                error_holder.append(f"GStreamer error: {err} ({debug})")
                loop.quit()
            elif msg.type == Gst.MessageType.EOS:
                print("[capture] Stream ended (EOS).")
                loop.quit()

        gst_bus.connect("message", _on_gst_msg)
        state_ret = pipeline.set_state(Gst.State.PLAYING)
        if state_ret == Gst.StateChangeReturn.FAILURE:
            error_holder.append("Failed to transition GStreamer pipeline to PLAYING state.")
            loop.quit()
            return

        paths.capture_state_file.write_text(
            json.dumps(
                {
                    "pid": os.getpid(),
                    "node_id": node_id,
                    "options": asdict(opts),
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )

    def _on_start_ok(results: dict[str, Any]) -> None:
        streams = results.get("streams") or []
        if not streams:
            error_holder.append("Wayland ScreenCast portal returned no streams.")
            loop.quit()
            return
        node_id = int(streams[0][0])
        _start_pipeline(node_id)

    def _on_select_ok(_results: dict[str, Any]) -> None:
        _portal_call(
            lambda tok: screencast.Start(
                session_path,
                "",
                dbus.Dictionary({"handle_token": dbus.String(tok)}, signature="sv"),
            ),
            _on_start_ok,
        )

    def _on_create_ok(results: dict[str, Any]) -> None:
        nonlocal session_path
        session_path = str(results["session_handle"])
        source_types = (1 if opts.allow_monitors else 0) | (2 if opts.allow_windows else 0)
        if source_types == 0:
            source_types = 3
        cursor_mode = 2 if opts.include_cursor else 1
        _portal_call(
            lambda tok: screencast.SelectSources(
                session_path,
                dbus.Dictionary(
                    {
                        "handle_token": dbus.String(tok),
                        "types": dbus.UInt32(source_types),
                        "multiple": dbus.Boolean(False),
                        "cursor_mode": dbus.UInt32(cursor_mode),
                    },
                    signature="sv",
                ),
            ),
            _on_select_ok,
        )

    def _handle_signal(_signum: int, _frame: Any) -> None:
        loop.quit()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    session_token = f"ttls_sess_{uuid.uuid4().hex[:10]}"
    _portal_call(
        lambda tok: screencast.CreateSession(
            dbus.Dictionary(
                {
                    "handle_token": dbus.String(tok),
                    "session_handle_token": dbus.String(session_token),
                },
                signature="sv",
            )
        ),
        _on_create_ok,
    )

    try:
        loop.run()
    finally:
        if pipeline is not None:
            pipeline.set_state(Gst.State.NULL)
        if pw_fd is not None:
            try:
                os.close(pw_fd)
            except OSError:
                pass
        if session_path:
            try:
                sess_obj = bus.get_object("org.freedesktop.portal.Desktop", session_path)
                dbus.Interface(sess_obj, "org.freedesktop.portal.Session").Close()
            except Exception:
                pass
        paths.capture_pid_file.unlink(missing_ok=True)
        paths.capture_state_file.unlink(missing_ok=True)

    if error_holder:
        raise RuntimeError(error_holder[0])
    return 0


def spawn_capture_background(paths: AppPaths, opts: CaptureOptions) -> subprocess.Popen[Any]:
    """Start the capture bridge in a background subprocess using this Python module."""
    paths.ensure_dirs()
    log_path = paths.logs_dir / "capture-bridge.log"
    log_file = log_path.open("a", encoding="utf-8")
    cmd = [
        sys.executable,
        "-m",
        "ttls_ubuntu.cli",
        "capture",
        "start",
        "--foreground",
        "--device",
        opts.device,
        "--width",
        str(opts.width),
        "--height",
        str(opts.height),
        "--fps",
        str(opts.fps),
    ]
    if not opts.include_cursor:
        cmd.append("--no-cursor")
    return subprocess.Popen(
        cmd,
        env=_subprocess_env_with_pkg(),
        stdout=log_file,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
