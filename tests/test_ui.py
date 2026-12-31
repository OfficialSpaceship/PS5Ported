import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ["SDL_VIDEODRIVER"] = "dummy"
os.environ["SDL_AUDIODRIVER"] = "dummy"
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pygame
from art import clear_art_cache, create_hero_wallpaper, game_cover, load_art
from boot import ColdBootSequence
from file_browser import DiskFileBrowser
from game_manager import GameManager
from icons import clear_icon_cache, get_anti_aliased_btn_badge
from main import PS5Application
from renderer import clear_renderer_cache, draw_text
from screens import ControlCenterScreen, HomeScreen
from settings_screen import RealSettingsScreen
from app_catalog import APPS
from store import AppStore
from store_art import launcher_mark
from tools.render_preview import SilentSound


def key_event(key, kind=pygame.KEYDOWN, text="", mod=0):
    return pygame.event.Event(kind, key=key, unicode=text, mod=mod)


class UITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = ROOT / "games.json"
        cls.original_library = path.read_bytes() if path.exists() else None
        pygame.init()
        pygame.display.set_mode((1280, 720))

    @classmethod
    def tearDownClass(cls):
        path = ROOT / "games.json"
        assert (path.read_bytes() if path.exists() else None) == cls.original_library, "User library was modified"
        clear_renderer_cache()
        clear_art_cache()
        pygame.quit()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ps5-ui-test-")
        self.root = Path(self.temp.name)
        self.db = self.root / "games.json"
        entries = [{"id": "signal_fire", "title": "Signal Fire", "type": "game", "cmd": None},
                   {"id": "test_game", "title": "Test Game", "type": "game", "cmd": "/example/test-game.py"}]
        self.fixture_library = json.dumps(entries).encode("utf-8")
        self.db.write_bytes(self.fixture_library)
        self.manager = GameManager(self.db)
        self.apps = []
        self.sound = SilentSound()
        self.surface = pygame.display.set_mode((1280, 720))

    def tearDown(self):
        for app in self.apps:
            app.close()
        pygame.event.clear()
        self.temp.cleanup()

    def home(self, width=1280, height=720):
        return HomeScreen(width, height, self.sound, self.manager)

    def app(self):
        with patch("main.SoundManager", return_value=self.sound):
            app = PS5Application(windowed=True, skip_boot=True, library_path=self.db, artwork_enabled=False)
        profile = app.accounts.create("Test Player", "Test_Player")
        app._handle_action({"action": "account_created", "profile": profile})
        app.toast.clear()
        self.apps.append(app)
        pygame.event.clear()
        return app

    def test_loading_does_not_rewrite_user_library(self):
        self.assertEqual(self.db.read_bytes(), self.fixture_library)

    def test_apps_and_unknown_metadata_survive_reload(self):
        entries = self.manager.games + [{"id": "my_app", "title": "My app", "cmd": "firefox https://example.com", "type": "app", "custom_field": 42}]
        self.db.write_text(json.dumps(entries))
        before = self.db.read_bytes()
        reloaded = GameManager(self.db)
        self.assertEqual(reloaded.games[-1]["custom_field"], 42)
        self.assertEqual(self.db.read_bytes(), before)

    def test_invalid_library_is_not_overwritten(self):
        self.db.write_text("{ broken json")
        manager = GameManager(self.db)
        self.assertIsNotNone(manager.load_error)
        with self.assertRaises(ValueError):
            manager.add_game("Example", "/example/game")
        self.assertEqual(self.db.read_text(), "{ broken json")

    def test_import_deduplicates_and_persists(self):
        first = self.manager.add_game("My Game", "/example/game.sh")
        count = len(self.manager.games)
        second = self.manager.add_game("My Game Again", "/example/game.sh")
        self.assertIs(first, second)
        self.assertEqual(len(self.manager.games), count)
        self.assertEqual(GameManager(self.db).games[0]["cmd"], "/example/game.sh")

    def test_library_changes_render_before_the_next_animation_update(self):
        home = self.home()
        home.update(.1)
        original_count = len(home._get_items())
        entry = self.manager.add_game("New Render Game", "/example/new-game.sh")
        home._cached_items = None
        home.render(self.surface)
        self.assertEqual(len(home.card_scales), original_count + 1)
        self.manager.remove_game(entry["id"])
        home._cached_items = None
        home.render(self.surface)
        self.assertEqual(len(home.card_scales), original_count)

    def test_game_paths_with_spaces_are_not_shell_commands(self):
        directory = self.root / "My Game"
        directory.mkdir()
        game = directory / "run ; game.sh"
        game.write_text("#!/bin/sh\nexit 0\n")
        with patch("game_manager.subprocess.Popen") as process:
            success, _ = self.manager.launch({"title": "Test", "cmd": str(game)})
        self.assertTrue(success)
        self.assertEqual(process.call_args.args[0][-1], str(game))
        self.assertEqual(process.call_args.kwargs["cwd"], str(directory))
        self.assertNotIn("shell", process.call_args.kwargs)

    def test_windows_executable_uses_wine_or_reports_missing_runtime(self):
        game = self.root / "Windows Game.exe"
        game.write_bytes(b"fixture, never executed")
        prefix = self.root / "Existing Wine"
        (prefix / "drive_c").mkdir(parents=True)
        (prefix / "system.reg").write_text("existing Wine registry fixture")
        with patch.dict(os.environ, {"WINEPREFIX": str(prefix)}), \
                patch("game_manager.shutil.which", return_value="/usr/bin/wine"), patch("game_manager.subprocess.Popen") as process:
            success, _ = self.manager.launch({"title": "Test", "cmd": str(game)})
            self.assertTrue(success)
            self.assertEqual(process.call_args.args[0], ["/usr/bin/wine", str(game)])
            self.assertEqual(process.call_args.kwargs["env"]["WINEPREFIX"], str(prefix))
        with patch("game_manager.shutil.which", return_value=None), patch("game_manager.subprocess.Popen") as process:
            success, message = self.manager.launch({"title": "Test", "cmd": str(game)})
            self.assertFalse(success)
            self.assertIn("additional setup", message)
            process.assert_not_called()

    def test_titles_without_game_files_never_launch(self):
        home = self.home()
        index = next(i for i, game in enumerate(home._get_items()) if game.get("id") == "signal_fire")
        home._select(index)
        home.handle_input(key_event(pygame.K_RETURN))
        action = home.handle_input(key_event(pygame.K_RETURN, pygame.KEYUP))
        self.assertIsNone(action)
        self.assertTrue(home.info_import)
        self.assertEqual(home.info_panel[1], "Game information")

    def test_short_press_is_dispatched_on_release(self):
        app = self.app()
        home = app.home_screen
        home._select(next(i for i, game in enumerate(home._get_items()) if game.get("cmd")))
        with patch.object(app.game_mgr, "launch_spec", return_value=(["/fixture/game"], None)), \
                patch.object(app.app_screen, "open_game") as launch:
            pygame.event.post(key_event(pygame.K_RETURN))
            app.handle_events()
            launch.assert_not_called()
            pygame.event.post(key_event(pygame.K_RETURN, pygame.KEYUP))
            app.handle_events()
            launch.assert_called_once()

    def test_long_press_opens_menu_without_launching(self):
        app = self.app()
        home = app.home_screen
        pygame.event.post(key_event(pygame.K_RETURN))
        app.handle_events()
        for _ in range(40):
            home.update(1 / 60)
        self.assertTrue(home.context_menu_open)
        with patch.object(app.app_screen, "open_game") as launch:
            pygame.event.post(key_event(pygame.K_RETURN))
            pygame.event.post(key_event(pygame.K_RETURN, pygame.KEYUP))
            app.handle_events()
            launch.assert_not_called()
        self.assertTrue(home.context_menu_open)

    def test_pending_press_is_cancelled_on_screen_change_and_focus_loss(self):
        app = self.app()
        app.home_screen.handle_input(key_event(pygame.K_RETURN))
        app._handle_action("open_cc")
        self.assertEqual(app.home_screen.press_tile_index, -1)
        app._handle_action("close_cc")
        app.home_screen.handle_input(key_event(pygame.K_RETURN))
        pygame.event.post(pygame.event.Event(pygame.WINDOWFOCUSLOST))
        app.handle_events()
        self.assertEqual(app.home_screen.press_tile_index, -1)

    def test_gamepad_confirmation_works_in_settings_store_and_importer(self):
        app = self.app()

        def tap():
            app._process_gamepad_keys({pygame.K_RETURN}, 1 / 60)
            app._process_gamepad_keys(set(), 1 / 60)

        app.settings_screen.open_category("Sound")
        app._set_state("settings")
        tap()
        self.assertFalse(app.sound.enabled)
        app._handle_action("open_store")
        tap()
        self.assertEqual(app.store_app.view_state, "detail")
        with patch.object(app.app_downloads, "request", return_value=True) as download:
            tap()
        download.assert_called_once_with("app_chiaki")
        self.assertFalse(any(g.get("id") == "app_chiaki" for g in app.game_mgr.games))
        game = self.root / "Imported Game.py"
        game.write_text("print('test fixture')\n")
        app._handle_action("open_browser")
        app.file_browser._change_dir(str(self.root))
        app.file_browser.selected_idx = next(i for i, item in enumerate(app.file_browser.items) if item["path"] == str(game))
        with patch.object(app.game_mgr, "launch") as launch:
            tap()
            launch.assert_not_called()
        self.assertEqual(app.state, "browser")
        self.assertTrue(app.file_browser.keyboard.active)
        app.file_browser.keyboard.value = "Imported Game"
        app._process_gamepad_keys({pygame.K_BACKQUOTE}, 1 / 60)
        app._process_gamepad_keys(set(), 1 / 60)
        self.assertEqual(app.state, "home")
        self.assertFalse(app.file_browser.active)
        self.assertEqual(app.home_screen.selected_item()["cmd"], str(game))

    def test_controller_navigation_repeats_at_a_bounded_rate(self):
        app = self.app()
        for _ in range(3):
            app._process_gamepad_keys({pygame.K_RIGHT}, .1)
        self.assertEqual(app.home_screen.selected_index, 1)
        app._process_gamepad_keys({pygame.K_RIGHT}, .15)
        self.assertEqual(app.home_screen.selected_index, 2)
        app._process_gamepad_keys(set(), .01)

    def test_search_accepts_spaces_and_filters_library(self):
        home = self.home()
        home.open_library(search=True)
        for char in "Signal Fire":
            home.handle_input(key_event(pygame.K_SPACE if char == " " else pygame.K_UNKNOWN, text=char))
        self.assertEqual(home.search_query, "Signal Fire")
        self.assertEqual(len(home._library_games()), 1)
        home.handle_input(key_event(pygame.K_ESCAPE))
        self.assertFalse(home.library_open)

    def test_media_apps_can_be_selected_with_keyboard_and_controller(self):
        home = self.home()
        home._switch_tab("Media")
        home.handle_input(key_event(pygame.K_DOWN))
        self.assertEqual(home.focus, "media_apps")
        home.handle_input(key_event(pygame.K_RIGHT))
        action = home.handle_input(key_event(pygame.K_RETURN))
        self.assertEqual(action, {"action": "view_store_item", "id": "app_spotify"})
        home.update(.1)
        home.render(self.surface)
        home.handle_input(key_event(pygame.K_UP))
        self.assertEqual(home.focus, "ribbon")

    def test_added_apps_keep_their_brand_artwork_in_the_ribbon(self):
        app = APPS["steam"]
        self.manager.add_game(app["title"], app["cmd"], entry_type="app", identity=app["id"],
                              metadata={"icon_type": app["icon_type"], "gradient": app["gradient"]})
        home = self.home()
        home._switch_tab("Media")
        home._select(1)
        for _ in range(60):
            home.update(1 / 60)
        with patch("screens.draw_system_icon") as icon, patch("screens.draw_button") as button:
            home.render(self.surface)
        self.assertNotIn("game", [call.args[1] for call in icon.call_args_list])
        self.assertIn("Open App", [call.args[2] for call in button.call_args_list])

    def test_mouse_status_icons_and_widgets_are_routed(self):
        app = self.app()
        app.render()
        rect = next(rect for rect, kind, name in app.home_screen._hitboxes if kind == "top" and name == "settings")
        pygame.event.post(pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=rect.center, button=1))
        app.handle_events()
        self.assertEqual(app.state, "settings")
        app._handle_action("close_settings")
        app.render()
        rect = next(rect for rect, kind, name in app.home_screen._hitboxes if kind == "widget" and name == 3)
        pygame.event.post(pygame.event.Event(pygame.MOUSEBUTTONDOWN, pos=rect.center, button=1))
        app.handle_events()
        self.assertEqual(app.state, "browser")

    def test_browser_import_and_cancel(self):
        imported = []
        browser = DiskFileBrowser(1280, 720, self.sound, lambda *args: imported.append(args))
        game = self.root / "game_file.sh"
        game.write_text("#!/bin/sh\nexit 0\n")
        browser._change_dir(str(self.root))
        browser.open()
        browser.selected_idx = next(i for i, item in enumerate(browser.items) if item["path"] == str(game))
        self.assertIsNone(browser.handle_input(key_event(pygame.K_RETURN)))
        self.assertTrue(browser.keyboard.active)
        self.assertFalse(imported)
        for char in "My Game":
            browser.handle_input(key_event(pygame.K_UNKNOWN, text=char))
        self.assertEqual(browser.handle_input(key_event(pygame.K_RETURN)), "game_imported")
        self.assertEqual(imported, [("My Game", str(game))])
        self.assertFalse(browser.active)
        browser.open()
        self.assertEqual(browser.handle_input(key_event(pygame.K_ESCAPE)), "close_browser")

    def test_browser_rejects_non_executable_files(self):
        imported = []
        browser = DiskFileBrowser(1280, 720, self.sound, lambda *args: imported.append(args))
        browser._change_dir(str(self.root))
        browser.open()
        browser.selected_idx = next(i for i, item in enumerate(browser.items) if item["path"] == str(self.db))
        self.assertIsNone(browser.handle_input(key_event(pygame.K_RETURN)))
        self.assertFalse(imported)
        self.assertTrue(browser.error)

    def test_settings_actions_and_volume_have_real_effects(self):
        app = self.app()
        settings = app.settings_screen
        settings.open_category("Sound")
        settings.handle_input(key_event(pygame.K_RETURN))
        self.assertFalse(app.sound.enabled)
        settings.setting_index = 1
        settings.handle_input(key_event(pygame.K_LEFT))
        self.assertAlmostEqual(app.sound.volume, .7)
        settings.open_category("Accessibility")
        settings.handle_input(key_event(pygame.K_RETURN))
        self.assertFalse(app.home_screen.motion_enabled)

    def test_control_center_power_only_changes_shell_state(self):
        app = self.app()
        app._handle_action("open_cc")
        cc = app.cc_screen
        cc.selected_tile = 10
        cc.handle_input(key_event(pygame.K_RETURN))
        self.assertEqual(cc.popover, "Power")
        app._handle_action(cc.handle_input(key_event(pygame.K_RETURN)))
        self.assertEqual(app.state, "rest")
        app.render()
        app._handle_action(app._dispatch_event(key_event(pygame.K_RETURN)))
        self.assertEqual(app.state, "home")
        app._handle_action("restart_ui")
        self.assertEqual(app.state, "boot")
        self.assertEqual(app.boot_screen.elapsed, 0)

    def test_control_center_library_control_opens_library(self):
        cc = ControlCenterScreen(1280, 720, self.sound)
        cc.selected_tile = next(index for index, (label, _) in enumerate(cc.ITEMS) if label == "Library")
        self.assertEqual(cc.handle_input(key_event(pygame.K_RETURN)), "open_library")

    def test_overlay_backgrounds_do_not_dim_cumulatively(self):
        home = self.home()
        home.update(.1)
        home.render(self.surface)
        backdrop = self.surface.copy()
        original = pygame.image.tobytes(backdrop, "RGB")
        for overlay in (ControlCenterScreen(1280, 720, self.sound),
                        DiskFileBrowser(1280, 720, self.sound)):
            with self.subTest(overlay=type(overlay).__name__):
                if isinstance(overlay, ControlCenterScreen):
                    overlay.show(backdrop, home.selected_item())
                    for _ in range(60):
                        overlay.update(1 / 60)
                else:
                    overlay.open(backdrop)
                overlay.render(self.surface)
                first = pygame.image.tobytes(self.surface, "RGB")
                overlay.render(self.surface)
                self.assertEqual(first, pygame.image.tobytes(self.surface, "RGB"))
                self.assertEqual(original, pygame.image.tobytes(backdrop, "RGB"))
                overlay.resize(960, 540)
                overlay.render(pygame.Surface((960, 540)))

    def test_launcher_mark_has_transparent_edges(self):
        mark = launcher_mark(96)
        self.assertEqual(mark.get_at((0, 0)).a, 0)
        self.assertEqual(mark.get_at((48, 48)).a, 255)

    def test_missing_or_corrupt_artwork_falls_back(self):
        bad = self.root / "bad.bmp.gz"
        bad.write_bytes(b"not a gzip file")
        self.assertIsNone(load_art(bad))
        image = create_hero_wallpaper({"title": "Unknown Game", "hero_path": str(bad)}, 1280, 720)
        self.assertEqual(image.get_size(), (1280, 720))

    def test_missing_custom_covers_keep_distinct_titles_when_asset_paths_are_shared(self):
        path = str(self.root / "missing-cover.bmp.gz")
        first = game_cover({"id": "first", "title": "First Adventure", "cover_path": path,
                            "hero_path": path})
        second = game_cover({"id": "second", "title": "Second Adventure", "cover_path": path,
                             "hero_path": path})
        self.assertNotEqual(pygame.image.tobytes(first, "RGB"), pygame.image.tobytes(second, "RGB"))

    def test_controller_prompt_cache_stays_bounded_across_resizes(self):
        clear_icon_cache()
        for size in range(12, 56):
            get_anti_aliased_btn_badge("cross", size)
        from icons import _BADGE_CACHE
        self.assertLessEqual(len(_BADGE_CACHE), 32)
        clear_icon_cache()

    def test_wallpaper_picker_applies_and_cancels_with_mouse(self):
        home = self.home()
        home._open_wallpapers()
        home.render(self.surface)
        preview = next(rect for rect, kind, index in home._hitboxes if kind == "wallpaper" and index == 2)
        home.handle_input(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=preview.center))
        apply = next(rect for rect, kind, _ in home._hitboxes if kind == "wallpaper_apply")
        result = home.handle_input(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=apply.center))
        self.assertEqual(result, "preferences_changed")
        self.assertEqual(home.wallpaper, "gt7")

        home._open_wallpapers()
        home.render(self.surface)
        preview = next(rect for rect, kind, index in home._hitboxes if kind == "wallpaper" and index == 4)
        home.handle_input(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=preview.center))
        cancel = next(rect for rect, kind, _ in home._hitboxes if kind == "wallpaper_cancel")
        home.handle_input(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=cancel.center))
        self.assertIsNone(home.wallpaper_index)
        self.assertEqual(home.wallpaper, "gt7")

    def test_cached_text_remains_antialiased_and_deterministic(self):
        first, second = pygame.Surface((250, 80)), pygame.Surface((250, 80))
        for surface in (first, second):
            surface.fill((33, 38, 42))
            draw_text(surface, "Games", (10, 10), 30)
        self.assertEqual(pygame.image.tobytes(first, "RGB"), pygame.image.tobytes(second, "RGB"))

    def test_game_backgrounds_are_distinct(self):
        hashes = set()
        for i in range(10):
            item = {"title": f"Fixture Game {i}", "color": (50 + i * 15, 85, 155 - 10 * i)}
            pic = create_hero_wallpaper(item, 480, 270)
            hashes.add(hashlib.sha256(pygame.image.tobytes(pic, "RGB")).digest())
        self.assertEqual(len(hashes), 10)

    def test_every_screen_renders_at_tv_and_ultrawide_resolutions(self):
        for width, height in ((960, 540), (1280, 720), (1920, 1080), (2560, 1080)):
            with self.subTest(resolution=(width, height)):
                surface = pygame.display.set_mode((width, height))
                home = self.home(width, height)
                home.update(.1)
                home.render(surface)
                home._select(4)
                for _ in range(10):
                    home.update(.1)
                home.render(surface)
                home.focus, home.target_depth = "activities", 1
                for _ in range(10):
                    home.update(.1)
                home.render(surface)
                home.open_library()
                home.render(surface)
                cc = ControlCenterScreen(width, height, self.sound)
                cc.show(surface, home.selected_item())
                cc.update(.1)
                cc.render(surface)
                settings = RealSettingsScreen(width, height, self.sound)
                for category in settings.categories:
                    settings.open_category(category["name"])
                    settings.render(surface)
                store = AppStore(width, height, self.sound, self.manager)
                store.render(surface)
                store.view_state = "detail"
                store.render(surface)
                browser = DiskFileBrowser(width, height, self.sound)
                browser.open(surface)
                browser.render(surface)
                boot = ColdBootSequence(width, height, self.sound)
                boot.update(.1)
                boot.render(surface)


if __name__ == "__main__":
    unittest.main()
