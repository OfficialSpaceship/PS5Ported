#!/usr/bin/env python3
import os
import hashlib
import sys
from pathlib import Path

import pygame

from account_screen import AccountScreen
from app_catalog import BY_ID, LEGACY_STORE_IDS
from app_downloads import AppDownloads
from app_screen import AppScreen
from app_host import configure_display
from art import ambient_wallpaper, clear_art_cache
from artwork_lookup import ArtworkDownloads
from boot import ColdBootSequence
from constants import APP_NAME, FPS
from file_browser import DiskFileBrowser
from game_manager import GameManager
from game_performance import GamePerformance
from game_sessions import GameSessions
from preferences import ConsolePreferences
from profiles import ProfileManager
from renderer import UILayout, clear_renderer_cache, create_alpha_surface
from runtime_paths import console_root, game_drive
from screens import ControlCenterScreen, HomeScreen, NotificationToast
from settings_screen import RealSettingsScreen
from sound import SoundManager
from store import AppStore
from store_art import launcher_mark
from trophies import TrophyManager, session_trophies
from trophy_screen import TrophyScreen

try:
    from pygame._sdl2 import controller as sdl_controller
except ImportError:
    sdl_controller = None


class PS5Application:
    def __init__(self, windowed=False, skip_boot=False, library_path=None, data_dir=None, artwork_enabled=True, console_dir=None):
        os.environ.setdefault("SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", "1")
        os.environ.setdefault("SDL_VIDEO_X11_WMCLASS", APP_NAME)
        configure_display()
        pygame.mixer.pre_init(48000, -16, 2, 512)
        pygame.init()
        pygame.joystick.init()
        if sdl_controller:
            sdl_controller.init()
        self.windowed = windowed
        self.window_size = (1280, 720)
        self.width, self.height = self.window_size if windowed else self._desktop_size()
        flags = pygame.RESIZABLE if windowed else pygame.FULLSCREEN | pygame.DOUBLEBUF
        try:
            self.screen = pygame.display.set_mode((self.width, self.height), flags)
        except pygame.error:
            self.windowed = True
            self.width, self.height = self.window_size
            self.screen = pygame.display.set_mode(self.window_size, pygame.RESIZABLE)
        pygame.display.set_caption(APP_NAME)
        pygame.display.set_icon(launcher_mark(96))
        pygame.mouse.set_visible(self.windowed)
        pygame.key.set_repeat(340, 110)
        self.clock = pygame.time.Clock()
        self.running = True
        self._exit_after_app = False
        self.closed = False
        self.sound = SoundManager()
        self.game_mgr = GameManager(library_path)
        if console_dir is not None:
            self.console_dir = Path(console_dir).resolve()
        elif library_path is not None:
            self.console_dir = Path(self.game_mgr.db_path).resolve().parent
        else:
            self.console_dir = console_root()
        self.app_downloads = AppDownloads(self.console_dir / "apps")
        self.data_dir = Path(data_dir) if data_dir is not None else Path(self.game_mgr.db_path).resolve().parent / "data"
        self.accounts = ProfileManager(self.data_dir / "accounts.json")
        self.toast = NotificationToast()
        self.trophy_mgr = TrophyManager(self.data_dir / "trophies.json", on_unlock=self._on_trophy_unlocked)
        self.sessions = GameSessions(self.trophy_mgr, self.data_dir / "trophy-events")
        self.artwork_downloads = ArtworkDownloads(self.data_dir / "artwork", enabled=artwork_enabled)
        self._data_errors = set()
        self.home_screen = HomeScreen(self.width, self.height, self.sound, self.game_mgr, self.toast, self.accounts, self.trophy_mgr)
        self.preferences = ConsolePreferences(self.data_dir / "settings.json")
        self.preferences.apply(self.sound, self.home_screen)
        self.game_performance = GamePerformance(self.data_dir / "game-performance")
        self.boot_screen = ColdBootSequence(self.width, self.height, self.sound,
                                            "Welcome back." if self.accounts.profiles else f"Welcome to {APP_NAME}.")
        self.cc_screen = ControlCenterScreen(self.width, self.height, self.sound, self.toast,
                                              self.accounts, self.artwork_downloads, self.trophy_mgr)
        self.account_screen = AccountScreen(self.width, self.height, self.sound, self.accounts, self.trophy_mgr, self.game_mgr)
        self.account_screen.open_select()
        self.trophy_screen = TrophyScreen(self.width, self.height, self.sound, self.accounts, self.trophy_mgr, self.game_mgr)
        self._account_return = self._trophy_return = "home"
        self.settings_screen = RealSettingsScreen(self.width, self.height, self.sound, app_instance=self)
        self.store_app = AppStore(self.width, self.height, self.sound, self.game_mgr, self.toast, self.app_downloads)
        self.app_screen = AppScreen(self.width, self.height, self.sound, self.app_downloads)
        self.file_browser = DiskFileBrowser(self.width, self.height, self.sound, self._on_game_imported)
        self.state = "accounts" if skip_boot else "boot"
        self.input_mode = "keyboard"
        self.joysticks, self.controllers = [], {}
        self._pad_keys, self._keyboard_keys = set(), set()
        self._pad_repeat = {}
        self._focused = True
        self._native_render_key = None
        self._init_joysticks()
        if self.game_mgr.load_error:
            self.toast.show("notifications", "Your library couldn't be read. The original file is unchanged.", 6)
        if self.trophy_mgr.load_error:
            self.toast.show("notifications", "Your trophy collection couldn't be read. Your saved data has been kept.", 6)
        if self.preferences.load_error:
            self.toast.show("notifications", "Your settings couldn't be read. Your saved data has been kept.", 6)
        if self.game_performance.load_error:
            self.toast.show("notifications", "Your game performance settings couldn't be read. The original file is unchanged.", 6)
        for game in self.game_mgr.games:
            self._register_game_trophies(game)

    @staticmethod
    def _desktop_size():
        try:
            return pygame.display.get_desktop_sizes()[0]
        except (pygame.error, IndexError):
            return 1280, 720

    def _init_joysticks(self):
        known = set()
        for joy in self.joysticks:
            try:
                if joy.get_init():
                    known.add(joy.get_instance_id())
            except pygame.error:
                continue
        self.joysticks, self.controllers = [], {}
        for index in range(pygame.joystick.get_count()):
            try:
                joy = pygame.joystick.Joystick(index)
                joy.init()
                self.joysticks.append(joy)
                if sdl_controller and sdl_controller.is_controller(index):
                    self.controllers[joy.get_instance_id()] = sdl_controller.Controller.from_joystick(joy)
                if joy.get_instance_id() not in known:
                    self.toast.show("controller", f"Connected: {joy.get_name()}")
            except pygame.error:
                continue
        self.home_screen._refresh_hardware_stats()

    def _resize(self, width, height):
        self.width, self.height = width, height
        for screen in (self.boot_screen, self.home_screen, self.cc_screen, self.settings_screen, self.store_app,
                        self.file_browser, self.account_screen, self.trophy_screen, self.app_screen):
            screen.resize(width, height)

    def toggle_fullscreen(self):
        if self.state == "app" or self.app_screen.process is not None or self.app_screen.launch_pending:
            self.toast.show("notifications", f"Close your open {'game' if self.app_screen.is_game else 'app'} before changing the display mode.")
            return
        if self.windowed:
            self.window_size = self.screen.get_size()
            size = self._desktop_size()
            flags = pygame.FULLSCREEN | pygame.DOUBLEBUF
        else:
            size, flags = self.window_size, pygame.RESIZABLE
        try:
            self.screen = pygame.display.set_mode(size, flags)
        except pygame.error:
            self.toast.show("notifications", "Display mode couldn't be changed. Try again.")
            return
        self.windowed = not self.windowed
        pygame.mouse.set_visible(self.windowed)
        self._resize(*self.screen.get_size())

    def _set_state(self, state):
        if state != self.state:
            self.home_screen.cancel_press()
        if self.state == "control_center" and state != "control_center":
            self.cc_screen.hide()
        if self.state == "app" and state != "app":
            self.app_screen.hide()
        self.state = state

    def _on_game_imported(self, title, path):
        entry = self.game_mgr.add_game(title, path)
        self._register_game_trophies(entry)
        self.artwork_downloads.request(entry)
        home = self.home_screen
        home._cached_items = None
        home._switch_tab("Games")
        home.library_open = False
        home.info_panel = None
        home.context_menu_open = home.gallery_open = False
        home.focus = "ribbon"
        home.selected_index = next((i for i, item in enumerate(home._get_items()) if item.get("id") == entry["id"]), 0)
        home._refresh_hardware_stats()
        self.toast.show("disc", f"Added to your library: {entry['title']}")
        self._set_state("home")

    def _register_game_trophies(self, game):
        if self.trophy_mgr.load_error:
            return None
        try:
            return self.trophy_mgr.register_game(game)
        except (OSError, ValueError, TypeError):
            try:
                entry = self.trophy_mgr.register_game(game, session_trophies(), kind="session")
            except (OSError, ValueError, TypeError):
                self._data_error("trophies", "Your trophy collection couldn't be saved.")
                return None
            self.toast.show("trophy", f"Play Session Trophies are available for {game['title']}.")
            return entry

    def _data_error(self, identity, message):
        if identity not in self._data_errors:
            self._data_errors.add(identity)
            self.toast.show("notifications", message, 6)

    def _on_trophy_unlocked(self, trophy):
        if trophy["player_id"] == self.accounts.active_id:
            self.toast.show_trophy(trophy)
            self.sound.play_trophy()

    def _save_preferences(self):
        try:
            self.preferences.save(self.sound, self.home_screen)
        except (OSError, ValueError):
            self._data_error("settings", "Your settings couldn't be saved.")

    def _open_trophies(self, game_id=None):
        self._trophy_return = self.state if self.state in ("home", "accounts", "settings") else "home"
        self.trophy_screen.open(game_id)
        self._set_state("trophies")

    def _launch_game(self, game):
        if game.get("store_app") or game.get("id") in BY_ID or game.get("id") in LEGACY_STORE_IDS:
            self._open_store_app(game.get("store_id", game.get("id")))
            return
        current = self.app_screen
        if current.item and current.phase in ("launching", "running", "closing"):
            same_game = current.source == "game" and current.item.get("id") == game.get("id")
            current.reopen()
            self._set_state("app")
            if not same_game:
                self.toast.show("notifications", f"Close your open {'game' if current.is_game else 'app'} before starting another.")
            return
        if game.get("type") != "app" and self.sessions.is_running(game.get("id")):
            self.toast.show("controller", "This game is already running.")
            return
        try:
            self.game_mgr.launch_spec(game)
        except (OSError, ValueError, TypeError) as error:
            self.toast.show("controller", str(error) if isinstance(error, ValueError) else "This game couldn't be started. Try again.")
            return
        token, environment = None, None
        self._register_game_trophies(game)
        if self.trophy_mgr.definitions(game.get("id")) and not self.trophy_mgr.load_error:
            try:
                token, environment = self.sessions.prepare(self.accounts.active_id, game, waiting_for_host=True)
            except (OSError, ValueError):
                self._data_error("sessions", "Play session tracking is unavailable right now.")
        identity = hashlib.sha256(str(game.get("id", game.get("cmd"))).encode()).hexdigest()[:24]
        runtime = self.data_dir / "game-hosts" / identity

        def started(process):
            self.game_mgr.last_process = process
            if token:
                self.sessions.attach(token, process)

        def aborted():
            if token:
                self.sessions.discard(token)

        self.render()
        current.open_game(game, lambda entry, rect, cancel, **options:
                          self.game_mgr.launch_hosted(entry, runtime, rect, cancel, environment=environment,
                          performance=self.game_performance, progress=lambda message: current.set_preparation_status(cancel, message), **options),
                          self.screen, on_started=started, on_aborted=aborted)
        self._set_state("app")

    def _open_store_app(self, identity):
        identity = LEGACY_STORE_IDS.get(identity, identity)
        if identity not in BY_ID or not self.app_downloads.package_entry(identity):
            if identity in BY_ID:
                self.store_app.open_item(identity)
                self._set_state("store")
            self.toast.show("notifications", "Download this app from the App Store to continue.")
            return
        current = self.app_screen
        if current.item and current.item["id"] != identity and current.phase in ("launching", "running", "closing"):
            current.reopen()
            self._set_state("app")
            self.toast.show("notifications", f"Close your open {'game' if current.is_game else 'app'} before starting another.")
            return
        try:
            self._apply_app_download(identity, notify=False)
        except (OSError, ValueError):
            self._data_error("app-library", "Your app couldn't be added to the library. Its download has been kept.")
        self.render()
        self.app_screen.open(identity, self.screen)
        self._set_state("app")

    def _apply_app_download(self, identity, notify=True):
        item = BY_ID.get(identity)
        path = self.app_downloads.package_entry(identity)
        if not item or path is None:
            return
        metadata = {"icon_type": item["icon_type"], "gradient": item["gradient"], "store_app": True,
                    "store_id": identity, "store_platform": "linux"}
        existing = next((game for game in self.game_mgr.games if game.get("id") == identity), None)
        if existing is not None:
            fields = {"title": item["title"], "cmd": str(path), "subtitle": item["category"], "type": "app", **metadata}
            if any(existing.get(key) != value for key, value in fields.items()) or "app_installer" in existing:
                previous = dict(existing)
                existing.update(fields)
                existing.pop("app_installer", None)
                try:
                    self.game_mgr.save_games()
                except (OSError, ValueError):
                    existing.clear()
                    existing.update(previous)
                    raise
        else:
            self.game_mgr.add_game(item["title"], str(path), subtitle=item["category"], color=item["gradient"][0],
                                   entry_type="app", identity=identity, metadata=metadata)
        self.home_screen._cached_items = None
        if notify:
            self.toast.show("download", f"Downloaded {item['title']} to Console Storage.")

    def _scan_for_games(self):
        directories = [str(Path.home() / "Games"), str(Path.home() / "games"), str(game_drive() / "Games"), "/usr/games"]
        candidates = []
        imported = {game.get("cmd") for game in self.game_mgr.games if isinstance(game.get("cmd"), str)}
        for directory in directories:
            try:
                with os.scandir(directory) as entries:
                    for entry in entries:
                        if entry.name.startswith(".") or not entry.is_file() or not DiskFileBrowser._can_import(entry.path):
                            continue
                        if entry.path not in imported:
                            candidates.append(entry.path)
            except OSError:
                continue
        self.home_screen.render(self.screen)
        if candidates:
            self.file_browser.open_candidates(sorted(set(candidates)), self.screen)
            self.toast.show("disc", f"{len(candidates)} games found. Choose one to add.")
        else:
            self.file_browser.open(self.screen)
            self.toast.show("disc", "No new games found. Browse your collection to add a game.")
        self._set_state("browser")

    def _delete_app(self, identity):
        game = next((entry for entry in self.game_mgr.games if entry.get("id") == identity and entry.get("type") == "app"), None)
        if game is None:
            return
        native = game.get("store_id", identity)
        native = LEGACY_STORE_IDS.get(native, native)
        current = self.app_screen
        if (current.item and current.item["id"] == native
                and (current.process is not None or current.launch_pending or current.phase in ("launching", "running", "closing"))):
            self.toast.show("notifications", "Close this app before deleting it.")
            return
        if native in self.app_downloads.pending or native in self.app_downloads.removing:
            self.toast.show("notifications", "Wait for this app to finish before deleting it.")
            return
        try:
            if native in self.app_downloads.manifests:
                self.app_downloads.remove(native, commit=lambda: self.game_mgr.remove_game(identity))
                self.toast.show("download", f"Deleting {game['title']}…")
            else:
                self.game_mgr.remove_game(identity)
                self.toast.show("download", f"Removed {game['title']} from your library. Its files were kept.")
        except (OSError, ValueError, TypeError):
            self.toast.show("notifications", "This app couldn't be deleted. Your saved data has been kept.", 6)
            return
        self.home_screen.cancel_press()
        self.home_screen._cached_items = None
        self.home_screen.context_menu_target = None
        self.home_screen.hero_key = None
        self.home_screen._refresh_hardware_stats()

    def handle_events(self):
        dt = min(.1, self.clock.get_time() / 1000)
        if self.state == "app":
            if self.app_screen.menu_pressed():
                self.app_screen.toggle_menu()
            if self.app_screen.home_pressed():
                self._handle_action("close_app_view")
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                self._request_exit()
                return
            if event.type in (pygame.VIDEORESIZE, pygame.WINDOWRESIZED, pygame.WINDOWSIZECHANGED) and self.windowed:
                width = getattr(event, "w", getattr(event, "x", self.screen.get_width()))
                height = getattr(event, "h", getattr(event, "y", self.screen.get_height()))
                size = (max(640, width), max(360, height))
                if size != (width, height):
                    from pygame._sdl2 import Window
                    Window.from_display_module().size = size
                self.screen = pygame.display.get_surface()
                self.window_size = self.screen.get_size()
                self._resize(*self.screen.get_size())
                continue
            if event.type in (pygame.JOYDEVICEADDED, pygame.JOYDEVICEREMOVED):
                self._init_joysticks()
                continue
            if event.type == pygame.WINDOWFOCUSLOST:
                self._focused = False
                self.home_screen.cancel_press()
                self._keyboard_keys.clear()
                continue
            if event.type == pygame.WINDOWFOCUSGAINED:
                self._focused = True
                continue
            if event.type in (pygame.KEYDOWN, pygame.KEYUP):
                key = event.key
                if event.type == pygame.KEYDOWN:
                    mod = getattr(event, "mod", 0)
                    if (key == pygame.K_F4 and mod & pygame.KMOD_ALT) or (key == pygame.K_q and mod & pygame.KMOD_CTRL):
                        self._request_exit()
                        return
                    if key in self._keyboard_keys and key in (pygame.K_RETURN, pygame.K_SPACE, pygame.K_ESCAPE,
                                                              pygame.K_F1, pygame.K_F2, pygame.K_F3, pygame.K_F11,
                                                              pygame.K_TAB, pygame.K_BACKQUOTE):
                        continue
                    self._keyboard_keys.add(key)
                    if key == pygame.K_F11:
                        self.toggle_fullscreen()
                        continue
                else:
                    self._keyboard_keys.discard(key)
                self.input_mode = "keyboard"
                self._handle_action(self._dispatch_event(event))
            elif event.type in (pygame.MOUSEBUTTONDOWN, pygame.MOUSEWHEEL):
                self.input_mode = "keyboard"
                self._handle_action(self._dispatch_event(event))
        if self._focused or self.state == "app":
            self._poll_gamepads(dt)
        for screen in (self.home_screen, self.cc_screen, self.settings_screen, self.store_app, self.file_browser,
                       self.account_screen, self.trophy_screen, self.app_screen):
            screen.set_input_mode(self.input_mode)

    def _dispatch_event(self, event):
        if self.state == "rest":
            if event.type in (pygame.KEYDOWN, pygame.MOUSEBUTTONDOWN):
                return "resume_ui"
            return None
        screens = {"boot": self.boot_screen, "home": self.home_screen, "control_center": self.cc_screen,
                   "settings": self.settings_screen, "store": self.store_app, "browser": self.file_browser,
                    "accounts": self.account_screen, "trophies": self.trophy_screen, "app": self.app_screen}
        screen = screens.get(self.state)
        if screen is None:
            return None
        if hasattr(screen, "set_input_mode"):
            screen.set_input_mode(self.input_mode)
        return screen.handle_input(event)

    def _request_exit(self):
        view = self.app_screen
        if view.item and view.phase in ("running", "closing") and view.process is not None:
            view.request_close()
            view.reopen()
            self._set_state("app")
            self._exit_after_app = True
            self.toast.show("notifications", f"Close your {'game' if view.is_game else 'app'} to turn off your console.")
            return
        if view.launch_pending or view.process is not None:
            view.close()
        self.running = False

    def _gamepad_keys(self, joy):
        keys = set()
        controller = self.controllers.get(joy.get_instance_id())
        if controller is not None and controller.attached():
            buttons = {pygame.CONTROLLER_BUTTON_A: pygame.K_RETURN, pygame.CONTROLLER_BUTTON_B: pygame.K_ESCAPE,
                       pygame.CONTROLLER_BUTTON_X: pygame.K_F2, pygame.CONTROLLER_BUTTON_Y: pygame.K_F1,
                       pygame.CONTROLLER_BUTTON_START: pygame.K_BACKQUOTE, pygame.CONTROLLER_BUTTON_GUIDE: pygame.K_TAB,
                       pygame.CONTROLLER_BUTTON_LEFTSHOULDER: pygame.K_q, pygame.CONTROLLER_BUTTON_RIGHTSHOULDER: pygame.K_e,
                       pygame.CONTROLLER_BUTTON_DPAD_LEFT: pygame.K_LEFT, pygame.CONTROLLER_BUTTON_DPAD_RIGHT: pygame.K_RIGHT,
                       pygame.CONTROLLER_BUTTON_DPAD_UP: pygame.K_UP, pygame.CONTROLLER_BUTTON_DPAD_DOWN: pygame.K_DOWN}
            keys.update(key for button, key in buttons.items() if controller.get_button(button))
            ax = controller.get_axis(pygame.CONTROLLER_AXIS_LEFTX) / 32768
            ay = controller.get_axis(pygame.CONTROLLER_AXIS_LEFTY) / 32768
        else:
            ps = any(name in joy.get_name().casefold() for name in ("dualsense", "dualshock", "ps5", "ps4", "sony"))
            buttons = {0: pygame.K_RETURN, 1: pygame.K_ESCAPE, 2: pygame.K_F1 if ps else pygame.K_F2,
                       3: pygame.K_F2 if ps else pygame.K_F1,
                       4: pygame.K_q, 5: pygame.K_e, 9 if ps else 7: pygame.K_BACKQUOTE,
                       10 if ps else 8: pygame.K_TAB}
            keys.update(key for button, key in buttons.items() if button < joy.get_numbuttons() and joy.get_button(button))
            if joy.get_numhats():
                hx, hy = joy.get_hat(0)
                if hx:
                    keys.add(pygame.K_LEFT if hx < 0 else pygame.K_RIGHT)
                if hy:
                    keys.add(pygame.K_UP if hy > 0 else pygame.K_DOWN)
            ax, ay = (joy.get_axis(0), joy.get_axis(1)) if joy.get_numaxes() >= 2 else (0, 0)
        if abs(ax) > .5:
            keys.add(pygame.K_LEFT if ax < 0 else pygame.K_RIGHT)
        if abs(ay) > .5:
            keys.add(pygame.K_UP if ay < 0 else pygame.K_DOWN)
        return keys

    def _poll_gamepads(self, dt):
        keys = set()
        for joy in self.joysticks:
            try:
                keys.update(self._gamepad_keys(joy))
            except pygame.error:
                continue
        self._process_gamepad_keys(keys, dt)

    def _process_gamepad_keys(self, keys, dt):
        directions = (pygame.K_LEFT, pygame.K_RIGHT, pygame.K_UP, pygame.K_DOWN)
        for key in sorted(self._pad_keys - keys):
            self._pad_repeat.pop(key, None)
            self._handle_action(self._dispatch_event(pygame.event.Event(pygame.KEYUP, key=key)))
        for key in sorted(keys):
            new = key not in self._pad_keys
            if new:
                self._pad_repeat[key] = .34
            elif key in directions:
                self._pad_repeat[key] -= dt
            repeat = key in directions and self._pad_repeat.get(key, 1) <= 0
            if new or repeat:
                self.input_mode = "controller"
                self._handle_action(self._dispatch_event(pygame.event.Event(pygame.KEYDOWN, key=key, unicode="", mod=0)))
                if repeat:
                    self._pad_repeat[key] = .14
        self._pad_keys = set(keys)

    def _handle_action(self, action):
        if not action:
            return
        name = action.get("action") if isinstance(action, dict) else action
        if not self.accounts.active_profile and name not in ("boot_complete", "account_created", "account_signed_in", "quit_app"):
            self.account_screen.open_select()
            self._set_state("accounts")
            return
        if isinstance(action, dict):
            if name == "launch_real_game":
                self._launch_game(action["game"])
            elif name == "launch_store_app":
                self._open_store_app(action["id"])
            elif name == "delete_app" and action.get("confirmed") is True:
                self._delete_app(action.get("id"))
            elif name == "open_trophies":
                self._open_trophies(action.get("game_id"))
            elif name in ("account_created", "account_signed_in"):
                self.toast.clear()
                self.home_screen.cancel_press()
                self.home_screen.info_panel = None
                self.home_screen.delete_target = None
                self.home_screen.library_open = self.home_screen.gallery_open = self.home_screen.context_menu_open = False
                self.home_screen._switch_tab("Games")
                self.home_screen.selected_index = 0
                self.home_screen.wallpaper_index = None
                self._set_state("home")
            elif name == "account_updated":
                self.toast.show("profile", "Your account has been updated.")
            elif name == "settings_category":
                game = next((entry for entry in self.game_mgr.games if entry.get("id") == action.get("game_id")), None)
                self.settings_screen.open_category(action.get("category"), game=game)
                self._set_state("settings")
            elif name == "game_performance_changed":
                identity = action.get("game_id")
                game = next((entry for entry in self.game_mgr.games if entry.get("id") == identity), None) if identity else None
                if identity and (not game or game.get("type") == "app"):
                    return
                if (action.get("option") == "wine_profile" and action.get("value") == "optimized" or
                        action.get("option") == "visual_cpp" and action.get("value") is True) and action.get("confirmed") is not True:
                    return
                try:
                    self.game_performance.set_option(action.get("option"), action.get("value"), game)
                    self.settings_screen._build_categories()
                except (OSError, ValueError, TypeError):
                    self.toast.show("notifications", "Game performance settings couldn't be saved. Your original settings were kept.", 6)
            elif name == "view_store_item":
                self.store_app.open_item(LEGACY_STORE_IDS.get(action["id"], action["id"]))
                self._set_state("store")
            return
        if action == "boot_complete":
            if self.accounts.active_profile:
                self._set_state("home")
            else:
                self.account_screen.open_select()
                self._set_state("accounts")
        elif action == "open_settings":
            self.settings_screen.open_category()
            self._set_state("settings")
        elif action in ("close_settings", "exit_store", "resume_ui"):
            self._set_state("home")
        elif action in ("close_app_view", "app_finished", "close_store_app"):
            if action == "close_store_app" and self.app_screen.request_close():
                return
            if action in ("close_store_app", "app_finished"):
                self.app_screen.close()
            if action == "app_finished" and self._exit_after_app:
                self.running = False
            elif action == "close_app_view":
                self._exit_after_app = False
            self._set_state("home")
            self.home_screen._cached_items = None
        elif action == "app_close_cancelled":
            self._exit_after_app = False
            self.toast.show("notifications", f"Your {'game' if self.app_screen.is_game else 'app'} is still open.")
        elif action in ("open_store", "open_media_store"):
            self.store_app.open_tab(1 if action == "open_media_store" else 0)
            self._set_state("store")
        elif action == "open_browser":
            self.home_screen.render(self.screen)
            self.file_browser.open(self.screen)
            self._set_state("browser")
        elif action in ("close_browser", "game_imported"):
            self.file_browser.close()
            self._set_state("home")
        elif action == "open_cc":
            home = self.home_screen
            home.update(0)
            self.cc_screen.show(home.hero_current, home.selected_item(), home.motion_enabled)
            self._set_state("control_center")
        elif action == "close_cc":
            self._set_state("home")
        elif action in ("open_library", "open_search"):
            self._set_state("home")
            self.home_screen.open_library(action == "open_search")
        elif action == "open_profile":
            self._account_return = self.state if self.state in ("home", "settings") else "home"
            self.account_screen.open_profile()
            self._set_state("accounts")
        elif action == "open_trophies":
            self._open_trophies()
        elif action == "close_trophies":
            self._set_state(self._trophy_return)
        elif action == "close_accounts":
            self._set_state(self._account_return)
        elif action == "account_settings":
            if self.state != "accounts":
                self._account_return = self.state if self.state in ("home", "settings") else "home"
            self.account_screen.open_edit()
            self._set_state("accounts")
        elif action in ("switch_user", "add_user"):
            self._account_return = "home"
            self.account_screen.open_select(can_close=True)
            if action == "add_user":
                self.account_screen.begin_setup()
            self._set_state("accounts")
        elif action == "sign_out":
            self.accounts.sign_out()
            self.toast.clear()
            self.account_screen.open_select()
            self._set_state("accounts")
        elif action == "preferences_changed":
            self._save_preferences()
        elif action == "scan_games":
            try:
                self._scan_for_games()
            except (OSError, ValueError):
                self.toast.show("notifications", "Game folders couldn't be searched.", 6)
        elif action in ("toggle_fullscreen", "fullscreen_toggled"):
            self.toggle_fullscreen()
        elif action == "enter_rest_mode":
            self._set_state("rest")
        elif action == "restart_ui":
            self.accounts.sign_out()
            self.toast.clear()
            self.boot_screen = ColdBootSequence(self.width, self.height, self.sound, "Welcome back.")
            self.home_screen.focus, self.home_screen.target_depth = "ribbon", 0
            self.home_screen.library_open = self.home_screen.gallery_open = False
            self.home_screen.info_panel = None
            self._set_state("boot")
        elif action == "quit_app":
            self._request_exit()

    def update(self):
        dt = min(.1, self.clock.get_time() / 1000)
        app_action = self.app_screen.update(dt)
        if self.state == "app":
            self._handle_action(app_action)
        elif app_action == "app_finished":
            self.app_screen.close()
            self.home_screen._cached_items = None
        elif app_action == "app_close_cancelled":
            self._exit_after_app = False
        for identity, result, error in self.app_downloads.take_results():
            if result:
                try:
                    self._apply_app_download(identity)
                except (OSError, ValueError):
                    self._data_error("app-library", "The app was downloaded, but your library couldn't be saved.")
            elif error:
                item = BY_ID.get(identity, {"title": "App"})
                self.toast.show("download", f"Download cancelled: {item['title']}" if error == "cancelled" else f"{item['title']} couldn't be downloaded. Try again.")
        for identity, error in self.app_downloads.take_removals():
            title = BY_ID[identity]["title"]
            self.toast.show("download", f"Deleted {title}. Saved app data has been kept." if not error
                            else f"{title} was removed, but some files could not be deleted.", 5)
        try:
            self.sessions.update(dt)
        except (OSError, ValueError):
            self._data_error("sessions", "Your play session couldn't be saved.")
        for identity, title, paths in self.artwork_downloads.take_results():
            game = next((game for game in self.game_mgr.games if game.get("id") == identity and game.get("title") == title), None)
            if game and paths:
                try:
                    if self.game_mgr.update_artwork(identity, paths):
                        clear_art_cache()
                        self.home_screen.hero_key = None
                        self.home_screen._cached_items = None
                        self.toast.show("download", f"Artwork ready for {title}.")
                except (OSError, ValueError):
                    self._data_error("artwork", "Game artwork couldn't be saved.")
        if self.state == "boot":
            self._handle_action(self.boot_screen.update(dt))
        elif self.state in ("home", "control_center", "browser"):
            self._handle_action(self.home_screen.update(dt))
            if self.state == "control_center":
                self.cc_screen.update(dt)
            elif self.state == "browser":
                self.file_browser.update(dt)
        elif self.state == "settings":
            self.settings_screen.update(dt)
        elif self.state == "store":
            self.store_app.update(dt)
        elif self.state == "accounts":
            self.account_screen.update(dt)
        elif self.state == "trophies":
            self.trophy_screen.update(dt)
        self.toast.update(dt)

    def _render_rest(self):
        ui = UILayout(self.width, self.height)
        self.screen.blit(ambient_wallpaper(self.width, self.height), (0, 0))
        dim = create_alpha_surface(self.width, self.height)
        dim.fill((2, 3, 5, 175))
        self.screen.blit(dim, (0, 0))
        mark = launcher_mark(ui.px(123))
        self.screen.blit(mark, mark.get_rect(center=ui.point(960, 426)))
        ui.text(self.screen, "Rest Mode", 960, 577, 44, (231, 221, 199), anchor="midtop", weight="light")
        ui.text(self.screen, "Press any button to return to your console.", 960, 665, 24, (172, 178, 190), anchor="midtop")

    def render(self):
        covered = self.state == "app" and self.app_screen.native_visible
        key = (self.app_screen.host.window, self.width, self.height) if covered else None
        if covered and self._native_render_key == key:
            return False
        if self.state == "boot":
            self.boot_screen.render(self.screen)
        elif self.state == "home":
            self.home_screen.render(self.screen)
        elif self.state == "control_center":
            if self.cc_screen.background is None:
                self.home_screen.render(self.screen)
            self.cc_screen.render(self.screen)
        elif self.state == "browser":
            if self.file_browser.background is None:
                self.home_screen.render(self.screen)
            self.file_browser.render(self.screen)
        elif self.state == "settings":
            self.settings_screen.render(self.screen)
        elif self.state == "store":
            self.store_app.render(self.screen)
        elif self.state == "rest":
            self._render_rest()
        elif self.state == "accounts":
            self.account_screen.render(self.screen)
        elif self.state == "trophies":
            self.trophy_screen.render(self.screen)
        elif self.state == "app":
            self.app_screen.render(self.screen)
        if not covered:
            self.toast.render(self.screen, self.width)
        pygame.display.flip()
        self._native_render_key = key
        return True

    def run(self):
        try:
            while self.running:
                self.handle_events()
                self.update()
                self.render()
                self.clock.tick(FPS)
        finally:
            self.close()
            pygame.quit()

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.artwork_downloads.close()
        self.app_downloads.close()
        self.app_screen.close()
        try:
            self.sessions.close()
        except (OSError, ValueError):
            self._data_error("sessions", "Your play session couldn't be saved.")
        self._save_preferences()
        clear_renderer_cache()
        clear_art_cache()


def start():
    if not sys.platform.startswith("linux"):
        raise SystemExit(f"{APP_NAME} currently runs on Linux only.")
    import argparse
    parser = argparse.ArgumentParser(description="Start your console.")
    parser.add_argument("--windowed", "-w", action="store_true")
    parser.add_argument("--skip-boot", action="store_true")
    parser.add_argument("--self-check", type=Path, help="Write an isolated release smoke-check report")
    parser.add_argument("--check-app", choices=sorted(BY_ID), help="Include real app-window hosting in the self-check")
    parser.add_argument("--check-apps-dir", type=Path, help="Existing isolated app downloads for the self-check")
    parser.add_argument("--check-timeout", type=int, default=180, help="App-hosting check timeout in seconds")
    parser.add_argument("--check-settle", type=int, default=4, help="Wait for vendor first-run setup before checking content")
    parser.add_argument("--check-game-fixture", type=Path, help="Include a compiled, isolated native test game in the self-check")
    args = parser.parse_args()
    if args.self_check:
        from release_check import run
        raise SystemExit(0 if run(args.self_check, args.check_app, args.check_apps_dir,
                                 args.check_timeout, args.check_settle, args.check_game_fixture) else 1)
    if args.check_app or args.check_apps_dir or args.check_game_fixture:
        parser.error("Use app-hosting checks with --self-check.")
    PS5Application(windowed=args.windowed, skip_boot=args.skip_boot).run()


if __name__ == "__main__":
    start()
