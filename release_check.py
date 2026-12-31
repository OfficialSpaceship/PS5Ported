from importlib.machinery import EXTENSION_SUFFIXES
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time
import traceback

import pygame

from app_downloads import AppDownloads, file_hash
from app_catalog import BY_ID
from app_host import _host_binaries
from icons import draw_system_icon
from runtime_paths import console_root, packaged, resource_root, state_root
from x11_capture import capture, window_surface


def owned_survivors(process):
    state = process.status()
    pids = {process.pid, state.get("app_pid"), state.get("server_pid")}
    marker = b"CONSOLE_APP_INSTANCE=" + process.desktop.encode("ascii")
    for path in Path("/proc").glob("[0-9]*/environ"):
        try:
            if marker in path.read_bytes().split(b"\0"):
                pids.add(int(path.parent.name))
        except OSError:
            continue
    live = []
    for pid in pids:
        if not isinstance(pid, int) or pid <= 0:
            continue
        try:
            stat = Path(f"/proc/{pid}/stat").read_text()
            if stat[stat.rfind(")") + 2:].split()[0] not in ("Z", "X"):
                live.append(pid)
        except OSError:
            continue
    return sorted(live)


def exercise_ui(app, directory):
    from profiles import ProfileManager
    from trophies import TrophyManager
    rendered = []

    def draw(name, screen):
        screen.render(app.screen)
        pygame.display.flip()
        rendered.append(name)

    setup = app.account_screen
    setup.begin_setup()
    draw("account-welcome", setup)
    setup._name()
    draw("account-keyboard", setup)
    setup.keyboard.active = False
    setup.draft.update(name="Release Check", player_id="Release_Check", avatar=3)
    setup.view, setup.avatar_index = "avatar", 3
    draw("account-avatar", setup)
    setup._pin()
    draw("account-passcode", setup)
    setup.keyboard.active = False
    player = app.accounts.create("Release Check", "Release_Check", avatar=3, pin="2468")
    app._handle_action({"action": "account_created", "profile": player})
    game_path = directory / "Render Check.py"
    game_path.write_text("pass\n")
    game_path.with_suffix(".trophies.json").write_text(json.dumps({"trophies": [
        {"id": "render", "name": "Ready to Play", "description": "Finish this isolated check.", "grade": "bronze"}]}))
    app._on_game_imported("Render Check", str(game_path))
    game = app.game_mgr.games[0]
    app.trophy_mgr.unlock(player["id"], game["id"], "render")
    draw("home", app.home_screen)
    app.home_screen.open_library()
    draw("library", app.home_screen)
    app.home_screen.library_open = False
    app.home_screen._switch_tab("Media")
    draw("media", app.home_screen)
    app.home_screen._switch_tab("Games")
    setup.open_profile()
    draw("profile", setup)
    setup.open_edit()
    draw("account-settings", setup)
    app.trophy_screen.open(game["id"])
    draw("trophies", app.trophy_screen)
    for category in ("Sound", "Storage", "Users and Accounts", "Game Performance"):
        app.settings_screen.open_category(category)
        draw("settings-" + category, app.settings_screen)
    settings = app.settings_screen
    settings.open_category("Game Performance", game={**game, "cmd": str(directory / "Windows Render Check.exe")})
    draw("game-performance", settings)
    settings._performance_action("wine_profile")
    draw("game-profile-confirmation", settings)
    profile_kept = settings._confirm_performance(False) is None
    app.game_performance.set_option("hud", True)
    app.game_performance.set_option("frame_limit", 90, game)
    from game_performance import GamePerformance
    performance = GamePerformance(app.game_performance.directory)
    perf_saved = bool(profile_kept and performance.options()["hud"]
        and performance.options(game)["frame_limit"] == 90
        and performance.options(game)["wine_profile"] == "existing"
        and not (app.game_performance.directory / "profiles").exists())
    for tab in range(4):
        app.store_app.open_tab(tab)
        draw("store-" + str(tab), app.store_app)
    app.store_app.open_item("app_chiaki")
    draw("store-detail", app.store_app)
    app.app_downloads.states["app_chiaki"] = {"phase": "downloading", "bytes": 1024, "total": 4096}
    draw("store-progress", app.store_app)
    app.app_downloads.states.pop("app_chiaki")
    app.cc_screen.show(app.screen, game)
    draw("control-center", app.cc_screen)
    app.cc_screen.hide()
    app.app_screen.open("app_chiaki")
    app.app_screen.elapsed = .4
    draw("app-launch", app.app_screen)
    app.app_screen.toggle_menu()
    app.app_screen.update(.2)
    draw("app-quick-menu", app.app_screen)
    app.app_screen.resume()
    app.app_screen.close()
    app.app_screen.open_game(game, lambda *args, **kwargs: None)
    app.app_screen.elapsed = .4
    draw("game-launch", app.app_screen)
    app.app_screen.toggle_menu()
    app.app_screen.update(.2)
    draw("game-quick-menu", app.app_screen)
    app.app_screen.close()
    app_path = directory / "Imported App.sh"
    app_path.write_text("#!/bin/sh\nexit 0\n")
    app_original = app_path.read_bytes()
    imported = app.game_mgr.add_game("Imported App Check", str(app_path), entry_type="app")
    home = app.home_screen
    home._cached_items = None
    home._open_context_menu(imported)
    draw("app-options", home)
    home.context_menu_sel = next(index for index, (_, action) in enumerate(home.context_menu_options) if action == "delete_app")
    home._context_action()
    draw("app-delete-confirmation", home)
    home._finish_delete(False)
    cancelled = any(entry.get("id") == imported["id"] for entry in app.game_mgr.games)
    home._open_context_menu(imported)
    home.context_menu_sel = len(home.context_menu_options) - 1
    home._context_action()
    app._handle_action(home._finish_delete(True))
    deletion = bool(cancelled and app_path.read_bytes() == app_original
                    and not any(entry.get("id") == imported["id"] for entry in app.game_mgr.games))
    profiles = ProfileManager(app.data_dir / "accounts.json")
    profiles.sign_in(player["id"], "2468")
    trophies = TrophyManager(app.data_dir / "trophies.json")
    persisted = bool(profiles.active_profile and trophies.game_summary(player["id"], game["id"])["earned"] == 1)
    return rendered, persisted and deletion and perf_saved, player


def _tick(app):
    app.handle_events()
    app.update()
    app.render()
    app.clock.tick(60)


def _wait(app, predicate, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        _tick(app)
        if predicate():
            return True
    return False


def _key(*keys):
    subprocess.run(["xdotool", "key", "--clearmodifiers", *keys], check=True, timeout=5)


def _click(host, x, y):
    subprocess.run(["xdotool", "windowraise", str(host.parent), "mousemove", "--window", str(host.parent),
                    str(x), str(y), "click", "1"], check=True, timeout=5)


def exercise_quick_menu(app, report_path, reopen):
    view, host, process = app.app_screen, app.app_screen.host, app.app_screen.process
    result = {"full_window": view.content_rect() == app.screen.get_rect()
              and window_surface(host, host.window).get_size() == app.screen.get_size()}
    _key("ctrl+Escape")
    opened = _wait(app, lambda: view.menu_open and view.menu_elapsed >= .2, 4)
    result["quick_menu"] = bool(opened and not host.shown and host.embedded() and process.poll() is None)
    result["menu_snapshot"] = view.menu_background is not None
    result["menu_screenshot"] = capture(host, report_path.with_name(report_path.stem + "-quick-menu.png"))
    _key("Escape")
    result["menu_resume"] = bool(_wait(app, lambda: not view.menu_open and host.shown, 4)
                                 and view.process is process)
    _key("ctrl+Escape")
    if not _wait(app, lambda: view.menu_open, 4):
        return result
    _key("Down", "Return")
    result["menu_home"] = bool(_wait(app, lambda: app.state == "home", 4)
                              and not host.shown and view.process is process and process.poll() is None)
    reopen()
    result["home_resume"] = bool(_wait(app, lambda: view.phase == "running" and host.shown, 6)
                                and view.process is process and host.embedded())
    return result


def exercise_game(app, fixture, directory, report_path, player, timeout):
    folder = directory / "Original Game Folder With Spaces"
    folder.mkdir()
    script, state_path = folder / "Run This Game.sh", folder / "fixture-state.json"
    script.write_text("#!/bin/sh\nexec " + " ".join(shlex.quote(str(part)) for part in
                      (fixture, state_path, "--game", "--confirm-close", "1200")) + "\n")
    script.with_suffix(".trophies.json").write_text(json.dumps({"trophies": [
        {"id": "begin", "name": "Ready to Play", "grade": "bronze"},
        {"id": "mouse", "name": "Hit the Target", "grade": "silver"},
        {"id": "keyboard", "name": "Move Your Player", "grade": "gold"},
        {"id": "platinum", "name": "Game Check Complete", "grade": "platinum"}]}))
    save_path = folder / "Original Save.json"
    save_path.write_text('{"progress":"preserve this original save"}\n')
    original = {path: file_hash(path) for path in (script, script.with_suffix(".trophies.json"), save_path)}
    old_env = {name: os.environ.get(name, "") for name in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "WINEPREFIX")}
    app._on_game_imported("Native Target Game Check", str(script))
    game = app.game_mgr.games[0]
    app._launch_game(game)
    view = app.app_screen
    result = {"ok": False, "kind": "game", "id": game["id"]}

    def state():
        try:
            return json.loads(state_path.read_text())
        except (OSError, ValueError):
            return {}

    early = _wait(app, lambda: bool(state().get("pid")), 15)
    result["early_events_wait_for_host"] = bool(early and view.phase == "launching"
        and app.trophy_mgr.summary(player["id"])["total"] == 1
        and any(app.sessions.events_dir.glob("*.json")))
    if not _wait(app, lambda: view.phase in ("running", "error"), timeout) or view.phase != "running":
        result["error"] = view.error or "The test game did not open a native window"
        return result, view.process
    host, process = view.host, view.process
    result.update(embedded=host.embedded(), pid=process.pid, runtime=str(process.runtime),
                  display_backend=process.status().get("display_backend"),
                  gpu_fallback=process.status().get("gpu_fallback"),
                  original_working_directory=state().get("cwd") == str(folder),
                  profiles_preserved=all(state().get(name) == value for name, value in old_env.items()),
                  parent_appimage_not_inherited=not state().get("APPIMAGE") and not state().get("APPDIR"))
    _wait(app, lambda: app.trophy_mgr.game_summary(player["id"], game["id"])["earned"] >= 1, 3)
    second = app.accounts.create("Other Game Check", "Other_Game_Check")
    app._handle_action({"action": "account_created", "profile": second})
    app._launch_game(game)
    _wait(app, lambda: view.phase == "running" and host.shown, 6)
    initial_x = state().get("player_x")
    _click(host, *view.content_rect().center)
    _key("Right")
    _wait(app, lambda: state().get("keys", 0) > 0 and state().get("clicks", 0) > 0, 4)
    result.update(mouse_input=state().get("clicks", 0) > 0,
                  keyboard_gameplay=state().get("player_x", 0) > initial_x,
                  screenshot=capture(host, report_path.with_name(report_path.stem + "-game.png")))
    _wait(app, lambda: app.trophy_mgr.game_summary(player["id"], game["id"])["earned"] == 4, 4)
    result["trophies_follow_launching_player"] = bool(
        app.trophy_mgr.game_summary(player["id"], game["id"])["earned"] == 4
        and app.trophy_mgr.game_summary(second["id"], game["id"])["earned"] == 0)
    result.update(exercise_quick_menu(app, report_path, lambda: app._launch_game(game)))
    subprocess.run(["xdotool", "windowsize", str(host.parent), "1536", "864"], check=True, timeout=5)
    result["resize_full_window"] = bool(_wait(app, lambda: (state().get("width"), state().get("height")) == (1536, 864), 5)
        and view.content_rect() == app.screen.get_rect() and view.process is process)
    _key("ctrl+alt+Home")
    result["legacy_home"] = bool(_wait(app, lambda: app.state == "home", 4) and view.process is process)
    app._launch_game(game)
    _wait(app, lambda: view.phase == "running" and host.shown, 6)
    _key("ctrl+Escape")
    _wait(app, lambda: view.menu_open, 4)
    _key("Down", "Down", "Return")
    result["menu_close_confirmation"] = bool(_wait(app, lambda: state().get("dialog"), 4)
        and view.phase == "closing" and host.shown and host.embedded())
    capture(host, report_path.with_name(report_path.stem + "-game-close.png"))
    _key("Escape")
    result["close_cancelled"] = bool(_wait(app, lambda: view.phase == "running" and state().get("cancelled") == 1, 4))
    app._request_exit()
    result["interface_exit_waits"] = bool(_wait(app, lambda: state().get("dialog") and host.shown, 5)
                                          and app.running and app._exit_after_app and host.embedded())
    _key("Escape")
    result["interface_exit_can_cancel"] = bool(_wait(app, lambda: view.phase == "running" and state().get("cancelled") == 2, 4)
                                               and app.running and not app._exit_after_app)
    view.request_close()
    _wait(app, lambda: state().get("dialog"), 4)
    _key("c")
    result["normal_close"] = bool(_wait(app, lambda: process.poll() is not None and app.state == "home", 12)
                                  and state().get("confirmed"))
    result["original_files_preserved"] = all(file_hash(path) == digest for path, digest in original.items())
    temporary = state().get("tmpdir")
    result["short_temporary_path"] = bool(temporary and len(os.fsencode(temporary)) < 50)
    result["temporary_cleaned_up"] = bool(temporary and not Path(temporary).exists())
    result["ok"] = all(value for name, value in result.items() if name not in
                       ("ok", "kind", "id", "pid", "runtime", "display_backend", "gpu_fallback"))
    return result, process


def run(report_path, app_id=None, apps_dir=None, timeout=180, settle=4, game_fixture=None):
    from main import PS5Application
    report_path = Path(report_path)
    report = {"ok": False, "packaged": packaged(), "state_root": str(state_root()),
             "console_root": str(console_root()), "resource_root": str(resource_root()), "isolated": True}
    report["default_apps_dir"] = str(console_root() / "apps")
    report_path.parent.mkdir(parents=True, exist_ok=True)
    app, process = None, None
    try:
        names = ("main", "account_screen", "app_screen", "app_host", "app_downloads", "store",
                 "game_manager", "game_sessions", "game_performance", "wine_runtime", "settings_screen",
                 "runtime_paths", "profiles", "trophies", "renderer", "x11_capture", "sound")
        report["native_modules"] = {name: str(getattr(sys.modules.get(name), "__file__", "")).endswith(tuple(EXTENSION_SUFFIXES))
                                    for name in names}
        try:
            report["native_host"] = all(path.is_file() for path in _host_binaries())
        except OSError:
            report["native_host"] = False
        with tempfile.TemporaryDirectory(prefix="console-release-check-") as temporary:
            app = PS5Application(windowed=True, library_path=Path(temporary) / "games.json", artwork_enabled=False)
            report["apps_directory"] = str(app.app_downloads.directory)
            for _ in range(480):
                app.handle_events()
                app.update()
                app.render()
                app.clock.tick(60)
                if app.state == "accounts":
                    break
            mark = pygame.Surface((48, 48), pygame.SRCALPHA)
            draw_system_icon(mark, "store", mark.get_rect())
            report.update(video_driver=pygame.display.get_driver(), mixer=pygame.mixer.get_init(),
                          store_icon=bool(mark.get_bounding_rect()),
                          store_apps=list(BY_ID), state=app.state)
            report["ok"] = bool(app.state == "accounts" and not app.accounts.profiles
                                 and not app.game_mgr.games and report["store_icon"])
            if packaged():
                report["ok"] = report["ok"] and report["native_host"] and all(report["native_modules"].values())
            rendered, persisted, player = exercise_ui(app, Path(temporary))
            report.update(rendered=rendered, saves_persisted=persisted)
            report["ok"] = report["ok"] and persisted
            app.store_app.render(app.screen)
            pygame.display.flip()
            if game_fixture:
                if app_id or not Path(game_fixture).is_file():
                    raise ValueError("Choose a compiled isolated game fixture, separately from app checks.")
                report["hosting"], process = exercise_game(app, Path(game_fixture).resolve(), Path(temporary), report_path, player, timeout)
                report["ok"] = report["ok"] and report["hosting"]["ok"]
            elif app_id:
                if app_id not in BY_ID or apps_dir is None:
                    raise ValueError("Choose a catalogue app and an isolated apps directory.")
                app.app_downloads.close()
                app.app_downloads = AppDownloads(apps_dir)
                app.app_screen.downloads = app.app_downloads
                app.store_app.downloads = app.app_downloads
                if not app.app_downloads.package_entry(app_id):
                    raise ValueError("The selected app hasn't been downloaded to that directory.")
                app._handle_action({"action": "account_created", "profile": player})
                app._open_store_app(app_id)
                deadline, ready_since = time.monotonic() + timeout, None
                hosting = {"ok": False, "id": app_id}
                report["hosting"] = hosting
                while time.monotonic() < deadline:
                    app.handle_events()
                    app.update()
                    app.render()
                    app.clock.tick(60)
                    if app.app_screen.process is not None:
                        process = app.app_screen.process
                    if app.app_screen.phase == "error":
                        hosting["error"] = app.app_screen.error
                        break
                    if app.app_screen.phase == "running":
                        ready_since = ready_since or time.monotonic()
                        if time.monotonic() - ready_since < settle:
                            continue
                        host, process = app.app_screen.host, app.app_screen.process
                        hosting.update(embedded=host.embedded(), parent=host.parent, child=host.window)
                        try:
                            hosting["screenshot"] = capture(host, report_path.with_suffix(".png"))
                            pixels = pygame.surfarray.array3d(window_surface(host, host.window))
                            hosting["visible_content"] = bool(pixels.std() > 8 and (pixels.max(axis=2) > 20).mean() > .1)
                        except (OSError, ImportError):
                            hosting["screenshot"] = hosting["visible_content"] = False
                        hosting.update(exercise_quick_menu(app, report_path, lambda: app._open_store_app(app_id)))
                        _key("ctrl+Escape")
                        _wait(app, lambda: app.app_screen.menu_open, 4)
                        _key("Down", "Down", "Return")
                        _wait(app, lambda: app.app_screen.phase == "closing" or process.poll() is not None, 4)
                        hosting["menu_close_requested"] = app.app_screen.phase == "closing" or process.poll() is not None
                        close_by = time.monotonic() + 15
                        while time.monotonic() < close_by and process.poll() is None:
                            app.handle_events()
                            app.update()
                            app.render()
                            app.clock.tick(60)
                        hosting["normal_close"] = process.poll() is not None
                        hosting["payload_preserved"] = app.app_downloads.verify(app_id) is not None
                        temporary = process.status().get("tmpdir")
                        hosting["temporary_cleaned_up"] = bool(temporary and not Path(temporary).exists())
                        required = ("embedded", "screenshot", "visible_content", "payload_preserved", "full_window", "quick_menu",
                                    "menu_snapshot", "menu_screenshot", "menu_resume", "menu_home", "home_resume",
                                    "menu_close_requested", "normal_close", "temporary_cleaned_up")
                        hosting["ok"] = all(hosting.get(name, False) for name in required)
                        break
                report["ok"] = report["ok"] and hosting["ok"]
            app.close()
            app = None
    except Exception as error:
        report["ok"] = False
        report["error"] = str(error)
        report["traceback"] = traceback.format_exc()
    finally:
        if app is not None:
            process = app.app_screen.process or process
            app.close()
        if process is not None:
            hosting = report.setdefault("hosting", {"ok": False, "id": app_id})
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and (process.poll() is None or owned_survivors(process)):
                pygame.event.pump()
                pygame.time.wait(30)
            hosting["cleaned_up"] = process.poll() is not None and not owned_survivors(process)
            hosting["ok"] = hosting["ok"] and hosting["cleaned_up"]
            report["ok"] = report["ok"] and hosting["ok"]
        pygame.quit()
        report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return report["ok"]
