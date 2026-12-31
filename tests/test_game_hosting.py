import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

os.environ["SDL_VIDEODRIVER"] = "dummy"
os.environ["SDL_AUDIODRIVER"] = "dummy"
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pygame
from app_host import game_environment, launch_game
from app_screen import AppScreen
from art import clear_art_cache
from game_manager import GameManager
from main import PS5Application
from renderer import clear_renderer_cache
from tools.render_preview import SilentSound


class GameHost:
    parent = 777

    def __init__(self):
        self.window = None
        self.shown = self.closed = False

    def find(self, process, desktop):
        return 1234

    def attach(self, window, rect):
        self.window, self.rect = window, rect

    def embedded(self):
        return bool(self.window and not self.closed)

    alive = embedded

    def show(self):
        self.shown = True

    def hide(self):
        self.shown = False

    def close(self):
        self.closed = True


class GameHostingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        pygame.init()
        pygame.display.set_mode((1280, 720))

    @classmethod
    def tearDownClass(cls):
        clear_renderer_cache()
        clear_art_cache()
        pygame.quit()

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="console-game-host-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.sound = SilentSound()
        self.process = Mock(pid=4321)
        self.process.poll.return_value = None
        self.process.status.return_value = {"close_cancelled": 0}
        self.host = GameHost()
        self.executable = self.root / "My Game ; With Spaces.sh"
        self.executable.write_text("#!/bin/sh\nexit 0\n")
        self.game = {"id": "my_game", "title": "My Game", "type": "game", "cmd": str(self.executable)}

    def immediate_threads(self):
        return patch("app_screen.threading.Thread", side_effect=lambda **options: Mock(start=options["target"]))

    def app(self):
        with patch("main.SoundManager", return_value=self.sound):
            app = PS5Application(windowed=True, skip_boot=True, library_path=self.root / "games.json", artwork_enabled=False)
        self.addCleanup(app.close)
        player = app.accounts.create("Game Player", "Game_Player")
        app._handle_action({"action": "account_created", "profile": player})
        app.toast.clear()
        app.app_screen.host_factory = lambda: self.host
        app.game_mgr.launch_hosted = Mock(return_value=(self.process, "OwnedGame"))
        return app

    def test_interface_hosts_games_fullscreen_and_only_attaches_tracking_when_ready(self):
        app = self.app()
        with patch.object(app.game_mgr, "launch") as external:
            app._launch_game(self.game)
            self.assertEqual(app.state, "app")
            self.assertEqual(app.app_screen.phase, "launching")
            token, session = next(iter(app.sessions.sessions.items()))
            self.assertIsNone(session["process"])
            with self.immediate_threads():
                app.app_screen.update(.7)
            self.assertFalse(self.host.shown)
            app.app_screen.update(.6)
        external.assert_not_called()
        self.assertEqual(app.app_screen.phase, "running")
        self.assertTrue(self.host.shown)
        self.assertEqual(self.host.rect, pygame.Rect(0, 0, 1280, 720))
        self.assertIs(session["process"], self.process)
        self.assertIs(app.game_mgr.last_process, self.process)
        environment = app.game_mgr.launch_hosted.call_args.kwargs["environment"]
        self.assertEqual(environment["PS5_TROPHY_TOKEN"], token)
        self.assertEqual(environment["PS5_PLAYER_ID"], app.accounts.active_id)
        self.assertEqual(self.executable.read_text(), "#!/bin/sh\nexit 0\n")

    def test_invalid_game_command_lists_fail_before_expanding_the_executable(self):
        manager = GameManager(self.root / "games.json")
        for command in ([], [None], [False], [""], ["\0"], [sys.executable, None], [sys.executable, ""]):
            with self.subTest(command=command), patch("game_manager.os.path.expanduser") as expand, \
                    self.assertRaises(ValueError):
                manager.launch_spec({**self.game, "cmd": command})
            expand.assert_not_called()

    def test_home_and_ctrl_escape_resume_the_same_game_without_new_tracking(self):
        app = self.app()
        app._launch_game(self.game)
        with self.immediate_threads():
            app.app_screen.update(.7)
        app.app_screen.update(.6)
        view = app.app_screen
        view.handle_input(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_ESCAPE, mod=pygame.KMOD_CTRL))
        self.assertTrue(view.menu_open)
        self.assertFalse(self.host.shown)
        with patch("app_screen.draw_button") as button:
            view.render(app.screen)
        labels = [call.args[2] for call in button.call_args_list]
        self.assertEqual(labels, ["Resume Game", "Return to Home", "Close Game"])
        app._handle_action(view._menu_action(1))
        self.assertEqual(app.state, "home")
        app._launch_game(self.game)
        view.update(1.2)
        self.assertIs(view.process, self.process)
        self.assertTrue(self.host.shown)
        app.game_mgr.launch_hosted.assert_called_once()
        self.assertEqual(len(app.sessions.sessions), 1)

    def test_early_home_and_resume_do_not_discard_a_game_still_in_its_animation(self):
        app = self.app()
        app._launch_game(self.game)
        token = next(iter(app.sessions.sessions))
        app._handle_action("close_app_view")
        app._launch_game(self.game)
        self.assertEqual(list(app.sessions.sessions), [token])
        self.assertEqual(app.app_screen.phase, "launching")
        self.assertFalse(app.app_screen.cancel_launch.is_set())

    def test_another_game_cannot_replace_a_close_dialog_or_an_early_launch(self):
        app = self.app()
        app._launch_game(self.game)
        second = {**self.game, "id": "second_game", "title": "Second Game"}
        with patch.object(app.game_mgr, "launch_spec") as resolve:
            app._launch_game(second)
        resolve.assert_not_called()
        self.assertEqual(app.app_screen.item["id"], "my_game")
        self.assertEqual(len(app.sessions.sessions), 1)
        app.app_screen.process = self.process
        app.app_screen.phase = "closing"
        app._launch_game(second)
        self.assertEqual(app.app_screen.phase, "closing")
        self.process.abort.assert_not_called()
        self.assertIn("Close your open game", app.toast.message)

    def test_close_game_and_interface_exit_keep_confirmations_hosted(self):
        app = self.app()
        app._launch_game(self.game)
        with self.immediate_threads():
            app.app_screen.update(.7)
        app.app_screen.update(.6)
        app.app_screen.toggle_menu()
        app._handle_action(app.app_screen._menu_action(2))
        self.process.request_close.assert_called_once_with(detach=False)
        self.assertFalse(app.app_screen.menu_open)
        self.assertTrue(self.host.shown)
        self.assertEqual(app.app_screen.phase, "closing")
        app._handle_action("close_app_view")
        app._request_exit()
        self.assertTrue(app.running)
        self.assertTrue(app._exit_after_app)
        self.assertEqual(app.state, "app")
        self.process.abort.assert_not_called()

    def test_incompatible_hosting_discards_tracking_without_external_launch(self):
        app = self.app()
        app.app_screen.host_factory = Mock(side_effect=OSError("private display details"))
        app._launch_game(self.game)
        with self.assertLogs("app_screen", level="WARNING"):
            app.app_screen.update(.7)
        self.assertEqual(app.app_screen.phase, "error")
        self.assertEqual(app.sessions.sessions, {})
        app.game_mgr.launch_hosted.assert_not_called()
        self.assertNotIn("private", app.app_screen.error)

    def test_failed_game_parenting_does_not_award_or_retain_a_session(self):
        app = self.app()
        self.host.embedded = lambda: False
        app._launch_game(self.game)
        with self.immediate_threads():
            app.app_screen.update(.7)
        with self.assertLogs("app_screen", level="WARNING"):
            app.app_screen.update(.6)
        self.assertEqual(app.sessions.sessions, {})
        self.assertEqual(app.trophy_mgr.summary(app.accounts.active_id)["total"], 0)
        self.process.abort.assert_called_once_with()
        self.assertFalse(self.host.shown)

    def test_a_game_returning_after_cancellation_is_aborted_and_never_attached(self):
        aborted, started = Mock(), Mock()
        view = AppScreen(1280, 720, self.sound, None, lambda: self.host)
        self.addCleanup(view.close)

        def launcher(*args, **kwargs):
            view.close()
            return self.process, "LateGame"

        view.open_game(self.game, launcher, on_started=started, on_aborted=aborted)
        with self.immediate_threads():
            view.update(.7)
        self.assertEqual(view.phase, "idle")
        self.assertTrue(view.launch_results.empty())
        self.process.abort.assert_called_once_with()
        aborted.assert_called_once_with()
        started.assert_not_called()

    def test_game_host_keeps_home_xdg_wine_prefix_and_trophy_environment(self):
        environment = {"HOME": str(self.root / "Existing Home"), "XDG_CONFIG_HOME": "/saved/config",
                       "WINEPREFIX": "/saved/wine", "LD_LIBRARY_PATH": "/game/lib",
                       "PS5_PLAYER_ID": "player", "PS5_GAME_ID": "game", "PS5_TROPHY_TOKEN": "token",
                       "APPIMAGE": "/console/ConsoleUI.AppImage", "APPDIR": "/mounted/console",
                       "CONSOLE_APP_HOME": "/wrong/home"}
        with patch("app_host._host_binaries", return_value=(Path("/host"), Path("/Xephyr"))), \
                patch("app_host.subprocess.Popen") as spawn:
            process, _ = launch_game(["/game/run", "argument with spaces"], str(self.root), self.root / "hosts",
                                     pygame.Rect(0, 0, 1280, 720), parent=777, environment=environment)
        actual = spawn.call_args.kwargs["env"]
        for name in ("HOME", "XDG_CONFIG_HOME", "WINEPREFIX", "LD_LIBRARY_PATH", "PS5_PLAYER_ID", "PS5_GAME_ID", "PS5_TROPHY_TOKEN"):
            self.assertEqual(actual[name], environment[name])
        for name in ("APPDIR", "APPIMAGE", "CONSOLE_APP_HOME"):
            self.assertNotIn(name, actual)
        self.assertEqual(spawn.call_args.kwargs["cwd"], str(self.root))
        self.assertEqual(spawn.call_args.args[0][-2:], ["/game/run", "argument with spaces"])
        self.assertIs(process.process, spawn.return_value)

    def test_wine_games_select_the_initialized_default_prefix_without_creating_another(self):
        home = self.root / "Original Player Home"
        prefix = home / ".wine"
        (prefix / "drive_c").mkdir(parents=True)
        registry = prefix / "system.reg"
        registry.write_text("Preserve installed game dependencies")
        environment = {"HOME": str(home), "XDG_CONFIG_HOME": "/original/config", "CONSOLE_APP_HOME": "/wrong/home"}
        with patch("app_host._spawn_host") as spawn:
            launch_game(["/usr/bin/wine", str(self.executable)], str(self.root), self.root / "game-hosts",
                        pygame.Rect(0, 0, 1280, 720), parent=777, environment=environment)
        actual = spawn.call_args.args[2]
        self.assertEqual(actual["HOME"], str(home))
        self.assertEqual(actual["WINEPREFIX"], str(prefix))
        self.assertEqual(actual["XDG_CONFIG_HOME"], environment["XDG_CONFIG_HOME"])
        self.assertNotIn("CONSOLE_APP_HOME", actual)
        self.assertNotIn("WINEPREFIX", environment)
        self.assertEqual(registry.read_text(), "Preserve installed game dependencies")
        self.assertFalse((self.root / "game-hosts").exists())
        self.assertFalse((self.root / ".wine").exists())
        self.assertEqual(game_environment(["wine"], {"HOME": str(home), "WINEPREFIX": "~/.wine"})["WINEPREFIX"], str(prefix))

    def test_wine_games_keep_an_existing_explicit_prefix_and_never_make_the_default(self):
        home, prefix = self.root / "Home Without Wine", self.root / "Existing Wine With Spaces"
        home.mkdir()
        (prefix / "drive_c").mkdir(parents=True)
        (prefix / "system.reg").write_text("Existing custom Wine registry")
        environment = {"HOME": str(home), "WINEPREFIX": str(prefix)}
        with patch("app_host._spawn_host") as spawn:
            launch_game(["/usr/bin/wine64", str(self.executable)], str(self.root), self.root / "hosts",
                        pygame.Rect(0, 0, 1280, 720), parent=777, environment=environment)
        self.assertEqual(spawn.call_args.args[2]["WINEPREFIX"], str(prefix))
        self.assertEqual(environment, {"HOME": str(home), "WINEPREFIX": str(prefix)})
        self.assertFalse((home / ".wine").exists())

    def test_wine_games_refuse_missing_empty_or_relative_prefixes_without_initializing_them(self):
        home, empty = self.root / "Player Home", self.root / "Empty Prefix"
        home.mkdir()
        empty.mkdir()
        for prefix in (None, str(self.root / "Missing Prefix"), str(empty), "relative-prefix"):
            environment = {"HOME": str(home), **({"WINEPREFIX": prefix} if prefix is not None else {})}
            before = sorted(str(path.relative_to(self.root)) for path in self.root.rglob("*"))
            with self.subTest(prefix=prefix), patch("app_host._spawn_host") as spawn, self.assertRaisesRegex(ValueError, "Wine profile"):
                launch_game(["wine", str(self.executable)], str(self.root), self.root / "hosts",
                            pygame.Rect(0, 0, 1280, 720), parent=777, environment=environment)
            spawn.assert_not_called()
            self.assertEqual(sorted(str(path.relative_to(self.root)) for path in self.root.rglob("*")), before)

    def test_low_level_windows_launch_also_refuses_to_create_a_new_prefix(self):
        manager = GameManager(self.root / "games.json")
        executable = self.root / "Windows Game.exe"
        executable.write_bytes(b"harmless fixture, never executed")
        home = self.root / "Player Without A Wine Prefix"
        home.mkdir()
        with patch("game_manager.shutil.which", return_value="/usr/bin/wine"), \
                patch("game_manager.subprocess.Popen") as spawn:
            success, message = manager.launch({**self.game, "cmd": str(executable)}, environment={"HOME": str(home)})
        self.assertFalse(success)
        self.assertIn("existing Wine profile", message)
        spawn.assert_not_called()
        self.assertFalse((home / ".wine").exists())

    def test_packaged_game_library_paths_do_not_leak_bundled_python_libraries(self):
        with patch("app_host.packaged", return_value=True), \
                patch("app_host.resource_root", return_value=Path("/bundled")), \
                patch("app_host._spawn_host") as spawn:
            launch_game(["/game/run"], None, self.root, pygame.Rect(0, 0, 1280, 720), parent=777,
                        environment={"LD_LIBRARY_PATH": "/bundled", "LD_LIBRARY_PATH_ORIG": "/game/original"})
        environment = spawn.call_args.args[2]
        self.assertEqual(environment["LD_LIBRARY_PATH"], "/bundled:/game/original")
        self.assertEqual(environment["CONSOLE_APP_LD_LIBRARY_PATH"], "/game/original")

    def test_cancelled_game_preparation_never_spawns(self):
        cancelled = threading.Event()
        cancelled.set()
        with patch("app_host.subprocess.Popen") as spawn, self.assertRaises(InterruptedError):
            launch_game(["/game/run"], None, self.root, pygame.Rect(0, 0, 1280, 720), cancelled, parent=777)
        spawn.assert_not_called()

    def test_desktop_games_use_exec_directly_without_gio_or_dbus_activation(self):
        desktop = self.root / "My Game.desktop"
        desktop.write_text('[Desktop Entry]\nType=Application\nName=My Game\nDBusActivatable=true\n'
                           'Icon=game-icon\nExec=/bin/echo "argument with spaces" %f %i %c %%\n'
                           f'Path={self.root}\n')
        original = desktop.read_bytes()
        manager = GameManager(self.root / "games.json")
        arguments, cwd = manager.launch_spec({"title": "My Game", "cmd": str(desktop)})
        self.assertEqual(arguments, ["/bin/echo", "argument with spaces", "--icon", "game-icon", "My Game", "%"])
        self.assertEqual(cwd, str(self.root))
        self.assertEqual(desktop.read_bytes(), original)

    def test_corrupt_or_terminal_desktop_games_fail_before_launching(self):
        manager = GameManager(self.root / "games.json")
        desktop = self.root / "Bad Game.desktop"
        for contents in ("not an entry", "[Desktop Entry]\nName=One\nName=Two\nExec=/bin/echo\n",
                         "[Desktop Entry]\nTerminal=true\nExec=/bin/echo\n"):
            desktop.write_text(contents)
            with self.subTest(contents=contents), self.assertRaises(ValueError):
                manager.launch_spec({"title": "Bad Game", "cmd": str(desktop)})
            self.assertEqual(desktop.read_text(), contents)


if __name__ == "__main__":
    unittest.main()
