from copy import deepcopy
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import struct
import sys
import tarfile
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

os.environ["SDL_VIDEODRIVER"] = "dummy"
os.environ["SDL_AUDIODRIVER"] = "dummy"
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pygame
from app_downloads import file_hash
from app_host import X11Host, external_environment, launch_game, launch_profile_setup
from app_screen import AppScreen
from game_manager import GameManager
from game_performance import DEFAULT_OPTIONS, GamePerformance, game_key
from main import PS5Application
from tools.render_preview import SilentSound
from wine_runtime import (DXVK_DLLS, VKD3D_DLLS, NATIVE_DLLS, NATIVE_OVERRIDES, PACKAGES,
                          GameSetupError, WineProfiles, pe_machine, safe_directory, setup_lock)


def pe_fixture(machine=0x8664):
    data = bytearray(128)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 60, 64)
    data[64:68] = b"PE\0\0"
    struct.pack_into("<H", data, 68, machine)
    return bytes(data)


class CompletedSetup:
    returncode = 0

    def poll(self):
        return self.returncode


class ManagedRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="console-runtime-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.directory = self.root / "game-performance"
        self.specifications = deepcopy(PACKAGES)
        self.contents = {}
        for identity, architectures, names in (("dxvk", ("x64", "x32"), DXVK_DLLS), ("vkd3d", ("x64", "x86"), VKD3D_DLLS)):
            archive = io.BytesIO()
            with tarfile.open(fileobj=archive, mode="w:gz") as package:
                for arch, machine in zip(architectures, (0x8664, 0x14c)):
                    for name in names:
                        content = pe_fixture(machine)
                        member = tarfile.TarInfo(self.specifications[identity]["folder"] + "/" + arch + "/" + name + ".dll")
                        member.size = len(content)
                        package.addfile(member, io.BytesIO(content))
            self.contents[identity] = archive.getvalue()
            self.specifications[identity]["filename"] = identity + "-fixture.tar.gz"
        for identity, machine in (("vc64", 0x8664), ("vc32", 0x14c)):
            self.contents[identity] = pe_fixture(machine)
        for identity, content in self.contents.items():
            self.specifications[identity].update(bytes=len(content), sha256=hashlib.sha256(content).hexdigest())
        self.packages_patch = patch.dict("wine_runtime.PACKAGES", self.specifications)
        self.packages_patch.start()
        self.addCleanup(self.packages_patch.stop)
        self.downloads, self.setups = [], []
        self.profiles = WineProfiles(self.directory, opener=self.open_download, setup_launcher=self.setup_launcher)
        self.identity = "ab" * 12
        self.cancel = threading.Event()
        self.original = self.root / "Existing Prefix"
        (self.original / "drive_c").mkdir(parents=True)
        (self.original / "system.reg").write_text("Existing installed dependencies\n")
        (self.original / "keep-save.json").write_text('{"progress":99}\n')
        self.environment = {"HOME": str(self.root / "Original Home"), "XDG_CONFIG_HOME": "/original/config",
                            "WINEPREFIX": str(self.original), "PS5_TROPHY_TOKEN": "keep-this-token"}

    def open_download(self, url, hosts):
        identity = next(key for key, spec in self.specifications.items() if spec["url"] == url)
        self.downloads.append(identity)
        self.assertEqual(hosts, self.specifications[identity]["hosts"])
        response = io.BytesIO(self.contents[identity])
        response.headers = {"Content-Length": str(len(self.contents[identity]))}
        return response

    def setup_launcher(self, arguments, environment, runtime, rect, parent, cancelled):
        self.assertEqual(arguments[0], "/bin/sh")
        self.assertEqual(parent, 777)
        self.assertEqual(rect, pygame.Rect(0, 0, 1280, 720))
        self.setups.append((list(arguments), dict(environment), Path(runtime)))
        script = Path(arguments[1])
        if "wineboot" in script.read_text():
            prefix = Path(environment["WINEPREFIX"])
            for arch in ("system32", "syswow64"):
                directory = prefix / "drive_c/windows" / arch
                directory.mkdir(parents=True)
                for name in NATIVE_DLLS:
                    (directory / (name + ".dll")).write_bytes(b"builtin Wine runtime fixture")
            (prefix / "system.reg").write_text("New Wine registry fixture\n")
        script.with_suffix(".status").write_text("ready\n")
        return CompletedSetup(), "PrivateSetup"

    def ensure(self, **options):
        return self.profiles.ensure(self.identity, "/usr/bin/wine", self.environment, 777,
                                    pygame.Rect(0, 0, 1280, 720), self.cancel, **options)

    def test_new_profile_installs_both_architectures_without_touching_original_prefix(self):
        original = {path: file_hash(path) for path in self.original.rglob("*") if path.is_file()}
        prefix = self.ensure()
        self.assertNotEqual(prefix, self.original)
        self.assertTrue(prefix.is_relative_to(self.directory))
        self.assertEqual(self.downloads, ["dxvk", "vkd3d"])
        self.assertEqual(len(self.setups), 2)
        record = self.profiles._existing(self.directory / "profiles" / self.identity)[2]
        self.assertEqual(len(record["files"]), 14)
        for name in record["files"]:
            self.assertEqual(pe_machine(prefix / name), 0x8664 if "/system32/" in name else 0x14c)
            self.assertEqual((prefix / name).with_suffix(".dll.console-wine").read_bytes(), b"builtin Wine runtime fixture")
        self.assertEqual({path: file_hash(path) for path in original}, original)
        self.assertFalse(record["visual_cpp"])
        self.assertFalse((self.root / "Original Home/.wine").exists())

    def test_setup_uses_private_home_xdg_and_prefix_but_does_not_mutate_input_environment(self):
        original = dict(self.environment)
        prefix = self.ensure()
        for _, environment, _ in self.setups:
            self.assertEqual(environment["WINEPREFIX"], str(prefix))
            self.assertNotEqual(environment["HOME"], original["HOME"])
            self.assertTrue(Path(environment["HOME"]).is_relative_to(prefix.parent))
            self.assertNotEqual(environment["XDG_CONFIG_HOME"], original["XDG_CONFIG_HOME"])
            self.assertEqual(environment["WINEDLLOVERRIDES"], "mscoree,mshtml=")
        self.assertEqual(self.environment, original)

    def test_ready_profile_is_verified_and_reused_without_downloads_or_wineboot(self):
        prefix = self.ensure()
        (prefix / "saved-game.json").write_text("preserve progress in optimized profile")
        self.downloads.clear()
        self.setups.clear()
        self.assertEqual(self.ensure(), prefix)
        self.assertEqual(self.downloads, [])
        self.assertEqual(self.setups, [])
        self.assertEqual((prefix / "saved-game.json").read_text(), "preserve progress in optimized profile")

    def test_changed_dll_or_manifest_is_preserved_and_never_replaced_with_a_fresh_profile(self):
        prefix = self.ensure()
        dll = prefix / "drive_c/windows/system32/d3d11.dll"
        dll.write_bytes(b"keep the changed runtime")
        pointer = self.directory / "profiles" / self.identity / "profile.json"
        before = pointer.read_bytes()
        folders = sorted(pointer.parent.iterdir())
        self.downloads.clear()
        with self.assertRaisesRegex(GameSetupError, "saves were kept"):
            self.ensure()
        self.assertEqual(pointer.read_bytes(), before)
        self.assertEqual(sorted(pointer.parent.iterdir()), folders)
        self.assertEqual(dll.read_bytes(), b"keep the changed runtime")
        self.assertEqual(self.downloads, [])

    def test_visual_cpp_is_optional_and_only_installed_in_the_managed_prefix_once(self):
        prefix = self.ensure()
        self.setups.clear()
        self.downloads.clear()
        self.assertEqual(self.ensure(visual_cpp=True), prefix)
        self.assertEqual(self.downloads, ["vc64", "vc32"])
        self.assertEqual(len(self.setups), 1)
        script = Path(self.setups[0][0][1]).read_text()
        self.assertIn("/install /quiet /norestart", script)
        self.assertIn("0|194", script)
        self.assertEqual(self.setups[0][1]["WINEPREFIX"], str(prefix))
        record = self.profiles._existing(self.directory / "profiles" / self.identity)[2]
        self.assertTrue(record["visual_cpp"])
        self.assertEqual(set(record["visual_cpp_packages"]), {"vc32", "vc64"})
        self.setups.clear()
        self.assertEqual(self.ensure(visual_cpp=True), prefix)
        self.assertEqual(self.setups, [])

    def test_bad_visual_cpp_install_does_not_replace_an_existing_profile_or_manifest(self):
        prefix = self.ensure()
        pointer = self.directory / "profiles" / self.identity / "profile.json"
        before = pointer.read_bytes()
        with patch.object(self.profiles, "_run_setup", side_effect=GameSetupError("Fixture install failed")), \
                self.assertRaises(GameSetupError):
            self.ensure(visual_cpp=True)
        self.assertEqual(pointer.read_bytes(), before)
        self.assertTrue((prefix / "system.reg").is_file())
        self.assertFalse(self.profiles._existing(pointer.parent)[2]["visual_cpp"])

    def test_corrupt_download_is_rejected_without_overwriting_existing_packages(self):
        directory = safe_directory(self.directory / "packages", self.directory)
        path = directory / self.specifications["dxvk"]["filename"]
        path.write_bytes(b"original damaged package")
        with self.assertRaisesRegex(GameSetupError, "kept, not replaced"):
            self.ensure()
        self.assertEqual(path.read_bytes(), b"original damaged package")
        self.assertEqual(self.downloads, [])
        self.assertEqual(self.setups, [])

    def test_unexpected_size_and_wrong_checksum_do_not_publish_a_download(self):
        identity = "dxvk"
        for contents in (self.contents[identity] + b"extra", bytes(len(self.contents[identity]))):
            response = io.BytesIO(contents)
            response.headers = {}
            with self.subTest(size=len(contents)), patch.object(self.profiles, "open", return_value=response), \
                    self.assertRaises(GameSetupError):
                self.profiles.download(identity, self.cancel)
            self.assertFalse((self.directory / "packages" / self.specifications[identity]["filename"]).exists())
            self.assertEqual(list((self.directory / "packages").glob(".runtime-*")), [])

    def test_cancelled_download_removes_only_its_incomplete_file(self):
        def progress(message):
            self.cancel.set()
        with self.assertRaises(InterruptedError):
            self.profiles.download("dxvk", self.cancel, progress)
        self.assertEqual(list((self.directory / "packages").iterdir()), [])
        self.assertEqual((self.original / "keep-save.json").read_text(), '{"progress":99}\n')

    def test_cancellation_before_setup_never_creates_a_profile_or_starts_wine(self):
        self.cancel.set()
        with self.assertRaises(InterruptedError):
            self.ensure()
        self.assertFalse(self.directory.exists())
        self.assertEqual(self.downloads, [])
        self.assertEqual(self.setups, [])

    def test_cancellation_during_setup_aborts_only_its_owned_host_and_keeps_incomplete_prefix(self):
        process = Mock(returncode=None)
        process.poll.return_value = None
        def launch(*args, **kwargs):
            self.setup_launcher(*args, **kwargs)
            self.cancel.set()
            return process, "PrivateSetup"
        with patch.object(self.profiles, "setup_launcher", side_effect=launch), self.assertRaises(InterruptedError):
            self.ensure()
        process.abort.assert_called_once_with()
        process.wait.assert_called_once_with(timeout=15)
        directory = self.directory / "profiles" / self.identity
        self.assertFalse((directory / "profile.json").exists())
        folders = list(directory.glob("profile-*"))
        self.assertEqual(len(folders), 1)
        self.assertTrue((folders[0] / "prefix/system.reg").is_file())
        self.assertTrue(json.loads((folders[0] / "setup-result.json").read_text())["cancelled"])

    def test_setup_failure_cannot_be_mistaken_for_a_ready_profile(self):
        process = CompletedSetup()
        process.returncode = 4
        with patch.object(self.profiles, "setup_launcher", return_value=(process, "PrivateSetup")), \
                self.assertRaisesRegex(GameSetupError, "setup failed"):
            self.ensure()
        self.assertFalse((self.directory / "profiles" / self.identity / "profile.json").exists())

    def test_invalid_identity_architecture_and_linked_managed_folders_are_rejected(self):
        with self.assertRaises(GameSetupError):
            self.profiles.ensure("../../original", "wine", self.environment, 777, None)
        with patch.dict(self.environment, {"WINEARCH": "win32"}), self.assertRaises(GameSetupError):
            self.ensure()
        self.directory.symlink_to(self.original, target_is_directory=True)
        with self.assertRaises(GameSetupError):
            self.ensure()
        self.assertFalse((self.original / "profiles").exists())

    def test_directory_traversal_and_links_cannot_redirect_setup_to_saved_files(self):
        self.directory.mkdir()
        with self.assertRaises(GameSetupError):
            safe_directory(self.directory / "../Saved Files", self.directory)
        (self.directory / "cache").symlink_to(self.original, target_is_directory=True)
        with self.assertRaises(GameSetupError):
            safe_directory(self.directory / "cache/nvidia", self.directory)
        self.assertFalse((self.original / "nvidia").exists())
        self.assertFalse((self.root / "Saved Files").exists())

    def test_a_waiting_setup_lock_is_cancellable_without_touching_its_owner(self):
        self.directory.mkdir()
        with setup_lock(self.directory, threading.Event()):
            event = threading.Event()
            with patch.object(event, "wait", side_effect=lambda timeout: event.set()), self.assertRaises(InterruptedError):
                with setup_lock(self.directory, event):
                    self.fail("The locked setup must not execute")
        with setup_lock(self.directory, threading.Event()):
            pass

    def test_pe_headers_require_a_real_signature_and_supported_offset(self):
        path = self.root / "runtime.dll"
        for content in (b"MZ", bytes(128), pe_fixture()[:65]):
            path.write_bytes(content)
            with self.subTest(content=len(content)), self.assertRaises(GameSetupError):
                pe_machine(path)


class PerformanceSettingsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="console-performance-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.directory = self.root / "game-performance"
        self.profiles = Mock()
        self.performance = GamePerformance(self.directory, profiles=self.profiles)
        self.game = {"id": "game_one", "title": "Game One", "type": "game", "cmd": "/original/Game.exe"}
        self.home = self.root / "Original Home"
        self.prefix = self.home / ".wine"
        (self.prefix / "drive_c").mkdir(parents=True)
        (self.prefix / "system.reg").write_text("Keep original Wine dependencies\n")
        self.environment = {"HOME": str(self.home), "XDG_CONFIG_HOME": "/original/config", "PATH": "/usr/bin"}

    def prepare(self, arguments=None, environment=None, **options):
        with patch("game_performance.shutil.which", return_value=None):
            return self.performance.prepare_launch(self.game, arguments or ["/usr/bin/wine", self.game["cmd"]],
                    self.environment if environment is None else environment, threading.Event(), 777,
                    pygame.Rect(0, 0, 1280, 720), **options)

    def test_initialization_has_conservative_defaults_and_does_not_write_any_data(self):
        self.assertEqual(self.performance.options(), DEFAULT_OPTIONS)
        self.assertFalse(self.directory.exists())
        self.profiles.ensure.assert_not_called()

    def test_default_game_launch_keeps_original_prefix_home_and_dependencies(self):
        before = (self.prefix / "system.reg").read_bytes()
        arguments, result = self.prepare()
        self.assertEqual(arguments, ["/usr/bin/wine", self.game["cmd"]])
        self.assertEqual(result["WINEPREFIX"], str(self.prefix))
        self.assertEqual(result["HOME"], self.environment["HOME"])
        self.assertEqual(result["XDG_CONFIG_HOME"], self.environment["XDG_CONFIG_HOME"])
        self.assertEqual(result["PS5_GAME_DISPLAY_MODE"], "auto")
        self.assertEqual(result["WINEDEBUG"], "-all")
        self.assertNotIn("DXVK_HUD", result)
        self.assertNotIn("DXVK_CONFIG", result)
        self.assertNotIn("WINEDLLOVERRIDES", result)
        self.assertEqual((self.prefix / "system.reg").read_bytes(), before)
        self.profiles.ensure.assert_not_called()

    def test_defaults_and_individual_overrides_persist_separately(self):
        self.performance.set_option("hud", True)
        self.performance.set_option("display", "compat", self.game)
        self.performance.set_option("frame_limit", 90, self.game)
        again = GamePerformance(self.directory, profiles=self.profiles)
        self.assertTrue(again.options()["hud"])
        self.assertEqual(again.options()["display"], "auto")
        self.assertEqual(again.options(self.game)["display"], "compat")
        self.assertEqual(again.options(self.game)["frame_limit"], 90)
        self.assertEqual(again.options({"id": "other"})["frame_limit"], 0)
        self.assertEqual(game_key(self.game), game_key({**self.game, "title": "Renamed Game"}))

    def test_explicit_launch_overrides_win_even_when_optimized_profile_is_selected(self):
        self.performance.set_option("wine_profile", "optimized", self.game)
        self.performance.set_option("hud", True, self.game)
        self.performance.set_option("frame_limit", 60, self.game)
        explicit = {**self.environment, "WINEPREFIX": str(self.prefix), "PS5_GAME_DISPLAY_MODE": "compat",
                    "WINEESYNC": "0", "WINEFSYNC": "0", "WINEDEBUG": "+seh", "DXVK_HUD": "",
                    "WINEDLLOVERRIDES": "d3d11=b", "DXVK_CONFIG": "dxgi.maxFrameRate = 24",
                    "VKD3D_FRAME_RATE": "24", "DXVK_LOG_LEVEL": "debug", "DXVK_SHADER_CACHE_PATH": "/original/dxvk",
                    "VKD3D_SHADER_CACHE_PATH": "", "MESA_SHADER_CACHE_DIR": "/original/mesa",
                    "__GL_SHADER_DISK_CACHE_PATH": "/original/nvidia", "__GL_SHADER_DISK_CACHE": "0"}
        original = dict(explicit)
        _, result = self.prepare(environment=explicit)
        for name, value in explicit.items():
            self.assertEqual(result[name], value, name)
        self.profiles.ensure.assert_not_called()
        self.assertEqual(explicit, original)

    def test_an_explicit_empty_prefix_is_rejected_without_provisioning_or_falling_back_to_default(self):
        self.performance.set_option("wine_profile", "optimized", self.game)
        with self.assertRaises(ValueError):
            self.prepare(environment={**self.environment, "WINEPREFIX": ""})
        self.profiles.ensure.assert_not_called()
        self.assertFalse((self.directory / "profiles").exists())
        self.assertEqual((self.prefix / "system.reg").read_text(), "Keep original Wine dependencies\n")

    def test_opt_in_managed_profile_is_created_only_for_this_game_and_can_be_switched_back(self):
        managed = self.root / "Managed Prefix"
        (managed / "drive_c").mkdir(parents=True)
        (managed / "system.reg").write_text("Managed runtime registry")
        self.profiles.ensure.return_value = managed
        self.performance.set_option("wine_profile", "optimized", self.game)
        self.performance.set_option("visual_cpp", True, self.game)
        _, result = self.prepare()
        self.assertEqual(result["WINEPREFIX"], str(managed))
        self.assertEqual(result["WINEDLLOVERRIDES"], NATIVE_OVERRIDES)
        self.assertEqual(result["HOME"], str(self.home))
        self.assertTrue(self.profiles.ensure.call_args.kwargs["visual_cpp"])
        self.assertEqual(self.profiles.ensure.call_args.args[0], game_key(self.game))
        self.performance.set_option("wine_profile", "existing", self.game)
        self.profiles.ensure.reset_mock()
        _, result = self.prepare()
        self.assertEqual(result["WINEPREFIX"], str(self.prefix))
        self.profiles.ensure.assert_not_called()
        self.assertEqual((managed / "system.reg").read_text(), "Managed runtime registry")

    def test_linux_games_never_initialize_wine_or_receive_wine_logging_tweaks(self):
        self.performance.set_option("wine_profile", "optimized", self.game)
        arguments, environment = self.prepare(arguments=["/original/Game.sh"])
        self.assertEqual(arguments, ["/original/Game.sh"])
        self.assertNotIn("WINEPREFIX", environment)
        self.assertNotIn("WINEDEBUG", environment)
        self.profiles.ensure.assert_not_called()

    def test_fps_controls_add_real_dxvk_and_vkd3d_configuration(self):
        self.performance.set_option("hud", True, self.game)
        self.performance.set_option("frame_limit", 120, self.game)
        _, result = self.prepare()
        self.assertEqual(result["DXVK_HUD"], "fps,frametimes,devinfo")
        self.assertIn("dxgi.maxFrameRate = 120", result["DXVK_CONFIG"])
        self.assertIn("d3d9.maxFrameRate = 120", result["DXVK_CONFIG"])
        self.assertEqual(result["VKD3D_FRAME_RATE"], "120")
        _, result = self.prepare(environment={**self.environment, "DXVK_CONFIG_FILE": "/original/config.ini"})
        self.assertNotIn("DXVK_CONFIG", result)

    def test_gamemode_wraps_launch_only_if_available_and_requested(self):
        command = ["/usr/bin/wine", self.game["cmd"]]
        with patch("game_performance.shutil.which", return_value="/usr/bin/gamemoderun"):
            arguments, _ = self.performance.prepare_launch(self.game, command, self.environment, None, 777, None)
        self.assertEqual(arguments, ["/usr/bin/gamemoderun", *command])
        self.performance.set_option("gamemode", False, self.game)
        with patch("game_performance.shutil.which") as lookup:
            arguments, _ = self.performance.prepare_launch(self.game, command, self.environment, None, 777, None)
        self.assertEqual(arguments, command)
        lookup.assert_not_called()

    def test_packaged_preparation_restores_library_paths_idempotently(self):
        environment = {**self.environment, "LD_LIBRARY_PATH": "/bundled:/game/lib", "LD_LIBRARY_PATH_ORIG": "/game/lib"}
        with patch("app_host.packaged", return_value=True), patch("app_host.resource_root", return_value=Path("/bundled")), \
                patch("app_host._spawn_host") as spawn:
            arguments, result = self.prepare(environment=environment)
            launch_game(arguments, None, self.root / "hosts", pygame.Rect(0, 0, 1280, 720), parent=777, environment=result)
        final = spawn.call_args.args[2]
        self.assertEqual(final["CONSOLE_APP_LD_LIBRARY_PATH"], "/game/lib")
        self.assertEqual(final["LD_LIBRARY_PATH"], "/bundled:/game/lib")
        self.assertNotIn("LD_LIBRARY_PATH_ORIG", result)

    def test_packaged_sanitization_keeps_explicit_nonbundled_library_paths(self):
        with patch("app_host.packaged", return_value=True), patch("app_host.resource_root", return_value=Path("/bundled")):
            first = external_environment({"LD_LIBRARY_PATH": "/bundled:/game/lib:/bundled/subdir"})
            self.assertEqual(first["LD_LIBRARY_PATH"], "/game/lib")
            self.assertEqual(external_environment(first), first)

    def test_cancelled_launch_does_not_initialize_profiles_create_cache_or_start_a_game(self):
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(InterruptedError):
            self.performance.prepare_launch(self.game, ["wine"], self.environment, cancel, 777, None)
        self.assertFalse(self.directory.exists())
        self.profiles.ensure.assert_not_called()

    def test_invalid_global_prefix_choices_types_and_unknown_options_are_rejected(self):
        for name, value in (("wine_profile", "optimized"), ("visual_cpp", True), ("frame_limit", True),
                            ("hud", "true"), ("display", "external"), ("unknown", False)):
            with self.subTest(name=name), self.assertRaises(GameSetupError):
                self.performance.set_option(name, value)
        self.assertFalse(self.directory.exists())

    def test_corrupt_and_linked_settings_are_preserved_and_cannot_be_saved_over(self):
        self.directory.mkdir()
        path = self.directory / "settings.json"
        path.write_text("Keep damaged settings")
        performance = GamePerformance(self.directory)
        self.assertIsNotNone(performance.load_error)
        with self.assertRaises(ValueError):
            performance.set_option("hud", True)
        self.assertEqual(path.read_text(), "Keep damaged settings")
        path.unlink()
        saved = self.root / "saved-settings.json"
        saved.write_text(json.dumps({"version": 1, "defaults": DEFAULT_OPTIONS, "games": {}}))
        path.symlink_to(saved)
        performance = GamePerformance(self.directory)
        self.assertIsNotNone(performance.load_error)
        with self.assertRaises(ValueError):
            performance.set_option("hud", True)
        self.assertTrue(path.is_symlink())
        self.assertFalse(json.loads(saved.read_text())["defaults"]["hud"])

    def test_failed_setting_save_rolls_back_in_memory_and_keeps_original_file(self):
        self.performance.set_option("hud", True)
        before = self.performance.store.path.read_bytes()
        with patch.object(self.performance.store, "save", side_effect=OSError("fixture disk error")), self.assertRaises(OSError):
            self.performance.set_option("hud", False)
        self.assertTrue(self.performance.options()["hud"])
        self.assertEqual(self.performance.store.path.read_bytes(), before)

    def test_host_modes_choose_verified_gpu_or_contained_compatibility_without_external_fallback(self):
        for mode, gpu in (("auto", "/verified/Xephyr-gpu"), ("gpu", "/verified/Xephyr-gpu"), ("compat", None)):
            with self.subTest(mode=mode), patch("app_host._host_binaries", return_value=(Path("/host"), Path("/Xephyr"))), \
                    patch("app_host._gpu_binary", return_value=Path("/verified/Xephyr-gpu")) as accelerated, \
                    patch("app_host.subprocess.Popen") as spawn:
                launch_game(["/game/run"], None, self.root / "hosts", pygame.Rect(0, 0, 1280, 720), parent=777,
                            environment={"PS5_GAME_DISPLAY_MODE": mode})
            environment = spawn.call_args.kwargs["env"]
            self.assertEqual(environment["CONSOLE_APP_DISPLAY_MODE"], mode)
            self.assertEqual(environment.get("CONSOLE_APP_GPU_SERVER"), gpu)
            self.assertEqual(accelerated.call_count, int(mode != "compat"))

    def test_unavailable_gpu_can_fall_back_before_launch_but_gpu_only_fails_without_spawning(self):
        for mode in ("auto", "gpu"):
            with self.subTest(mode=mode), patch("app_host._host_binaries", return_value=(Path("/host"), Path("/Xephyr"))), \
                    patch("app_host._gpu_binary", side_effect=OSError("unavailable")), patch("app_host.subprocess.Popen") as spawn:
                if mode == "gpu":
                    with self.assertRaises(OSError):
                        launch_game(["/game/run"], None, self.root, pygame.Rect(0, 0, 1280, 720), parent=777,
                                    environment={"PS5_GAME_DISPLAY_MODE": mode})
                    spawn.assert_not_called()
                else:
                    launch_game(["/game/run"], None, self.root, pygame.Rect(0, 0, 1280, 720), parent=777,
                                environment={"PS5_GAME_DISPLAY_MODE": mode})
                    self.assertNotIn("CONSOLE_APP_GPU_SERVER", spawn.call_args.kwargs["env"])

    def test_profile_setup_uses_its_unmapped_host_and_the_store_compatibility_backend(self):
        with patch("app_host._spawn_host") as spawn:
            launch_profile_setup(["/bin/sh", "/isolated/setup.sh"], {"HOME": "/isolated/home"}, self.root, None, 777)
        self.assertEqual(spawn.call_args.args[-1], "wine-profile-setup")
        self.assertEqual(spawn.call_args.args[2]["HOME"], "/isolated/home")
        self.assertNotIn("CONSOLE_APP_GPU_SERVER", spawn.call_args.args[2])


class PerformanceUITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pygame.init()
        pygame.display.set_mode((1280, 720))

    @classmethod
    def tearDownClass(cls):
        pygame.quit()

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="console-performance-ui-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        with patch("main.SoundManager", return_value=SilentSound()):
            self.app = PS5Application(windowed=True, skip_boot=True, library_path=self.root / "games.json", artwork_enabled=False)
        self.addCleanup(self.app.close)
        profile = self.app.accounts.create("Performance Check", "Performance_Test")
        self.app._handle_action({"action": "account_created", "profile": profile})
        executable = self.root / "Windows Fixture.exe"
        executable.write_bytes(pe_fixture())
        self.game = self.app.game_mgr.add_game("Windows Fixture", str(executable))
        self.settings = self.app.settings_screen
        with patch("game_manager.shutil.which", return_value="/usr/bin/wine"):
            self.settings.open_category("Game Performance", game=self.game)
        self.app._set_state("settings")
        self.app.toast.clear()

    def select(self, identity):
        items = self.settings.categories[self.settings.cat_index]["items"]
        self.settings.setting_index = next(i for i, item in enumerate(items) if item.get("action_id") == "performance_" + identity)

    def press(self, key):
        self.app._handle_action(self.settings.handle_input(pygame.event.Event(pygame.KEYDOWN, key=key)))

    def test_tile_options_route_to_the_individual_games_performance_settings(self):
        home = self.app.home_screen
        home._open_context_menu(self.game)
        home.context_menu_sel = next(i for i, (_, action) in enumerate(home.context_menu_options) if action == "performance")
        action = home._context_action()
        with patch("game_manager.shutil.which", return_value="/usr/bin/wine"):
            self.app._handle_action(action)
        self.assertEqual(self.app.state, "settings")
        self.assertEqual(self.settings.performance_game["id"], self.game["id"])
        self.assertTrue(self.settings.performance_is_windows)
        self.assertEqual(self.settings.categories[self.settings.cat_index]["name"], "Game Performance")

    def test_new_profile_requires_confirmation_and_cancel_is_the_initial_choice(self):
        self.select("wine_profile")
        self.press(pygame.K_RETURN)
        self.assertIsNotNone(self.settings.performance_confirmation)
        self.assertEqual(self.settings.confirm_choice, 0)
        self.press(pygame.K_RETURN)
        self.assertIsNone(self.settings.performance_confirmation)
        self.assertEqual(self.app.game_performance.options(self.game)["wine_profile"], "existing")
        self.press(pygame.K_RETURN)
        self.press(pygame.K_RIGHT)
        self.press(pygame.K_RETURN)
        self.assertEqual(self.app.game_performance.options(self.game)["wine_profile"], "optimized")
        self.assertFalse((self.app.game_performance.directory / "profiles").exists())

    def test_unconfirmed_profile_and_visual_cpp_actions_cannot_bypass_the_prompt(self):
        for option, value in (("wine_profile", "optimized"), ("visual_cpp", True)):
            self.app._handle_action({"action": "game_performance_changed", "game_id": self.game["id"], "option": option, "value": value})
        self.assertEqual(self.app.game_performance.options(self.game)["wine_profile"], "existing")
        self.assertFalse(self.app.game_performance.options(self.game)["visual_cpp"])

    def test_visual_cpp_prompt_is_controller_accessible_and_saves_only_after_confirmation(self):
        self.app.game_performance.set_option("wine_profile", "optimized", self.game)
        self.settings._build_categories()
        self.select("visual_cpp")
        self.app._process_gamepad_keys({pygame.K_RETURN}, .016)
        self.app._process_gamepad_keys(set(), .016)
        self.assertEqual(self.settings.confirm_choice, 0)
        self.app._process_gamepad_keys({pygame.K_RIGHT}, .016)
        self.app._process_gamepad_keys(set(), .016)
        self.app._process_gamepad_keys({pygame.K_RETURN}, .016)
        self.assertTrue(self.app.game_performance.options(self.game)["visual_cpp"])
        self.assertIsNone(self.settings.performance_confirmation)

    def test_confirmation_and_seven_performance_rows_fit_tv_and_ultrawide_sizes(self):
        self.app.game_performance.set_option("wine_profile", "optimized", self.game)
        self.settings._build_categories()
        for size in ((1280, 720), (1920, 1080), (3440, 1440)):
            surface = pygame.Surface(size)
            self.settings.resize(*size)
            self.settings.render(surface)
            for rect, _, _ in self.settings._hitboxes:
                self.assertTrue(surface.get_rect().contains(rect))
            self.settings._performance_action("visual_cpp")
            self.settings.render(surface)
            self.assertEqual(len(self.settings._hitboxes), 2)
            for rect, _, _ in self.settings._hitboxes:
                self.assertTrue(surface.get_rect().contains(rect))
            self.settings._confirm_performance(False)

    def test_unchanged_native_content_skips_invisible_clears_and_display_uploads(self):
        view = self.app.app_screen
        view.visible, view.phase = True, "running"
        view.host = Mock(window=888, shown=True)
        self.app.state = "app"
        with patch.object(view, "render") as render, patch("main.pygame.display.flip") as flip:
            self.assertTrue(self.app.render())
            for _ in range(60):
                self.assertFalse(self.app.render())
            self.assertEqual(render.call_count, 1)
            self.assertEqual(flip.call_count, 1)
            view.menu_open = True
            self.assertTrue(self.app.render())
            view.menu_open = False
            self.assertTrue(self.app.render())
            self.app.width += 1
            self.assertTrue(self.app.render())
            self.assertEqual(flip.call_count, 4)

    def test_unchanged_native_geometry_and_hide_do_not_send_redundant_x11_calls(self):
        x = Mock()
        x.XOpenDisplay.return_value = 1
        x.XSetErrorHandler.return_value = None
        with patch("app_host.ctypes.CDLL", return_value=x), patch("app_host.ctypes.util.find_library", return_value="libX11.so.6"):
            host = X11Host(777)
        self.addCleanup(host.close)
        host.window = 888
        host._tree = Mock(return_value=(777, []))
        rect = pygame.Rect(0, 0, 1280, 720)
        host.attach(888, rect)
        calls = x.XSync.call_count
        for _ in range(10):
            host.attach(888, rect)
            host.hide()
        self.assertEqual(x.XSync.call_count, calls)
        self.assertEqual(x.XMoveResizeWindow.call_count, 1)
        x.XUnmapWindow.assert_not_called()
        host.attach(888, pygame.Rect(0, 0, 1440, 810))
        self.assertEqual(x.XMoveResizeWindow.call_count, 2)
        host.shown = True
        host.hide()
        host.hide()
        x.XUnmapWindow.assert_called_once_with(1, 888)

    def test_old_preparation_updates_cannot_modify_a_new_launch(self):
        view = self.app.app_screen
        view.open_game(self.game, Mock())
        old = view.cancel_launch
        view.close()
        view.open_game(self.game, Mock())
        view.set_preparation_status(old, "stale message")
        view.set_preparation_status(view.cancel_launch, "Installing verified runtime…")
        view.update(.1)
        self.assertEqual(view.preparation_status, "Installing verified runtime…")

    def test_long_profile_setup_does_not_use_up_the_games_window_readiness_deadline(self):
        view = self.app.app_screen
        view.open_game(self.game, Mock())
        view.launch_pending = True
        view.elapsed = 300
        view.started -= 300
        process = Mock()
        process.poll.return_value = None
        view.launch_results.put((process, "ReadySetup", None))
        view.update(.01)
        self.assertEqual(view.phase, "launching")
        self.assertFalse(view.cancel_launch.is_set())


if __name__ == "__main__":
    unittest.main()
