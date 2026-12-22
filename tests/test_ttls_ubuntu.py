"""Unit tests for the TikTok LIVE Studio Ubuntu compatibility layer."""

from __future__ import annotations

import json
import os
import stat
import struct
import tempfile
import unittest
from pathlib import Path

from ttls_ubuntu.audio_bridge import (
    build_virtual_mix_commands,
    install_mmdevapi_override,
    remove_mmdevapi_override,
    validate_patched_mmdevapi_dll,
)
from ttls_ubuntu.bcrypt_fix import (
    bcrypt_rc4_status,
    find_bundled_bcrypt_rc4_dll,
    install_bcrypt_rc4_override,
    remove_bcrypt_rc4_override,
    validate_bcrypt_rc4_dll,
)
from ttls_ubuntu.capture_bridge import (
    CaptureOptions,
    build_gst_pipeline_description,
    build_standby_gst_pipeline,
    extract_video_nr,
    generate_v4l2_modprobe_configs,
)
from ttls_ubuntu.cli import build_parser
from ttls_ubuntu.config import AppConfig, AppPaths, load_config, save_config
from ttls_ubuntu.desktop_integration import (
    desktop_shortcut_status,
    install_desktop_shortcut,
    remove_desktop_shortcut,
)
from ttls_ubuntu.display_capture_shm import (
    CAPTURE_MAGIC,
    HEADER_STRUCT,
    ShmFrameWriter,
    prepare_patched_proton,
    validate_patched_winex11_so,
)
from ttls_ubuntu.installer import (
    apply_golive_version_pin,
    detect_installed_version,
    find_studio_executable,
    find_version_executable,
    get_golive_compatible_release,
    is_golive_broken_version,
    is_newer_version,
    md5_file,
    parse_settings_release,
    parse_version,
    release_golive_version_pin,
)
from ttls_ubuntu.launcher import inspect_app_debug_summary, parse_minidump_fault
from ttls_ubuntu.mfh264_fix import (
    find_bundled_mfh264enc_dll,
    install_mfh264enc_override,
    mfh264enc_status,
    remove_mfh264enc_override,
    validate_mfh264enc_dll,
)
from ttls_ubuntu.runtime import (
    build_proton_env,
    discover_proton_installations,
    discover_umu_run,
    extract_proton_major,
    select_proton,
)
from ttls_ubuntu.system_probe import parse_os_release


class TestConfigAndPaths(unittest.TestCase):
    def test_xdg_resolution_and_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = {
                "HOME": tmp,
                "XDG_CONFIG_HOME": f"{tmp}/cfg",
                "XDG_DATA_HOME": f"{tmp}/data",
                "XDG_CACHE_HOME": f"{tmp}/cache",
                "XDG_RUNTIME_DIR": f"{tmp}/run",
            }
            paths = AppPaths.resolve(env)
            paths.ensure_dirs()
            cfg = AppConfig(capture_width=1080, capture_height=1920, capture_fps=60, software_gl=True)
            save_config(paths, cfg)

            loaded = load_config(paths)
            self.assertEqual(loaded.capture_width, 1080)
            self.assertEqual(loaded.capture_height, 1920)
            self.assertEqual(loaded.capture_fps, 60)
            self.assertTrue(loaded.software_gl)
            self.assertEqual(loaded.effective_prefix(paths), Path(f"{tmp}/data/tiktok-live-studio-ubuntu/prefix"))


class TestRuntimeDiscoveryAndEnv(unittest.TestCase):
    def test_proton_discovery_prefers_newest_ge_proton11(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            env = {
                "HOME": tmp,
                "XDG_CONFIG_HOME": f"{tmp}/cfg",
                "XDG_DATA_HOME": f"{tmp}/data",
                "XDG_CACHE_HOME": f"{tmp}/cache",
                "XDG_RUNTIME_DIR": f"{tmp}/run",
            }
            paths = AppPaths.resolve(env)
            steam_compat = home / ".local" / "share" / "Steam" / "compatibilitytools.d"
            p10 = steam_compat / "GE-Proton10-4"
            p11_11 = steam_compat / "GE-Proton11-11-x86_64"
            p11_19 = steam_compat / "GE-Proton11-19-x86_64"
            for p in (p10, p11_11, p11_19):
                p.mkdir(parents=True)
                (p / "toolmanifest.vdf").write_text('"manifest" {}', encoding="utf-8")

            cfg = AppConfig()
            discovered = discover_proton_installations(paths, cfg, env=env)
            self.assertEqual([d.name for d in discovered[:3]], [
                "GE-Proton11-19-x86_64",
                "GE-Proton11-11-x86_64",
                "GE-Proton10-4",
            ])
            selected = select_proton(paths, cfg, env=env)
            self.assertIsNotNone(selected)
            assert selected is not None
            self.assertEqual(selected.name, "GE-Proton11-19-x86_64")
            self.assertEqual(extract_proton_major(selected.name), 11)

    def test_umu_discovery_finds_lutris_binary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            env = {
                "HOME": tmp,
                "XDG_CONFIG_HOME": f"{tmp}/cfg",
                "XDG_DATA_HOME": f"{tmp}/data",
                "XDG_CACHE_HOME": f"{tmp}/cache",
                "XDG_RUNTIME_DIR": f"{tmp}/run",
            }
            paths = AppPaths.resolve(env)
            lutris_umu = home / ".local" / "share" / "lutris" / "runtime" / "umu" / "umu-run"
            lutris_umu.parent.mkdir(parents=True)
            lutris_umu.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            lutris_umu.chmod(lutris_umu.stat().st_mode | stat.S_IXUSR)

            cfg = AppConfig(umu_run_path=str(lutris_umu))
            found = discover_umu_run(paths, cfg, env=env)
            self.assertEqual(found, lutris_umu)

    def test_proton_env_includes_mmdevapi_and_software_gl(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = {
                "HOME": tmp,
                "XDG_CONFIG_HOME": f"{tmp}/cfg",
                "XDG_DATA_HOME": f"{tmp}/data",
                "XDG_CACHE_HOME": f"{tmp}/cache",
                "XDG_RUNTIME_DIR": f"{tmp}/run",
            }
            paths = AppPaths.resolve(env)
            paths.ensure_dirs()
            cfg = AppConfig(software_gl=True, extra_env={"CUSTOM_VAR": "42"})
            # Simulate Proton's read-only symlink in system32/mmdevapi.dll
            orig_proton_dll = Path(tmp) / "proton_orig_mmdevapi.dll"
            orig_proton_dll.write_bytes(b"ORIG_PROTON_DLL")
            orig_proton_dll.chmod(0o444)
            sys32 = cfg.effective_prefix(paths) / "drive_c" / "windows" / "system32"
            sys32.mkdir(parents=True)
            (sys32 / "mmdevapi.dll").symlink_to(orig_proton_dll)

            fake_dll = Path(tmp) / "mmdevapi.dll"
            fake_dll.write_bytes(b"MZfake")
            install_mmdevapi_override(paths, cfg, fake_dll)
            # Original Proton file must remain untouched!
            self.assertEqual(orig_proton_dll.read_bytes(), b"ORIG_PROTON_DLL")
            self.assertFalse((sys32 / "mmdevapi.dll").is_symlink())
            self.assertEqual((sys32 / "mmdevapi.dll").read_bytes(), b"MZfake")

            proton_dir = Path(tmp) / "GE-Proton11-19-x86_64"
            proton_dir.mkdir()
            built = build_proton_env(paths, cfg, proton_dir, base_env={"PATH": "/usr/bin"})
            self.assertEqual(built["PROTONPATH"], str(proton_dir))
            self.assertEqual(built["GAMEID"], "umu-default")
            self.assertIn("mmdevapi=n,b", built["WINEDLLOVERRIDES"])
            self.assertEqual(built["TTLS_SOFTWARE_RENDER"], "1")
            self.assertNotIn("LIBGL_ALWAYS_SOFTWARE", built)
            self.assertEqual(built["CUSTOM_VAR"], "42")

            # Verify removal restores original Proton symlink cleanly
            self.assertTrue(remove_mmdevapi_override(paths, cfg))
            self.assertFalse((cfg.effective_prefix(paths) / ".ttls_mmdevapi_patched").exists())
            self.assertTrue((sys32 / "mmdevapi.dll").is_symlink())
            self.assertEqual(os.readlink(sys32 / "mmdevapi.dll"), str(orig_proton_dll))


class TestInstallerParsing(unittest.TestCase):
    def test_parse_tiktok_settings_release(self) -> None:
        payload = {
            "data": {
                "settings": {
                    "live_studio_downloader_windows": {
                        "version": "1.41.2",
                        "url": "https://www.tiktok.com/tos-live-studio/releases/1.41.2/tiktok_live_studio-1.41.2-x64.exe",
                        "md5": "C31A4353DBF7B41CD6D630B54106CBD5",
                        "pack_size": 820,
                    }
                }
            }
        }
        rel = parse_settings_release(payload)
        self.assertEqual(rel.version, "1.41.2")
        self.assertEqual(rel.md5, "c31a4353dbf7b41cd6d630b54106cbd5")
        self.assertEqual(rel.pack_size, 820)

    def test_md5_and_executable_lookup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "sample.bin"
            p.write_bytes(b"tiktok-ubuntu")
            self.assertEqual(len(md5_file(p)), 32)

            prefix = Path(tmp) / "prefix"
            exe = prefix / "drive_c" / "Program Files" / "TikTok LIVE Studio" / "TikTok LIVE Studio Launcher.exe"
            exe.parent.mkdir(parents=True)
            exe.write_bytes(b"MZ")
            self.assertEqual(find_studio_executable(prefix), exe)

            cfg_json = exe.parent / "launcher_config.json"
            cfg_json.write_text(json.dumps({"cur_path": "1.42.4"}), encoding="utf-8")
            env = {
                "HOME": tmp,
                "XDG_CONFIG_HOME": f"{tmp}/cfg",
                "XDG_DATA_HOME": f"{tmp}/data",
                "XDG_CACHE_HOME": f"{tmp}/cache",
                "XDG_RUNTIME_DIR": f"{tmp}/run",
            }
            paths = AppPaths.resolve(env)
            self.assertEqual(detect_installed_version(prefix, paths), "1.42.4")
            self.assertEqual(parse_version("1.42.4"), (1, 42, 4))
            self.assertFalse(is_newer_version("1.41.2", "1.42.4"))
            self.assertTrue(is_newer_version("1.43.0", "1.42.4"))


class TestBridgesAndProbe(unittest.TestCase):
    def test_gst_pipeline_landscape_and_portrait(self) -> None:
        desc = build_gst_pipeline_description(
            pw_fd=7,
            node_id=99,
            opts=CaptureOptions(device="/dev/video10", width=1080, height=1920, fps=60),
        )
        self.assertIn("pipewiresrc fd=7 path=99", desc)
        self.assertIn("width=1080,height=1920,framerate=60/1", desc)
        self.assertIn("v4l2sink device=/dev/video10", desc)
        standby = build_standby_gst_pipeline(CaptureOptions(device="/dev/video10", width=1920, height=1080))
        self.assertIn("videotestsrc is-live=true pattern=black", standby)
        self.assertIn("v4l2sink device=/dev/video10", standby)

    def test_v4l2_config_generation(self) -> None:
        self.assertEqual(extract_video_nr("/dev/video10"), 10)
        self.assertEqual(extract_video_nr("/dev/videoX"), 10)
        mod_load, modprobe = generate_v4l2_modprobe_configs(10, "TikTok Studio Capture")
        self.assertIn("v4l2loopback", mod_load)
        self.assertIn('video_nr=10 card_label="TikTok Studio Capture" exclusive_caps=1', modprobe)

    def test_virtual_mix_commands(self) -> None:
        cmds = build_virtual_mix_commands("mix_sink", "mix_mic", include_mic_loopback=True)
        self.assertEqual(len(cmds), 3)
        self.assertIn("module-null-sink", cmds[0])
        self.assertIn("master=mix_sink.monitor", cmds[1])
        self.assertIn("module-loopback", cmds[2])

    def test_parse_os_release(self) -> None:
        text = 'PRETTY_NAME="Ubuntu 26.04.1 LTS"\nVERSION_CODENAME=resolute\n'
        name, codename = parse_os_release(text)
        self.assertEqual(name, "Ubuntu 26.04.1 LTS")
        self.assertEqual(codename, "resolute")

    def test_cli_parser_accepts_core_subcommands(self) -> None:
        parser = build_parser()
        for argv in (
            ["gui"],
            ["desktop-icon"],
            ["desktop-icon", "--remove"],
            ["doctor", "--json"],
            ["debug", "--json"],
            ["setup", "--skip-install"],
            ["install", "--dry-run"],
            ["install", "--compat", "--dry-run"],
            ["install", "--latest", "--dry-run"],
            ["launch", "--with-capture", "--software-gl"],
            ["capture", "start", "--portrait", "--fps", "60"],
            ["capture", "switch"],
            ["capture", "install-winex11"],
            ["capture", "daemon", "--pick-now"],
            ["capture", "standby", "--portrait"],
            ["audio", "setup-mix"],
            ["audio", "auto-install-mmdevapi"],
            ["runtime", "status"],
            ["runtime", "install-bcrypt"],
            ["runtime", "remove-bcrypt"],
            ["runtime", "install-mfh264"],
            ["runtime", "remove-mfh264"],
            ["prefix", "status"],
            ["config", "show"],
        ):
            parsed = parser.parse_args(argv)
            self.assertTrue(hasattr(parsed, "func"))

    def test_gui_module_and_presets(self) -> None:
        from ttls_ubuntu.gui import CAPTURE_PRESETS, CUSTOM_CSS

        self.assertGreaterEqual(len(CAPTURE_PRESETS), 2)
        self.assertIn(".ttls-hero", CUSTOM_CSS)
        self.assertIn(".ttls-launch-btn", CUSTOM_CSS)

    def test_desktop_shortcut_lifecycle(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            desk = Path(tmp) / "Desktop"
            created = install_desktop_shortcut(desktop_dir=desk)
            self.assertTrue(created.is_file())
            self.assertIn("StartupWMClass=io.github.tiktok_live_studio_ubuntu", created.read_text(encoding="utf-8"))
            self.assertTrue(desktop_shortcut_status(desktop_dir=desk)["exists"])
            self.assertTrue(remove_desktop_shortcut(desktop_dir=desk))
            self.assertFalse(desktop_shortcut_status(desktop_dir=desk)["exists"])

    def test_mmdevapi_pe_validator(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "not_a_dll.dll"
            bad.write_bytes(b"<html>404</html>")
            with self.assertRaises(ValueError):
                validate_patched_mmdevapi_dll(bad)

            good = Path(tmp) / "valid_mmdevapi.dll"
            buf = bytearray(70000)
            buf[0:2] = b"MZ"
            buf[0x3C:0x40] = (0x80).to_bytes(4, "little")
            buf[0x80:0x84] = b"PE\x00\x00"
            buf[0x84:0x86] = (0x8664).to_bytes(2, "little")
            marker = "root#media".encode("utf-16-le")
            buf[0x200 : 0x200 + len(marker)] = marker
            good.write_bytes(bytes(buf))
            validate_patched_mmdevapi_dll(good)

    def test_winex11_validator_shm_writer_and_overlay(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.so"
            bad.write_bytes(b"not-an-elf")
            with self.assertRaises(ValueError):
                validate_patched_winex11_so(bad)

            good_so = Path(tmp) / "winex11.so"
            elf = bytearray(70000)
            elf[0:4] = b"\x7fELF"
            elf[4] = 2  # ELFCLASS64
            elf[18:20] = (0x3E).to_bytes(2, "little")  # EM_X86_64
            marker = b"WINE_SCREEN_CAPTURE_SHM"
            elf[0x200 : 0x200 + len(marker)] = marker
            good_so.write_bytes(bytes(elf))
            validate_patched_winex11_so(good_so)

            # Verify TLSC SHM frame writer binary layout
            shm_base = Path(tmp) / "cap"
            writer = ShmFrameWriter(shm_base, max_width=64, max_height=64)
            writer.open()
            try:
                frame = bytes([10, 20, 30, 255]) * (4 * 2)
                self.assertTrue(writer.write_bgrx_frame(4, 2, frame))
                raw = Path(f"{shm_base}.1").read_bytes()
                magic, ver, seq, w, h, stride, fmt, _res, _lr = HEADER_STRUCT.unpack_from(raw, 0)
                self.assertEqual(magic, CAPTURE_MAGIC)
                self.assertEqual(ver, 1)
                self.assertEqual(seq % 2, 0)
                self.assertEqual((w, h, stride, fmt), (4, 2, 16, 0))
                self.assertEqual(raw[64 : 64 + len(frame)], frame)
            finally:
                writer.close()

            # Verify Proton overlay does NOT mutate source Proton's winex11.so
            env = {
                "HOME": tmp,
                "XDG_CONFIG_HOME": f"{tmp}/cfg",
                "XDG_DATA_HOME": f"{tmp}/data",
                "XDG_CACHE_HOME": f"{tmp}/cache",
                "XDG_RUNTIME_DIR": f"{tmp}/run",
            }
            paths = AppPaths.resolve(env)
            paths.ensure_dirs()
            # Verify Proton overlay rejects ABI-mismatched Proton and succeeds on GE-Proton11-11
            bad_proton = Path(tmp) / "GE-Proton11-19-x86_64"
            bad_so = bad_proton / "files" / "lib" / "wine" / "x86_64-unix" / "winex11.so"
            bad_so.parent.mkdir(parents=True)
            bad_so.write_bytes(b"ORIG_WINEX11")
            with self.assertRaises(ValueError):
                prepare_patched_proton(paths, bad_proton, good_so)

            src_proton = Path(tmp) / "GE-Proton11-11-x86_64"
            src_so = src_proton / "files" / "lib" / "wine" / "x86_64-unix" / "winex11.so"
            src_so.parent.mkdir(parents=True)
            src_so.write_bytes(b"ORIG_WINEX11")
            overlay = prepare_patched_proton(paths, src_proton, good_so)
            self.assertEqual(src_so.read_bytes(), b"ORIG_WINEX11")
            self.assertEqual((overlay / "files/lib/wine/x86_64-unix/winex11.so").read_bytes(), bytes(elf))

    def test_golive_compat_pin_and_minidump_parser(self) -> None:
        rel = get_golive_compatible_release()
        self.assertEqual(rel.version, "1.40.2")
        self.assertEqual(len(rel.md5), 32)
        self.assertFalse(is_golive_broken_version("1.40.2"))
        self.assertTrue(is_golive_broken_version("1.41.2"))
        self.assertTrue(is_golive_broken_version("1.42.4"))

        with tempfile.TemporaryDirectory() as tmp:
            prefix = Path(tmp) / "prefix"
            root = prefix / "drive_c" / "Program Files" / "TikTok LIVE Studio"
            exe_140 = root / "1.40.2" / "TikTok LIVE Studio.exe"
            exe_140.parent.mkdir(parents=True)
            exe_140.write_bytes(b"MZ")
            self.assertEqual(find_version_executable(prefix, "1.40.2"), exe_140)

            # Create an existing updater cache directory to confirm pin replaces it with a read-only guard file
            cache_dir = prefix / "drive_c" / "users" / "steamuser" / "AppData" / "Local" / "app_shell_cache_8311"
            cache_dir.mkdir(parents=True)
            (cache_dir / "pending.exe").write_bytes(b"stale")

            info = apply_golive_version_pin(prefix, "1.40.2")
            cfg_file = Path(info["launcher_config"])
            guard_file = Path(info["updater_guard"])
            self.assertTrue(cfg_file.is_file())
            self.assertEqual(json.loads(cfg_file.read_text(encoding="utf-8"))["cur_path"], "1.40.2")
            self.assertTrue(guard_file.is_symlink())
            self.assertEqual(os.readlink(guard_file), info["updater_guard_target"])
            # Re-applying pin idempotently must succeed without raising IsADirectoryError
            info2 = apply_golive_version_pin(prefix, "1.40.2")
            self.assertEqual(info2["updater_guard_target"], info["updater_guard_target"])

            release_golive_version_pin(prefix)
            self.assertFalse(guard_file.exists())
            self.assertFalse(guard_file.is_symlink())

            # Build a minimal valid MDMP minidump with ModuleListStream (4) and ExceptionStream (6)
            mod_name_utf16 = "C:\\Program Files\\TikTok LIVE Studio\\1.42.4\\metasecml.dll".encode("utf-16-le")
            # Layout: header(32) + stream_dir(24) + mod_name_str(4+len) + mod_list(4+108) + exc_stream(168)
            sdir_rva = 32
            name_rva = sdir_rva + 24
            mod_rva = name_rva + 4 + len(mod_name_utf16)
            exc_rva = mod_rva + 4 + 108

            buf = bytearray()
            buf += struct.pack("<4sIIIIIIQ", b"MDMP", 0xA793, 2, sdir_rva, 0, 0, 0, 0)[:32]
            buf += struct.pack("<III", 4, 4 + 108, mod_rva)
            buf += struct.pack("<III", 6, 168, exc_rva)
            buf += struct.pack("<I", len(mod_name_utf16)) + mod_name_utf16
            # ModuleList: count=1, base=0x6fffe84b0000, size=0x1441000, csum=0, ts=0, name_rva
            buf += struct.pack("<I", 1)
            mod_entry = struct.pack("<QIIII", 0x6FFFE84B0000, 0x1441000, 0, 0, name_rva)
            buf += mod_entry + b"\x00" * (108 - len(mod_entry))
            # ExceptionStream: tid=388, align=0, code=0xc0000005, flags=0, rec=0, addr=base+0x3781ff, nparams=2
            exc_entry = struct.pack("<IIIIQQI", 388, 0, 0xC0000005, 0, 0, 0x6FFFE84B0000 + 0x3781FF, 2)
            buf += exc_entry + b"\x00" * (168 - len(exc_entry))

            dmp_file = Path(tmp) / "test_crash.dmp"
            dmp_file.write_bytes(bytes(buf))
            parsed = parse_minidump_fault(dmp_file)
            self.assertIsNotNone(parsed)
            assert parsed is not None
            self.assertEqual(parsed["exception_code"], "0xc0000005")
            self.assertEqual(parsed["fault_module"], "metasecml.dll")
            self.assertEqual(parsed["fault_offset"], "0x3781ff")

    def test_bcrypt_rc4_proxy_lifecycle_and_env(self) -> None:
        bundled = find_bundled_bcrypt_rc4_dll()
        self.assertIsNotNone(bundled)
        assert bundled is not None
        validate_bcrypt_rc4_dll(bundled)

        with tempfile.TemporaryDirectory() as tmp:
            env = {
                "HOME": tmp,
                "XDG_CONFIG_HOME": f"{tmp}/cfg",
                "XDG_DATA_HOME": f"{tmp}/data",
                "XDG_CACHE_HOME": f"{tmp}/cache",
                "XDG_RUNTIME_DIR": f"{tmp}/run",
            }
            paths = AppPaths.resolve(env)
            paths.ensure_dirs()
            cfg = AppConfig()

            proton_dir = Path(tmp) / "GE-Proton11-11-x86_64"
            proton_bcrypt = proton_dir / "files" / "lib" / "wine" / "x86_64-windows" / "bcrypt.dll"
            proton_bcrypt.parent.mkdir(parents=True)
            proton_bcrypt.write_bytes(b"ORIG_WINE_BCRYPT")
            proton_bcrypt.chmod(0o444)

            sys32 = cfg.effective_prefix(paths) / "drive_c" / "windows" / "system32"
            sys32.mkdir(parents=True)
            (sys32 / "bcrypt.dll").symlink_to(proton_bcrypt)

            installed = install_bcrypt_rc4_override(paths, cfg, proton_path=proton_dir)
            self.assertEqual(installed, sys32 / "bcrypt.dll")
            # Source Proton bcrypt.dll must remain untouched
            self.assertEqual(proton_bcrypt.read_bytes(), b"ORIG_WINE_BCRYPT")
            self.assertFalse((sys32 / "bcrypt.dll").is_symlink())
            self.assertEqual((sys32 / "bcrypt_wine.dll").read_bytes(), b"ORIG_WINE_BCRYPT")
            self.assertTrue(bcrypt_rc4_status(paths, cfg)["active"])

            built_env = build_proton_env(paths, cfg, proton_dir, base_env={"PATH": "/usr/bin"})
            self.assertIn("bcrypt=n,b", built_env["WINEDLLOVERRIDES"])

            self.assertTrue(remove_bcrypt_rc4_override(paths, cfg))
            self.assertFalse(bcrypt_rc4_status(paths, cfg)["active"])
            self.assertTrue((sys32 / "bcrypt.dll").is_symlink())
            self.assertEqual(os.readlink(sys32 / "bcrypt.dll"), str(proton_bcrypt))
            self.assertFalse((sys32 / "bcrypt_wine.dll").exists())

    def test_mfh264enc_lifecycle_nvenc_env_and_debug_detection(self) -> None:
        bundled = find_bundled_mfh264enc_dll()
        self.assertIsNotNone(bundled)
        assert bundled is not None
        validate_mfh264enc_dll(bundled)

        with tempfile.TemporaryDirectory() as tmp:
            env = {
                "HOME": tmp,
                "XDG_CONFIG_HOME": f"{tmp}/cfg",
                "XDG_DATA_HOME": f"{tmp}/data",
                "XDG_CACHE_HOME": f"{tmp}/cache",
                "XDG_RUNTIME_DIR": f"{tmp}/run",
            }
            paths = AppPaths.resolve(env)
            paths.ensure_dirs()
            cfg = AppConfig()
            prefix = cfg.effective_prefix(paths)

            proton_dir = Path(tmp) / "GE-Proton11-11-x86_64"
            proton_mf = proton_dir / "files" / "lib" / "wine" / "x86_64-windows" / "mfh264enc.dll"
            proton_mf.parent.mkdir(parents=True)
            proton_mf.write_bytes(b"ORIG_WINE_MFH264ENC")
            proton_mf.chmod(0o444)

            sys32 = prefix / "drive_c" / "windows" / "system32"
            sys32.mkdir(parents=True)
            (sys32 / "mfh264enc.dll").symlink_to(proton_mf)
            user_reg = prefix / "user.reg"
            user_reg.write_text(
                'WINE REGISTRY Version 2\n\n[Software\\\\Wine\\\\DllOverrides]\n"bcrypt"="native,builtin"\n',
                encoding="utf-8",
            )

            # Simulate TikTok MediaSDK log containing the exact h264_mf codec failure
            roaming_logs = (
                prefix / "drive_c" / "users" / "steamuser" / "AppData" / "Roaming" / "TikTok LIVE Studio" / "logs"
            )
            roaming_logs.mkdir(parents=True)
            (roaming_logs / "1.42.4-2026-12-22_23_02_03-server_sdkv2.txt").write_text(
                "av_log [h264_mf @ 0x1] failed processing input: MF_E_TRANSFORM_TYPE_NOT_SET\n",
                encoding="utf-8",
            )
            dbg_before = inspect_app_debug_summary(paths, cfg)
            self.assertTrue(
                any(
                    f["severity"] == "fail" and "h264_mf" in f["area"]
                    for f in dbg_before["findings"]  # type: ignore[index]
                )
            )

            installed = install_mfh264enc_override(paths, cfg)
            self.assertEqual(installed, sys32 / "mfh264enc.dll")
            self.assertEqual(proton_mf.read_bytes(), b"ORIG_WINE_MFH264ENC")
            self.assertFalse((sys32 / "mfh264enc.dll").is_symlink())
            self.assertTrue(mfh264enc_status(paths, cfg)["active"])
            self.assertIn('"mfh264enc"="native,builtin"', user_reg.read_text(encoding="utf-8"))

            built_env = build_proton_env(paths, cfg, proton_dir, base_env={"PATH": "/usr/bin"})
            self.assertIn("mfh264enc=n,b", built_env["WINEDLLOVERRIDES"])
            self.assertEqual(built_env["PROTON_NVIDIA_LIBS"], "1")
            self.assertEqual(built_env["PROTON_NVIDIA_NVENC"], "1")
            self.assertEqual(built_env["PROTON_NVIDIA_NVCUDA"], "1")

            self.assertTrue(remove_mfh264enc_override(paths, cfg))
            self.assertFalse(mfh264enc_status(paths, cfg)["active"])
            self.assertTrue((sys32 / "mfh264enc.dll").is_symlink())
            self.assertEqual(os.readlink(sys32 / "mfh264enc.dll"), str(proton_mf))
            self.assertNotIn('"mfh264enc"', user_reg.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
