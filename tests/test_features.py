from contextlib import ExitStack
import gzip
import json
import os
from pathlib import Path
import re
import struct
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
import uuid
import zlib

os.environ["SDL_VIDEODRIVER"] = "dummy"
os.environ["SDL_AUDIODRIVER"] = "dummy"
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np
import pygame
from account_screen import AccountScreen
from art import clear_art_cache, game_cover, load_art
from artwork_lookup import ArtworkDownloads, ArtworkLookup, _allowed_url, bitmap_bytes, choose_match, fetch, normalise
from file_browser import DiskFileBrowser
from game_manager import GameManager
from game_sessions import GameSessions
from main import PS5Application
from preferences import ConsolePreferences
from profiles import ProfileManager
from renderer import clear_renderer_cache, draw_text as real_draw_text
from screens import HomeScreen, NotificationToast
from sound import SoundManager, startup_chime
from storage import atomic_json
from text_entry import TextEntry
from tools.render_preview import SilentSound
from trophies import TrophyManager, validate_definitions
from trophy_sdk import unlock as game_unlock


def key(keycode, text=""):
    return pygame.event.Event(pygame.KEYDOWN, key=keycode, unicode=text, mod=0)


class FakeClock:
    value = 0.0

    def __call__(self):
        return self.value


class FakeProcess:
    pid = 987654321
    exit_code = None

    def poll(self):
        return self.exit_code


EVENT_TROPHIES = [
    {"id": "begin", "name": "A New Adventure", "description": "Reach the first checkpoint.", "grade": "bronze"},
    {"id": "finish", "name": "Journey Complete", "description": "Complete the adventure.", "grade": "gold", "hidden": True},
    {"id": "platinum", "name": "Every Adventure", "description": "Earn all other trophies.", "grade": "platinum"},
]


class FeatureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        paths = [ROOT / "games.json", *(ROOT / "data" / name for name in ("accounts.json", "trophies.json", "settings.json"))]
        cls.original_data = {path: path.read_bytes() if path.exists() else None for path in paths}
        pygame.init()
        pygame.display.set_mode((1280, 720))

    @classmethod
    def tearDownClass(cls):
        for path, original in cls.original_data.items():
            assert (path.read_bytes() if path.exists() else None) == original, f"Console data changed: {path}"
        clear_renderer_cache()
        clear_art_cache()
        pygame.quit()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="ps5-feature-test-")
        self.root = Path(self.temp.name)
        self.db = self.root / "games.json"
        self.manager = GameManager(self.db)
        self.sound = SilentSound()
        self.clock = FakeClock()
        self.accounts = ProfileManager(self.root / "accounts.json", clock=self.clock)
        self.events = []
        self.trophies = TrophyManager(self.root / "trophies.json", on_unlock=self.events.append,
                                      now=lambda: "2026-11-22T12:34:00+00:00")
        self.apps = []
        self.surface = pygame.display.set_mode((1280, 720))

    def tearDown(self):
        for app in self.apps:
            app.close()
        pygame.event.clear()
        self.temp.cleanup()

    def player(self, name="Alex", player_id="Alex_01", pin=""):
        return self.accounts.create(name, player_id, avatar=2, pin=pin)

    def game(self, definitions=None):
        path = self.root / (uuid.uuid4().hex + ".py")
        path.write_text("pass\n")
        game = self.manager.add_game("Test Adventure", str(path))
        self.trophies.register_game(game, definitions)
        return game

    def sessions(self):
        return GameSessions(self.trophies, self.root / "events", clock=self.clock, group_alive=lambda pid: False)

    def app(self, sign_in=True):
        with patch("main.SoundManager", return_value=SilentSound()):
            app = PS5Application(windowed=True, skip_boot=True, library_path=self.db, artwork_enabled=False)
        self.apps.append(app)
        if sign_in:
            profile = (app.accounts.sign_in(app.accounts.profiles[0]["id"]) if app.accounts.profiles
                       else app.accounts.create("Alex", "Alex_01", avatar=2))
            app._handle_action({"action": "account_signed_in", "profile": profile})
        app.toast.clear()
        pygame.event.clear()
        return app

    @staticmethod
    def tap(app, keycode=pygame.K_RETURN):
        app._process_gamepad_keys({keycode}, 1 / 60)
        app._process_gamepad_keys(set(), 1 / 60)

    def pad_type(self, app, keyboard, value):
        for char in value:
            row, column = next((r, c) for r, keys in enumerate(keyboard._rows()) for c, item in enumerate(keys) if item == char)
            for _ in range(len(keyboard._rows())):
                if keyboard.row == row:
                    break
                self.tap(app, pygame.K_DOWN)
            for _ in range(len(keyboard._rows()[row])):
                if keyboard.column == column:
                    break
                self.tap(app, pygame.K_RIGHT)
            self.tap(app)

    @staticmethod
    def type_text(screen, value):
        for char in value:
            screen.handle_input(key(pygame.K_UNKNOWN, char))

    def png(self):
        width, height = 12, 8
        pixels = bytearray(bytes((181, 99, 73, 255)) * width * height)
        pixels[:4] = bytes(4)

        def chunk(name, payload):
            return struct.pack("!I", len(payload)) + name + payload + struct.pack("!I", zlib.crc32(name + payload) & 0xffffffff)

        rows = b"".join(b"\0" + pixels[y * width * 4:(y + 1) * width * 4] for y in range(height))
        return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack("!2I5B", width, height, 8, 6, 0, 0, 0))
                + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))

    def artwork_fetcher(self):
        image = self.png()

        def response(url, limit=None):
            if "storesearch" in url:
                return json.dumps({"items": [{"id": 42, "name": "Test Adventure"}]}).encode()
            if "appdetails" in url:
                return json.dumps({"42": {"success": True, "data": {"name": "Test Adventure", "type": "game",
                    "header_image": "https://shared.akamai.steamstatic.com/header.jpg",
                    "screenshots": [{"path_full": "https://shared.akamai.steamstatic.com/screenshot.jpg"}]}}}).encode()
            return image

        return Mock(side_effect=response)

    def test_fresh_library_is_empty_and_system_tiles_are_not_saved(self):
        self.assertEqual(self.manager.games, [])
        self.assertEqual(GameManager(self.db).games, [])
        home = HomeScreen(1280, 720, self.sound, self.manager)
        items = home._get_items()
        self.assertEqual([item["id"] for item in items], ["welcome_hub", "store", "disc_import", "game_library"])
        home.update(.1)
        home.render(self.surface)
        self.assertEqual(json.loads(self.db.read_text()), [])

    def test_missing_library_parent_is_created_without_demo_games(self):
        path = self.root / "new" / "console" / "games.json"
        manager = GameManager(path)
        self.assertEqual(manager.games, [])
        self.assertEqual(json.loads(path.read_text()), [])

    def test_game_name_is_required_by_the_data_layer(self):
        before = self.db.read_bytes()
        for title in ("", "   ", None, "x" * 81, "a\nb"):
            with self.subTest(title=title), self.assertRaises(ValueError):
                self.manager.add_game(title, "/game/file")
        self.assertEqual(self.manager.games, [])
        self.assertEqual(self.db.read_bytes(), before)
        self.assertEqual(self.manager.add_game("  My Game  ", "/game/file")["title"], "My Game")

    def test_profile_is_saved_with_avatar_and_hashed_passcode(self):
        player = self.player(pin="2468")
        saved = json.loads(self.accounts.store.path.read_text())
        self.assertNotIn("pin_hash", player)
        self.assertNotIn("pin_salt", player)
        self.assertEqual(player["avatar"], 2)
        self.assertTrue(player["locked"])
        self.assertNotEqual(saved["profiles"][0]["pin_hash"], "2468")
        reloaded = ProfileManager(self.accounts.store.path)
        self.assertIsNone(reloaded.active_profile)
        with self.assertRaises(ValueError):
            reloaded.sign_in(player["id"], "0000")
        self.assertIsNone(reloaded.active_profile)
        self.assertEqual(reloaded.sign_in(player["id"], "2468")["name"], "Alex")

    def test_player_ids_are_validated_and_unique_without_case(self):
        self.player()
        for handle in ("alex_01", "a", "_invalid", "with spaces", "x" * 17):
            with self.subTest(handle=handle), self.assertRaises(ValueError):
                self.accounts.create("Other", handle)
        for pin in ("123", "12345", "abcd", "１２３４", 1234):
            with self.subTest(pin=pin), self.assertRaises(ValueError):
                self.accounts.create("Other", "Other_01", pin=pin)
        self.assertEqual(len(self.accounts.profiles), 1)

    def test_passcode_salts_are_distinct_and_sign_in_is_rate_limited(self):
        first = self.player(pin="1234")
        second = self.player("Sam", "Sam_01", pin="1234")
        saved = self.accounts.store.data["profiles"]
        self.assertNotEqual(saved[0]["pin_hash"], saved[1]["pin_hash"])
        self.accounts.sign_out()
        for _ in range(5):
            with self.assertRaises(ValueError):
                self.accounts.sign_in(first["id"], "0000")
        with self.assertRaisesRegex(ValueError, "Too many"):
            self.accounts.sign_in(first["id"], "1234")
        self.assertEqual(self.accounts.sign_in(second["id"], "1234")["id"], second["id"])
        self.clock.value = 31
        self.assertEqual(self.accounts.sign_in(first["id"], "1234")["id"], first["id"])

    def test_profile_changes_persist_and_passcode_changes_require_the_current_one(self):
        player = self.player(pin="2468")
        with self.assertRaises(ValueError):
            self.accounts.update(pin="1234", current_pin="0000")
        self.accounts.update(name="New Name", player_id="New_ID", avatar=5)
        self.accounts.update(pin="1234", current_pin="2468")
        reloaded = ProfileManager(self.accounts.store.path)
        with self.assertRaises(ValueError):
            reloaded.sign_in(player["id"], "2468")
        profile = reloaded.sign_in(player["id"], "1234")
        self.assertEqual((profile["name"], profile["player_id"], profile["avatar"]), ("New Name", "New_ID", 5))
        reloaded.update(pin="", current_pin="1234")
        self.assertFalse(reloaded.active_profile["locked"])

    def test_failed_account_saves_do_not_create_or_change_profiles(self):
        with patch.object(self.accounts.store, "save", side_effect=OSError("read only")), self.assertRaises(OSError):
            self.player()
        self.assertIsNone(self.accounts.active_profile)
        self.assertEqual(self.accounts.profiles, [])
        player = self.player()
        before = self.accounts.store.path.read_bytes()
        with patch.object(self.accounts.store, "save", side_effect=OSError("read only")), self.assertRaises(OSError):
            self.accounts.update(name="Not saved")
        self.assertEqual(self.accounts.active_profile, player)
        self.assertEqual(self.accounts.store.path.read_bytes(), before)

    def test_corrupt_accounts_and_bad_passcode_hashes_are_preserved(self):
        path = self.accounts.store.path
        for data in ("{broken", json.dumps({"version": 1, "profiles": [{"id": "a", "name": "A", "player_id": "ABC", "pin_hash": "bad"}]})):
            with self.subTest(data=data):
                path.write_text(data)
                manager = ProfileManager(path)
                self.assertIsNotNone(manager.load_error)
                with self.assertRaises(ValueError):
                    manager.create("Alex", "Alex_01")
                self.assertEqual(path.read_text(), data)

    def test_first_run_requires_setup_even_when_the_boot_is_skipped(self):
        app = self.app(sign_in=False)
        self.assertEqual(app.state, "accounts")
        app._handle_action("open_library")
        self.assertEqual(app.state, "accounts")
        app._handle_action(app._dispatch_event(key(pygame.K_ESCAPE)))
        self.assertEqual(app.state, "accounts")
        app.render()
        self.assertEqual(app.accounts.profiles, [])

    def test_account_onboarding_is_complete_using_only_a_controller(self):
        app = self.app(sign_in=False)
        self.tap(app)
        keyboard = app.account_screen.keyboard
        self.assertTrue(keyboard.active)
        self.pad_type(app, keyboard, "sam")
        self.tap(app, pygame.K_BACKQUOTE)
        self.assertEqual(app.account_screen.step, "player_id")
        self.tap(app, pygame.K_BACKQUOTE)
        self.assertEqual(app.account_screen.view, "avatar")
        self.tap(app, pygame.K_RIGHT)
        self.tap(app)
        self.assertEqual(app.account_screen.step, "pin")
        self.tap(app, pygame.K_BACKQUOTE)
        self.assertEqual(app.account_screen.view, "complete")
        self.tap(app)
        self.assertEqual(app.state, "home")
        self.assertEqual(app.accounts.active_profile["name"], "sam")
        self.assertEqual(app.accounts.active_profile["avatar"], 1)
        self.assertEqual(app.trophy_mgr.summary(app.accounts.active_id)["total"], 0)

    def test_keyboard_onboarding_confirms_the_passcode(self):
        screen = AccountScreen(1280, 720, self.sound, self.accounts, self.trophies, self.manager)
        screen.handle_input(key(pygame.K_RETURN))
        self.type_text(screen, "Alex")
        screen.handle_input(key(pygame.K_RETURN))
        screen.handle_input(key(pygame.K_RETURN))
        screen.handle_input(key(pygame.K_RETURN))
        self.type_text(screen, "1234")
        screen.handle_input(key(pygame.K_RETURN))
        self.assertEqual(screen.step, "confirm_pin")
        self.type_text(screen, "0000")
        self.assertIsNone(screen.handle_input(key(pygame.K_RETURN)))
        self.assertTrue(screen.keyboard.error)
        screen.keyboard.value = "1234"
        screen.handle_input(key(pygame.K_RETURN))
        result = screen.handle_input(key(pygame.K_RETURN))
        self.assertEqual(result["action"], "account_created")
        self.assertTrue(result["profile"]["locked"])

    def test_sign_out_cannot_be_bypassed_and_saved_players_can_sign_back_in(self):
        app = self.app()
        identity = app.accounts.active_id
        app._handle_action("sign_out")
        self.assertIsNone(app.accounts.active_profile)
        app._handle_action("close_accounts")
        self.assertEqual(app.state, "accounts")
        app._handle_action(app._dispatch_event(key(pygame.K_RETURN)))
        self.assertEqual(app.state, "home")
        self.assertEqual(app.accounts.active_id, identity)

    def test_profile_editing_updates_the_home_and_account_settings(self):
        app = self.app()
        app._handle_action("account_settings")
        screen = app.account_screen
        screen.handle_input(key(pygame.K_RETURN))
        self.type_text(screen, "X")
        app._handle_action(screen.handle_input(key(pygame.K_RETURN)))
        self.assertEqual(app.accounts.active_profile["name"], "AlexX")
        app.settings_screen.open_category("Users and Accounts")
        self.assertEqual(app.settings_screen.categories[app.settings_screen.cat_index]["items"][0]["value"], "AlexX")

    def test_registered_games_have_no_earned_trophies_until_played(self):
        player = self.player()
        game = self.game()
        self.assertEqual(len(self.trophies.definitions(game["id"])), 4)
        self.assertEqual(self.trophies.game_summary(player["id"], game["id"])["earned"], 0)
        self.assertEqual(self.trophies.summary(player["id"])["level"], 1)
        self.assertEqual(self.trophies.summary(player["id"])["progress"], 0)
        self.assertEqual(self.events, [])

    def test_running_sessions_earn_real_time_milestones_and_platinum_once(self):
        player, game = self.player(), self.game()
        sessions = self.sessions()
        token, environment = sessions.prepare(player["id"], game)
        sessions.attach(token, FakeProcess())
        self.assertEqual(environment["PS5_PLAYER_ID"], player["id"])
        self.clock.value = 1
        sessions.update(1)
        self.assertEqual(self.trophies.summary(player["id"])["total"], 0)
        self.clock.value = 2
        sessions.update(1)
        self.assertEqual(self.trophies.summary(player["id"])["total"], 1)
        self.clock.value = 3600
        sessions.update(3598)
        self.assertEqual(self.trophies.summary(player["id"])["total"], 2)
        self.clock.value = 36000
        sessions.update(32400)
        summary = self.trophies.summary(player["id"])
        self.assertEqual(summary["counts"], {"platinum": 1, "gold": 1, "silver": 1, "bronze": 1})
        self.assertEqual(summary["points"], 435)
        self.assertEqual(len(self.events), 4)
        sessions.update(0)
        self.assertEqual(len(self.events), 4)
        reloaded = TrophyManager(self.trophies.store.path)
        self.assertEqual(reloaded.summary(player["id"]), summary)
        self.assertEqual(reloaded.game_summary(player["id"], game["id"])["seconds"], 36000)

    def test_trophy_events_cannot_skip_play_time_requirements(self):
        player, game = self.player(), self.game()
        for trophy_id in ("first_session", "one_hour", "ten_hours", "platinum"):
            self.assertEqual(self.trophies.unlock(player["id"], game["id"], trophy_id), [])
        self.assertEqual(self.trophies.summary(player["id"])["total"], 0)

    def test_short_lived_or_failed_launches_do_not_earn_trophies(self):
        player, game = self.player(), self.game()
        sessions, process = self.sessions(), FakeProcess()
        token, _ = sessions.prepare(player["id"], game)
        sessions.attach(token, process)
        self.clock.value = .5
        sessions.update(.5)
        process.exit_code = 1
        self.clock.value = 1
        sessions.update(.5)
        progress = self.trophies.game_summary(player["id"], game["id"])
        self.assertEqual((progress["earned"], progress["seconds"], progress["sessions"]), (0, 0, 0))
        app = self.app()
        with patch.object(app.game_mgr, "launch_spec", side_effect=ValueError("Couldn't start")):
            app._handle_action({"action": "launch_real_game", "game": game})
        self.assertEqual(app.sessions.sessions, {})
        self.assertEqual(app.trophy_mgr.summary(app.accounts.active_id)["total"], 0)

    def test_stopped_games_do_not_accumulate_more_play_time(self):
        player, game = self.player(), self.game()
        sessions, process = self.sessions(), FakeProcess()
        token, _ = sessions.prepare(player["id"], game)
        sessions.attach(token, process)
        self.clock.value = 10
        sessions.update(10)
        process.exit_code = 0
        self.clock.value = 20
        sessions.update(10)
        self.clock.value = 100
        sessions.update(80)
        self.assertEqual(self.trophies.game_summary(player["id"], game["id"])["seconds"], 10)
        self.assertNotIn(token, sessions.sessions)

    def test_failed_session_saves_retry_without_double_counting_or_losing_time(self):
        player, game = self.player(), self.game()
        sessions, process = self.sessions(), FakeProcess()
        token, _ = sessions.prepare(player["id"], game)
        sessions.attach(token, process)
        with patch.object(self.trophies.store, "save", side_effect=OSError("disk full")):
            self.clock.value = 2
            with self.assertRaises(OSError):
                sessions.update(2)
            self.clock.value = 3
            with self.assertRaises(OSError):
                sessions.update(1)
        progress = self.trophies.game_summary(player["id"], game["id"])
        self.assertEqual((progress["sessions"], progress["seconds"], progress["earned"]), (1, 3, 0))
        process.exit_code = 0
        self.clock.value = 4
        sessions.update(1)
        progress = TrophyManager(self.trophies.store.path).game_summary(player["id"], game["id"])
        self.assertEqual((progress["sessions"], progress["seconds"], progress["earned"]), (1, 3, 1))

    def test_a_time_trophy_is_retried_after_a_failed_save_even_when_the_game_stops(self):
        player, game = self.player(), self.game()
        sessions, process = self.sessions(), FakeProcess()
        token, _ = sessions.prepare(player["id"], game)
        sessions.attach(token, process)
        self.clock.value = 2
        sessions.update(2)
        with patch.object(self.trophies.store, "save", side_effect=OSError("disk full")):
            self.clock.value = 3600
            with self.assertRaises(OSError):
                sessions.update(3598)
        process.exit_code = 0
        self.clock.value = 3601
        sessions.update(1)
        progress = TrophyManager(self.trophies.store.path).game_summary(player["id"], game["id"])
        self.assertEqual((progress["seconds"], progress["earned"]), (3600, 2))

    def test_play_time_stays_with_the_player_who_launched_the_game(self):
        first, game = self.player(), self.game()
        sessions = self.sessions()
        token, _ = sessions.prepare(first["id"], game)
        sessions.attach(token, FakeProcess())
        second = self.player("Sam", "Sam_01")
        self.clock.value = 3600
        sessions.update(3600)
        self.assertEqual(self.trophies.game_summary(first["id"], game["id"])["seconds"], 3600)
        self.assertEqual(self.trophies.summary(first["id"])["total"], 2)
        self.assertEqual(self.trophies.summary(second["id"])["total"], 0)

    def test_running_games_cannot_be_launched_twice_from_the_interface(self):
        app = self.app()
        game = app.game_mgr.add_game("Adventure", "/fixture/game")
        token, _ = app.sessions.prepare(app.accounts.active_id, game)
        app.sessions.attach(token, FakeProcess())
        with patch.object(app.game_mgr, "launch") as launch:
            app._handle_action({"action": "launch_real_game", "game": game})
        launch.assert_not_called()
        self.assertEqual(app.toast.message, "This game is already running.")

    def test_a_real_fixture_process_can_award_game_trophies_through_the_sdk(self):
        app = self.app()
        executable = self.root / "Harmless Trophy Fixture.py"
        executable.write_text(
            "import os, sys\nfrom pathlib import Path\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "from trophy_sdk import unlock\n"
            "Path('fixture-player.txt').write_text(os.environ['PS5_PLAYER_ID'])\n"
            "assert unlock('begin')\nassert unlock('finish')\n"
        )
        executable.with_suffix(".trophies.json").write_text(json.dumps({"trophies": EVENT_TROPHIES}))
        app._on_game_imported("Harmless Trophy Fixture", str(executable))
        game = app.game_mgr.games[0]
        token, environment = app.sessions.prepare(app.accounts.active_id, game)
        success, _ = app.game_mgr.launch(game, environment)
        self.assertTrue(success)
        process = app.game_mgr.last_process
        app.sessions.attach(token, process)
        self.assertIsNotNone(process)
        try:
            self.assertEqual(process.wait(timeout=5), 0)
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=5)
        app.sessions.update(.3)
        self.assertEqual(app.trophy_mgr.summary(app.accounts.active_id)["total"], 3)
        self.assertEqual((self.root / "fixture-player.txt").read_text(), app.accounts.active_id)
        self.assertEqual(TrophyManager(app.trophy_mgr.store.path).summary(app.accounts.active_id)["total"], 3)

    def test_a_launcher_child_is_tracked_after_the_launcher_exits(self):
        player, game = self.player(), self.game()
        sessions, process = self.sessions(), FakeProcess()
        child_alive = Mock(return_value=True)
        sessions.group_alive = child_alive
        token, _ = sessions.prepare(player["id"], game)
        sessions.attach(token, process)
        process.exit_code = 0
        self.clock.value = 3
        sessions.update(3)
        self.assertEqual(self.trophies.game_summary(player["id"], game["id"])["seconds"], 3)
        child_alive.assert_called_with(process.pid)
        child_alive.return_value = False
        self.clock.value = 4
        sessions.update(1)
        self.assertIsNotNone(sessions.sessions[token]["ended"])

    def test_game_trophy_manifest_is_loaded_and_not_replaced_with_time_trophies(self):
        executable = self.root / "Adventure.py"
        executable.write_text("pass\n")
        executable.with_suffix(".trophies.json").write_text(json.dumps({"trophies": EVENT_TROPHIES}))
        game = self.manager.add_game("Adventure", str(executable))
        entry = self.trophies.register_game(game)
        self.assertEqual(entry["kind"], "game")
        self.assertEqual([trophy["id"] for trophy in entry["trophies"]], ["begin", "finish", "platinum"])

    def test_game_sdk_unlocks_are_authenticated_account_linked_and_deduplicated(self):
        first, game = self.player(), self.game(EVENT_TROPHIES)
        sessions = self.sessions()
        token, environment = sessions.prepare(first["id"], game)
        sessions.attach(token, FakeProcess())
        second = self.player("Sam", "Sam_01")
        with patch.dict(os.environ, environment):
            self.assertTrue(game_unlock("begin"))
            self.assertTrue(game_unlock("begin"))
            self.assertTrue(game_unlock("platinum"))
        sessions.consume_events()
        self.assertEqual(self.trophies.summary(first["id"])["total"], 1)
        self.assertEqual(self.trophies.summary(second["id"])["total"], 0)
        with patch.dict(os.environ, environment):
            self.assertTrue(game_unlock("finish"))
        sessions.consume_events()
        self.assertEqual(self.trophies.summary(first["id"])["total"], 3)
        self.assertEqual(len(self.events), 3)
        self.assertEqual(self.trophies.recent(first["id"])[0]["earned_at"], "2026-11-22T12:34:00+00:00")
        self.assertEqual(list(sessions.events_dir.iterdir()), [])

    def test_unauthenticated_and_unattached_game_events_are_ignored(self):
        player, game = self.player(), self.game(EVENT_TROPHIES)
        sessions = self.sessions()
        token, environment = sessions.prepare(player["id"], game)
        sessions.events_dir.mkdir(exist_ok=True)
        for event in ({"token": "wrong", "trophy_id": "begin"}, {"token": token, "trophy_id": "begin"}, ["not", "an", "event"]):
            (sessions.events_dir / (uuid.uuid4().hex + ".json")).write_text(json.dumps(event))
        sessions.consume_events()
        self.assertEqual(self.trophies.summary(player["id"])["total"], 0)
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(game_unlock("begin"))
        self.assertFalse(game_unlock("../../outside"))

    def test_hosted_game_events_wait_for_the_first_verified_window(self):
        player, game = self.player(), self.game(EVENT_TROPHIES)
        sessions = self.sessions()
        token, environment = sessions.prepare(player["id"], game, waiting_for_host=True)
        with patch.dict(os.environ, environment):
            self.assertTrue(game_unlock("begin"))
        sessions.consume_events()
        self.assertEqual(self.trophies.summary(player["id"])["total"], 0)
        self.assertEqual(len(list(sessions.events_dir.glob("*.json"))), 1)
        self.clock.value = 90
        sessions.update(90)
        self.assertEqual(self.trophies.game_summary(player["id"], game["id"])["seconds"], 0)
        sessions.attach(token, FakeProcess())
        sessions.consume_events()
        self.assertEqual(self.trophies.summary(player["id"])["total"], 1)
        self.assertEqual(list(sessions.events_dir.iterdir()), [])
        self.assertEqual(sessions.sessions[token]["last"], 90)

    def test_failed_hosting_discards_queued_trophy_events_without_awarding_them(self):
        player, game = self.player(), self.game(EVENT_TROPHIES)
        sessions = self.sessions()
        token, environment = sessions.prepare(player["id"], game, waiting_for_host=True)
        with patch.dict(os.environ, environment):
            game_unlock("begin")
        sessions.discard(token)
        sessions.consume_events()
        self.assertEqual(self.trophies.summary(player["id"])["total"], 0)
        self.assertEqual(list(sessions.events_dir.iterdir()), [])

    def test_valid_trophy_events_are_kept_if_saving_fails(self):
        player, game = self.player(), self.game(EVENT_TROPHIES)
        sessions = self.sessions()
        token, environment = sessions.prepare(player["id"], game)
        sessions.attach(token, FakeProcess())
        with patch.dict(os.environ, environment):
            game_unlock("begin")
        with patch.object(self.trophies.store, "save", side_effect=OSError("disk full")):
            sessions.consume_events()
        self.assertEqual(len(list(sessions.events_dir.glob("*.json"))), 1)
        self.assertEqual(self.trophies.summary(player["id"])["total"], 0)
        self.assertEqual(self.events, [])
        sessions.consume_events()
        self.assertEqual(self.trophies.summary(player["id"])["total"], 1)

    def test_bad_trophy_definitions_and_corrupt_saved_trophies_are_rejected(self):
        for definitions in ([], [{"id": "x", "name": "X", "grade": "invalid"}],
                            [{"id": "x", "name": "X", "rule": {"play_seconds": float("nan")}}],
                            [{"id": "x", "name": "X", "rule": {"play_seconds": True}}],
                            [{"id": "x", "name": "X"}, {"id": "x", "name": "Y"}],
                            [{"id": "p", "name": "P", "grade": "platinum"}]):
            with self.subTest(definitions=definitions), self.assertRaises(ValueError):
                validate_definitions(definitions)
        self.trophies.store.path.write_text("{ damaged")
        manager = TrophyManager(self.trophies.store.path)
        with self.assertRaises(ValueError):
            manager.register_game({"id": "x", "title": "Game", "cmd": "/game"})
        self.assertEqual(manager.store.path.read_text(), "{ damaged")

    def test_trophy_ui_filters_hidden_details_and_shows_earned_records(self):
        app = self.app()
        game = self.manager.add_game("Adventure", "/fixture/game")
        app.game_mgr.load_games()
        app.trophy_mgr.register_game(game, EVENT_TROPHIES)
        app._handle_action({"action": "open_trophies", "game_id": game["id"]})
        screen = app.trophy_screen
        self.assertEqual(len(screen._items()), 3)
        screen.handle_input(key(pygame.K_RIGHT))
        self.assertEqual(screen._items(), [])
        app.trophy_mgr.unlock(app.accounts.active_id, game["id"], "begin")
        self.assertEqual(len(screen._items()), 1)
        screen.handle_input(key(pygame.K_RETURN))
        self.assertEqual(screen.detail["id"], "begin")
        app.render()
        screen.handle_input(key(pygame.K_ESCAPE))
        screen.handle_input(key(pygame.K_RIGHT))
        self.assertEqual(len(screen._items()), 2)
        app.render()

    def test_trophy_notifications_are_queued_without_losing_unlocks(self):
        toast = NotificationToast()
        for trophy in EVENT_TROPHIES:
            toast.show_trophy({**trophy, "game_title": "Adventure"})
        self.assertEqual(toast.message, EVENT_TROPHIES[0]["name"])
        self.assertEqual(len(toast.queue), 2)
        self.assertEqual(len(toast.history), 3)
        toast.update(6)
        self.assertEqual(toast.message, EVENT_TROPHIES[1]["name"])
        toast.render(self.surface, 1280)

    def test_game_import_requires_an_explicit_name_and_can_cancel_the_name_step(self):
        imported = []
        browser = DiskFileBrowser(1280, 720, self.sound, lambda *args: imported.append(args))
        executable = self.root / "opaque-file-name.py"
        executable.write_text("pass\n")
        browser._change_dir(str(self.root))
        browser.open()
        browser.selected_idx = next(i for i, item in enumerate(browser.items) if item["path"] == str(executable))
        browser.handle_input(key(pygame.K_RETURN))
        self.assertEqual(browser.keyboard.value, "")
        browser.handle_input(key(pygame.K_RETURN))
        self.assertTrue(browser.keyboard.error)
        self.assertFalse(imported)
        browser.handle_input(key(pygame.K_ESCAPE))
        self.assertTrue(browser.active)
        self.assertFalse(browser.keyboard.active)
        browser.handle_input(key(pygame.K_RETURN))
        self.type_text(browser, "Portal 2")
        self.assertEqual(browser.handle_input(key(pygame.K_RETURN)), "game_imported")
        self.assertEqual(imported, [("Portal 2", str(executable))])

    def test_named_import_requests_artwork_without_launching_or_blocking(self):
        app = self.app()
        path = self.root / "filename.py"
        path.write_text("pass\n")
        with patch.object(app.artwork_downloads, "request") as request, patch.object(app.game_mgr, "launch") as launch:
            app._on_game_imported("Portal 2", str(path))
        launch.assert_not_called()
        self.assertEqual(request.call_args.args[0]["title"], "Portal 2")
        self.assertEqual(app.game_mgr.games[0]["title"], "Portal 2")
        self.assertEqual(app.state, "home")

    def test_scanned_games_still_require_a_name_before_being_added(self):
        browser = DiskFileBrowser(1280, 720, self.sound)
        executable = self.root / "filename.py"
        executable.write_text("pass\n")
        browser.open_candidates([executable])
        browser.handle_input(key(pygame.K_RETURN))
        self.assertTrue(browser.keyboard.active)
        self.assertEqual(browser.keyboard.value, "")
        self.assertEqual(self.manager.games, [])

    def test_console_keyboard_has_letters_digits_hyphens_and_underscores(self):
        keyboard = TextEntry(1280, 720, self.sound)
        keyboard.open("Name")
        characters = [char for row in keyboard._rows() for char in row if len(char) == 1]
        self.assertTrue(set("abcdefghijklmnopqrstuvwxyz0123456789-_'&.:") <= set(characters))
        keyboard.render(self.surface)

    def test_artwork_matching_avoids_sequels_soundtracks_and_ambiguous_names(self):
        entries = [{"id": 1, "name": "Portal 2 Soundtrack"}, {"id": 2, "name": "Portal"}, {"id": 3, "name": "Portal 2"}]
        self.assertEqual(choose_match("Portal 2", entries)["id"], 3)
        self.assertIsNone(choose_match("Portal 3", entries))
        self.assertIsNone(choose_match("Portal 2", entries[:2]))
        self.assertEqual(normalise("God of War: Ragnarök"), normalise("God of War Ragnarok"))
        self.assertIsNone(choose_match("", entries))

    def test_artwork_sources_are_https_and_restricted_to_the_image_service(self):
        self.assertTrue(_allowed_url("https://shared.akamai.steamstatic.com/art.jpg"))
        for url in ("file:///etc/passwd", "http://steamstatic.com/art.jpg", "https://127.0.0.1/art.jpg",
                    "https://steamstatic.com.evil.example/art.jpg", "https://user:pass@steamstatic.com/a.jpg",
                    "https://steamstatic.com:8080/a.jpg"):
            with self.subTest(url=url):
                self.assertFalse(_allowed_url(url))
                with self.assertRaises(ValueError):
                    fetch(url)

    def test_artwork_downloads_convert_to_usable_bitmaps_and_are_cached(self):
        fetcher = self.artwork_fetcher()
        lookup = ArtworkLookup(self.root / "art", fetcher)
        paths = lookup.lookup("Test Adventure")
        self.assertEqual(set(paths), {"cover_path", "hero_path", "gallery_path", "logo_path"})
        for role, path in paths.items():
            with self.subTest(role=role):
                self.assertTrue(gzip.decompress(Path(path).read_bytes()).startswith(b"BM"))
                self.assertIsNotNone(load_art(path))
        self.assertEqual(load_art(paths["logo_path"]).get_at((0, 0)).a, 0)
        fetcher.reset_mock()
        self.assertEqual(lookup.lookup("Test Adventure"), paths)
        fetcher.assert_not_called()

    def test_no_match_network_errors_and_invalid_images_leave_no_game_artwork(self):
        no_match = Mock(return_value=b'{"items": []}')
        self.assertEqual(ArtworkLookup(self.root / "no-match", no_match).lookup("Unknown Adventure 17"), {})
        offline = Mock(side_effect=OSError("offline"))
        self.assertEqual(ArtworkLookup(self.root / "offline", offline).lookup("Unknown Adventure 17"), {})
        response = self.artwork_fetcher()
        original = response.side_effect
        response.side_effect = lambda url, limit=None: original(url, limit) if "storesearch" in url or "appdetails" in url else b"not an image"
        self.assertEqual(ArtworkLookup(self.root / "bad", response).lookup("Test Adventure"), {})
        self.assertFalse(list((self.root / "bad").rglob("*.bmp.gz")))
        app = self.app()
        game = app.game_mgr.add_game("Unknown Adventure 17", "/fixture/game")
        app.artwork_downloads.results.put((game["id"], game["title"], {}))
        app.update()
        self.assertFalse(any(field.endswith("_path") for field in game))

    def test_local_artwork_works_offline(self):
        art = self.root / "cover.bmp.gz"
        art.write_bytes(gzip.compress(bitmap_bytes(self.png(), "cover")))
        net = Mock(side_effect=OSError("offline"))
        self.assertIsNotNone(load_art(art))
        self.assertEqual(game_cover({"id": "offline", "cover_path": str(art)}).get_size(), (256, 256))
        self.assertEqual(ArtworkLookup(self.root / "offline", net).lookup("Unknown Game"), {})

    def test_invalid_and_out_of_bounds_images_are_rejected(self):
        with self.assertRaises(ValueError):
            bitmap_bytes(b"<svg><script>bad</script></svg>", "cover")
        image = b"\x89PNG\r\n\x1a\n" + bytes(8) + struct.pack("!II", 40_000_000, 1)
        with self.assertRaises(ValueError):
            bitmap_bytes(image, "cover")
        with self.assertRaises(ValueError):
            bitmap_bytes(b"\x89PNG\r\n\x1a\n", "cover")

    def test_malformed_artwork_service_responses_are_optional_and_do_not_crash(self):
        for response in (b'[]', b'{"items": 3}', b'null', b'{broken'):
            with self.subTest(response=response):
                self.assertEqual(ArtworkLookup(self.root / "art", Mock(return_value=response)).lookup("Unknown Adventure 17"), {})
        for data in (None, [], {"name": "A Different Game", "type": "game"}):
            responses = [b'{"items": [{"id": 42, "name": "Test Adventure"}]}',
                         json.dumps({"42": {"success": True, "data": data}}).encode()]
            self.assertEqual(ArtworkLookup(self.root / "art", Mock(side_effect=responses)).lookup("Test Adventure"), {})

    def test_corrupt_or_escaped_cache_entries_are_not_reused(self):
        fetcher = self.artwork_fetcher()
        lookup = ArtworkLookup(self.root / "art", fetcher)
        paths = lookup.lookup("Test Adventure")
        directory = Path(paths["cover_path"]).parent
        outside = self.root / "outside.bmp.gz"
        outside.write_bytes(Path(paths["cover_path"]).read_bytes())
        atomic_json(directory / "artwork.json", {"paths": {"cover_path": str(outside)}})
        fetcher.reset_mock()
        restored = lookup.lookup("Test Adventure")
        self.assertNotEqual(restored.get("cover_path"), str(outside))
        self.assertTrue(fetcher.called)

    def test_artwork_queue_applies_results_and_refreshes_the_selected_game(self):
        app = self.app()
        game = app.game_mgr.add_game("Test Adventure", "/fixture/game")
        paths = ArtworkLookup(self.root / "art", self.artwork_fetcher()).lookup(game["title"])
        app.home_screen._select(next(i for i, item in enumerate(app.home_screen._get_items()) if item.get("id") == game["id"]))
        app.home_screen.update(.1)
        old_key = app.home_screen.hero_key
        app.artwork_downloads.pending[game["id"]] = game["title"]
        app.artwork_downloads.results.put((game["id"], game["title"], paths))
        app.update()
        self.assertEqual(game["cover_path"], paths["cover_path"])
        self.assertNotIn(game["id"], app.artwork_downloads.pending)
        self.assertNotEqual(app.home_screen.hero_key, old_key)
        self.assertEqual(GameManager(self.db).games[0]["hero_path"], paths["hero_path"])
        app.render()

    def test_artwork_worker_can_be_closed_without_waiting_or_importing_again(self):
        downloads = ArtworkDownloads(self.root / "art")
        game = {"id": "test", "title": "Test Adventure"}
        downloads.lookup.lookup = Mock(return_value={})
        downloads.jobs.put(None)
        with patch("artwork_lookup.threading.Thread") as thread:
            downloads.request(game)
            downloads.request(game)
            self.assertEqual(thread.call_count, 1)
        downloads.close()
        downloads.request({"id": "other", "title": "Other"})
        self.assertNotIn("other", downloads.pending)

    def test_sound_and_motion_preferences_survive_a_restart(self):
        app = self.app()
        settings = app.settings_screen
        settings.open_category("Sound")
        app._handle_action(settings.handle_input(key(pygame.K_RETURN)))
        settings.setting_index = 1
        app._handle_action(settings.handle_input(key(pygame.K_LEFT)))
        settings.open_category("Accessibility")
        app._handle_action(settings.handle_input(key(pygame.K_RETURN)))
        app.home_screen.wallpaper = "gt7"
        app._handle_action("preferences_changed")
        app.close()
        reloaded = self.app(sign_in=False)
        self.assertFalse(reloaded.sound.enabled)
        self.assertAlmostEqual(reloaded.sound.volume, .7)
        self.assertFalse(reloaded.home_screen.motion_enabled)
        self.assertEqual(reloaded.home_screen.wallpaper, "gt7")
        self.assertEqual(reloaded.state, "accounts")

    def test_save_failures_show_console_messages_not_system_exception_details(self):
        app = self.app()
        error = OSError("host backend details /private/path")
        app.account_screen.open_edit()
        with patch.object(app.accounts, "update", side_effect=error):
            app.account_screen._save_edit(name="Alex")
        self.assertNotIn("backend", app.account_screen.error)
        self.assertNotIn("/private", app.account_screen.error)
        app.store_app.view_state = "detail"
        with patch.object(app.app_downloads, "request", side_effect=error):
            app.store_app._confirm()
        self.assertNotIn("backend", app.toast.history[0]["message"])
        executable = self.root / "game.py"
        executable.write_text("pass\n")
        with patch("game_manager.subprocess.Popen", side_effect=error), self.assertLogs("game_manager", level="WARNING"):
            success, message = app.game_mgr.launch({"title": "Adventure", "cmd": str(executable)})
        self.assertFalse(success)
        self.assertNotIn("backend", message)
        self.assertNotIn("/private", message)

    def test_temporarily_unavailable_audio_does_not_overwrite_the_sound_preference(self):
        preferences = ConsolePreferences(self.root / "settings.json")
        home = HomeScreen(1280, 720, self.sound, self.manager)
        self.sound.available = False
        preferences.apply(self.sound, home)
        self.assertFalse(self.sound.enabled)
        preferences.save(self.sound, home)
        self.assertTrue(preferences.store.data["sound"])
        self.sound.available = True
        preferences.apply(self.sound, home)
        self.assertTrue(self.sound.enabled)

    def test_closing_the_app_releases_cached_fonts_before_pygame_shutdown(self):
        import renderer
        app = self.app()
        app.render()
        self.assertTrue(renderer._FONT_CACHE)
        app.close()
        self.assertFalse(renderer._FONT_CACHE)
        self.assertFalse(renderer._TEXT_CACHE)
        self.assertFalse(renderer._IMAGE_CACHE)

    def test_startup_audio_is_stereo_finite_fades_out_and_uses_the_mixer_rate(self):
        left, right = startup_chime(48000)
        self.assertEqual(len(left), 175200)
        self.assertTrue(np.isfinite(left).all() and np.isfinite(right).all())
        self.assertFalse(np.array_equal(left, right))
        self.assertLessEqual(np.max(np.abs(left)), .581)
        self.assertEqual((left[0], right[0], left[-1], right[-1]), (0, 0, 0, 0))
        sound = SoundManager()
        self.assertTrue(sound.available)
        self.assertIn("trophy", sound._cache)
        self.assertAlmostEqual(sound._cache["boot"].get_length(), 3.65, places=2)

    def test_new_screens_render_at_tv_and_ultrawide_sizes(self):
        app = self.app()
        game = app.game_mgr.add_game("Adventure", "/fixture/game")
        app.trophy_mgr.register_game(game, EVENT_TROPHIES)
        app.trophy_mgr.unlock(app.accounts.active_id, game["id"], "begin")
        for width, height in ((960, 540), (1280, 720), (1920, 1080), (2560, 1080)):
            with self.subTest(resolution=(width, height)):
                surface = pygame.display.set_mode((width, height))
                app._resize(width, height)
                for view in ("welcome", "select", "avatar", "complete", "profile", "edit"):
                    app.account_screen.view = view
                    app.account_screen.render(surface)
                app.account_screen._name()
                app.account_screen.render(surface)
                app.account_screen.keyboard.active = False
                app.trophy_screen.open(game["id"])
                app.trophy_screen.render(surface)
                app.trophy_screen._confirm()
                app.trophy_screen.render(surface)

    def test_rendered_console_copy_contains_no_backend_or_demo_disclaimers(self):
        app = self.app()
        captured = []

        def record(surface, text, *args, **kwargs):
            captured.append(str(text))
            return real_draw_text(surface, text, *args, **kwargs)

        with ExitStack() as stack:
            for module in ("renderer", "screens", "settings_screen", "account_screen", "trophy_screen", "text_entry"):
                stack.enter_context(patch(module + ".draw_text", side_effect=record))
            app.home_screen.update(.1)
            app.home_screen.render(self.surface)
            app.home_screen.open_library()
            app.home_screen.render(self.surface)
            app.home_screen.library_open = False
            for category in app.settings_screen.categories:
                app.settings_screen.open_category(category["name"])
                app.settings_screen.render(self.surface)
            app.store_app.render(self.surface)
            app.store_app.view_state = "detail"
            app.store_app.render(self.surface)
            app.cc_screen.show(self.surface)
            for _, icon in app.cc_screen.ITEMS:
                label = next(label for label, candidate in app.cc_screen.ITEMS if candidate == icon)
                app.cc_screen.popover = label
                app.cc_screen.render(self.surface)
            app.account_screen.open_profile()
            app.account_screen.render(self.surface)
            app.trophy_screen.open()
            app.trophy_screen.render(self.surface)
            app._render_rest()
        forbidden = re.compile(r"\b(host|backend|preview|PSN|integration|custom)\b|Player 1", re.IGNORECASE)
        self.assertEqual([text for text in captured if forbidden.search(text)], [])
        self.assertIn("Welcome back, Alex.", captured)
        self.assertIn("Level 1", captured)
        self.assertIn("Trophies", captured)


if __name__ == "__main__":
    unittest.main()
