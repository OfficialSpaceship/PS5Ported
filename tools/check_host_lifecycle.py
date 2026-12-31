#!/usr/bin/env python3
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
if os.environ.get("CONSOLE_CHECK_NATIVE_MODULES"):
    sys.path.insert(0, os.environ["CONSOLE_CHECK_NATIVE_MODULES"])
os.environ.setdefault("SDL_VIDEODRIVER", "x11")
if os.environ.get("CONSOLE_CHECK_NATIVE_MODULES"):
    sys._MEIPASS = str(ROOT)

import pygame
from app_downloads import file_hash
from app_screen import AppScreen
from app_host import configure_display, launch_app
from art import clear_art_cache
from x11_capture import capture, window_surface
from renderer import clear_renderer_cache
from tools.render_preview import SilentSound

class FixtureDownloads:
    def __init__(self, directory, executable):
        self.directory, self.executable = directory, executable
        self.manifests = {"app_vlc": {"entry_sha256": file_hash(executable)}}

    def package_entry(self, identity):
        return self.executable

    installed_entry = package_entry


def read_state(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def click_content(host, rect):
    x, y = rect.center
    subprocess.run(["xdotool", "windowraise", str(host.parent), "mousemove", "--window", str(host.parent),
                    str(x), str(y), "click", "1"], check=True, timeout=5)


def key(sequence):
    subprocess.run(["xdotool", "key", "--clearmodifiers", sequence], check=True, timeout=5)


def build_fixture(output):
    compiler = shutil.which("cc") or shutil.which("gcc")
    if not compiler:
        raise OSError("Choose --fixture with an already compiled native host fixture.")
    target = output / "host_fixture"
    subprocess.run([compiler, "-O2", "-s", "-Wall", "-Wextra",
                    str(ROOT / "tools/native/linux_host_fixture.c"), "-o", str(target), "-lX11"], check=True)
    return target


def check(directory, output, executable=None):
    output.mkdir(parents=True, exist_ok=True)
    executable = executable or build_fixture(output)
    state_path = output / "fixture-state.json"
    argument = str(state_path)
    configure_display()
    pygame.init()
    surface = pygame.display.set_mode((1280, 720), pygame.RESIZABLE)
    pygame.display.set_caption(os.environ.get("CONSOLE_CHECK_WINDOW_TITLE", "Console Host Lifecycle Check"))
    downloads = FixtureDownloads(directory, executable)
    view = AppScreen(1280, 720, SilentSound(), downloads,
                     launcher=lambda path, apps, rect, cancel, args, **options:
                         launch_app(path, apps, rect, cancel, (argument, "--confirm-close"), **options))
    clock, stage, since = pygame.time.Clock(), "starting", time.monotonic()
    finished = False
    report = {"ok": False, "driver": pygame.display.get_driver(),
              "native_modules": bool(os.environ.get("CONSOLE_CHECK_NATIVE_MODULES"))}
    deadline = since + 150
    try:
        view.open("app_vlc")
        while time.monotonic() < deadline:
            home = view.home_pressed()
            if view.menu_pressed():
                view.toggle_menu()
            for event in pygame.event.get():
                if event.type == pygame.QUIT:
                    raise InterruptedError("Lifecycle check was closed.")
                if event.type in (pygame.VIDEORESIZE, pygame.WINDOWRESIZED, pygame.WINDOWSIZECHANGED):
                    surface = pygame.display.get_surface()
                    view.resize(*surface.get_size())
            action = view.update(min(.1, clock.get_time() / 1000))
            finished = finished or action == "app_finished"
            view.render(surface)
            pygame.display.flip()
            clock.tick(60)
            now, state = time.monotonic(), read_state(state_path)
            if view.phase == "error":
                raise OSError(view.error)
            if stage == "starting" and view.phase == "running":
                report["embedded"] = view.host.embedded()
                report["full_screen"] = view.content_rect() == surface.get_rect()
                report["pid"] = view.process.pid
                report["native_display"] = view.process.status().get("display")
                report["runtime"] = str(view.process.runtime)
                click_content(view.host, view.content_rect())
                stage, since = "input-focus", now
            elif stage == "input-focus" and now - since > .25:
                key("k")
                stage, since = "input", now
            elif stage == "input" and now - since > 2:
                report["mouse"] = state.get("clicks", 0) > 0
                report["keyboard"] = state.get("keys", 0) > 0
                report["screenshot"] = capture(view.host, output / "live-input.png")
                pixels = pygame.surfarray.array3d(window_surface(view.host, view.host.window))
                report["visible_content"] = float(((pixels[:, :, 0] == 24) & (pixels[:, :, 1] == 75)
                                                   & (pixels[:, :, 2] == 115)).mean()) > .5
                stage, since = "capture-input" if os.environ.get("CONSOLE_CHECK_CAPTURE_BRIDGE") else "menu-start", now
                if stage == "capture-input":
                    (output / "capture-request.json").write_text(json.dumps({"stage": "live-input"}))
            elif stage == "capture-input" and ((output / "capture-done-live-input").is_file() or now - since > 8):
                stage = "menu-start"
            elif stage == "menu-start":
                key("ctrl+Escape")
                stage, since = "quick-menu", now
            elif stage == "quick-menu" and now - since > .6:
                report["quick_menu"] = bool(view.menu_open and not view.host.shown and view.host.embedded()
                                            and view.process.pid == report["pid"])
                report["quick_menu_snapshot"] = view.menu_background is not None
                capture(view.host, output / "quick-menu.png")
                view.handle_input(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_ESCAPE, mod=0))
                stage, since = "menu-resume", now
            elif stage == "menu-resume" and now - since > .5:
                report["quick_menu_resume"] = not view.menu_open and view.host.shown and view.process.pid == report["pid"]
                stage = "resize-start"
            elif stage == "resize-start":
                subprocess.run(["xdotool", "windowsize", str(view.host.parent), "1440", "810"], check=True, timeout=5)
                stage, since = "resize", now
            elif stage == "resize" and now - since > 2:
                rect = view.content_rect()
                report["resize"] = (state.get("width"), state.get("height")) == rect.size and rect.width > 1232
                report["resized_client"] = [state.get("width"), state.get("height")]
                report["full_screen_after_resize"] = rect == surface.get_rect()
                report["surface_size"] = list(surface.get_size())
                click_content(view.host, rect)
                stage, since = "home-focus", now
            elif stage == "home-focus" and now - since > .25:
                key("ctrl+alt+Home")
                stage, since = "home", now
            elif stage == "home" and (home or now - since > 3):
                report["home_hotkey"] = home
                view.hide()
                view.update(.4)
                view.open("app_vlc")
                view.update(1.2)
                report["resumed"] = view.phase == "running" and view.host.embedded() and view.process.pid == report["pid"]
                report["close_requested"] = view.request_close()
                report["resume_state"] = {"phase": view.phase, "visible": view.visible,
                                          "shown": view.host.shown, "host": view.process.status()}
                stage, since = "confirmation", now
            elif stage == "confirmation" and now - since > 2:
                report["close_confirmation"] = bool(state.get("dialog") and view.host.embedded() and view.phase == "closing")
                report["confirmation_state"] = {"phase": view.phase, "visible": view.visible,
                    "shown": view.host.shown, "fixture": state, "host": view.process.status()}
                capture(view.host, output / "close-confirmation.png")
                stage, since = "capture-confirmation" if os.environ.get("CONSOLE_CHECK_CAPTURE_BRIDGE") else "confirm-close", now
                if stage == "capture-confirmation":
                    (output / "capture-request.json").write_text(json.dumps({"stage": "close-confirmation"}))
            elif stage == "capture-confirmation" and ((output / "capture-done-close-confirmation").is_file() or now - since > 8):
                stage = "confirm-close"
            elif stage == "confirm-close":
                key("Escape")
                stage, since = "cancel-close", now
            elif stage == "cancel-close" and now - since > 1:
                report["close_cancelled"] = bool(state.get("cancelled") == 1 and not state.get("dialog")
                                                and view.phase == "running" and view.host.embedded())
                report["second_close_requested"] = view.request_close()
                stage, since = "second-confirmation", now
            elif stage == "second-confirmation" and now - since > 1:
                click_content(view.host, view.content_rect())
                stage, since = "confirm-focus", now
            elif stage == "confirm-focus" and now - since > .25:
                key("c")
                stage, since = "closed", now
            elif stage == "closed" and (finished or now - since > 5):
                report["normal_close"] = bool(state.get("confirmed") and finished)
                break
        report["ok"] = all(report.get(name, False) for name in
                            ("embedded", "full_screen", "full_screen_after_resize", "visible_content", "mouse", "keyboard", "resize", "home_hotkey", "resumed",
                             "quick_menu", "quick_menu_snapshot", "quick_menu_resume",
                             "close_confirmation", "close_cancelled", "normal_close"))
        temporary = read_state(state_path).get("tmpdir", "")
        report["short_temporary_path"] = bool(temporary and len(os.fsencode(temporary)) < 50)
        report["temporary_cleaned_up"] = bool(temporary and not Path(temporary).exists())
        report["ok"] = report["ok"] and report["short_temporary_path"] and report["temporary_cleaned_up"]
    except Exception as error:
        report["error"] = str(error)
    finally:
        view.close()
        clear_renderer_cache()
        clear_art_cache()
        pygame.quit()
        (output / "lifecycle-check.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2), flush=True)
    return report["ok"]


def main():
    parser = argparse.ArgumentParser(description="Check hosted app startup and shutdown.")
    parser.add_argument("--apps-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=ROOT / ".work/ps5-host-lifecycle")
    parser.add_argument("--fixture", type=Path)
    args = parser.parse_args()
    raise SystemExit(0 if check(args.apps_dir.resolve(), args.output.resolve(),
                               args.fixture.resolve() if args.fixture else None) else 1)


if __name__ == "__main__":
    main()
