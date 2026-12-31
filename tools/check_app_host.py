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
    sys._MEIPASS = str(ROOT)
os.environ.setdefault("SDL_VIDEODRIVER", "x11")

import pygame
from app_downloads import AppDownloads
from app_screen import AppScreen
from app_host import configure_display, launch_app
from art import clear_art_cache
from renderer import clear_renderer_cache
from tools.check_host_cleanup import owned_survivors
from tools.check_host_lifecycle import click_content, key
from tools.render_preview import SilentSound
from x11_capture import capture, window_surface


def make_media(output):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise OSError("The VLC playback check requires ffmpeg for its isolated test clip.")
    path = output / "playback-fixture.avi"
    subprocess.run([ffmpeg, "-nostdin", "-hide_banner", "-loglevel", "error", "-n",
                    "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=15:duration=90",
                    "-c:v", "mpeg4", "-q:v", "4", str(path)], check=True, timeout=30)
    return path


def check(apps_directory, identity, output, timeout=180, playback=False, settle=4, input_check=False):
    output.mkdir(parents=True, exist_ok=True)
    media = make_media(output) if playback else None
    if playback and identity != "app_vlc":
        raise ValueError("The local playback check is for VLC.")
    configure_display()
    pygame.init()
    surface = pygame.display.set_mode((1280, 720), pygame.RESIZABLE)
    pygame.display.set_caption("Console App Hosting Check")
    downloads = AppDownloads(apps_directory)
    def launcher(path, apps, rect, cancel, arguments, **options):
        extra = ("--loop", "--aout=dummy", "--vout=xcb_x11", str(media)) if media else ()
        return launch_app(path, apps, rect, cancel, (*arguments, *extra), **options)

    view = AppScreen(1280, 720, SilentSound(), downloads, launcher=launcher)
    clock = pygame.time.Clock()
    report = {"ok": False, "app": identity, "platform": "linux", "driver": pygame.display.get_driver(),
              "phase": "idle", "native_modules": bool(os.environ.get("CONSOLE_CHECK_NATIVE_MODULES")),
              "vendor_setup": "Login, subscriptions and console pairing are not completed by this check."}
    actions = []
    process = None

    def tick():
        nonlocal surface
        if view.menu_pressed():
            view.toggle_menu()
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                raise InterruptedError("Hosting check was closed.")
            if event.type in (pygame.VIDEORESIZE, pygame.WINDOWRESIZED, pygame.WINDOWSIZECHANGED):
                surface = pygame.display.get_surface()
                view.resize(*surface.get_size())
            action = view.handle_input(event)
            if action:
                actions.append(action)
                if action == "close_app_view":
                    view.hide()
                elif action == "close_store_app":
                    view.request_close()
        view.update(min(.1, clock.get_time() / 1000))
        view.render(surface)
        pygame.display.flip()
        clock.tick(60)

    def wait(predicate, seconds):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            tick()
            if predicate():
                return True
        return False

    def pixels():
        data = pygame.surfarray.array3d(window_surface(view.host, view.host.window))
        width, height = data.shape[:2]
        return data[width // 5:width * 4 // 5, height // 4:height * 3 // 4].astype("int16")

    def change(first, second):
        return float((abs(first - second).max(axis=2) > 20).mean())

    def native_click(x, y):
        subprocess.run(["xdotool", "mousemove", "--window", str(view.host.parent), str(x), str(y), "click", "1"],
                       check=True, timeout=5)

    def region(rect):
        data = pygame.surfarray.array3d(window_surface(view.host, view.host.window)).astype("int16")
        return data[rect[0]:rect[2], rect[1]:rect[3]]

    def vendor_input():
        if identity == "app_chiaki":
            native_click(574, 451)
            wait(lambda: False, .6)
            before = region((180, 80, 1100, 590))
            native_click(1010, 40)
            wait(lambda: False, .6)
            native_click(574, 480)
            wait(lambda: False, .6)
            native_click(720, 128)
            report["mouse_input"] = change(before, region((180, 80, 1100, 590))) > .01
            field = (550, 100, 945, 153)
        elif identity == "app_discord":
            before = region((280, 380, 696, 426))
            native_click(470, 406)
            wait(lambda: False, .25)
            report["mouse_input"] = change(before, region((280, 380, 696, 426))) > .001
            native_click(470, 314)
            field = (280, 294, 696, 338)
        elif identity == "app_steam":
            before = region((1050, 400, 1140, 450))
            native_click(1096, 425)
            wait(lambda: False, .3)
            report["mouse_input"] = change(before, region((1050, 400, 1140, 450))) > .01
            native_click(1096, 425)
            native_click(940, 290)
            field = (792, 270, 1131, 310)
        else:
            raise ValueError("Choose Chiaki-ng, Discord or Steam for the non-authenticating input check.")
        capture(view.host, output / "vendor-mouse-input.png")
        before = region(field)
        subprocess.run(["xdotool", "type", "--clearmodifiers", "--delay", "25", "console-check.invalid"],
                       check=True, timeout=5)
        wait(lambda: False, .4)
        typed = region(field)
        report["keyboard_input"] = change(before, typed) > .002
        capture(view.host, output / "vendor-keyboard-input.png")
        key("ctrl+a")
        key("BackSpace")
        wait(lambda: False, .3)
        report["fixture_text_cleared"] = change(typed, region(field)) > .002
        if identity == "app_chiaki":
            key("Escape")
            wait(lambda: False, .3)
        report["input_note"] = "Only non-submitted fixture text; no vendor sign-in or console pairing."
    try:
        if not downloads.package_entry(identity):
            raise ValueError("Download the selected app to the isolated apps folder first.")
        view.open(identity)
        ready = wait(lambda: view.phase in ("running", "error"), timeout)
        report["phase"] = view.phase
        if not ready or view.phase != "running":
            raise OSError(view.error or "The native app did not open a hosted window before the check timeout.")
        process = view.process
        report.update(embedded=view.host.embedded(), parent=view.host.parent, child=view.host.window,
                      pid=process.pid, host_state=process.status(), runtime=str(process.runtime))
        wait(lambda: view.phase != "running", settle)
        if view.phase != "running":
            raise OSError(view.error or "The native app did not remain open.")
        report["screenshot"] = capture(view.host, output / "embedded-app.png")
        content = pixels()
        report["visible_content"] = bool(content.std() > 8 and (content.max(axis=2) > 20).mean() > .1)
        report["full_window"] = (view.content_rect() == surface.get_rect()
                                 and window_surface(view.host, view.host.window).get_size() == surface.get_size())
        if input_check:
            vendor_input()
        if media:
            first = pixels()
            wait(lambda: False, .8)
            playing = change(first, pixels())
            click_content(view.host, view.content_rect())
            wait(lambda: False, .25)
            key("space")
            wait(lambda: False, .5)
            first = pixels()
            wait(lambda: False, .8)
            paused = change(first, pixels())
            capture(view.host, output / "paused-app.png")
            key("space")
            wait(lambda: False, .5)
            first = pixels()
            wait(lambda: False, .8)
            resumed = change(first, pixels())
            report.update(playback=playing > .01, keyboard_pause_resume=paused < .005 and resumed > .01,
                          frame_changes={"playing": playing, "paused": paused, "resumed": resumed})
            key("space")
            wait(lambda: False, .5)
            before = pygame.surfarray.array3d(window_surface(view.host, view.host.window)).astype("int16")
            rect = view.content_rect()
            subprocess.run(["xdotool", "mousemove", "--window", str(view.host.parent), str(rect.x + 18),
                            str(rect.y + 12), "click", "1"], check=True, timeout=5)
            wait(lambda: False, .5)
            after = pygame.surfarray.array3d(window_surface(view.host, view.host.window)).astype("int16")
            report["mouse_menu"] = change(before, after) > .001
            capture(view.host, output / "mouse-menu.png")
            key("Escape")
        key("ctrl+Escape")
        opened = wait(lambda: view.menu_open and view.menu_elapsed >= .2, 4)
        report["quick_menu"] = bool(opened and not view.host.shown and view.process is process and view.host.embedded())
        report["quick_menu_snapshot"] = view.menu_background is not None
        report["quick_menu_screenshot"] = capture(view.host, output / "quick-menu.png")
        key("Escape")
        report["quick_menu_resume"] = bool(wait(lambda: not view.menu_open and view.host.shown, 4) and view.process is process)
        key("ctrl+Escape")
        wait(lambda: view.menu_open and view.menu_elapsed >= .2, 4)
        key("Down")
        key("Return")
        report["menu_home"] = bool(wait(lambda: not view.visible, 4) and "close_app_view" in actions
                                   and view.process is process and process.poll() is None)
        view.open(identity)
        wait(lambda: view.phase == "running", 5)
        report["resumed"] = view.phase == "running" and view.host.embedded() and view.process.pid == process.pid
        key("ctrl+Escape")
        wait(lambda: view.menu_open and view.menu_elapsed >= .2, 4)
        close_rect = next(rect for rect, action in view._hitboxes if action == 2)
        native_click(*close_rect.center)
        wait(lambda: "close_store_app" in actions, 4)
        report["close_requested"] = "close_store_app" in actions
        report["normal_close"] = wait(lambda: process.poll() is not None, 15)
        report["payload_preserved"] = downloads.verify(identity) is not None
        required = ("embedded", "resumed", "visible_content", "screenshot", "payload_preserved", "full_window",
                    "quick_menu", "quick_menu_snapshot", "quick_menu_screenshot", "quick_menu_resume", "menu_home",
                    "close_requested", "normal_close")
        if input_check:
            required += ("mouse_input", "keyboard_input", "fixture_text_cleared")
        if media:
            required += ("playback", "keyboard_pause_resume", "mouse_menu")
        report["ok"] = all(report.get(name, False) for name in required)
    except Exception as error:
        report["error"] = str(error)
    finally:
        process = view.process or process
        view.close()
        if process:
            report["cleaned_up"] = wait(lambda: process.poll() is not None and not owned_survivors(process, output / "unused.json"), 15)
            temporary = process.status().get("tmpdir")
            report["short_temporary_path"] = bool(temporary and len(os.fsencode(temporary)) < 50)
            report["temporary_cleaned_up"] = bool(temporary and not Path(temporary).exists())
            report["ok"] = report["ok"] and report["cleaned_up"] and report["short_temporary_path"] and report["temporary_cleaned_up"]
        downloads.close()
        clear_renderer_cache()
        clear_art_cache()
        pygame.quit()
        (output / "hosting-check.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2), flush=True)
    return report["ok"]


def main():
    parser = argparse.ArgumentParser(description="Check the Linux app host.")
    parser.add_argument("--apps-dir", type=Path, required=True)
    parser.add_argument("--app", default="app_vlc")
    parser.add_argument("--output", type=Path, default=ROOT / ".work/ps5-app-host-check")
    parser.add_argument("--timeout", type=int, default=180)
    parser.add_argument("--settle", type=int, default=4, help="Keep the native app open for first-run setup before capturing")
    parser.add_argument("--playback", action="store_true", help="Verify VLC playing a local moving clip and accepting input")
    parser.add_argument("--input", action="store_true", help="Check genuine Chiaki-ng/Discord/Steam mouse and keyboard input without signing in")
    args = parser.parse_args()
    raise SystemExit(0 if check(args.apps_dir.resolve(), args.app, args.output.resolve(), args.timeout,
                               args.playback, args.settle, args.input) else 1)


if __name__ == "__main__":
    main()
