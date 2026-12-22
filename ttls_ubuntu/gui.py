"""Native Ubuntu GTK 4 + Libadwaita GUI for the TikTok LIVE Studio compatibility layer."""

from __future__ import annotations

import os
import queue
import shutil
import subprocess
import sys
import threading
import traceback
from pathlib import Path
from typing import Any, Callable

from . import __app_name__, __version__
from .audio_bridge import (
    audio_status,
    download_and_install_mmdevapi,
    install_mmdevapi_override,
    remove_mmdevapi_override,
    setup_audio_mix,
    teardown_audio_mix,
)
from .capture_bridge import (
    CaptureOptions,
    find_virtual_camera_device,
    read_capture_status,
    setup_v4l2loopback_commands,
    spawn_capture_background,
    spawn_standby_background,
    stop_capture_bridge,
)
from .config import GOLIVE_COMPAT_VERSION, AppConfig, AppPaths, load_config, save_config
from .desktop_integration import install_desktop_shortcut, remove_desktop_shortcut
from .display_capture_shm import (
    download_and_install_winex11,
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
    get_golive_compatible_release,
    read_installed_meta,
    release_golive_version_pin,
    run_silent_install,
)
from .launcher import inspect_app_debug_summary, start_studio_process
from .runtime import (
    build_proton_env,
    discover_proton_installations,
    discover_umu_run,
    install_ge_proton,
    install_umu_zipapp,
    select_proton,
)
from .setup_manager import install_system_deps_elevated, run_full_auto_setup
from .system_probe import SystemReport, run_doctor

CUSTOM_CSS = """
.ttls-hero {
    background: linear-gradient(135deg, alpha(#25f4ee, 0.14), alpha(#fe2c55, 0.14));
    border: 1px solid alpha(@borders, 0.7);
    border-radius: 16px;
    padding: 20px;
}
.ttls-launch-btn {
    background: linear-gradient(135deg, #fe2c55, #d91e48);
    color: #ffffff;
    font-weight: 700;
    padding: 10px 22px;
    border-radius: 999px;
}
.ttls-launch-btn:hover {
    background: linear-gradient(135deg, #ff3e64, #e62550);
}
.ttls-badge-ok {
    background-color: alpha(#2ec27e, 0.18);
    color: #2ec27e;
    border-radius: 999px;
    padding: 3px 10px;
    font-weight: 700;
    font-size: 0.85em;
}
.ttls-badge-warn {
    background-color: alpha(#e5a50a, 0.20);
    color: #e5a50a;
    border-radius: 999px;
    padding: 3px 10px;
    font-weight: 700;
    font-size: 0.85em;
}
.ttls-badge-fail {
    background-color: alpha(#e01b24, 0.20);
    color: #e01b24;
    border-radius: 999px;
    padding: 3px 10px;
    font-weight: 700;
    font-size: 0.85em;
}
.ttls-log-view {
    font-family: monospace;
    font-size: 12px;
}
"""

CAPTURE_PRESETS: list[tuple[str, int, int]] = [
    ("Landscape Full HD (1920×1080)", 1920, 1080),
    ("Portrait TikTok 9:16 (1080×1920)", 1080, 1920),
    ("Landscape HD (1280×720)", 1280, 720),
    ("Portrait HD 9:16 (720×1280)", 720, 1280),
]


def _load_gtk_adw() -> tuple[Any, Any, Any, Any, Any]:
    try:
        import gi  # type: ignore

        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # type: ignore
    except Exception as exc:
        raise RuntimeError(
            "GTK 4 and Libadwaita Python bindings are required for the GUI.\n"
            "Install on Ubuntu with: sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1\n"
            f"Detail: {exc}"
        ) from exc
    return Adw, Gdk, Gio, GLib, Gtk


def _find_asset_icon() -> Path | None:
    candidates = [
        Path(__file__).resolve().parent.parent / "assets" / "tiktok-live-studio-ubuntu.svg",
        Path("/usr/share/icons/hicolor/scalable/apps/tiktok-live-studio-ubuntu.svg"),
    ]
    for p in candidates:
        if p.is_file():
            return p
    return None


def _find_helper_script(name: str) -> Path | None:
    candidates = [
        Path(__file__).resolve().parent.parent / "scripts" / name,
        Path(f"/usr/share/{__app_name__}/scripts/{name}"),
    ]
    for p in candidates:
        if p.is_file():
            return p
    return None


class _QueueWriter:
    """Thread-safe stream redirector into the GUI log buffer."""

    def __init__(self, q: queue.Queue[str]) -> None:
        self._q = q

    def write(self, text: str) -> int:
        if text:
            self._q.put(text)
        return len(text)

    def flush(self) -> None:
        return None


def launch_gui(argv: list[str] | None = None) -> int:
    """Start the GTK 4 + Libadwaita Control Center application."""
    Adw, Gdk, Gio, GLib, Gtk = _load_gtk_adw()

    class MainWindow(Adw.ApplicationWindow):
        def __init__(self, app: Any) -> None:
            super().__init__(application=app, title="TikTok LIVE Studio — Ubuntu")
            self.set_default_size(940, 720)
            self.set_size_request(760, 560)

            self.paths = AppPaths.resolve()
            self.paths.ensure_dirs()
            self.cfg = load_config(self.paths)
            self._busy = False
            self._studio_proc: subprocess.Popen[bytes] | None = None
            self._studio_started_capture = False
            self._studio_started_audio = False
            self._log_queue: queue.Queue[str] = queue.Queue()
            self._discovered_protons: list[Path] = []
            self._health_rows: list[Any] = []
            self._updating_widgets = False

            self._install_css()
            self._build_ui()

            GLib.timeout_add(120, self._drain_log_queue)
            GLib.idle_add(self.refresh_all_async)

        def _install_css(self) -> None:
            provider = Gtk.CssProvider()
            provider.load_from_data(CUSTOM_CSS.encode("utf-8"))
            display = Gdk.Display.get_default()
            if display is not None:
                Gtk.StyleContext.add_provider_for_display(
                    display,
                    provider,
                    Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
                )

        def _build_ui(self) -> None:
            self.toast_overlay = Adw.ToastOverlay()
            self.set_content(self.toast_overlay)

            toolbar_view = Adw.ToolbarView()
            self.toast_overlay.set_child(toolbar_view)

            # Header bar with ViewSwitcher + Refresh + Activity Spinner
            header = Adw.HeaderBar()
            toolbar_view.add_top_bar(header)

            self.stack = Adw.ViewStack()
            switcher = Adw.ViewSwitcher()
            switcher.set_stack(self.stack)
            switcher.set_policy(Adw.ViewSwitcherPolicy.WIDE)
            header.set_title_widget(switcher)

            self.spinner = Gtk.Spinner()
            self.spinner.set_visible(False)
            header.pack_end(self.spinner)

            refresh_btn = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
            refresh_btn.set_tooltip_text("Refresh system diagnostics")
            refresh_btn.connect("clicked", lambda _b: self.refresh_all_async())
            header.pack_end(refresh_btn)

            # Native Libadwaita primary hamburger menu button
            menu = Gio.Menu()
            section_actions = Gio.Menu()
            section_actions.append("Auto-Setup Everything", "win.auto_setup")
            section_actions.append("Analyze TikTok Logs", "win.analyze_logs")
            section_actions.append("Create Desktop Icon", "win.create_desktop_icon")
            section_actions.append("Remove Desktop Icon", "win.remove_desktop_icon")
            menu.append_section(None, section_actions)

            section_folders = Gio.Menu()
            section_folders.append("Open Wine Prefix Folder", "win.open_prefix")
            section_folders.append("Open Logs Folder", "win.open_logs")
            section_folders.append("Open Config Folder", "win.open_config")
            menu.append_section(None, section_folders)

            section_app = Gio.Menu()
            section_app.append("About TikTok LIVE Studio (Ubuntu)", "win.about")
            section_app.append("Quit", "app.quit")
            menu.append_section(None, section_app)

            menu_btn = Gtk.MenuButton()
            menu_btn.set_icon_name("open-menu-symbolic")
            menu_btn.set_tooltip_text("Main Menu")
            menu_btn.set_menu_model(menu)
            header.pack_end(menu_btn)

            self._register_window_actions()

            toolbar_view.set_content(self.stack)

            # Build 4 main pages
            self._build_dashboard_page()
            self._build_bridges_page()
            self._build_runtime_page()
            self._build_logs_page()

            # Subtle bottom status bar
            status_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            status_bar.set_margin_start(16)
            status_bar.set_margin_end(16)
            status_bar.set_margin_top(6)
            status_bar.set_margin_bottom(6)
            self.status_label = Gtk.Label(label=f"Ready — Ubuntu Compatibility Layer v{__version__}")
            self.status_label.set_xalign(0.0)
            self.status_label.add_css_class("dim-label")
            self.status_label.set_hexpand(True)
            status_bar.append(self.status_label)
            toolbar_view.add_bottom_bar(status_bar)

        def _register_window_actions(self) -> None:
            actions = {
                "auto_setup": lambda _a, _p: self._on_auto_setup_all_clicked(None),
                "analyze_logs": lambda _a, _p: (
                    self.stack.set_visible_child_name("logs"),
                    self._on_analyze_debug_logs(None),
                ),
                "create_desktop_icon": lambda _a, _p: self._on_create_desktop_icon(),
                "remove_desktop_icon": lambda _a, _p: self._on_remove_desktop_icon(),
                "open_prefix": lambda _a, _p: self._on_open_prefix_folder(None),
                "open_logs": lambda _a, _p: self._on_open_logs_folder(None),
                "open_config": lambda _a, _p: self._on_open_config_folder(),
                "about": lambda _a, _p: self._on_show_about(),
            }
            for name, handler in actions.items():
                act = Gio.SimpleAction.new(name, None)
                act.connect("activate", handler)
                self.add_action(act)

        def _on_create_desktop_icon(self) -> None:
            try:
                shortcut = install_desktop_shortcut()
                self.show_toast(f"Created Desktop icon: {shortcut.name}")
            except Exception as exc:
                self.show_toast(f"Could not create Desktop icon: {exc}", timeout=5)

        def _on_remove_desktop_icon(self) -> None:
            removed = remove_desktop_shortcut()
            self.show_toast("Removed Desktop icon." if removed else "No Desktop icon found.")

        def _on_open_config_folder(self) -> None:
            self.paths.config_dir.mkdir(parents=True, exist_ok=True)
            subprocess.Popen(["xdg-open", str(self.paths.config_dir)])

        def _on_show_about(self) -> None:
            about = Adw.AboutDialog(
                application_name="TikTok LIVE Studio (Ubuntu)",
                application_icon="tiktok-live-studio-ubuntu",
                version=__version__,
                comments=(
                    "Ubuntu 24.04/26.04 compatibility layer running TikTok LIVE Studio "
                    "via GE-Proton, umu-launcher, PipeWire audio, and Wayland Display Capture."
                ),
                license_type=Gtk.License.MIT_X11,
            )
            about.present(self)

        # ---- Page 1: Dashboard ----
        def _build_dashboard_page(self) -> None:
            page = Adw.PreferencesPage()

            # Hero card inside a custom group
            hero_group = Adw.PreferencesGroup()
            hero_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
            hero_box.add_css_class("ttls-hero")

            top_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
            icon_path = _find_asset_icon()
            if icon_path:
                img = Gtk.Image.new_from_file(str(icon_path))
                img.set_pixel_size(64)
            else:
                img = Gtk.Image.new_from_icon_name("camera-video-symbolic")
                img.set_pixel_size(56)
            top_row.append(img)

            title_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            title_col.set_hexpand(True)
            title_lbl = Gtk.Label(label="TikTok LIVE Studio on Ubuntu")
            title_lbl.add_css_class("title-1")
            title_lbl.set_xalign(0.0)
            self.hero_subtitle = Gtk.Label(label="Checking installation and runtime status...")
            self.hero_subtitle.add_css_class("dim-label")
            self.hero_subtitle.set_xalign(0.0)
            self.hero_subtitle.set_wrap(True)
            title_col.append(title_lbl)
            title_col.append(self.hero_subtitle)
            top_row.append(title_col)

            self.launch_btn = Gtk.Button(label="Launch Studio")
            self.launch_btn.add_css_class("ttls-launch-btn")
            self.launch_btn.set_valign(Gtk.Align.CENTER)
            self.launch_btn.connect("clicked", self._on_launch_clicked)
            top_row.append(self.launch_btn)
            hero_box.append(top_row)

            # Launch options & quick actions row
            opts_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            opts_row.set_homogeneous(False)
            self.chk_with_capture = Gtk.CheckButton(label="Auto-start Wayland Capture")
            self.chk_with_audio = Gtk.CheckButton(label="Auto-start PipeWire Audio Mix")
            self.chk_software_gl = Gtk.CheckButton(label="Software GL Fallback")
            self.chk_software_gl.set_active(self.cfg.software_gl)

            opts_row.append(self.chk_with_capture)
            opts_row.append(self.chk_with_audio)
            opts_row.append(self.chk_software_gl)
            hero_box.append(opts_row)

            quick_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            self.btn_quick_setup = Gtk.Button(label="Auto-Setup Everything")
            self.btn_quick_setup.add_css_class("suggested-action")
            self.btn_quick_setup.set_tooltip_text(
                "Automatically download & configure umu, GE-Proton, patched mmdevapi.dll, TikTok LIVE Studio, and v4l2loopback"
            )
            self.btn_quick_setup.connect("clicked", self._on_auto_setup_all_clicked)
            self.btn_quick_capture = Gtk.Button(label="Pick Wayland Screen/Window")
            self.btn_quick_capture.connect("clicked", self._on_capture_switch_clicked)
            self.btn_quick_deps = Gtk.Button(label="Install Ubuntu Deps (pkexec)")
            self.btn_quick_deps.connect("clicked", self._on_install_sys_deps_clicked)

            quick_row.append(self.btn_quick_setup)
            quick_row.append(self.btn_quick_capture)
            quick_row.append(self.btn_quick_deps)
            hero_box.append(quick_row)

            hero_group.add(hero_box)
            page.add(hero_group)

            # System health diagnostics group
            self.health_group = Adw.PreferencesGroup(
                title="System Compatibility Diagnostics",
                description="Live checks across Ubuntu, GPU/Vulkan, umu-launcher, GE-Proton, PipeWire, and Wayland capture.",
            )
            page.add(self.health_group)

            scroll_page = self.stack.add_titled_with_icon(
                page, "overview", "Dashboard", "applications-multimedia-symbolic"
            )
            scroll_page.set_needs_attention(False)

        # ---- Page 2: Capture & Audio Bridges ----
        def _build_bridges_page(self) -> None:
            page = Adw.PreferencesPage()

            # Wayland Capture group
            cap_group = Adw.PreferencesGroup(
                title="Wayland Display Capture Bridge (Native TikTok Display Capture)",
                description="Hooks TikTok LIVE Studio's built-in 'Add source → Display capture' via patched winex11.so + Ubuntu Wayland ScreenCast Portal shared memory.",
            )

            self.cap_status_row = Adw.ActionRow(
                title="Native Display Capture Status",
                subtitle="Checking winex11.so and Wayland Display Capture daemon...",
            )
            self.cap_badge = Gtk.Label(label="STOPPED")
            self.cap_badge.add_css_class("ttls-badge-warn")
            self.cap_badge.set_valign(Gtk.Align.CENTER)
            self.cap_status_row.add_suffix(self.cap_badge)
            cap_group.add(self.cap_status_row)

            self.winex11_row = Adw.ActionRow(
                title="winex11.so Wayland Display Capture Hook",
                subtitle="Checking...",
            )
            btn_dl_winex11 = Gtk.Button(label="Auto-Download winex11.so")
            btn_dl_winex11.add_css_class("suggested-action")
            btn_dl_winex11.set_valign(Gtk.Align.CENTER)
            btn_dl_winex11.connect("clicked", self._on_auto_download_winex11)
            self.winex11_row.add_suffix(btn_dl_winex11)
            cap_group.add(self.winex11_row)

            # Preset ComboRow
            preset_model = Gtk.StringList.new([p[0] for p in CAPTURE_PRESETS])
            self.cap_preset_row = Adw.ComboRow(title="Capture Framing", model=preset_model)
            self._select_preset_for_config()
            self.cap_preset_row.connect("notify::selected", self._on_capture_preset_changed)
            cap_group.add(self.cap_preset_row)

            # FPS ComboRow
            fps_model = Gtk.StringList.new(["30 FPS", "60 FPS"])
            self.cap_fps_row = Adw.ComboRow(title="Frame Rate", model=fps_model)
            self.cap_fps_row.set_selected(1 if self.cfg.capture_fps >= 60 else 0)
            self.cap_fps_row.connect("notify::selected", self._on_capture_fps_changed)
            cap_group.add(self.cap_fps_row)

            # Virtual camera device EntryRow
            self.cap_device_row = Adw.EntryRow(title="v4l2loopback Device")
            self.cap_device_row.set_text(self.cfg.capture_device)
            self.cap_device_row.connect("changed", self._on_capture_device_changed)
            cap_group.add(self.cap_device_row)

            self.cap_cursor_row = Adw.SwitchRow(
                title="Include Mouse Cursor",
                subtitle="Embed cursor inside the Wayland capture stream",
            )
            self.cap_cursor_row.set_active(True)
            cap_group.add(self.cap_cursor_row)

            # Capture action buttons
            cap_btn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            cap_btn_box.set_margin_top(8)
            btn_start_cap = Gtk.Button(label="Start Capture")
            btn_start_cap.add_css_class("suggested-action")
            btn_start_cap.connect("clicked", self._on_capture_start_clicked)

            btn_switch_cap = Gtk.Button(label="Switch Screen / Window")
            btn_switch_cap.connect("clicked", self._on_capture_switch_clicked)

            btn_stop_cap = Gtk.Button(label="Stop Capture")
            btn_stop_cap.add_css_class("destructive-action")
            btn_stop_cap.connect("clicked", self._on_capture_stop_clicked)

            btn_standby_cap = Gtk.Button(label="Standby Camera")
            btn_standby_cap.set_tooltip_text(
                "Publish a lightweight 2 FPS black frame to /dev/video10 so TikTok detects the virtual camera before you pick a screen"
            )
            btn_standby_cap.connect("clicked", self._on_capture_standby_clicked)

            btn_setup_v4l = Gtk.Button(label="Setup v4l2loopback…")
            btn_setup_v4l.connect("clicked", self._on_v4l2_setup_dialog)

            for b in (btn_start_cap, btn_switch_cap, btn_standby_cap, btn_stop_cap, btn_setup_v4l):
                cap_btn_box.append(b)
            cap_group.add(cap_btn_box)
            page.add(cap_group)

            # Audio Bridge & mmdevapi group
            aud_group = Adw.PreferencesGroup(
                title="PipeWire Audio &amp; mmdevapi Topology Fix",
                description="Route desktop + mic audio via PipeWire and apply the Wine IDeviceTopology fix if TikTok shows 'No audio found'.",
            )

            self.audio_server_row = Adw.ActionRow(title="Audio Server", subtitle="Inspecting PipeWire...")
            aud_group.add(self.audio_server_row)

            self.audio_mix_row = Adw.ActionRow(
                title="PipeWire Virtual Audio Mix",
                subtitle="Creates TikTok_Studio_Audio_Mix sink + TikTok_Studio_Virtual_Mic source",
            )
            mix_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            mix_btns.set_valign(Gtk.Align.CENTER)
            self.btn_audio_mix_on = Gtk.Button(label="Enable Mix")
            self.btn_audio_mix_on.connect("clicked", self._on_audio_setup_mix)
            self.btn_audio_mix_off = Gtk.Button(label="Teardown")
            self.btn_audio_mix_off.connect("clicked", self._on_audio_teardown_mix)
            mix_btns.append(self.btn_audio_mix_on)
            mix_btns.append(self.btn_audio_mix_off)
            self.audio_mix_row.add_suffix(mix_btns)
            aud_group.add(self.audio_mix_row)

            self.mmdevapi_row = Adw.ActionRow(
                title="mmdevapi.dll Audio Topology Override",
                subtitle="Not installed",
            )
            mm_btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            mm_btns.set_valign(Gtk.Align.CENTER)
            btn_mm_auto = Gtk.Button(label="Auto-Download DLL")
            btn_mm_auto.add_css_class("suggested-action")
            btn_mm_auto.connect("clicked", self._on_auto_download_mmdevapi)
            btn_mm_pick = Gtk.Button(label="Local DLL…")
            btn_mm_pick.connect("clicked", self._on_pick_mmdevapi_dll)
            btn_mm_build = Gtk.Button(label="Build")
            btn_mm_build.set_tooltip_text("Compile patched mmdevapi.dll from Wine source locally")
            btn_mm_build.connect("clicked", self._on_build_mmdevapi)
            btn_mm_remove = Gtk.Button(label="Restore")
            btn_mm_remove.connect("clicked", self._on_remove_mmdevapi)
            mm_btns.append(btn_mm_auto)
            mm_btns.append(btn_mm_pick)
            mm_btns.append(btn_mm_build)
            mm_btns.append(btn_mm_remove)
            self.mmdevapi_row.add_suffix(mm_btns)
            aud_group.add(self.mmdevapi_row)

            page.add(aud_group)
            self.stack.add_titled_with_icon(
                page, "bridges", "Capture & Audio", "audio-card-symbolic"
            )

        # ---- Page 3: Runtime, Prefix & Settings ----
        def _build_runtime_page(self) -> None:
            page = Adw.PreferencesPage()

            rt_group = Adw.PreferencesGroup(
                title="Proton &amp; umu-launcher Runtime",
                description="GE-Proton 11+ (Wine ≥ 10.15) is required for TikTok LIVE Studio networking and Electron/CEF.",
            )

            self.umu_row = Adw.ActionRow(title="umu-launcher", subtitle="Searching...")
            btn_umu = Gtk.Button(label="Install Portable umu")
            btn_umu.set_valign(Gtk.Align.CENTER)
            btn_umu.connect("clicked", self._on_install_umu)
            self.umu_row.add_suffix(btn_umu)
            rt_group.add(self.umu_row)

            self.proton_combo = Adw.ComboRow(
                title="Active GE-Proton Runtime",
                subtitle="Detected in Steam compatibilitytools.d and local managed directory",
            )
            self.proton_combo.connect("notify::selected", self._on_proton_selected)
            rt_group.add(self.proton_combo)

            dl_proton_row = Adw.ActionRow(
                title="Download Latest GE-Proton",
                subtitle="Fetches latest x86_64 release from GloriousEggroll/proton-ge-custom with SHA-512 verification",
            )
            btn_dl_proton = Gtk.Button(label="Download Latest")
            btn_dl_proton.set_valign(Gtk.Align.CENTER)
            btn_dl_proton.connect("clicked", self._on_install_proton)
            dl_proton_row.add_suffix(btn_dl_proton)
            rt_group.add(dl_proton_row)

            page.add(rt_group)

            # Prefix maintenance group
            pfx_group = Adw.PreferencesGroup(
                title="Isolated Wine Prefix &amp; Application",
                description="Manage the dedicated TikTok LIVE Studio prefix without touching system Wine.",
            )
            self.prefix_row = Adw.ActionRow(
                title="Prefix Location",
                subtitle=str(self.cfg.effective_prefix(self.paths)),
            )
            btn_open_pfx = Gtk.Button(label="Open Folder")
            btn_open_pfx.set_valign(Gtk.Align.CENTER)
            btn_open_pfx.connect("clicked", self._on_open_prefix_folder)
            self.prefix_row.add_suffix(btn_open_pfx)
            pfx_group.add(self.prefix_row)

            pfx_actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            pfx_actions.set_margin_top(8)

            btn_install_compat = Gtk.Button(label=f"Install Go LIVE Build (v{GOLIVE_COMPAT_VERSION})")
            btn_install_compat.add_css_class("suggested-action")
            btn_install_compat.set_tooltip_text(
                f"Downloads & pins official unmodified TikTok LIVE Studio v{GOLIVE_COMPAT_VERSION}, "
                "preventing the >= 1.41.2 metasecml.dll crash when clicking Go LIVE"
            )
            btn_install_compat.connect("clicked", self._on_install_compat_clicked)

            btn_install_off = Gtk.Button(label="Install Latest CDN")
            btn_install_off.connect("clicked", self._on_install_latest_clicked)

            btn_install_exe = Gtk.Button(label="Install Local .exe…")
            btn_install_exe.connect("clicked", self._on_install_local_exe)

            btn_winecfg = Gtk.Button(label="Open winecfg")
            btn_winecfg.connect("clicked", self._on_open_winecfg)

            btn_reset_pfx = Gtk.Button(label="Reset Prefix")
            btn_reset_pfx.add_css_class("destructive-action")
            btn_reset_pfx.connect("clicked", self._on_reset_prefix)

            for b in (btn_install_compat, btn_install_off, btn_install_exe, btn_winecfg, btn_reset_pfx):
                pfx_actions.append(b)
            pfx_group.add(pfx_actions)
            page.add(pfx_group)

            # Preferences toggles
            cfg_group = Adw.PreferencesGroup(title="Compatibility Options")
            self.sw_auto_bcrypt = Adw.SwitchRow(
                title="Auto-Install Wine RC4 Crypto Fix (bcrypt.dll)",
                subtitle=(
                    "Provides standard Windows CNG RC4 in Wine bcrypt.dll — fixes the Go LIVE crash "
                    "in metasecml.dll on TikTok LIVE Studio >= 1.41.2 (including 1.42.4+)"
                ),
            )
            self.sw_auto_bcrypt.set_active(self.cfg.auto_install_bcrypt_rc4)
            self.sw_auto_bcrypt.connect("notify::active", self._on_cfg_toggle("auto_install_bcrypt_rc4"))
            cfg_group.add(self.sw_auto_bcrypt)

            self.sw_auto_mfh264 = Adw.SwitchRow(
                title="Auto-Install H.264 Encoder MFT Fix (mfh264enc.dll)",
                subtitle=(
                    "Replaces GE-Proton11's stub Media Foundation H.264 encoder with OpenH264 — "
                    "fixes 'Codec not available' errors that stop the stream on Go LIVE"
                ),
            )
            self.sw_auto_mfh264.set_active(self.cfg.auto_install_mfh264enc)
            self.sw_auto_mfh264.connect("notify::active", self._on_cfg_toggle("auto_install_mfh264enc"))
            cfg_group.add(self.sw_auto_mfh264)

            self.sw_pin_golive = Adw.SwitchRow(
                title=f"Pin Legacy Build (v{GOLIVE_COMPAT_VERSION})",
                subtitle=(
                    "Optional fallback: pins official v1.40.2 (off by default — latest 1.42.4+ works with the Wine RC4 fix above)"
                ),
            )
            self.sw_pin_golive.set_active(self.cfg.pin_golive_compatible_version)
            self.sw_pin_golive.connect("notify::active", self._on_cfg_toggle("pin_golive_compatible_version"))
            cfg_group.add(self.sw_pin_golive)

            self.sw_auto_update = Adw.SwitchRow(
                title="Check for TikTok Updates Before Launch",
                subtitle="Silently updates when TikTok's CDN offers a newer version (avoids broken in-app updater)",
            )
            self.sw_auto_update.set_active(self.cfg.auto_update)
            self.sw_auto_update.connect("notify::active", self._on_cfg_toggle("auto_update"))
            cfg_group.add(self.sw_auto_update)

            self.sw_auto_mmdevapi = Adw.SwitchRow(
                title="Auto-Download Patched mmdevapi.dll",
                subtitle="Automatically downloads and applies the Wine 11 audio topology fix before launch",
            )
            self.sw_auto_mmdevapi.set_active(self.cfg.auto_install_mmdevapi)
            self.sw_auto_mmdevapi.connect("notify::active", self._on_cfg_toggle("auto_install_mmdevapi"))
            cfg_group.add(self.sw_auto_mmdevapi)

            self.sw_auto_winex11 = Adw.SwitchRow(
                title="Auto-Download Patched winex11.so (Display Capture)",
                subtitle="Automatically enables TikTok LIVE Studio's built-in Display Capture on Ubuntu Wayland",
            )
            self.sw_auto_winex11.set_active(self.cfg.auto_install_winex11)
            self.sw_auto_winex11.connect("notify::active", self._on_cfg_toggle("auto_install_winex11"))
            cfg_group.add(self.sw_auto_winex11)

            self.sw_auto_standby = Adw.SwitchRow(
                title="Auto-Activate Virtual Camera Standby on Launch",
                subtitle="Publishes a low-CPU 2 FPS feed on /dev/video10 before launch so TikTok detects TikTok Studio Capture",
            )
            self.sw_auto_standby.set_active(self.cfg.auto_standby_camera)
            self.sw_auto_standby.connect("notify::active", self._on_cfg_toggle("auto_standby_camera"))
            cfg_group.add(self.sw_auto_standby)

            self.sw_nvapi = Adw.SwitchRow(
                title="Enable NVIDIA NVAPI & NVENC",
                subtitle="Exposes NVIDIA NVAPI, CUDA, and NVENC hardware encoding inside Proton (recommended for RTX GPUs)",
            )
            self.sw_nvapi.set_active(self.cfg.enable_nvapi)
            self.sw_nvapi.connect("notify::active", self._on_cfg_toggle("enable_nvapi"))
            cfg_group.add(self.sw_nvapi)

            self.sw_soft_gl = Adw.SwitchRow(
                title="Default to Software GL / WineD3D",
                subtitle="Enable only if Electron/CEF renders a black window on your GPU driver",
            )
            self.sw_soft_gl.set_active(self.cfg.software_gl)
            self.sw_soft_gl.connect("notify::active", self._on_cfg_toggle("software_gl"))
            cfg_group.add(self.sw_soft_gl)

            self.sw_wayland_drv = Adw.SwitchRow(
                title="Experimental Wine Wayland Driver",
                subtitle="Off by default (XWayland is generally more reliable for Electron/CEF)",
            )
            self.sw_wayland_drv.set_active(self.cfg.use_wayland_driver)
            self.sw_wayland_drv.connect("notify::active", self._on_cfg_toggle("use_wayland_driver"))
            cfg_group.add(self.sw_wayland_drv)

            self.entry_dll_overrides = Adw.EntryRow(title="Extra WINEDLLOVERRIDES")
            self.entry_dll_overrides.set_text(self.cfg.extra_winedlloverrides)
            self.entry_dll_overrides.connect("changed", self._on_extra_overrides_changed)
            cfg_group.add(self.entry_dll_overrides)

            page.add(cfg_group)
            self.stack.add_titled_with_icon(
                page, "runtime", "Runtime & Settings", "preferences-system-symbolic"
            )

        # ---- Page 4: Logs & Activity ----
        def _build_logs_page(self) -> None:
            outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            outer.set_margin_start(16)
            outer.set_margin_end(16)
            outer.set_margin_top(12)
            outer.set_margin_bottom(12)

            bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            lbl = Gtk.Label(label="Live Task & Launch Output")
            lbl.add_css_class("heading")
            lbl.set_xalign(0.0)
            lbl.set_hexpand(True)
            bar.append(lbl)

            btn_analyze = Gtk.Button(label="Analyze TikTok Logs")
            btn_analyze.add_css_class("suggested-action")
            btn_analyze.connect("clicked", self._on_analyze_debug_logs)
            btn_latest_log = Gtk.Button(label="Load Latest Launch Log")
            btn_latest_log.connect("clicked", self._on_load_latest_log)
            btn_open_logs = Gtk.Button(label="Open Logs Folder")
            btn_open_logs.connect("clicked", self._on_open_logs_folder)
            btn_clear = Gtk.Button(label="Clear")
            btn_clear.connect("clicked", self._on_clear_logs)
            for b in (btn_analyze, btn_latest_log, btn_open_logs, btn_clear):
                bar.append(b)
            outer.append(bar)

            scroll = Gtk.ScrolledWindow()
            scroll.set_vexpand(True)
            scroll.set_hexpand(True)
            scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)

            self.log_view = Gtk.TextView()
            self.log_view.set_editable(False)
            self.log_view.set_monospace(True)
            self.log_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
            self.log_view.add_css_class("ttls-log-view")
            self.log_buffer = self.log_view.get_buffer()
            scroll.set_child(self.log_view)
            outer.append(scroll)

            self.stack.add_titled_with_icon(
                outer, "logs", "Logs", "utilities-terminal-symbolic"
            )

        # ---- Logging & Background Task Helpers ----
        def append_log(self, text: str) -> None:
            self._log_queue.put(text if text.endswith("\n") else text + "\n")

        def _drain_log_queue(self) -> bool:
            chunks: list[str] = []
            while True:
                try:
                    chunks.append(self._log_queue.get_nowait())
                except queue.Empty:
                    break
            if chunks:
                end_iter = self.log_buffer.get_end_iter()
                self.log_buffer.insert(end_iter, "".join(chunks))
                mark = self.log_buffer.create_mark(None, self.log_buffer.get_end_iter(), False)
                self.log_view.scroll_to_mark(mark, 0.0, False, 0.0, 0.0)
            return True

        def show_toast(self, message: str, timeout: int = 4) -> None:
            toast = Adw.Toast.new(message)
            toast.set_timeout(timeout)
            self.toast_overlay.add_toast(toast)

        def _set_busy(self, busy: bool, status_text: str = "") -> None:
            self._busy = busy
            self.spinner.set_visible(busy)
            if busy:
                self.spinner.start()
            else:
                self.spinner.stop()
            if status_text:
                self.status_label.set_text(status_text)

        def _run_background(
            self,
            label: str,
            fn: Callable[[], Any],
            *,
            on_done: Callable[[Any], None] | None = None,
            switch_to_logs: bool = False,
        ) -> None:
            if self._busy:
                self.show_toast("Another task is currently running — check the Logs tab.")
                return
            self._set_busy(True, label)
            self.append_log(f"\n=== {label} ===")
            if switch_to_logs:
                self.stack.set_visible_child_name("logs")

            def _worker() -> None:
                writer = _QueueWriter(self._log_queue)
                old_stdout, old_stderr = sys.stdout, sys.stderr
                try:
                    sys.stdout = writer  # type: ignore[assignment]
                    sys.stderr = writer  # type: ignore[assignment]
                    result = fn()
                    GLib.idle_add(self._finish_background, label, result, None, on_done)
                except Exception as exc:
                    tb = traceback.format_exc()
                    self._log_queue.put(f"[ERROR] {exc}\n{tb}\n")
                    GLib.idle_add(self._finish_background, label, None, exc, on_done)
                finally:
                    sys.stdout, sys.stderr = old_stdout, old_stderr

            threading.Thread(target=_worker, daemon=True).start()

        def _finish_background(
            self,
            label: str,
            result: Any,
            exc: Exception | None,
            on_done: Callable[[Any], None] | None,
        ) -> bool:
            self._set_busy(False, f"Idle — last task: {label}")
            if exc is not None:
                self.show_toast(f"Failed: {exc}", timeout=6)
            else:
                if on_done is not None:
                    on_done(result)
                self.refresh_all_async()
            return False

        # ---- State Refresh ----
        def refresh_all_async(self) -> bool:
            def _probe() -> dict[str, Any]:
                cfg = load_config(self.paths)
                report = run_doctor(self.paths, cfg)
                cap = read_capture_status(self.paths, cfg)
                shm_cap = read_display_daemon_status(self.paths, cfg)
                aud = audio_status(self.paths, cfg)
                protons = discover_proton_installations(self.paths, cfg)
                umu = discover_umu_run(self.paths, cfg)
                prefix = cfg.effective_prefix(self.paths)
                exe = find_studio_executable(prefix)
                meta = read_installed_meta(self.paths)
                detected_ver = detect_installed_version(prefix, self.paths)
                return {
                    "cfg": cfg,
                    "report": report,
                    "cap": cap,
                    "shm_cap": shm_cap,
                    "aud": aud,
                    "protons": protons,
                    "umu": umu,
                    "prefix": prefix,
                    "exe": exe,
                    "meta": meta,
                    "detected_ver": detected_ver,
                }

            def _worker() -> None:
                data = _probe()
                GLib.idle_add(self._apply_probe_results, data)

            threading.Thread(target=_worker, daemon=True).start()
            return False

        def _apply_probe_results(self, data: dict[str, Any]) -> bool:
            self._updating_widgets = True
            try:
                self.cfg = data["cfg"]
                report: SystemReport = data["report"]
                cap: dict[str, Any] = data["cap"]
                aud: dict[str, Any] = data["aud"]
                protons: list[Path] = data["protons"]
                umu: Path | None = data["umu"]
                exe: Path | None = data["exe"]
                meta: dict[str, Any] = data["meta"]

                # Hero status
                studio_running = self._studio_proc is not None and self._studio_proc.poll() is None
                if exe:
                    ver = data.get("detected_ver") or meta.get("version") or "installed"
                    state_str = "RUNNING" if studio_running else "ready"
                    self.hero_subtitle.set_text(
                        f"TikTok LIVE Studio (v{ver}) {state_str} · {report.os_name} ({report.session_type})"
                    )
                    self.launch_btn.set_label("Stop Studio" if studio_running else "Launch Studio")
                else:
                    self.hero_subtitle.set_text(
                        f"Not installed yet · {report.os_name} ({report.session_type}) · Click Install or Launch to set up automatically."
                    )
                    self.launch_btn.set_label("Install & Launch")

                # Rebuild health check rows cleanly
                for row in self._health_rows:
                    self.health_group.remove(row)
                self._health_rows.clear()

                for check in report.checks:
                    subtitle = check.summary
                    if check.hint:
                        subtitle += f"\n{check.hint}"
                    row = Adw.ActionRow(
                        title=GLib.markup_escape_text(check.name),
                        subtitle=GLib.markup_escape_text(subtitle),
                    )
                    badge = Gtk.Label(label=check.status.upper())
                    badge.add_css_class(f"ttls-badge-{check.status}")
                    badge.set_valign(Gtk.Align.CENTER)
                    row.add_suffix(badge)
                    self.health_group.add(row)
                    self._health_rows.append(row)

                # Capture bridge status (Native SHM Display Capture + v4l2 fallback)
                shm_cap: dict[str, Any] = data["shm_cap"]
                shm_state = shm_cap.get("state") or {}
                self.cap_badge.remove_css_class("ttls-badge-ok")
                self.cap_badge.remove_css_class("ttls-badge-warn")
                self.cap_badge.remove_css_class("ttls-badge-fail")
                if shm_cap["running"] and shm_state.get("streaming"):
                    self.cap_badge.set_label(
                        f"LIVE {shm_state.get('width', 0)}×{shm_state.get('height', 0)}"
                    )
                    self.cap_badge.add_css_class("ttls-badge-ok")
                elif shm_cap["running"]:
                    self.cap_badge.set_label(f"READY (PID {shm_cap['pid']})")
                    self.cap_badge.add_css_class("ttls-badge-ok")
                elif shm_cap["winex11_installed"]:
                    self.cap_badge.set_label("IDLE")
                    self.cap_badge.add_css_class("ttls-badge-warn")
                else:
                    self.cap_badge.set_label("NO HOOK")
                    self.cap_badge.add_css_class("ttls-badge-fail")

                shm_desc = (
                    f"Mode: {shm_state.get('mode', 'idle')} · frames={shm_state.get('frames', 0)}"
                    if shm_cap["running"]
                    else "Auto-starts when you launch TikTok LIVE Studio"
                )
                self.cap_status_row.set_subtitle(
                    GLib.markup_escape_text(
                        f"Native TikTok Display Capture: {shm_desc}\n"
                        f"In TikTok: Add source → Display capture (Ubuntu picker opens automatically)"
                    )
                )
                self.winex11_row.set_subtitle(
                    GLib.markup_escape_text(
                        f"Ready: {shm_cap['winex11_path']}"
                        if shm_cap["winex11_installed"]
                        else "Not downloaded yet — click Auto-Download winex11.so"
                    )
                )

                # Audio status
                self.audio_server_row.set_subtitle(
                    GLib.markup_escape_text(
                        f"{aud['audio_server']}\nOutput: {aud['default_sink'] or 'n/a'} · Mic: {aud['default_source'] or 'n/a'}"
                    )
                )
                mix_state = "Active" if aud["virtual_mix_active"] else "Inactive"
                self.audio_mix_row.set_subtitle(
                    GLib.markup_escape_text(
                        f"Status: {mix_state} · Creates TikTok_Studio_Audio_Mix sink + TikTok_Studio_Virtual_Mic source"
                    )
                )
                if aud["mmdevapi_applied_in_prefix"]:
                    self.mmdevapi_row.set_subtitle(
                        GLib.markup_escape_text(f"Active in prefix ({aud['mmdevapi_dll_path']})")
                    )
                elif aud["mmdevapi_override_configured"]:
                    self.mmdevapi_row.set_subtitle(
                        GLib.markup_escape_text(f"Configured ({aud['mmdevapi_dll_path']}) — syncs on launch")
                    )
                else:
                    self.mmdevapi_row.set_subtitle(
                        "Not configured (optional; needed if TikTok shows 'No audio found')"
                    )

                # Runtime status
                self.umu_row.set_subtitle(
                    GLib.markup_escape_text(str(umu) if umu else "Not found — click Install Portable umu")
                )
                self._discovered_protons = protons
                if protons:
                    names = [p.name for p in protons]
                    self.proton_combo.set_model(Gtk.StringList.new(names))
                    selected = select_proton(self.paths, self.cfg)
                    idx = 0
                    if selected and selected in protons:
                        idx = protons.index(selected)
                    self.proton_combo.set_selected(idx)
                else:
                    self.proton_combo.set_model(Gtk.StringList.new(["No GE-Proton installed"]))
                    self.proton_combo.set_selected(0)

                self.prefix_row.set_subtitle(
                    GLib.markup_escape_text(f"{data['prefix']}\nApp: {exe or 'Not installed'}")
                )
            finally:
                self._updating_widgets = False
            return False

        # ---- Config widget helpers ----
        def _select_preset_for_config(self) -> None:
            for idx, (_label, w, h) in enumerate(CAPTURE_PRESETS):
                if self.cfg.capture_width == w and self.cfg.capture_height == h:
                    self.cap_preset_row.set_selected(idx)
                    return
            self.cap_preset_row.set_selected(0)

        def _on_capture_preset_changed(self, row: Any, _pspec: Any) -> None:
            if self._updating_widgets:
                return
            idx = row.get_selected()
            if 0 <= idx < len(CAPTURE_PRESETS):
                _, w, h = CAPTURE_PRESETS[idx]
                self.cfg.capture_width = w
                self.cfg.capture_height = h
                save_config(self.paths, self.cfg)

        def _on_capture_fps_changed(self, row: Any, _pspec: Any) -> None:
            if self._updating_widgets:
                return
            self.cfg.capture_fps = 60 if row.get_selected() == 1 else 30
            save_config(self.paths, self.cfg)

        def _on_capture_device_changed(self, row: Any) -> None:
            if self._updating_widgets:
                return
            val = row.get_text().strip()
            if val:
                self.cfg.capture_device = val
                save_config(self.paths, self.cfg)

        def _on_cfg_toggle(self, attr: str) -> Callable[[Any, Any], None]:
            def _handler(row: Any, _pspec: Any) -> None:
                if self._updating_widgets:
                    return
                active = bool(row.get_active())
                setattr(self.cfg, attr, active)
                if attr == "software_gl":
                    self.chk_software_gl.set_active(active)
                elif attr == "pin_golive_compatible_version":
                    prefix = self.cfg.effective_prefix(self.paths)
                    if active:
                        apply_golive_version_pin(prefix, GOLIVE_COMPAT_VERSION)
                    else:
                        release_golive_version_pin(prefix)
                save_config(self.paths, self.cfg)

            return _handler

        def _on_extra_overrides_changed(self, row: Any) -> None:
            if self._updating_widgets:
                return
            self.cfg.extra_winedlloverrides = row.get_text().strip()
            save_config(self.paths, self.cfg)

        def _on_proton_selected(self, row: Any, _pspec: Any) -> None:
            if self._updating_widgets:
                return
            idx = row.get_selected()
            if 0 <= idx < len(self._discovered_protons):
                self.cfg.proton_path = str(self._discovered_protons[idx])
                save_config(self.paths, self.cfg)

        # ---- Actions ----
        def _on_launch_clicked(self, _btn: Any) -> None:
            if self._studio_proc is not None and self._studio_proc.poll() is None:
                self._studio_proc.terminate()
                self.show_toast("Stopping TikTok LIVE Studio...")
                return

            with_cap = self.chk_with_capture.get_active()
            with_aud = self.chk_with_audio.get_active()
            sw_gl = self.chk_software_gl.get_active()

            def _do_start() -> tuple[subprocess.Popen[bytes], Path, bool, bool]:
                return start_studio_process(
                    self.paths,
                    self.cfg,
                    check_updates=self.cfg.auto_update,
                    software_gl=sw_gl,
                    with_capture=with_cap,
                    with_audio_mix=with_aud,
                )

            def _on_started(res: tuple[subprocess.Popen[bytes], Path, bool, bool]) -> None:
                proc, log_path, started_cap, started_aud = res
                self._studio_proc = proc
                self._studio_started_capture = started_cap
                self._studio_started_audio = started_aud
                self.status_label.set_text(f"TikTok LIVE Studio running (PID {proc.pid}) — log: {log_path.name}")
                self.show_toast("TikTok LIVE Studio launched.")

                def _watch() -> None:
                    rc = proc.wait()
                    if self._studio_started_capture:
                        stop_display_daemon(self.paths)
                        stop_capture_bridge(self.paths)
                    if self._studio_started_audio:
                        teardown_audio_mix(self.paths)
                    GLib.idle_add(self._on_studio_exited, rc)

                threading.Thread(target=_watch, daemon=True).start()

            self._run_background(
                "Preparing & Launching TikTok LIVE Studio",
                _do_start,
                on_done=_on_started,
            )

        def _on_studio_exited(self, rc: int) -> bool:
            self._studio_proc = None
            self._studio_started_capture = False
            self._studio_started_audio = False
            self.status_label.set_text(f"TikTok LIVE Studio exited (code {rc})")
            self.show_toast(f"TikTok LIVE Studio exited (code {rc}).")
            self.refresh_all_async()
            return False

        def _on_auto_setup_all_clicked(self, _btn: Any) -> None:
            def _do_all() -> dict[str, Any]:
                return run_full_auto_setup(
                    self.paths,
                    self.cfg,
                    install_sys_deps=True,
                )

            self._run_background(
                "Auto-Downloading & Configuring All Components (Runtime, DLLs, App)",
                _do_all,
                on_done=lambda _s: self.show_toast("All components downloaded and configured!"),
                switch_to_logs=True,
            )

        def _on_install_sys_deps_clicked(self, _btn: Any) -> None:
            def _do_deps() -> bool:
                ok = install_system_deps_elevated()
                if not ok:
                    raise RuntimeError("System dependency installation was cancelled or failed.")
                return ok

            self._run_background(
                "Installing Ubuntu System Dependencies & v4l2loopback",
                _do_deps,
                on_done=lambda _ok: self.show_toast("Ubuntu system dependencies installed."),
                switch_to_logs=True,
            )

        def _on_auto_download_mmdevapi(self, _btn: Any) -> None:
            self._run_background(
                "Downloading & Installing Patched mmdevapi.dll",
                lambda: download_and_install_mmdevapi(self.paths, self.cfg),
                on_done=lambda target: self.show_toast(
                    f"Installed patched mmdevapi.dll -> {target.name}. Restart TikTok LIVE Studio to detect audio."
                ),
                switch_to_logs=True,
            )

        def _on_install_compat_clicked(self, _btn: Any) -> None:
            def _do_install() -> str:
                rel = get_golive_compatible_release()
                print(f"Downloading official Go LIVE-compatible release: v{rel.version} (md5={rel.md5})")
                installer = download_official_installer(self.paths, rel)
                exe = run_silent_install(self.paths, self.cfg, installer, version=rel.version)
                apply_golive_version_pin(self.cfg.effective_prefix(self.paths), GOLIVE_COMPAT_VERSION)
                self.cfg.pin_golive_compatible_version = True
                save_config(self.paths, self.cfg)
                return f"Installed & pinned Go LIVE-compatible v{rel.version} ({exe})"

            self._run_background(
                f"Installing Go LIVE-Compatible TikTok LIVE Studio v{GOLIVE_COMPAT_VERSION}",
                _do_install,
                on_done=lambda msg: self.show_toast(msg),
                switch_to_logs=True,
            )

        def _on_install_latest_clicked(self, _btn: Any) -> None:
            def _do_install() -> str:
                rel = fetch_latest_release()
                print(f"Latest TikTok LIVE Studio: v{rel.version} (md5={rel.md5})")
                installer = download_official_installer(self.paths, rel)
                exe = run_silent_install(self.paths, self.cfg, installer, version=rel.version)
                return f"Installed v{rel.version} ({exe})"

            self._run_background(
                "Downloading & Installing TikTok LIVE Studio",
                _do_install,
                on_done=lambda msg: self.show_toast(msg),
                switch_to_logs=True,
            )

        def _on_install_local_exe(self, _btn: Any) -> None:
            dialog = Gtk.FileDialog(title="Select TikTok LIVE Studio Windows Installer (.exe)")
            filt = Gtk.FileFilter()
            filt.set_name("Windows Installers (*.exe)")
            filt.add_pattern("*.exe")
            filters = Gio.ListStore.new(Gtk.FileFilter)
            filters.append(filt)
            dialog.set_filters(filters)

            def _on_chosen(dlg: Any, res: Any) -> None:
                try:
                    gfile = dlg.open_finish(res)
                except Exception:
                    return
                if not gfile:
                    return
                exe_path = Path(gfile.get_path())
                self._run_background(
                    f"Installing {exe_path.name}",
                    lambda: run_silent_install(self.paths, self.cfg, exe_path, version="local-exe"),
                    on_done=lambda _r: self.show_toast(f"Installed from {exe_path.name}"),
                    switch_to_logs=True,
                )

            dialog.open(self, None, _on_chosen)

        def _current_capture_opts(self) -> CaptureOptions:
            idx = self.cap_preset_row.get_selected()
            w, h = (CAPTURE_PRESETS[idx][1], CAPTURE_PRESETS[idx][2]) if 0 <= idx < len(CAPTURE_PRESETS) else (1920, 1080)
            fps = 60 if self.cap_fps_row.get_selected() == 1 else 30
            dev_input = self.cap_device_row.get_text().strip() or self.cfg.capture_device
            dev = find_virtual_camera_device(dev_input, self.cfg.capture_label) or dev_input
            return CaptureOptions(
                device=dev,
                width=w,
                height=h,
                fps=fps,
                include_cursor=self.cap_cursor_row.get_active(),
            )

        def _on_auto_download_winex11(self, _btn: Any) -> None:
            self._run_background(
                "Downloading & Installing Patched winex11.so",
                lambda: download_and_install_winex11(self.paths, self.cfg),
                on_done=lambda target: self.show_toast(
                    f"Installed patched winex11.so -> {target.name}. Relaunch TikTok LIVE Studio for Display Capture."
                ),
                switch_to_logs=True,
            )

        def _on_capture_start_clicked(self, _btn: Any) -> None:
            shm_st = read_display_daemon_status(self.paths, self.cfg)
            if shm_st["running"]:
                request_display_capture_switch(self.paths)
                self.append_log("[display] Triggered Ubuntu Wayland picker for TikTok Display Capture.")
            else:
                proc = spawn_display_daemon_background(self.paths, pick_immediately=True)
                self.append_log(f"[display] Started Wayland Display Capture daemon (pid={proc.pid}) and opened picker.")
            self.show_toast("Choose your monitor or window in Ubuntu's Share dialog.")
            GLib.timeout_add(900, self.refresh_all_async)

        def _on_capture_standby_clicked(self, _btn: Any) -> None:
            opts = self._current_capture_opts()
            if not Path(opts.device).exists():
                self.show_toast(f"{opts.device} not found. Enable v4l2loopback first.", timeout=5)
                self._on_v4l2_setup_dialog(None)
                return
            stop_capture_bridge(self.paths)
            proc = spawn_standby_background(self.paths, opts)
            self.append_log(
                f"[capture] Started standby feed (pid={proc.pid}) -> {opts.device}."
            )
            self.show_toast(f"Virtual camera standby active on {opts.device}.")
            GLib.timeout_add(900, self.refresh_all_async)

        def _on_capture_switch_clicked(self, _btn: Any) -> None:
            self._on_capture_start_clicked(_btn)

        def _on_capture_stop_clicked(self, _btn: Any) -> None:
            stopped_shm = stop_display_daemon(self.paths)
            stopped_v4l = stop_capture_bridge(self.paths)
            self.show_toast(
                "Stopped Wayland capture bridge." if (stopped_shm or stopped_v4l) else "Capture bridge was not running."
            )
            self.refresh_all_async()

        def _show_command_dialog(self, heading: str, body: str, commands: list[str]) -> None:
            cmd_block = "\n".join(commands)
            dlg = Adw.AlertDialog(heading=heading, body=f"{body}\n\n{cmd_block}")
            dlg.add_response("copy", "Copy Commands")
            dlg.add_response("close", "Close")
            dlg.set_default_response("copy")
            dlg.set_close_response("close")

            def _on_resp(_d: Any, resp: str) -> None:
                if resp == "copy":
                    display = Gdk.Display.get_default()
                    if display:
                        display.get_clipboard().set(cmd_block)
                    self.show_toast("Commands copied to clipboard.")

            dlg.connect("response", _on_resp)
            dlg.present(self)

        def _on_v4l2_setup_dialog(self, _btn: Any) -> None:
            cmds = setup_v4l2loopback_commands(self.cfg.capture_device, self.cfg.capture_label)
            self._show_command_dialog(
                "Enable v4l2loopback Virtual Camera",
                "Run these commands in a terminal once to enable persistent /dev/video10 virtual camera support on Ubuntu:",
                cmds,
            )

        def _on_show_deps_dialog(self, _btn: Any) -> None:
            script = _find_helper_script("install_ubuntu_deps.sh")
            cmds = [f"sudo '{script}'" if script else "sudo apt install v4l2loopback-dkms v4l2loopback-utils pulseaudio-utils"]
            self._show_command_dialog(
                "Ubuntu System Dependencies",
                "Run the included Ubuntu 24.04/26.04 setup script in a terminal to install v4l2loopback, PipeWire utils, and optional umu-launcher .deb:",
                cmds,
            )

        def _on_audio_setup_mix(self, _btn: Any) -> None:
            self._run_background(
                "Creating PipeWire Virtual Audio Mix",
                lambda: setup_audio_mix(self.paths, self.cfg, include_mic_loopback=True),
                on_done=lambda _s: self.show_toast("PipeWire virtual audio mix active."),
            )

        def _on_audio_teardown_mix(self, _btn: Any) -> None:
            self._run_background(
                "Removing PipeWire Virtual Audio Mix",
                lambda: teardown_audio_mix(self.paths),
                on_done=lambda u: self.show_toast(f"Unloaded {len(u)} audio mix module(s)."),
            )

        def _on_pick_mmdevapi_dll(self, _btn: Any) -> None:
            dialog = Gtk.FileDialog(title="Select Patched 64-bit mmdevapi.dll")
            filt = Gtk.FileFilter()
            filt.set_name("Windows DLL (*.dll)")
            filt.add_pattern("*.dll")
            filters = Gio.ListStore.new(Gtk.FileFilter)
            filters.append(filt)
            dialog.set_filters(filters)

            def _on_chosen(dlg: Any, res: Any) -> None:
                try:
                    gfile = dlg.open_finish(res)
                except Exception:
                    return
                if not gfile:
                    return
                dll_path = Path(gfile.get_path())
                self._run_background(
                    f"Installing {dll_path.name}",
                    lambda: install_mmdevapi_override(self.paths, self.cfg, dll_path),
                    on_done=lambda target: self.show_toast(f"Installed mmdevapi.dll -> {target}"),
                )

            dialog.open(self, None, _on_chosen)

        def _on_build_mmdevapi(self, _btn: Any) -> None:
            script = _find_helper_script("build_mmdevapi.sh")
            if not script:
                self.show_toast("build_mmdevapi.sh helper script not found.")
                return
            out_dll = self.paths.overrides_dir / "mmdevapi.dll"

            def _do_build() -> Path:
                proc = subprocess.Popen(
                    [str(script), "--out", str(out_dll)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                )
                assert proc.stdout is not None
                for line in proc.stdout:
                    print(line, end="")
                rc = proc.wait()
                if rc != 0:
                    raise RuntimeError(f"build_mmdevapi.sh failed with exit code {rc}")
                return install_mmdevapi_override(self.paths, self.cfg, out_dll)

            self._run_background(
                "Building & Installing Patched mmdevapi.dll",
                _do_build,
                on_done=lambda _t: self.show_toast("Built and installed patched mmdevapi.dll!"),
                switch_to_logs=True,
            )

        def _on_remove_mmdevapi(self, _btn: Any) -> None:
            self._run_background(
                "Restoring Original mmdevapi.dll",
                lambda: remove_mmdevapi_override(self.paths, self.cfg),
                on_done=lambda removed: self.show_toast(
                    "Restored original mmdevapi.dll." if removed else "No override was active."
                ),
            )

        def _on_install_umu(self, _btn: Any) -> None:
            def _do() -> Path:
                target = install_umu_zipapp(self.paths)
                self.cfg.umu_run_path = str(target)
                save_config(self.paths, self.cfg)
                return target

            self._run_background(
                "Installing Portable umu-launcher",
                _do,
                on_done=lambda t: self.show_toast(f"Installed umu-run at {t}"),
                switch_to_logs=True,
            )

        def _on_install_proton(self, _btn: Any) -> None:
            def _do() -> Path:
                target = install_ge_proton(self.paths)
                self.cfg.proton_path = str(target)
                save_config(self.paths, self.cfg)
                return target

            self._run_background(
                "Downloading Latest GE-Proton",
                _do,
                on_done=lambda t: self.show_toast(f"Installed {t.name}"),
                switch_to_logs=True,
            )

        def _on_open_winecfg(self, _btn: Any) -> None:
            umu = discover_umu_run(self.paths, self.cfg)
            proton = select_proton(self.paths, self.cfg)
            if not umu or not proton:
                self.show_toast("umu-run and GE-Proton are required first.")
                return
            env = build_proton_env(self.paths, self.cfg, proton)
            subprocess.Popen([str(umu), "winecfg"], env=env)
            self.show_toast("Opening winecfg...")

        def _on_open_prefix_folder(self, _btn: Any) -> None:
            prefix = self.cfg.effective_prefix(self.paths)
            prefix.mkdir(parents=True, exist_ok=True)
            subprocess.Popen(["xdg-open", str(prefix)])

        def _on_reset_prefix(self, _btn: Any) -> None:
            prefix = self.cfg.effective_prefix(self.paths)
            dlg = Adw.AlertDialog(
                heading="Reset Wine Prefix?",
                body=f"This permanently deletes {prefix} and your saved TikTok LIVE Studio login session.",
            )
            dlg.add_response("cancel", "Cancel")
            dlg.add_response("reset", "Delete Prefix")
            dlg.set_response_appearance("reset", Adw.ResponseAppearance.DESTRUCTIVE)
            dlg.set_default_response("cancel")

            def _on_resp(_d: Any, resp: str) -> None:
                if resp != "reset":
                    return

                def _do_reset() -> None:
                    if prefix.exists():
                        shutil.rmtree(prefix)
                    self.paths.installed_meta_file.unlink(missing_ok=True)

                self._run_background(
                    "Resetting Wine Prefix",
                    _do_reset,
                    on_done=lambda _r: self.show_toast("Wine prefix deleted."),
                )

            dlg.connect("response", _on_resp)
            dlg.present(self)

        def _on_analyze_debug_logs(self, _btn: Any) -> None:
            summary = inspect_app_debug_summary(self.paths, self.cfg)
            lc = summary.get("latest_crash")
            crash_line = "none"
            if isinstance(lc, dict):
                fault = (
                    f"{lc.get('fault_module')}+{lc.get('fault_offset')}"
                    if lc.get("fault_module")
                    else lc.get("exception_address")
                )
                crash_line = f"{lc.get('dump_file')} ({lc.get('exception_code')} at {fault})"
            lines = [
                f"=== TikTok LIVE Studio App Debug Analysis (v{summary.get('installed_version') or 'unknown'}) ===",
                f"Internal logs dir : {summary.get('roaming_logs_dir')}",
                f"Detected cameras  : {summary.get('detected_cameras')}",
                f"WebGPU adapter    : {summary.get('webgpu_adapter') or 'not logged yet'}",
                f"Latest crash dump : {crash_line}",
                "",
            ]
            for f in summary.get("findings", []):  # type: ignore[union-attr]
                sev = str(f.get("severity", "info")).upper()
                lines.append(f"[{sev}] {f.get('area')}: {f.get('detail')}")
                if f.get("fix"):
                    lines.append(f"      Fix -> {f.get('fix')}")
            self.log_buffer.set_text("\n".join(lines) + "\n")
            self.show_toast("Analyzed TikTok LIVE Studio internal logs.")

        def _on_load_latest_log(self, _btn: Any) -> None:
            logs = sorted(self.paths.logs_dir.glob("*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
            if not logs:
                self.show_toast("No launch logs found yet.")
                return
            latest = logs[0]
            content = latest.read_text(encoding="utf-8", errors="replace")
            self.log_buffer.set_text(f"--- {latest} ---\n{content}")

        def _on_open_logs_folder(self, _btn: Any) -> None:
            self.paths.logs_dir.mkdir(parents=True, exist_ok=True)
            subprocess.Popen(["xdg-open", str(self.paths.logs_dir)])

        def _on_clear_logs(self, _btn: Any) -> None:
            self.log_buffer.set_text("")

    class TikTokStudioUbuntuApp(Adw.Application):
        def __init__(self) -> None:
            super().__init__(
                application_id="io.github.tiktok_live_studio_ubuntu",
                flags=Gio.ApplicationFlags.FLAGS_NONE,
            )
            GLib.set_application_name("TikTok LIVE Studio (Ubuntu)")
            Gtk.Window.set_default_icon_name("tiktok-live-studio-ubuntu")
            quit_action = Gio.SimpleAction.new("quit", None)
            quit_action.connect("activate", lambda _a, _p: self.quit())
            self.add_action(quit_action)
            self.set_accels_for_action("app.quit", ["<Primary>q"])

        def do_activate(self) -> None:
            win = self.props.active_window
            if not win:
                win = MainWindow(self)
                win.set_icon_name("tiktok-live-studio-ubuntu")
            win.present()

    app = TikTokStudioUbuntuApp()
    return int(app.run(argv if argv is not None else [sys.argv[0]]))
