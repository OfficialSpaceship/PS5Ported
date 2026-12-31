#!/usr/bin/env python3
import argparse
import ctypes
import ctypes.util
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app_downloads import file_hash
from x11_capture import capture, window_surface


def check(output):
    if not os.environ.get("DISPLAY") or not os.environ.get("PS5_CHECK_DISPLAY"):
        raise ValueError("Run this check through tools/run_x11_check.py on its private display.")
    output.mkdir(parents=True, exist_ok=True)
    metadata = json.loads((ROOT / "dist/linux/BUILD.json").read_text())
    binary = ROOT / "dist/linux/ConsoleUI"
    if binary.is_symlink() or file_hash(binary) != metadata["sha256"]:
        raise ValueError("The native executable does not match its verified build.")
    report = {"ok": False, "artifact": str(binary), "isolated": True, "launches": []}
    x = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
    x.XOpenDisplay.argtypes, x.XOpenDisplay.restype = [ctypes.c_char_p], ctypes.c_void_p
    x.XCloseDisplay.argtypes = [ctypes.c_void_p]
    x.XDefaultRootWindow.argtypes, x.XDefaultRootWindow.restype = [ctypes.c_void_p], ctypes.c_ulong
    x.XQueryTree.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong),
                            ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.POINTER(ctypes.c_ulong)),
                            ctypes.POINTER(ctypes.c_uint)]
    x.XInternAtom.argtypes, x.XInternAtom.restype = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int], ctypes.c_ulong
    x.XGetWindowProperty.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_ulong, ctypes.c_long, ctypes.c_long,
                                    ctypes.c_int, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong),
                                    ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_ulong),
                                    ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_void_p)]
    x.XFree.argtypes = [ctypes.c_void_p]
    connection = x.XOpenDisplay(None)
    if not connection:
        raise OSError("The private check display could not be opened.")
    process, log = None, None

    def console_windows():
        root, parent, count = ctypes.c_ulong(), ctypes.c_ulong(), ctypes.c_uint()
        children = ctypes.POINTER(ctypes.c_ulong)()
        x.XQueryTree(connection, x.XDefaultRootWindow(connection), ctypes.byref(root), ctypes.byref(parent),
                     ctypes.byref(children), ctypes.byref(count))
        windows = [children[index] for index in range(count.value)] if children else []
        if children:
            x.XFree(children)
        atom = x.XInternAtom(connection, b"_NET_WM_NAME", 1)
        if not atom:
            return []
        matches = []
        for window in windows:
            kind, length, remaining = ctypes.c_ulong(), ctypes.c_ulong(), ctypes.c_ulong()
            format = ctypes.c_int()
            value = ctypes.c_void_p()
            status = x.XGetWindowProperty(connection, window, atom, 0, 64, 0, 0, ctypes.byref(kind),
                                          ctypes.byref(format), ctypes.byref(length), ctypes.byref(remaining),
                                          ctypes.byref(value))
            if status == 0 and value and format.value == 8 and ctypes.string_at(value, length.value) == b"PS5Ported":
                matches.append(window)
            if value:
                x.XFree(value)
        return matches

    def key(*names):
        subprocess.run(["xdotool", "key", "--clearmodifiers", "--delay", "80", *names], check=True, timeout=10)
        time.sleep(.2)

    def type_text(text):
        subprocess.run(["xdotool", "type", "--clearmodifiers", "--delay", "35", text], check=True, timeout=10)
        time.sleep(.2)

    def wait(predicate, seconds=8):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if process is not None and process.poll() is not None:
                raise OSError("The release closed during its startup check.")
            if predicate():
                return True
            time.sleep(.08)
        return False

    def stop():
        nonlocal process, log
        key("ctrl+q")
        result = process.wait(timeout=15)
        process = None
        log.close()
        log = None
        if result != 0:
            raise OSError(f"The release closed with status {result}.")

    try:
        with tempfile.TemporaryDirectory(prefix="console-release-startup-") as temporary:
            temporary = Path(temporary)
            state, console = temporary / "State With Spaces", temporary / "Console With Spaces"
            state.mkdir()
            original_game = temporary / "Original Game.sh"
            original_game.write_text("#!/bin/sh\nexit 0\n")
            library = state / "games.json"
            library.write_text(json.dumps([{"id": "startup_save_check", "title": "Startup Save Check",
                                           "type": "game", "cmd": str(original_game), "custom": "preserve metadata"}]))
            library_hash, game_hash = file_hash(library), file_hash(original_game)
            environment = dict(os.environ, PS5_STATE_ROOT=str(state), PS5_CONSOLE_ROOT=str(console), CONSOLE_UI_SOURCE="0")

            def start(arguments, name, expected_size):
                nonlocal process, log
                log = (output / (name + ".log")).open("xb")
                process = subprocess.Popen([str(ROOT / "run.sh"), *arguments], cwd=temporary, env=environment,
                                           stdout=log, stderr=subprocess.STDOUT)
                if not wait(console_windows, 60):
                    raise OSError("The release did not open its native console window.")
                window = console_windows()
                if len(window) != 1:
                    raise OSError("The private check did not find exactly one console window.")
                host = SimpleNamespace(x=x, display=connection, parent=window[0])
                subprocess.run(["xdotool", "windowfocus", "--sync", str(window[0])], check=True, timeout=5)
                visible = wait(lambda: window_surface(host).get_size() == expected_size
                               and int(window_surface(host).get_at((expected_size[0] // 2, expected_size[1] // 2))[2]) > 8)
                report["launches"].append({"arguments": arguments, "size": list(window_surface(host).get_size()),
                                           "visible": visible})
                return host

            host = start(["--windowed", "--skip-boot"], "first-run", (1280, 720))
            capture(host, output / "first-run.png")
            key("Return")
            type_text("Packaged Player")
            key("Return")
            key(*(["BackSpace"] * 16))
            type_text("Package_Check")
            key("Return")
            key("Right", "Right", "Right", "Return")
            type_text("2468")
            key("Return")
            type_text("2468")
            key("Return")
            capture(host, output / "account-ready.png")
            key("Return")
            accounts_path = state / "data/accounts.json"

            def account_saved():
                try:
                    return bool(json.loads(accounts_path.read_text()).get("profiles"))
                except (OSError, ValueError):
                    return False

            if not wait(account_saved):
                capture(host, output / "failed-account-input.png")
                raise OSError("Real keyboard setup did not save the isolated player.")
            saved = json.loads(accounts_path.read_text())
            player = saved["profiles"][0]
            report["keyboard_account_setup"] = bool(player["name"] == "Packaged Player"
                and player["player_id"] == "Package_Check" and player["avatar"] == 3)
            report["hashed_passcode"] = bool(player.get("pin_hash") == hashlib.pbkdf2_hmac("sha256", b"2468",
                bytes.fromhex(player["pin_salt"]), 310_000).hex() and "pin" not in player)
            report["first_home_screenshot"] = capture(host, output / "first-home.png")
            stop()
            saved_hashes = {path: file_hash(path) for path in (library, accounts_path, state / "data/trophies.json", state / "data/settings.json")}
            host = start(["--windowed", "--skip-boot"], "saved-player", (1280, 720))
            capture(host, output / "saved-player.png")
            key("Return")
            capture(host, output / "passcode-sign-in.png")
            type_text("2468")
            key("Return")
            report["saved_player_home_screenshot"] = capture(host, output / "saved-player-home.png")
            stop()
            report["saves_persisted_after_restart"] = all(file_hash(path) == digest for path, digest in saved_hashes.items())
            for arguments, name, size in ((["--windowed"], "windowed-boot", (1280, 720)),
                                          ([], "fullscreen-boot", (1920, 1080))):
                host = start(arguments, name, size)
                time.sleep(8)
                report[name + "_screenshot"] = capture(host, output / (name + ".png"))
                stop()
            report["original_files_preserved"] = file_hash(library) == library_hash and file_hash(original_game) == game_hash
            report["all_launch_forms"] = all(launch["visible"] for launch in report["launches"]) and len(report["launches"]) == 4
            report["ok"] = all(report.get(name) for name in ("keyboard_account_setup", "hashed_passcode",
                "first_home_screenshot", "saved_player_home_screenshot", "saves_persisted_after_restart",
                "windowed-boot_screenshot", "fullscreen-boot_screenshot", "original_files_preserved", "all_launch_forms"))
    except Exception as error:
        report["error"] = str(error)
    finally:
        if process is not None and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
        if log is not None:
            log.close()
        x.XCloseDisplay(connection)
        (output / "startup-check.json").write_text(json.dumps(report, indent=2))
    print(json.dumps(report, indent=2), flush=True)
    return report["ok"]


def main():
    parser = argparse.ArgumentParser(description="Check startup and local saves.")
    parser.add_argument("--output", type=Path, default=ROOT / ".work/console-release-startup")
    args = parser.parse_args()
    raise SystemExit(0 if check(args.output.resolve()) else 1)


if __name__ == "__main__":
    main()
