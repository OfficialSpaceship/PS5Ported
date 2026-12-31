#!/usr/bin/env python3
import argparse
import os
import struct
import sys
import zlib
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pygame
from account_screen import AccountScreen
from app_downloads import AppDownloads
from app_screen import AppScreen
from boot import ColdBootSequence
from file_browser import DiskFileBrowser
from profiles import ProfileManager
from screens import ControlCenterScreen, HomeScreen, NotificationToast
from settings_screen import RealSettingsScreen
from store import AppStore
from trophies import TrophyManager
from trophy_screen import TrophyScreen


class SilentSound:
    enabled = True
    available = True
    volume = .75

    def __getattr__(self, name):
        return lambda *args, **kwargs: None


def save_png(surface, path):
    width, height = surface.get_size()
    data = pygame.image.tobytes(surface, "RGB")

    def chunk(name, payload):
        return struct.pack("!I", len(payload)) + name + payload + struct.pack("!I", zlib.crc32(name + payload) & 0xffffffff)

    scanlines = b"".join(b"\0" + data[y * width * 3:(y + 1) * width * 3] for y in range(height))
    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack("!2I5B", width, height, 8, 2, 0, 0, 0))
    Path(path).write_bytes(png + chunk(b"IDAT", zlib.compress(scanlines)) + chunk(b"IEND", b""))


def main():
    parser = argparse.ArgumentParser(description="Render screenshots of PS5Ported.")
    parser.add_argument("--output", type=Path, default=ROOT / ".work/ps5-ui-preview")
    parser.add_argument("--width", type=int, default=1920)
    parser.add_argument("--height", type=int, default=1080)
    args = parser.parse_args()
    if not 640 <= args.width <= 3840 or not 360 <= args.height <= 2160:
        parser.error("Choose a size between 640 × 360 and 3840 × 2160.")
    args.output.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
    os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
    pygame.init()
    surface = pygame.display.set_mode((args.width, args.height))
    sound = SilentSound()
    try:
        with TemporaryDirectory(prefix="ps5-preview-data-") as temporary:
            directory = Path(temporary)
            accounts = ProfileManager(directory / "accounts.json")
            trophies = TrophyManager(directory / "trophies.json")
            games = [
                {"id": "signal_fire", "title": "Signal Fire", "type": "game", "cmd": None, "color": (116, 70, 59)},
                {"id": "north_line", "title": "North Line", "type": "game", "cmd": None, "color": (63, 123, 150)},
                {"id": "drift_station", "title": "Drift Station", "type": "game", "cmd": None, "color": (81, 68, 137)},
            ]
            library = SimpleNamespace(games=games)
            toast = NotificationToast()
            home = HomeScreen(args.width, args.height, sound, library, toast, accounts, trophies)
            setup = AccountScreen(args.width, args.height, sound, accounts, trophies, library)
            trophy_screen = TrophyScreen(args.width, args.height, sound, accounts, trophies, library)

            def capture(name, screen, frames=35):
                for _ in range(frames):
                    screen.update(1 / 60)
                screen.render(surface)
                save_png(surface, args.output / (name + ".png"))

            setup.begin_setup()
            capture("account-welcome", setup)
            setup._name()
            capture("account-name", setup)
            setup.keyboard.active = False
            setup.draft.update(name="Alex", player_id="Alex_01", avatar=3)
            setup.view, setup.avatar_index = "avatar", 3
            capture("account-avatar", setup)
            setup._pin()
            capture("account-passcode", setup)
            setup.keyboard.active = False
            setup.view = "complete"
            capture("account-ready", setup)
            if accounts.profiles:
                accounts.active_id = accounts.last_user or accounts.profiles[0]["id"]
            elif not accounts.load_error:
                accounts.create("Alex", "Alex_01", avatar=3)
            setup.open_select()
            capture("account-select", setup)
            setup.open_profile()
            capture("profile", setup)
            setup.open_edit()
            capture("account-settings", setup)
            capture("welcome", home)
            capture("trophies", trophy_screen)
            i = next(i for i, item in enumerate(home._get_items()) if item["id"] == "signal_fire")
            home._select(i)
            if home.selected_item().get("type") == "game":
                home.focus, home.target_depth = "activities", 1
                capture("activities", home)
            home.focus, home.target_depth = "ribbon", 0
            capture("game", home)
            cc = ControlCenterScreen(args.width, args.height, sound, toast, accounts)
            cc.show(surface, home.selected_item())
            capture("control-center", cc)
            cc.selected_tile, cc.popover = 10, "Power"
            capture("power", cc)
            app = SimpleNamespace(home_screen=home, accounts=accounts, game_mgr=library, windowed=True)
            settings = RealSettingsScreen(args.width, args.height, sound, app)
            for category, name in (("Sound", "settings"), ("Storage", "storage"), ("Users and Accounts", "users-settings")):
                settings.open_category(category)
                capture(name, settings)
            downloads = AppDownloads(directory / "apps")
            store = AppStore(args.width, args.height, sound, library, downloads=downloads)
            capture("store", store)
            for i, tab in enumerate(("featured", "streaming", "launchers", "media")):
                store.open_tab(i)
                capture("store-" + tab, store, frames=0)
            store.open_tab()
            store.view_state = "detail"
            capture("store-detail", store)
            identity = store._get_current_catalog()[0]["id"]
            downloads.states[identity] = {"phase": "downloading", "bytes": 24 * 1024 ** 2, "total": 60 * 1024 ** 2}
            capture("store-download", store)
            app_view = AppScreen(args.width, args.height, sound, downloads)
            app_view.open(identity)
            app_view.elapsed = .4
            app_view.render(surface)
            save_png(surface, args.output / "app-launch.png")
            app_view.close()
            downloads.close()
            home.render(surface)
            browser = DiskFileBrowser(args.width, args.height, sound)
            browser.open(surface)
            capture("importer", browser)
            browser.keyboard.open("Name your game", "Enter the full game name to find its artwork.",
                                  placeholder="Game name", validator=browser._validate_title, button="Add Game")
            capture("game-name", browser)
            home.open_library()
            capture("library", home)
            home.library_open = False
            home._switch_tab("Media")
            capture("media", home)
            boot = ColdBootSequence(args.width, args.height, sound, "Welcome to PS5Ported.")
            boot.elapsed = 1.8
            capture("boot", boot, frames=0)
    finally:
        from renderer import clear_renderer_cache
        clear_renderer_cache()
        pygame.quit()
    print(f"Previews saved to {args.output}")


if __name__ == "__main__":
    main()
