import io
import ctypes
import hashlib
import json
import os
from pathlib import Path
import stat
import struct
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch
import tarfile

os.environ["SDL_VIDEODRIVER"] = "dummy"
os.environ["SDL_AUDIODRIVER"] = "dummy"
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pygame
from app_catalog import APPS, BY_ID
from app_downloads import (AppDownloads, allowed_url, extract_deb, file_hash,
                           package_specs, safe_extract, tree_hash, valid_executable)
from app_screen import AppScreen
from app_host import AppProcess, X11Host, external_environment, launch_app, request_process_close
from art import clear_art_cache
from game_manager import GameManager
from main import PS5Application
from renderer import clear_renderer_cache
from runtime_paths import console_root, resource_root, state_root
from screens import HomeScreen
from store import AppStore
from tools.render_preview import SilentSound


def elf_fixture(shared=False):
    data = bytearray(512)
    data[:7] = b"\x7fELF\x02\x01\x01"
    struct.pack_into("<HHI", data, 16, 3 if shared else 2, 62, 1)
    return bytes(data)


def tar_fixture(files, links=(), modes=None):
    result = io.BytesIO()
    with tarfile.open(fileobj=result, mode="w:gz") as archive:
        for name, data in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(data)
            member.mode = (modes or {}).get(name, 0o755 if data.startswith((b"\x7fELF", b"#!")) else 0o644)
            archive.addfile(member, io.BytesIO(data))
        for name, target, kind in links:
            member = tarfile.TarInfo(name)
            member.type, member.linkname = kind, target
            archive.addfile(member)
    return result.getvalue()


def deb_fixture(payload, postinst=b"#!/bin/sh\nexit 99\n"):
    result = bytearray(b"!<arch>\n")
    for name, data in (("debian-binary", b"2.0\n"), ("control.tar.gz", tar_fixture({"postinst": postinst})),
                       ("data.tar.gz", payload)):
        header = f"{name + '/':<16}{0:<12}{0:<6}{0:<6}{100644:<8}{len(data):<10}`\n".encode("ascii")
        assert len(header) == 60
        result.extend(header + data + (b"\n" if len(data) % 2 else b""))
    return bytes(result)


class Response(io.BytesIO):
    def __init__(self, data, url, total=None):
        super().__init__(data)
        self.url = url
        self.headers = {"Content-Length": str(len(data) if total is None else total)}

    def geturl(self):
        return self.url


class FakeProcess:
    pid = 4321

    def poll(self):
        return None

    def terminate(self):
        pass


class FakeHost:
    parent = 777
    def __init__(self):
        self.window = None
        self.shown = self.closed = False
        self.rect = None

    def find(self, process, desktop):
        return 1234

    def attach(self, window, rect):
        self.window, self.rect = window, rect

    def show(self):
        self.shown = True

    def hide(self):
        self.shown = False

    def alive(self):
        return bool(self.window and not self.closed)

    def home_pressed(self):
        return False

    def menu_pressed(self):
        return False

    def embedded(self):
        return bool(self.window and not self.closed)

    def close(self):
        self.closed = True


class StoreAppTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.saved = {p: p.read_bytes() if p.exists() else None
                     for p in [ROOT / "games.json", *(ROOT / "data").glob("*.json")]}
        pygame.init()
        pygame.display.set_mode((1280, 720))

    @classmethod
    def tearDownClass(cls):
        for path, contents in cls.saved.items():
            assert (path.read_bytes() if path.exists() else None) == contents, f"Saved console data changed: {path}"
        clear_renderer_cache()
        clear_art_cache()
        pygame.quit()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="console-store-test-")
        self.root = Path(self.temp.name)
        self.sound = SilentSound()
        self.manager = GameManager(self.root / "games.json")
        self.catalog_patches, self.payloads = [], {}
        for key, item in APPS.items():
            entry = (b"#!/bin/sh\nexit 0\n"
                     if key == "steam" else elf_fixture())
            payload = (entry if item["package_kind"] == "appimage" else
                       tar_fixture({item["entry"]: entry, "usr/share/licenses/fixture/COPYING": b"Isolated fixture"}))
            if item["package_kind"] == "deb":
                payload = deb_fixture(payload)
            self.payloads[item["download_url"]] = payload
            components = []
            if key == "vlc":
                for index, name in enumerate(("usr/lib/libvlc.so", "usr/lib/vlc/plugins/libqt_plugin.so")):
                    data = tar_fixture({name: elf_fixture(shared=True), ".PKGINFO": b"Ignored distro metadata"})
                    url = f"https://archive.archlinux.org/packages/v/vlc/fixture-{index}.tar.gz"
                    self.payloads[url] = data
                    components.append({"url": url, "filename": f"component-{index}.tar.gz", "kind": "tar",
                                       "hosts": ("archive.archlinux.org",), "bytes": len(data),
                                       "sha256": hashlib.sha256(data).hexdigest()})
            override = patch.dict(item, {"sha256": hashlib.sha256(payload).hexdigest(), "bytes": len(payload),
                                         "components": components})
            override.start()
            self.catalog_patches.append(override)
        self.downloads = AppDownloads(self.root / "apps", self.response)
        self.apps = []

    def tearDown(self):
        for app in self.apps:
            app.close()
        self.downloads.close()
        for override in reversed(self.catalog_patches):
            override.stop()
        self.temp.cleanup()

    def response(self, url, hosts):
        return Response(self.payloads[url], url)

    def app(self):
        with patch("main.SoundManager", return_value=self.sound):
            app = PS5Application(windowed=True, skip_boot=True, library_path=self.manager.db_path,
                                 artwork_enabled=False)
        app.app_downloads.open = self.response
        profile = app.accounts.create("Store Player", "Store_Player")
        app._handle_action({"action": "account_created", "profile": profile})
        app.toast.clear()
        self.apps.append(app)
        return app

    def immediate_threads(self):
        def thread(*args, **kwargs):
            return Mock(start=kwargs["target"])
        return patch("app_screen.threading.Thread", side_effect=thread)

    def test_catalogue_contains_downloads_not_browser_or_installed_package_shortcuts(self):
        for item in BY_ID.values():
            self.assertTrue(allowed_url(item["download_url"], item["hosts"]))
            self.assertIsNone(item["cmd"])
            self.assertNotIn("firefox", str(item))
            self.assertEqual(item["platform"], "linux")
            self.assertIn(item["package_kind"], ("appimage", "deb", "tar"))
            self.assertNotIn(".exe", item["entry"])
        self.assertIn("app_chiaki", BY_ID)
        self.assertNotIn("app_remoteplay", BY_ID)
        self.assertNotIn("app_youtube", BY_ID)

    def test_download_writes_actual_package_and_a_verified_manifest_under_apps(self):
        manifest = self.downloads.download("app_spotify")
        path = self.downloads.package_entry("app_spotify")
        self.assertTrue(path.is_relative_to(self.root / "apps"))
        self.assertEqual(path.read_bytes(), elf_fixture())
        self.assertEqual(manifest["entry_sha256"], file_hash(path))
        self.assertFalse(manifest["installer"])
        self.assertEqual(manifest["version"], 2)
        self.assertEqual(manifest["platform"], "linux")
        self.assertEqual(self.downloads.status("app_spotify")["bytes"], len(self.payloads[APPS["spotify"]["download_url"]]))
        self.assertEqual(self.downloads.verify("app_spotify"), path)
        reloaded = AppDownloads(self.root / "apps")
        self.addCleanup(reloaded.close)
        self.assertEqual(reloaded.package_entry("app_spotify"), path)

    def test_portable_package_is_extracted_and_ready_without_a_fake_install(self):
        manifest = self.downloads.download("app_vlc")
        entry = self.downloads.package_entry("app_vlc")
        self.assertFalse(manifest["installer"])
        self.assertTrue(valid_executable(entry))
        self.assertEqual(self.downloads.installed_entry("app_vlc"), entry)
        self.assertTrue((entry.parents[2] / "usr/share/licenses/fixture/COPYING").is_file())
        self.assertEqual(len(manifest["packages"]), 3)
        self.assertTrue((entry.parents[2] / "usr/lib/libvlc.so").is_file())
        self.assertFalse((entry.parents[2] / ".PKGINFO").exists())

    def test_incomplete_or_non_executable_downloads_do_not_become_ready(self):
        for payload, total in ((b"<html>not an app</html>" * 8, None), (elf_fixture(), 900)):
            with self.subTest(total=total):
                self.downloads.open = lambda url, hosts: Response(payload, url, total)
                with self.assertRaises(ValueError):
                    self.downloads.download("app_chiaki")
                self.assertIsNone(self.downloads.package_entry("app_chiaki"))
                folder = self.root / "apps/chiaki/linux"
                self.assertEqual(list(folder.iterdir()), [])

    def test_corrupt_packages_and_escaped_manifests_are_preserved_but_not_used(self):
        self.downloads.download("app_spotify")
        folder = self.root / "apps/spotify/linux"
        package = folder / "packages/spotify-client.deb"
        package.write_bytes(b"damaged")
        reloaded = AppDownloads(self.root / "apps")
        self.addCleanup(reloaded.close)
        self.assertIsNone(reloaded.package_entry("app_spotify"))
        with self.assertRaises(ValueError):
            reloaded.download("app_spotify")
        self.assertEqual(package.read_bytes(), b"damaged")
        manifest = json.loads((folder / "app.json").read_text())
        manifest["entry"] = "../../outside"
        (folder / "app.json").write_text(json.dumps(manifest))
        reloaded = AppDownloads(self.root / "apps")
        self.addCleanup(reloaded.close)
        self.assertIsNone(reloaded.package_entry("app_spotify"))

    def test_download_sources_reject_http_credentials_and_lookalike_domains(self):
        hosts = ("repository.spotify.com",)
        for url in ("http://repository.spotify.com/app.deb", "https://repository.spotify.com.bad/app.deb",
                    "file:///tmp/app.deb", "https://user:pass@repository.spotify.com/app.deb",
                    "https://repository.spotify.com:444/app.deb"):
            self.assertFalse(allowed_url(url, hosts))
        self.downloads.open = lambda url, hosts: Response(elf_fixture(), "https://untrusted.example/app")
        with self.assertRaises(ValueError):
            self.downloads.download("app_spotify")

    def test_tar_traversal_special_files_and_link_writes_are_rejected(self):
        for name in ("../../outside", "/outside", "directory\\outside", "directory/\x01outside"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                safe_extract(io.BytesIO(tar_fixture({name: elf_fixture()})), self.root / "unpack", threading.Event())
        for files, links in (({}, (("link", "../../outside", tarfile.SYMTYPE),)),
                             ({"link/file": b"unsafe"}, (("link", "usr", tarfile.SYMTYPE),)),
                             ({}, (("device", "", tarfile.CHRTYPE),))):
            with self.subTest(links=links), self.assertRaises(ValueError):
                safe_extract(io.BytesIO(tar_fixture(files, links)), self.root / "unpack", threading.Event())

    def test_extraction_limits_and_cancelled_downloads_leave_no_installed_files(self):
        package = io.BytesIO(tar_fixture({"bomb.bin": bytes(2048)}))
        with patch("app_downloads.MAX_UNPACKED", 1024), self.assertRaises(ValueError):
            safe_extract(package, self.root / "unpack", threading.Event())
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(InterruptedError):
            self.downloads.download("app_spotify", cancel)
        self.assertFalse((self.root / "apps/spotify/linux").exists())

    def test_legacy_downloads_are_kept_beside_native_apps_and_native_collisions_are_rejected(self):
        folder = self.root / "apps/spotify"
        folder.mkdir()
        (folder / "SpotifySetup.exe").write_text("User file")
        self.downloads.download("app_spotify")
        self.assertTrue(self.downloads.verify("app_spotify"))
        with self.assertRaises(ValueError):
            self.downloads.download("app_spotify")
        self.assertEqual((folder / "SpotifySetup.exe").read_text(), "User file")
        outside = self.root / "outside"
        outside.mkdir()
        (self.root / "apps/discord").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.downloads.download("app_discord")
        self.assertEqual(list(outside.iterdir()), [])

    def test_duplicate_requests_and_shutdown_do_not_start_extra_workers(self):
        with patch("app_downloads.threading.Thread") as thread:
            self.assertTrue(self.downloads.request("app_spotify"))
            self.assertFalse(self.downloads.request("app_spotify"))
            self.assertEqual(thread.call_count, 1)
        self.downloads.cancel("app_spotify")
        self.assertTrue(self.downloads.pending["app_spotify"].is_set())
        self.downloads.close()
        self.assertFalse(self.downloads.request("app_discord"))

    def test_library_membership_is_not_mistaken_for_a_download_or_installation(self):
        item = APPS["spotify"]
        self.manager.add_game(item["title"], None, identity=item["id"], entry_type="app")
        store = AppStore(1280, 720, self.sound, self.manager, downloads=self.downloads)
        self.assertFalse(store._is_installed(item))
        self.assertEqual(store._button_label(item), "Download")
        self.downloads.download(item["id"])
        self.assertTrue(store._is_installed(item))
        self.assertEqual(store._button_label(item), "Open App")

    def test_store_only_adds_an_app_to_the_library_after_a_completed_download(self):
        app = self.app()
        app.store_app.view_state = "detail"
        with patch.object(app.app_downloads, "request", return_value=True):
            app.store_app._confirm()
        self.assertEqual(app.game_mgr.games, [])
        result = app.app_downloads.download("app_chiaki")
        app.app_downloads.results.put(("app_chiaki", result, None))
        app.update()
        entry = app.game_mgr.games[0]
        self.assertEqual(entry["id"], "app_chiaki")
        self.assertNotIn("app_installer", entry)
        self.assertEqual(entry["store_platform"], "linux")
        self.assertTrue(Path(entry["cmd"]).is_relative_to(self.root / "apps"))
        self.assertTrue(entry["store_app"])
        app.state = "store"
        action = app.store_app._confirm()
        self.assertEqual(action, {"action": "launch_store_app", "id": "app_chiaki"})

    def test_saving_a_downloaded_library_entry_can_fail_without_losing_the_package(self):
        app = self.app()
        result = app.app_downloads.download("app_spotify")
        app.app_downloads.results.put(("app_spotify", result, None))
        with patch.object(app.game_mgr, "save_games", side_effect=OSError("private backend details")):
            app.update()
        self.assertEqual(app.game_mgr.games, [])
        self.assertTrue(app.app_downloads.package_entry("app_spotify").is_file())
        self.assertNotIn("backend", app.toast.message)

    def test_launch_animation_precedes_embedding_and_can_return_home_and_resume(self):
        self.downloads.download("app_vlc")
        host, launcher = FakeHost(), Mock(return_value=(FakeProcess(), "OwnedDesktop"))
        screen = AppScreen(1280, 720, self.sound, self.downloads, lambda: host, launcher)
        self.addCleanup(screen.close)
        screen.open("app_vlc")
        with self.immediate_threads():
            screen.update(.7)
        self.assertEqual(screen.phase, "launching")
        self.assertFalse(host.shown)
        screen.update(.6)
        self.assertEqual(screen.phase, "running")
        self.assertTrue(host.shown)
        self.assertEqual(host.rect, screen.content_rect())
        screen.hide()
        screen.update(.4)
        self.assertFalse(host.shown)
        screen.open("app_vlc")
        screen.update(1.2)
        self.assertTrue(host.shown)
        self.assertEqual(launcher.call_count, 1)

    def test_tampered_app_packages_never_launch_and_errors_stay_console_friendly(self):
        self.downloads.download("app_spotify")
        self.downloads.package_entry("app_spotify").write_bytes(elf_fixture() + b"tampered")
        launcher = Mock()
        screen = AppScreen(1280, 720, self.sound, self.downloads, FakeHost, launcher)
        self.addCleanup(screen.close)
        screen.open("app_spotify")
        with self.immediate_threads(), self.assertLogs("app_screen", level="WARNING"):
            screen.update(.8)
        self.assertEqual(screen.phase, "error")
        self.assertNotIn("backend", screen.error)
        self.assertNotIn("/tmp", screen.error)
        launcher.assert_not_called()

    def test_incompatible_display_does_not_silently_launch_an_external_app(self):
        self.downloads.download("app_vlc")
        launcher = Mock()
        screen = AppScreen(1280, 720, self.sound, self.downloads,
                           Mock(side_effect=OSError("Wayland backend /private")), launcher)
        self.addCleanup(screen.close)
        screen.open("app_vlc")
        with self.assertLogs("app_screen", level="WARNING"):
            screen.update(.8)
        self.assertEqual(screen.phase, "error")
        launcher.assert_not_called()
        self.assertNotIn("Wayland", screen.error)

    def test_game_and_app_badges_and_importer_type_labels_are_not_rendered(self):
        self.manager.add_game("Adventure", "/fixture/game", subtitle="Game")
        home = HomeScreen(1280, 720, self.sound, self.manager)
        home._select(1)
        for _ in range(40):
            home.update(1 / 60)
        surface = pygame.display.get_surface()
        with patch("screens.draw_text") as text:
            home.render(surface)
        forbidden = {"PS5", "GAME", "APP", "SYSTEM", "EXECUTABLE"}
        self.assertFalse(forbidden & {str(call.args[1]).upper() for call in text.call_args_list})

    def test_store_and_launch_screens_render_at_multiple_resolutions(self):
        store = AppStore(1280, 720, self.sound, self.manager, downloads=self.downloads)
        app = AppScreen(1280, 720, self.sound, self.downloads)
        self.addCleanup(app.close)
        app.open("app_chiaki")
        app.elapsed = .4
        for width, height in ((960, 540), (1920, 1080), (2560, 1080)):
            surface = pygame.display.set_mode((width, height))
            store.resize(width, height)
            store.open_tab()
            store.render(surface)
            store.view_state = "detail"
            self.downloads.states["app_chiaki"] = {"phase": "downloading", "bytes": 1024, "total": 4096}
            store.render(surface)
            app.resize(width, height)
            app.render(surface)

    def test_published_checksums_are_enforced_before_an_app_becomes_ready(self):
        with patch.dict(APPS["vlc"], {"sha256": "0" * 64}):
            with self.assertRaises(ValueError):
                self.downloads.download("app_vlc")
        self.assertIsNone(self.downloads.package_entry("app_vlc"))
        self.assertEqual(list((self.root / "apps/vlc/linux").iterdir()), [])

    def test_manifests_cannot_change_the_catalogue_entry_or_publisher(self):
        self.downloads.download("app_spotify")
        path = self.root / "apps/spotify/linux/app.json"
        original = json.loads(path.read_text())
        for field, value in (("entry", "another"), ("source", "https://untrusted.example/app.deb")):
            manifest = json.loads(json.dumps(original))
            if field == "source":
                manifest["packages"][0][field] = value
            else:
                manifest[field] = value
            path.write_text(json.dumps(manifest))
            reloaded = AppDownloads(self.root / "apps")
            self.addCleanup(reloaded.close)
            self.assertIsNone(reloaded.package_entry("app_spotify"))

    def test_an_old_store_shortcut_is_only_upgraded_after_a_download(self):
        app = self.app()
        old = app.game_mgr.add_game("Steam Big Picture Mode", "steam -bigpicture", entry_type="app",
                                   identity="app_steam", metadata={"custom_field": 42})
        self.assertEqual(old["cmd"], "steam -bigpicture")
        app.app_downloads.download("app_steam")
        app._apply_app_download("app_steam")
        self.assertEqual(len(app.game_mgr.games), 1)
        self.assertTrue(old["store_app"])
        self.assertTrue(Path(old["cmd"]).is_file())
        self.assertEqual(old["custom_field"], 42)

    def test_a_failed_shortcut_upgrade_keeps_the_existing_entry_and_download(self):
        app = self.app()
        old = app.game_mgr.add_game("Steam", "steam -bigpicture", entry_type="app", identity="app_steam")
        previous = dict(old)
        app.app_downloads.download("app_steam")
        with patch.object(app.game_mgr, "save_games", side_effect=OSError("disk unavailable")):
            with self.assertRaises(OSError):
                app._apply_app_download("app_steam")
        self.assertEqual(old, previous)
        self.assertTrue(app.app_downloads.package_entry("app_steam").is_file())

    def test_a_launch_still_preparing_can_be_resumed_without_starting_another_one(self):
        screen = AppScreen(1280, 720, self.sound, self.downloads, FakeHost, Mock())
        self.addCleanup(screen.close)
        screen.open("app_spotify")
        screen.launch_pending = True
        pending = screen.launch_results
        screen.hide()
        screen.open("app_spotify")
        self.assertTrue(screen.launch_pending)
        self.assertIs(screen.launch_results, pending)
        self.assertFalse(screen.cancel_launch.is_set())

    def test_a_parenting_failure_is_not_presented_as_a_running_app(self):
        self.downloads.download("app_vlc")
        host = FakeHost()
        host.embedded = lambda: False
        screen = AppScreen(1280, 720, self.sound, self.downloads, lambda: host,
                           Mock(return_value=(FakeProcess(), "OwnedDesktop")))
        self.addCleanup(screen.close)
        screen.open("app_vlc")
        with self.immediate_threads():
            screen.update(.7)
        with self.assertLogs("app_screen", level="WARNING"):
            screen.update(.6)
        self.assertEqual(screen.phase, "error")
        self.assertFalse(host.shown)

    def test_close_app_keeps_its_window_hosted_for_save_or_confirmation(self):
        app = self.app()
        process = FakeProcess()
        process.request_close = Mock()
        host = FakeHost()
        host.window, host.shown = 1234, True
        app.app_screen.item = BY_ID["app_vlc"]
        app.app_screen.process, app.app_screen.host = process, host
        app.app_screen.phase, app.app_screen.visible = "running", True
        app.state = "app"
        app._handle_action("close_store_app")
        process.request_close.assert_called_once_with(detach=False)
        self.assertEqual(app.state, "app")
        self.assertEqual(app.app_screen.phase, "closing")
        self.assertTrue(host.shown)
        self.assertFalse(host.closed)
        app.app_screen.update(1.2)
        self.assertEqual(app.app_screen.phase, "closing")
        host.find = lambda process, desktop: None
        self.assertEqual(app.app_screen.update(.4), "app_finished")
        app._handle_action("app_finished")
        self.assertEqual(app.state, "home")
        self.assertEqual(app.app_screen.phase, "idle")
        self.assertTrue(host.closed)

    def test_shutdown_closes_unconsumed_launch_results_and_is_idempotent(self):
        screen = AppScreen(1280, 720, self.sound, self.downloads, FakeHost)
        self.addCleanup(screen.close)
        screen.open("app_vlc")
        process = FakeProcess()
        process.abort = Mock()
        screen.launch_pending = True
        screen.launch_results.put((process, "OwnedContainer", None))
        screen.close()
        self.assertTrue(screen.cancel_launch.is_set())
        self.assertTrue(screen.launch_results.empty())
        process.abort.assert_called_once_with()
        screen.close()
        process.abort.assert_called_once_with()

    def test_interface_exit_waits_for_a_hosted_close_confirmation(self):
        app = self.app()
        process, host = FakeProcess(), FakeHost()
        process.request_close = Mock()
        host.window, host.shown = 1234, False
        app.app_screen.item = BY_ID["app_vlc"]
        app.app_screen.process, app.app_screen.host = process, host
        app.app_screen.phase, app.app_screen.visible = "running", False
        app._request_exit()
        process.request_close.assert_called_once_with(detach=False)
        self.assertTrue(app.running)
        self.assertTrue(app._exit_after_app)
        self.assertEqual(app.state, "app")
        self.assertEqual(app.app_screen.phase, "closing")
        app.app_screen.update(1.2)
        self.assertTrue(host.shown)
        app.app_screen.phase = "finished"
        app._handle_action("app_finished")
        self.assertFalse(app.running)
        self.assertTrue(host.closed)

    def test_cancelling_a_close_cancels_the_pending_interface_exit(self):
        app = self.app()
        process, host = FakeProcess(), FakeHost()
        process.status = Mock(return_value={"close_cancelled": 1})
        host.window, host.shown = 1234, True
        app.app_screen.item = BY_ID["app_vlc"]
        app.app_screen.process, app.app_screen.host = process, host
        app.app_screen.phase, app.app_screen.visible = "closing", True
        app.state, app._exit_after_app = "app", True
        action = app.app_screen.update(1.2)
        self.assertEqual(action, "app_close_cancelled")
        app._handle_action(action)
        self.assertTrue(app.running)
        self.assertFalse(app._exit_after_app)
        self.assertEqual(app.app_screen.phase, "running")

    def test_a_second_app_does_not_discard_an_open_apps_save_dialog(self):
        app = self.app()
        app.app_downloads.download("app_spotify")
        process, host = FakeProcess(), FakeHost()
        process.abort = Mock()
        host.window, host.shown = 1234, True
        app.app_screen.item = BY_ID["app_vlc"]
        app.app_screen.process, app.app_screen.host = process, host
        app.app_screen.phase, app.app_screen.visible = "closing", True
        app._open_store_app("app_spotify")
        self.assertIs(app.app_screen.process, process)
        self.assertEqual(app.app_screen.item["id"], "app_vlc")
        self.assertEqual(app.app_screen.phase, "closing")
        self.assertIn("Close your open app", app.toast.message)
        process.abort.assert_not_called()

    def test_a_hidden_finished_app_is_cleaned_up_without_changing_home_navigation(self):
        app = self.app()
        host, process = FakeHost(), FakeProcess()
        host.window = 1234
        host.find = lambda process, desktop: None
        app.app_screen.item = BY_ID["app_vlc"]
        app.app_screen.process, app.app_screen.host = process, host
        app.app_screen.phase, app.app_screen.elapsed = "running", 2
        app.app_screen.check_timer = .4
        app.state = "home"
        app.clock = Mock(get_time=Mock(return_value=400))
        app.update()
        self.assertEqual(app.state, "home")
        self.assertEqual(app.app_screen.phase, "idle")
        self.assertIsNone(app.app_screen.process)
        self.assertTrue(host.closed)

    def test_a_process_returning_after_launch_cancellation_is_closed_not_queued(self):
        self.downloads.download("app_vlc")
        host, process = FakeHost(), FakeProcess()
        process.abort = Mock()

        def cancelled_launcher(*args, **options):
            screen.close()
            return process, "OwnedContainer"

        screen = AppScreen(1280, 720, self.sound, self.downloads, lambda: host, cancelled_launcher)
        self.addCleanup(screen.close)
        screen.open("app_vlc")
        with self.immediate_threads():
            screen.update(.7)
        self.assertEqual(screen.phase, "idle")
        self.assertTrue(screen.cancel_launch.is_set())
        self.assertTrue(screen.launch_results.empty())
        self.assertTrue(host.closed)
        process.abort.assert_called_once_with()

    def test_native_close_controls_distinguish_confirmation_from_shutdown(self):
        child = Mock()
        child.poll.return_value = None
        token = "ConsoleApp_" + "a" * 32
        process = AppProcess(child, token, self.root / "runtime")
        with patch("app_host.socket.socket") as socket_factory, patch("app_host.subprocess.Popen") as launch:
            channel = socket_factory.return_value.__enter__.return_value
            request_process_close(process, detach=False)
            channel.sendto.assert_called_with(b"close", b"\0ConsoleHost_" + token.encode())
            self.assertFalse(process.shutdown_requested)
            request_process_close(process)
            channel.sendto.assert_called_with(b"shutdown", b"\0ConsoleHost_" + token.encode())
            self.assertTrue(process.shutdown_requested)
            request_process_close(process)
            child.poll.return_value = 0
            request_process_close(process)
            self.assertEqual(channel.sendto.call_count, 2)
            launch.assert_not_called()
        child.terminate.assert_not_called()

    def test_cancelled_preparation_does_not_spawn_a_native_app(self):
        cancelled = threading.Event()
        cancelled.set()
        with patch("app_host.subprocess.Popen") as launch:
            with self.assertRaises(InterruptedError):
                launch_app(self.root / "Fixture", self.downloads.directory, pygame.Rect(0, 0, 800, 600), cancelled)
        launch.assert_not_called()

    def test_complete_payload_verification_rejects_tampered_shared_libraries(self):
        self.downloads.download("app_vlc")
        payload = self.root / "apps/vlc/linux/payload"
        (payload / "usr/lib/libvlc.so").write_bytes(elf_fixture(shared=True) + b"tampered")
        with self.assertRaises(ValueError):
            self.downloads.verify("app_vlc")
        screen = AppScreen(1280, 720, self.sound, self.downloads, FakeHost, Mock())
        self.addCleanup(screen.close)
        screen.open("app_vlc")
        with self.immediate_threads(), self.assertLogs("app_screen", level="WARNING"):
            screen.update(.8)
        self.assertEqual(screen.phase, "error")
        screen.launcher.assert_not_called()

    def test_a_display_mode_change_cannot_destroy_a_hidden_app_container(self):
        app = self.app()
        app.app_screen.process = FakeProcess()
        app.state = "home"
        with patch("main.pygame.display.set_mode") as display:
            app.toggle_fullscreen()
        display.assert_not_called()
        self.assertIn("Close your open app", app.toast.message)

    def test_window_resize_uses_the_existing_sdl2_window_and_surface(self):
        app = self.app()
        surface = pygame.Surface((1440, 810))
        resize = pygame.event.Event(pygame.VIDEORESIZE, w=1440, h=810)
        with patch("main.pygame.event.get", return_value=[resize]), \
                patch("main.pygame.display.get_surface", return_value=surface), \
                patch("main.pygame.display.set_mode") as recreate:
            app.handle_events()
        recreate.assert_not_called()
        self.assertIs(app.screen, surface)
        self.assertEqual(app.window_size, (1440, 810))
        self.assertEqual((app.width, app.height), (1440, 810))

    def test_sdl2_size_changed_events_resize_the_host_without_recreating_its_parent(self):
        app = self.app()
        surface = pygame.Surface((1440, 810))
        for kind in (pygame.WINDOWRESIZED, pygame.WINDOWSIZECHANGED):
            with self.subTest(kind=kind), patch("main.pygame.event.get", return_value=[
                    pygame.event.Event(kind, x=1440, y=810)]), \
                    patch("main.pygame.display.get_surface", return_value=surface), \
                    patch("main.pygame.display.set_mode") as recreate:
                app.handle_events()
            recreate.assert_not_called()
            self.assertEqual(app.window_size, (1440, 810))
            self.assertEqual((app.app_screen.width, app.app_screen.height), (1440, 810))

    def test_linux_host_only_accepts_its_private_child_and_focuses_its_output(self):
        x = Mock()
        x.XOpenDisplay.return_value = 1
        x.XKeysymToKeycode.return_value = 110
        x.XSetErrorHandler.return_value = None
        process = Mock(pid=123, desktop="OwnedContainer")
        process.poll.return_value = None
        process.status.return_value = {"container": 888, "helper_pid": 123, "phase": "ready"}
        with patch("app_host.ctypes.CDLL", return_value=x), patch("app_host.ctypes.util.find_library", return_value="libX11.so.6"):
            host = X11Host(777)
            rect = pygame.Rect(24, 75, 1232, 576)
            host._tree = Mock(return_value=(777, [999]))
            host.prepare(process, "OwnedContainer", rect)
            self.assertEqual(host.find(process, "OwnedContainer"), 888)
            host.attach(888, rect)
            x.XMoveResizeWindow.assert_called_with(1, 888, 24, 75, 1232, 576)
            host.show()
            x.XSetInputFocus.assert_called_with(1, 999, 2, 0)
            host.show()
            x.XMapRaised.assert_called_once_with(1, 888)
            host.hide()
            x.XSetInputFocus.assert_called_with(1, 777, 2, 0)
            with self.assertRaises(OSError):
                host.attach(1234, rect)
            host.close()
            x.XReparentWindow.assert_not_called()

    def test_native_startup_cancellation_does_not_reject_a_disappearing_container(self):
        x = Mock()
        x.XOpenDisplay.return_value = 1
        x.XSetErrorHandler.return_value = None
        process = Mock(pid=123, desktop="OwnedContainer")
        process.status.return_value = {"container": 888, "helper_pid": 123, "phase": "starting"}
        with patch("app_host.ctypes.CDLL", return_value=x), \
                patch("app_host.ctypes.util.find_library", return_value="libX11.so.6"):
            host = X11Host(777)
            host._tree = Mock(return_value=(None, []))
            rect = pygame.Rect(24, 75, 1232, 576)
            host.prepare(process, "OwnedContainer", rect)
            self.assertIsNone(host.window)
            for phase in ("failed", "exited"):
                process.status.return_value["phase"] = phase
                host.prepare(process, "OwnedContainer", rect)
                self.assertIsNone(host.window)
            host.close()

    def test_native_startup_never_accepts_a_live_unrelated_parent(self):
        x = Mock()
        x.XOpenDisplay.return_value = 1
        x.XSetErrorHandler.return_value = None
        process = Mock(pid=123, desktop="OwnedContainer")
        process.status.return_value = {"container": 888, "helper_pid": 123, "phase": "starting"}
        with patch("app_host.ctypes.CDLL", return_value=x), \
                patch("app_host.ctypes.util.find_library", return_value="libX11.so.6"):
            host = X11Host(777)
            host._tree = Mock(return_value=(999, []))
            with self.assertRaises(OSError):
                host.prepare(process, "OwnedContainer", pygame.Rect(24, 75, 1232, 576))
            self.assertIsNone(host.window)
            host.close()

    def test_release_resources_and_writable_app_storage_are_separate(self):
        executable = self.root / "release/ConsoleUI"
        resources = self.root / "extracted"
        saved = self.root / "saved"
        store = self.root / "store"
        with patch.object(sys, "frozen", True, create=True), patch.object(sys, "executable", str(executable)), \
                patch.object(sys, "_MEIPASS", str(resources), create=True), \
                patch.dict(os.environ, {"PS5_CONSOLE_ROOT": str(store), "PS5_STATE_ROOT": str(saved)}):
            self.assertEqual(resource_root(), resources)
            self.assertEqual(state_root(), saved)
            self.assertEqual(console_root(), store)

    def test_linux_games_launch_natively_and_packaged_python_games_use_an_interpreter(self):
        game = self.root / "Native Game"
        game.write_bytes(elf_fixture())
        game.chmod(0o755)
        with patch("game_manager.subprocess.Popen") as process, patch("game_manager.shutil.which") as lookup:
            success, _ = self.manager.launch({"title": "Native Game", "cmd": str(game)})
        self.assertTrue(success)
        self.assertEqual(process.call_args.args[0], [str(game)])
        lookup.assert_not_called()
        script = self.root / "Script Game.py"
        script.write_text("pass\n")
        with patch("game_manager.packaged", return_value=True), patch("game_manager.shutil.which", return_value="python3"), \
                patch("game_manager.subprocess.Popen") as process:
            success, _ = self.manager.launch({"title": "Script Game", "cmd": str(script)})
        self.assertTrue(success)
        self.assertEqual(process.call_args.args[0], ["python3", str(script)])

    def test_linux_imports_accept_game_formats_but_not_every_existing_file(self):
        from file_browser import DiskFileBrowser
        text = self.root / "readme.txt"
        text.write_text("Not an executable")
        text.chmod(0o644)
        self.assertFalse(DiskFileBrowser._can_import(text))
        self.assertTrue(DiskFileBrowser._can_import(self.root / "game.exe"))
        self.assertTrue(DiskFileBrowser._can_import(self.root / "game.py"))
        self.assertTrue(DiskFileBrowser._can_import(self.root / "game.AppImage"))

    def test_safe_native_links_are_relocated_and_privileged_permissions_are_removed(self):
        data = tar_fixture({"usr/bin/app": elf_fixture(), "Name": b"A", "name": b"B"},
                           (("usr/bin/alias", "/usr/bin/app", tarfile.SYMTYPE),
                            ("usr/bin/hard", "usr/bin/app", tarfile.LNKTYPE)), {"usr/bin/app": 0o6777})
        target = self.root / "safe"
        with patch.object(Path, "chmod", autospec=True, side_effect=Path.chmod) as chmod:
            safe_extract(io.BytesIO(data), target, threading.Event())
        chmod.assert_any_call(target / "usr/bin/app", 0o755)
        self.assertEqual((target / "usr/bin/alias").resolve(), target / "usr/bin/app")
        self.assertEqual((target / "usr/bin/hard").stat().st_ino, (target / "usr/bin/app").stat().st_ino)
        self.assertFalse(stat.S_IMODE((target / "usr/bin/app").stat().st_mode) & (stat.S_ISUID | stat.S_ISGID))
        self.assertNotEqual((target / "Name").read_bytes(), (target / "name").read_bytes())
        self.assertEqual(len(tree_hash(target)), 64)

    def test_debian_payload_is_read_without_running_maintainer_scripts(self):
        marker = self.root / "do-not-run"
        data = deb_fixture(tar_fixture({"usr/bin/app": elf_fixture()}),
                           f"#!/bin/sh\ntouch '{marker}'\n".encode())
        package = self.root / "fixture.deb"
        package.write_bytes(data)
        with patch("app_host.subprocess.Popen") as launch:
            extract_deb(package, self.root / "debian", threading.Event())
        self.assertTrue(valid_executable(self.root / "debian/usr/bin/app"))
        self.assertFalse(marker.exists())
        launch.assert_not_called()

    def test_native_entry_validation_rejects_windows_files_wrong_architecture_and_missing_execute_permission(self):
        path = self.root / "entry"
        for data in (b"MZ" + bytes(510), b"#!/bin/sh\0\n" + bytes(100), b"<html>not an app</html>"):
            path.write_bytes(data)
            path.chmod(0o755)
            self.assertFalse(valid_executable(path))
        data = bytearray(elf_fixture())
        struct.pack_into("<H", data, 18, 183)
        path.write_bytes(data)
        self.assertFalse(valid_executable(path))
        path.write_bytes(elf_fixture())
        with patch("app_downloads.os.access", return_value=False):
            self.assertFalse(valid_executable(path))
        path.chmod(0o755)
        self.assertTrue(valid_executable(path))

    def test_bundled_runtime_environment_is_not_injected_into_native_apps_or_games(self):
        source = {"LD_LIBRARY_PATH": "/bundled", "LD_LIBRARY_PATH_ORIG": "/original", "PYTHONHOME": "/private",
                  "PYTHONPATH": "/private", "_PYI_PARENT_PROCESS_LEVEL": "1", "DISPLAY": ":1", "HOME": "/home/player"}
        result = external_environment(source)
        self.assertEqual(result["LD_LIBRARY_PATH"], "/original")
        self.assertNotIn("LD_LIBRARY_PATH_ORIG", result)
        self.assertNotIn("PYTHONHOME", result)
        self.assertNotIn("_PYI_PARENT_PROCESS_LEVEL", result)
        self.assertEqual(result["DISPLAY"], ":1")
        self.assertEqual(source["LD_LIBRARY_PATH"], "/bundled")

    def test_cancelled_complete_payload_verification_does_not_spawn_an_app(self):
        self.downloads.download("app_vlc")
        cancelled = threading.Event()
        cancelled.set()
        with self.assertRaises(InterruptedError):
            self.downloads.verify("app_vlc", cancelled)

    def test_native_app_manifests_reject_a_legacy_windows_version_without_rewriting_it(self):
        self.downloads.download("app_spotify")
        path = self.root / "apps/spotify/linux/app.json"
        data = json.loads(path.read_text())
        data.update(version=1, platform="windows", installer=True)
        path.write_text(json.dumps(data))
        before = path.read_bytes()
        manager = AppDownloads(self.root / "apps")
        self.addCleanup(manager.close)
        self.assertIsNone(manager.package_entry("app_spotify"))
        self.assertEqual(path.read_bytes(), before)

    def test_an_added_app_has_delete_in_its_long_press_menu_and_cancel_is_safe(self):
        app = self.app()
        app.game_mgr.add_game("My App", "/original/My App", identity="my_app", entry_type="app")
        home = app.home_screen
        home._switch_tab("Media")
        home._select(1)
        before = Path(app.game_mgr.db_path).read_bytes()
        home.handle_input(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_RETURN))
        for _ in range(7):
            home.update(.1)
        self.assertTrue(home.context_menu_open)
        self.assertIn(("Delete App", "delete_app"), home.context_menu_options)
        home.context_menu_sel = len(home.context_menu_options) - 1
        self.assertIsNone(home._context_action())
        self.assertEqual(home.delete_choice, 0)
        self.assertIsNone(home.handle_input(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_RETURN)))
        self.assertIsNone(home.delete_target)
        self.assertEqual(Path(app.game_mgr.db_path).read_bytes(), before)
        self.assertEqual(app.game_mgr.games[0]["id"], "my_app")

    def test_library_app_long_press_opens_options_without_launching(self):
        self.manager.add_game("Library App", "/original/app", identity="library_app", entry_type="app")
        home = HomeScreen(1280, 720, self.sound, self.manager)
        home.open_library()
        self.assertIsNone(home.handle_input(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_RETURN)))
        for _ in range(7):
            home.update(.1)
        self.assertTrue(home.context_menu_open)
        self.assertEqual(home.context_menu_target["id"], "library_app")
        self.assertIn(("Delete App", "delete_app"), home.context_menu_options)
        home.render(pygame.display.get_surface())
        self.assertTrue(all(kind == "menu" for _, kind, _ in home._hitboxes))
        self.assertIsNone(home.handle_input(pygame.event.Event(pygame.KEYUP, key=pygame.K_RETURN)))

    def test_confirmed_imported_app_removal_keeps_its_original_file(self):
        app = self.app()
        original = self.root / "Original App"
        original.write_bytes(elf_fixture())
        app.game_mgr.add_game("Original App", str(original), identity="original_app", entry_type="app")
        app._handle_action({"action": "delete_app", "id": "original_app"})
        self.assertEqual(len(app.game_mgr.games), 1)
        home = app.home_screen
        home._open_context_menu(app.game_mgr.games[0])
        home.context_menu_sel = len(home.context_menu_options) - 1
        home._context_action()
        home.handle_input(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_RIGHT))
        action = home.handle_input(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_RETURN))
        app._handle_action(action)
        self.assertEqual(app.game_mgr.games, [])
        self.assertEqual(GameManager(app.game_mgr.db_path).games, [])
        self.assertEqual(original.read_bytes(), elf_fixture())

    def test_deleting_a_store_app_preserves_profiles_legacy_files_other_apps_and_trophies(self):
        app = self.app()
        app.app_downloads.download("app_spotify")
        app.app_downloads.download("app_steam")
        app._apply_app_download("app_spotify", notify=False)
        folder = self.root / "apps/spotify/linux"
        profile = folder / "user/config/settings.json"
        profile.parent.mkdir(parents=True)
        profile.write_text("Private app settings")
        unrelated = folder / "keep-me.txt"
        unrelated.write_text("Other user work")
        legacy = folder.parent / "SpotifySetup.exe"
        legacy.write_text("Earlier download")
        saved = {path: path.read_bytes() for path in app.data_dir.glob("*.json")}
        app._handle_action({"action": "delete_app", "id": "app_spotify", "confirmed": True})
        app.app_downloads.close()
        self.assertEqual(app.game_mgr.games, [])
        self.assertFalse(any((folder / name).exists() for name in ("packages", "payload", "app.json")))
        self.assertEqual(profile.read_text(), "Private app settings")
        self.assertEqual(unrelated.read_text(), "Other user work")
        self.assertEqual(legacy.read_text(), "Earlier download")
        self.assertIsNotNone(app.app_downloads.verify("app_steam"))
        self.assertEqual({path: path.read_bytes() for path in saved}, saved)

    def test_a_failed_library_save_restores_every_staged_app_file_and_entry(self):
        self.downloads.download("app_spotify")
        self.manager.add_game("Spotify", str(self.downloads.package_entry("app_spotify")), identity="app_spotify", entry_type="app")
        folder = self.root / "apps/spotify/linux"
        before, library = tree_hash(folder), Path(self.manager.db_path).read_bytes()
        with patch.object(self.manager, "save_games", side_effect=OSError("Private failure")), self.assertRaises(OSError):
            self.downloads.remove("app_spotify", commit=lambda: self.manager.remove_game("app_spotify"))
        self.assertEqual(tree_hash(folder), before)
        self.assertEqual(Path(self.manager.db_path).read_bytes(), library)
        self.assertEqual(self.manager.games[0]["id"], "app_spotify")
        self.assertIsNotNone(self.downloads.verify("app_spotify"))
        self.assertEqual(list(folder.glob(".delete-*")), [])

    def test_a_running_hidden_closing_or_preparing_app_cannot_be_deleted(self):
        app = self.app()
        app.app_downloads.download("app_steam")
        app._apply_app_download("app_steam", notify=False)
        process = FakeProcess()
        process.abort = Mock()
        app.app_screen.item = BY_ID["app_steam"]
        before = Path(app.game_mgr.db_path).read_bytes()
        for phase, pending, child in (("running", False, process), ("closing", False, process), ("launching", True, None)):
            app.app_screen.phase, app.app_screen.launch_pending, app.app_screen.process = phase, pending, child
            app.app_screen.visible = False
            app._handle_action({"action": "delete_app", "id": "app_steam", "confirmed": True})
            self.assertEqual(Path(app.game_mgr.db_path).read_bytes(), before)
            self.assertIsNotNone(app.app_downloads.package_entry("app_steam"))
        process.abort.assert_not_called()

    def test_store_app_removal_rejects_a_replaced_installation_folder(self):
        self.downloads.download("app_spotify")
        folder = self.root / "apps/spotify/linux"
        outside = self.root / "outside"
        outside.mkdir()
        original = outside / "keep.txt"
        original.write_text("Not part of this installation")
        (folder / "payload").rename(folder / "original-payload")
        (folder / "payload").symlink_to(outside, target_is_directory=True)
        commit = Mock()
        with self.assertRaises(ValueError):
            self.downloads.remove("app_spotify", commit=commit)
        commit.assert_not_called()
        self.assertEqual(original.read_text(), "Not part of this installation")
        self.assertTrue((folder / "app.json").is_file())

    def test_store_app_removal_does_not_follow_nested_links_and_can_be_downloaded_again(self):
        self.downloads.download("app_spotify")
        folder = self.root / "apps/spotify/linux"
        profile = folder / "user/keep.txt"
        profile.parent.mkdir()
        profile.write_text("Saved profile")
        outside = self.root / "keep.txt"
        outside.write_text("Original file")
        (folder / "payload/outside-link").symlink_to(outside)
        self.downloads.remove("app_spotify")
        self.assertFalse(self.downloads.request("app_spotify"))
        self.downloads.removal_threads[-1].join(timeout=5)
        self.assertEqual(list(self.downloads.take_removals()), [("app_spotify", None)])
        self.assertEqual(outside.read_text(), "Original file")
        self.downloads.download("app_spotify")
        self.assertIsNotNone(self.downloads.verify("app_spotify"))
        self.assertEqual(profile.read_text(), "Saved profile")

    def test_delete_confirmation_is_mouse_accessible_and_never_offered_for_system_tiles(self):
        self.manager.add_game("Mouse App", "/original/app", identity="mouse_app", entry_type="app")
        home = HomeScreen(1280, 720, self.sound, self.manager)
        home._open_context_menu(home.selected_item())
        self.assertNotIn(("Delete App", "delete_app"), home.context_menu_options)
        home._open_context_menu(self.manager.games[0])
        home.context_menu_sel = len(home.context_menu_options) - 1
        home._context_action()
        for size in ((960, 540), (1920, 1080), (2560, 1080)):
            home.resize(*size)
            home.render(pygame.Surface(size))
            self.assertTrue(all(kind == "delete_choice" for _, kind, _ in home._hitboxes))
        button = next(rect for rect, _, choice in home._hitboxes if choice == 1)
        self.assertEqual(home.handle_input(pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=button.center, button=1)),
                         {"action": "delete_app", "id": "mouse_app", "confirmed": True})

    def test_native_apps_cover_every_pixel_with_no_console_header_or_footer(self):
        view = AppScreen(1280, 720, self.sound, self.downloads)
        self.addCleanup(view.close)
        view.item, view.phase = BY_ID["app_steam"], "running"
        for size in ((960, 540), (1920, 1080), (2560, 1080)):
            view.resize(*size)
            surface = pygame.Surface(size)
            self.assertEqual(view.content_rect(), surface.get_rect())
            with patch("app_screen.draw_button") as buttons:
                view.render(surface)
            buttons.assert_not_called()
            self.assertEqual(view._hitboxes, [])
            self.assertEqual(int(pygame.surfarray.array3d(surface).max()), 0)

    def test_ctrl_escape_quick_menu_keeps_the_app_and_resumes_without_relaunching(self):
        host, process = FakeHost(), FakeProcess()
        host.window, host.shown = 1234, True
        view = AppScreen(1280, 720, self.sound, self.downloads, lambda: host, Mock())
        self.addCleanup(view.close)
        view.item, view.phase, view.visible = BY_ID["app_steam"], "running", True
        view.host, view.process, view.desktop = host, process, "OwnedDesktop"
        backdrop = pygame.Surface((1280, 720))
        backdrop.fill((24, 75, 115))
        original = pygame.image.tobytes(backdrop, "RGB")
        with patch("x11_capture.window_surface", return_value=backdrop):
            view.handle_input(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_ESCAPE, mod=pygame.KMOD_CTRL))
        view.update(.4)
        self.assertTrue(view.menu_open)
        self.assertFalse(host.shown)
        surface = pygame.display.get_surface()
        view.render(surface)
        self.assertTrue(all(rect.right < view.width // 2 for rect, _ in view._hitboxes))
        first = pygame.image.tobytes(surface, "RGB")
        view.render(surface)
        self.assertEqual(pygame.image.tobytes(surface, "RGB"), first)
        self.assertEqual(pygame.image.tobytes(backdrop, "RGB"), original)
        view.handle_input(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_ESCAPE, mod=0))
        self.assertFalse(view.menu_open)
        self.assertTrue(host.shown)
        self.assertIs(view.process, process)
        view.launcher.assert_not_called()
        self.assertIsNone(view.handle_input(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_ESCAPE, mod=0)))

    def test_controller_guide_opens_the_left_menu_instead_of_leaving_the_app(self):
        app = self.app()
        host, process = FakeHost(), FakeProcess()
        host.window, host.shown = 1234, True
        app.app_screen.item, app.app_screen.process, app.app_screen.host = BY_ID["app_steam"], process, host
        app.app_screen.phase, app.app_screen.visible, app.state = "running", True, "app"
        app._process_gamepad_keys({pygame.K_TAB}, .1)
        self.assertEqual(app.state, "app")
        self.assertTrue(app.app_screen.menu_open)
        app._process_gamepad_keys(set(), .1)
        app._process_gamepad_keys({pygame.K_ESCAPE}, .1)
        self.assertFalse(app.app_screen.menu_open)
        self.assertTrue(host.shown)
        self.assertEqual(app.state, "app")

    def test_native_shortcuts_distinguish_ctrl_escape_from_the_legacy_home_key(self):
        from app_host import _XKeyEvent
        host = object.__new__(X11Host)
        host.x, host.display, host.parent = Mock(), 1, 777
        host.menu_key, host.home_key = 9, 110
        host.menu_hotkey = host.hotkey = True
        host._shortcuts = set()
        replies = [(9, 4), (110, 12)]

        def read(connection, parent, kind, target):
            if not replies:
                return 0
            key = ctypes.cast(target, ctypes.POINTER(_XKeyEvent)).contents
            key.keycode, key.state = replies.pop(0)
            return 1

        host.x.XCheckTypedWindowEvent.side_effect = read
        self.assertTrue(host.menu_pressed())
        self.assertTrue(host.home_pressed())
        self.assertFalse(host.menu_pressed())
        self.assertFalse(host.home_pressed())

    def test_extraction_never_writes_through_a_preexisting_link(self):
        outside = self.root / "outside"
        outside.mkdir()
        target = self.root / "unpack"
        target.mkdir()
        (target / "usr").symlink_to(outside, target_is_directory=True)
        for data in (tar_fixture({"usr/bin/app": elf_fixture()}),
                     tar_fixture({}, (("usr/alias", "bin/app", tarfile.SYMTYPE),))):
            with self.assertRaises(ValueError):
                safe_extract(io.BytesIO(data), target, threading.Event())
        self.assertEqual(list(outside.iterdir()), [])
