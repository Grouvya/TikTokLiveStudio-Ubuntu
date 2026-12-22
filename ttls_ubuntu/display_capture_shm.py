"""Native Wayland ScreenCast -> TLSC Shared Memory Display Capture bridge for Wine/Proton.

TikTok LIVE Studio's built-in "Add source -> Display capture" uses Windows GDI BitBlt
against the X11 root window, which returns black under Wayland. Pairing a patched
winex11.so (WINE_SCREEN_CAPTURE_SHM) with this host-side Wayland portal daemon feeds
real monitor or window frames directly into TikTok's native Display Capture source.
"""

from __future__ import annotations

import hashlib
import json
import mmap
import os
import shutil
import signal
import struct
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from .config import (
    WINEX11_MATCHED_PROTON_TAG,
    WINEX11_PREBUILT_URL,
    AppConfig,
    AppPaths,
    save_config,
)
from .runtime import discover_proton_installations, download_file_resumable

CAPTURE_MAGIC = 0x43534C54  # 'TLSC' little-endian
CAPTURE_VERSION = 1
CAPTURE_HEADER_SIZE = 64
HEADER_STRUCT = struct.Struct("<IIIIIIIIQ")

MAX_CAPTURE_WIDTH = 3840
MAX_CAPTURE_HEIGHT = 2160
SHM_FILE_SIZE = CAPTURE_HEADER_SIZE + (MAX_CAPTURE_WIDTH * MAX_CAPTURE_HEIGHT * 4)


def validate_patched_winex11_so(path: Path) -> None:
    """Verify that a file is an x86-64 ELF shared library containing the WINE_SCREEN_CAPTURE_SHM hook."""
    if not path.is_file():
        raise FileNotFoundError(f"winex11.so not found at {path}")
    data = path.read_bytes()
    if len(data) < 65536 or data[:4] != b"\x7fELF":
        raise ValueError(f"{path.name} is not a valid ELF shared object")
    if data[4] != 2:  # ELFCLASS64
        raise ValueError(f"{path.name} is not 64-bit ELF")
    machine = int.from_bytes(data[18:20], "little")
    if machine != 0x3E:  # EM_X86_64
        raise ValueError(f"{path.name} is not x86-64 (e_machine=0x{machine:02x})")
    if b"WINE_SCREEN_CAPTURE_SHM" not in data:
        raise ValueError(f"{path.name} does not contain the WINE_SCREEN_CAPTURE_SHM display capture hook")


def download_and_install_winex11(
    paths: AppPaths,
    cfg: AppConfig,
    url: str = WINEX11_PREBUILT_URL,
) -> Path:
    """Download, validate, and store the patched winex11.so display capture driver."""
    paths.ensure_dirs()
    cached = paths.downloads_dir / "winex11-patched.so"
    if cached.is_file():
        try:
            validate_patched_winex11_so(cached)
            print(f"[display] Using verified cached patched winex11.so: {cached}")
        except ValueError:
            cached.unlink(missing_ok=True)

    if not cached.is_file():
        print("[display] Downloading prebuilt patched winex11.so (Wayland Display Capture hook)...")
        download_file_resumable(url, cached, label="patched winex11.so")
        try:
            validate_patched_winex11_so(cached)
        except Exception:
            cached.unlink(missing_ok=True)
            raise

    stored = paths.overrides_dir / "winex11.so"
    tmp = stored.with_suffix(".so.tmp")
    shutil.copy2(cached, tmp)
    tmp.chmod(0o755)
    tmp.replace(stored)

    cfg.winex11_so_path = str(stored)
    save_config(paths, cfg)
    return stored


def _sha256_quick(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def is_proton_compatible_with_winex11(proton_dir: Path) -> bool:
    """Return True only if proton_dir matches the exact Wine/Proton build ABI of prebuilt winex11.so."""
    return proton_dir.name.startswith(WINEX11_MATCHED_PROTON_TAG)


def find_winex11_matched_proton(paths: AppPaths, cfg: AppConfig) -> Path | None:
    """Locate an installed GE-Proton matching the prebuilt winex11.so ABI (GE-Proton11-11)."""
    for candidate in discover_proton_installations(paths, cfg):
        if is_proton_compatible_with_winex11(candidate):
            return candidate
    return None


def prepare_patched_proton(
    paths: AppPaths,
    proton_dir: Path,
    winex11_so: Path,
    *,
    allow_abi_mismatch: bool = False,
) -> Path:
    """Create a hardlinked/reflinked per-app copy of GE-Proton with patched winex11.so swapped in.

    Leaves the user's Steam GE-Proton installation completely untouched and uses ~0 extra disk space.
    Refuses to inject winex11.so into a different GE-Proton release unless allow_abi_mismatch=True
    to prevent Wine unixcall/win32u ABI deadlocks.
    """
    validate_patched_winex11_so(winex11_so)
    if not allow_abi_mismatch and not is_proton_compatible_with_winex11(proton_dir):
        raise ValueError(
            f"Refusing to inject {WINEX11_MATCHED_PROTON_TAG} winex11.so into {proton_dir.name} "
            f"(Unix driver ABI mismatch can hang Wine windows). Install {WINEX11_MATCHED_PROTON_TAG}."
        )
    rel_so = Path("files/lib/wine/x86_64-unix/winex11.so")
    if not (proton_dir / rel_so).exists():
        raise FileNotFoundError(f"Expected {rel_so} inside Proton directory {proton_dir}")

    dest = paths.patched_proton_dir
    stamp_file = dest / ".ttls_overlay_stamp.json"
    want_stamp = {
        "source_proton": str(proton_dir.resolve()),
        "winex11_sha256": _sha256_quick(winex11_so),
    }

    if dest.is_dir() and stamp_file.is_file() and (dest / rel_so).is_file():
        try:
            if json.loads(stamp_file.read_text(encoding="utf-8")) == want_stamp:
                return dest
        except (OSError, json.JSONDecodeError):
            pass

    tmp = paths.data_dir / ".proton-capture.tmp"
    if tmp.exists():
        shutil.rmtree(tmp)

    # Hardlink first (instant, 0 disk space on same filesystem), fall back to reflink/copy
    rc = subprocess.run(["cp", "-al", str(proton_dir), str(tmp)], check=False).returncode
    if rc != 0:
        rc = subprocess.run(["cp", "-a", "--reflink=auto", str(proton_dir), str(tmp)], check=False).returncode
    if rc != 0:
        shutil.copytree(proton_dir, tmp, symlinks=True)

    target_so = tmp / rel_so
    target_so.unlink(missing_ok=True)
    shutil.copy2(winex11_so, target_so)
    target_so.chmod(0o755)
    (tmp / ".ttls_overlay_stamp.json").write_text(json.dumps(want_stamp, indent=2) + "\n", encoding="utf-8")

    if dest.exists():
        shutil.rmtree(dest)
    tmp.replace(dest)
    return dest


class ShmFrameWriter:
    """Writes BGRx video frames into the TLSC shared memory buffer read by patched winex11.so."""

    def __init__(self, shm_base: Path, max_width: int = MAX_CAPTURE_WIDTH, max_height: int = MAX_CAPTURE_HEIGHT) -> None:
        self.base = shm_base
        self.shm_file = Path(f"{shm_base}.1")
        self.request_file = Path(f"{shm_base}.1.request")
        self.reset_file = Path(f"{shm_base}.1.reset")
        self.max_width = max_width
        self.max_height = max_height
        self.file_size = CAPTURE_HEADER_SIZE + (max_width * max_height * 4)
        self._fd: int | None = None
        self._mm: mmap.mmap | None = None
        self._words: memoryview | None = None
        self._seq = 0

    def open(self) -> None:
        self.shm_file.parent.mkdir(parents=True, exist_ok=True)
        self._fd = os.open(str(self.shm_file), os.O_RDWR | os.O_CREAT, 0o600)
        os.ftruncate(self._fd, self.file_size)
        self._mm = mmap.mmap(self._fd, self.file_size, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE)
        # Word-by-word writes avoid struct.pack_into zeroing width/height mid-read
        self._words = memoryview(self._mm).cast("I")
        self._seq = 0
        self._words[0] = CAPTURE_MAGIC
        self._words[1] = CAPTURE_VERSION
        self._words[2] = 0
        self._words[3] = 0
        self._words[4] = 0
        self._words[5] = 0
        self._words[6] = 0
        self._words[7] = 0
        struct.pack_into("<Q", self._mm, 32, 0)

    def clear_frame(self) -> None:
        if self._words is None:
            return
        self._words[3] = 0
        self._words[4] = 0
        self._words[5] = 0

    def write_bgrx_frame(self, width: int, height: int, data: bytes | memoryview, src_stride: int | None = None) -> bool:
        if self._mm is None or self._words is None or width <= 0 or height <= 0:
            return False
        dst_stride = width * 4
        if CAPTURE_HEADER_SIZE + dst_stride * height > self.file_size:
            return False
        stride = dst_stride if src_stride is None else src_stride
        if len(data) < stride * height:
            return False

        self._seq += 1  # odd: tell winex11.so a write is in progress
        self._words[2] = self._seq

        if stride == dst_stride:
            total = dst_stride * height
            self._mm[CAPTURE_HEADER_SIZE : CAPTURE_HEADER_SIZE + total] = data[:total]
        else:
            mv = memoryview(data)
            out_off = CAPTURE_HEADER_SIZE
            in_off = 0
            for _ in range(height):
                self._mm[out_off : out_off + dst_stride] = mv[in_off : in_off + dst_stride]
                out_off += dst_stride
                in_off += stride

        self._words[3] = width
        self._words[4] = height
        self._words[5] = dst_stride
        self._words[6] = 0
        self._seq += 1  # even: frame ready for winex11.so
        self._words[2] = self._seq
        return True

    def last_read_ms(self) -> int:
        if self._mm is None:
            return 0
        return int(struct.unpack_from("<Q", self._mm, 32)[0])

    def close(self) -> None:
        if self._words is not None:
            try:
                self.clear_frame()
                self._words.release()
            except Exception:
                pass
            self._words = None
        if self._mm is not None:
            try:
                self._mm.close()
            except Exception:
                pass
            self._mm = None
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None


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


def _subprocess_env_with_pkg() -> dict[str, str]:
    env = dict(os.environ)
    pkg_parent = str(Path(__file__).resolve().parent.parent)
    parts = [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]
    if pkg_parent not in parts:
        parts.insert(0, pkg_parent)
    env["PYTHONPATH"] = os.pathsep.join(parts)
    return env


def read_display_daemon_status(paths: AppPaths, cfg: AppConfig) -> dict[str, Any]:
    pid = None
    running = False
    state: dict[str, Any] = {}
    if paths.display_daemon_pid_file.exists():
        try:
            pid = int(paths.display_daemon_pid_file.read_text(encoding="utf-8").strip())
            running = _is_pid_running(pid)
        except (OSError, ValueError):
            pid = None
            running = False
    if not running and paths.display_daemon_pid_file.exists():
        paths.display_daemon_pid_file.unlink(missing_ok=True)
    if running and paths.display_daemon_state_file.exists():
        try:
            state = json.loads(paths.display_daemon_state_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            state = {}

    winex11_path = Path(cfg.winex11_so_path).expanduser() if cfg.winex11_so_path else paths.overrides_dir / "winex11.so"
    return {
        "running": running,
        "pid": pid if running else None,
        "winex11_installed": winex11_path.is_file(),
        "winex11_path": str(winex11_path) if winex11_path.is_file() else "",
        "shm_base": str(paths.shm_capture_base),
        "state": state,
    }


def stop_display_daemon(paths: AppPaths, timeout: float = 4.0) -> bool:
    if not paths.display_daemon_pid_file.exists():
        return False
    try:
        pid = int(paths.display_daemon_pid_file.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        paths.display_daemon_pid_file.unlink(missing_ok=True)
        return False

    if not _is_pid_running(pid):
        paths.display_daemon_pid_file.unlink(missing_ok=True)
        paths.display_daemon_state_file.unlink(missing_ok=True)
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

    paths.display_daemon_pid_file.unlink(missing_ok=True)
    paths.display_daemon_state_file.unlink(missing_ok=True)
    return True


def request_display_capture_switch(paths: AppPaths) -> None:
    """Signal the running display capture daemon to re-open Ubuntu's Wayland screen/window picker."""
    paths.ensure_dirs()
    Path(f"{paths.shm_capture_base}.1.reset").write_text(f"{time.time()}\n", encoding="utf-8")


def spawn_display_daemon_background(
    paths: AppPaths,
    *,
    pick_immediately: bool = False,
) -> subprocess.Popen[Any]:
    paths.ensure_dirs()
    log_file = (paths.logs_dir / "display-capture.log").open("a", encoding="utf-8")
    cmd = [
        sys.executable,
        "-m",
        "ttls_ubuntu.cli",
        "capture",
        "daemon",
        "--foreground",
    ]
    if pick_immediately:
        cmd.append("--pick-now")
    return subprocess.Popen(
        cmd,
        env=_subprocess_env_with_pkg(),
        stdout=log_file,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )


def run_display_capture_daemon(
    paths: AppPaths,
    cfg: AppConfig,
    *,
    pick_immediately: bool = False,
    include_cursor: bool = True,
) -> int:
    """Host-side Wayland ScreenCast Portal -> GStreamer appsink -> TLSC SHM display capture daemon."""
    try:
        import dbus  # type: ignore
        from dbus.mainloop.glib import DBusGMainLoop  # type: ignore
        import gi  # type: ignore

        gi.require_version("Gst", "1.0")
        from gi.repository import GLib, Gst  # type: ignore
    except Exception as exc:
        raise RuntimeError(
            "Native Wayland Display Capture requires python3-dbus, python3-gi, and GStreamer 1.0 "
            f"(gstreamer1.0-pipewire, gstreamer1.0-plugins-base). Detail: {exc}"
        ) from exc

    DBusGMainLoop(set_as_default=True)
    Gst.init(None)

    paths.ensure_dirs()
    paths.display_daemon_pid_file.write_text(f"{os.getpid()}\n", encoding="utf-8")

    writer = ShmFrameWriter(paths.shm_capture_base)
    writer.open()
    # Clear stale trigger files from previous sessions
    writer.request_file.unlink(missing_ok=True)
    writer.reset_file.unlink(missing_ok=True)

    bus = dbus.SessionBus()
    sender_name = bus.get_unique_name()[1:].replace(".", "_")
    portal = bus.get_object("org.freedesktop.portal.Desktop", "/org/freedesktop/portal/desktop")
    screencast = dbus.Interface(portal, "org.freedesktop.portal.ScreenCast")
    loop = GLib.MainLoop()

    state: dict[str, Any] = {
        "mode": "waiting",
        "picking": False,
        "streaming": False,
        "width": 0,
        "height": 0,
        "frames": 0,
        "pipeline": None,
        "pw_fd": None,
        "session_path": None,
        "last_cancel_ts": 0.0,
    }

    def _save_state() -> None:
        try:
            paths.display_daemon_state_file.write_text(
                json.dumps(
                    {
                        "pid": os.getpid(),
                        "mode": state["mode"],
                        "streaming": state["streaming"],
                        "picking": state["picking"],
                        "width": state["width"],
                        "height": state["height"],
                        "frames": state["frames"],
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
        except OSError:
            pass

    def _teardown_stream() -> None:
        pipe = state["pipeline"]
        state["pipeline"] = None
        if pipe is not None:
            try:
                pipe.set_state(Gst.State.NULL)
            except Exception:
                pass
        fd = state["pw_fd"]
        state["pw_fd"] = None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        sess = state["session_path"]
        state["session_path"] = None
        if sess:
            try:
                sess_obj = bus.get_object("org.freedesktop.portal.Desktop", sess)
                dbus.Interface(sess_obj, "org.freedesktop.portal.Session").Close()
            except Exception:
                pass
        state["streaming"] = False
        state["mode"] = "waiting"
        state["width"] = 0
        state["height"] = 0
        writer.clear_frame()
        _save_state()

    def _portal_call(call_fn: Any, on_ok: Any, on_fail: Any) -> None:
        token = f"ttls_shm_{uuid.uuid4().hex[:12]}"
        req_path = f"/org/freedesktop/portal/desktop/request/{sender_name}/{token}"

        def _on_response(response: int, results: dict[str, Any]) -> None:
            bus.remove_signal_receiver(
                _on_response,
                signal_name="Response",
                dbus_interface="org.freedesktop.portal.Request",
                path=req_path,
            )
            if int(response) != 0:
                on_fail(int(response))
                return
            on_ok(results)

        bus.add_signal_receiver(
            _on_response,
            signal_name="Response",
            dbus_interface="org.freedesktop.portal.Request",
            path=req_path,
        )
        call_fn(token)

    def _start_gst_for_node(node_id: int, session_path: str) -> None:
        unix_fd = screencast.OpenPipeWireRemote(session_path, dbus.Dictionary({}, signature="sv"))
        pw_fd = unix_fd.take()
        state["pw_fd"] = pw_fd
        desc = (
            f"pipewiresrc fd={pw_fd} path={node_id} do-timestamp=true keepalive-time=1000 resend-last=true ! "
            f"videorate drop-only=true max-rate=60 ! "
            f"videoflip method=automatic ! "
            f"videoconvert ! "
            f"video/x-raw,format=BGRx ! "
            f"appsink name=sink emit-signals=true max-buffers=1 drop=true sync=false"
        )
        pipe = Gst.parse_launch(desc)
        sink = pipe.get_by_name("sink")

        def _on_new_sample(appsink: Any) -> Any:
            sample = appsink.emit("pull-sample")
            if sample is None:
                return Gst.FlowReturn.OK
            caps = sample.get_caps()
            buf = sample.get_buffer()
            if caps is None or buf is None or caps.get_size() < 1:
                return Gst.FlowReturn.OK
            struct_caps = caps.get_structure(0)
            ok_w, w_val = struct_caps.get_int("width")
            ok_h, h_val = struct_caps.get_int("height")
            if not ok_w or not ok_h or w_val <= 0 or h_val <= 0:
                return Gst.FlowReturn.OK
            w = int(w_val)
            h = int(h_val)
            buf_size = int(buf.get_size())
            if buf_size < w * h * 4:
                return Gst.FlowReturn.OK
            # extract_dup returns a pure Python bytes copy, avoiding PyGObject Gst.MapInfo crashes
            raw = buf.extract_dup(0, buf_size)
            stride = buf_size // h
            if writer.write_bgrx_frame(w, h, raw, src_stride=stride):
                state["frames"] += 1
                if state["width"] != w or state["height"] != h:
                    state["width"] = w
                    state["height"] = h
                    _save_state()
            return Gst.FlowReturn.OK

        sink.connect("new-sample", _on_new_sample)

        gst_bus = pipe.get_bus()
        gst_bus.add_signal_watch()

        def _on_gst_msg(_bus: Any, msg: Any) -> None:
            if msg.type == Gst.MessageType.ERROR:
                err, debug = msg.parse_error()
                print(f"[display] GStreamer error: {err} ({debug})", flush=True)
                _teardown_stream()
            elif msg.type == Gst.MessageType.EOS:
                print("[display] Stream ended (EOS).", flush=True)
                _teardown_stream()

        gst_bus.connect("message", _on_gst_msg)
        if pipe.set_state(Gst.State.PLAYING) == Gst.StateChangeReturn.FAILURE:
            print("[display] Failed to start GStreamer pipeline.", flush=True)
            _teardown_stream()
            return

        state["pipeline"] = pipe
        state["streaming"] = True
        state["picking"] = False
        state["mode"] = "streaming"
        _save_state()
        print(f"[display] Streaming PipeWire node {node_id} -> {writer.shm_file}", flush=True)

    def _begin_portal_pick() -> None:
        if state["picking"]:
            return
        _teardown_stream()
        state["picking"] = True
        state["mode"] = "picking"
        _save_state()
        print("[display] Opening Ubuntu Wayland ScreenCast picker...", flush=True)

        def _on_fail(code: int) -> None:
            print(f"[display] ScreenCast picker cancelled/failed (code={code}).", flush=True)
            state["picking"] = False
            state["last_cancel_ts"] = time.monotonic()
            _teardown_stream()

        def _on_start_ok(results: dict[str, Any]) -> None:
            streams = results.get("streams") or []
            if not streams or not state["session_path"]:
                _on_fail(2)
                return
            node_id = int(streams[0][0])
            _start_gst_for_node(node_id, state["session_path"])

        def _on_select_ok(_results: dict[str, Any]) -> None:
            _portal_call(
                lambda tok: screencast.Start(
                    state["session_path"],
                    "",
                    dbus.Dictionary({"handle_token": dbus.String(tok)}, signature="sv"),
                ),
                _on_start_ok,
                _on_fail,
            )

        def _on_create_ok(results: dict[str, Any]) -> None:
            state["session_path"] = str(results["session_handle"])
            cursor_mode = 2 if include_cursor else 1
            _portal_call(
                lambda tok: screencast.SelectSources(
                    state["session_path"],
                    dbus.Dictionary(
                        {
                            "handle_token": dbus.String(tok),
                            "types": dbus.UInt32(1 | 2),  # Monitor + Window
                            "multiple": dbus.Boolean(False),
                            "cursor_mode": dbus.UInt32(cursor_mode),
                        },
                        signature="sv",
                    ),
                ),
                _on_select_ok,
                _on_fail,
            )

        session_token = f"ttls_shm_sess_{uuid.uuid4().hex[:10]}"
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
            _on_fail,
        )

    def _poll_triggers() -> bool:
        if writer.reset_file.exists():
            writer.reset_file.unlink(missing_ok=True)
            writer.request_file.unlink(missing_ok=True)
            _begin_portal_pick()
            return True

        if writer.request_file.exists():
            writer.request_file.unlink(missing_ok=True)
            # Avoid spamming the picker immediately if the user just clicked Cancel
            if not state["streaming"] and not state["picking"]:
                if time.monotonic() - state["last_cancel_ts"] > 4.0:
                    _begin_portal_pick()
        return True

    def _handle_signal(_sig: int, _frame: Any) -> None:
        loop.quit()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    _save_state()
    print(f"[display] Wayland SHM Display Capture daemon ready ({writer.shm_file})", flush=True)
    GLib.timeout_add(150, _poll_triggers)
    if pick_immediately:
        GLib.idle_add(_begin_portal_pick)

    try:
        loop.run()
    finally:
        _teardown_stream()
        writer.close()
        paths.display_daemon_pid_file.unlink(missing_ok=True)
        paths.display_daemon_state_file.unlink(missing_ok=True)
    return 0
