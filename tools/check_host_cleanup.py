#!/usr/bin/env python3
import argparse
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
if os.environ.get("CONSOLE_CHECK_NATIVE_MODULES"):
    sys.path.insert(0, os.environ["CONSOLE_CHECK_NATIVE_MODULES"])
os.environ.setdefault("SDL_VIDEODRIVER", "x11")
if os.environ.get("CONSOLE_CHECK_NATIVE_MODULES"):
    sys._MEIPASS = str(ROOT)

import pygame
from app_screen import AppScreen
from app_host import _host_binaries, configure_display, create_host, launch_app
from art import clear_art_cache
from renderer import clear_renderer_cache
from tools.check_host_lifecycle import FixtureDownloads, build_fixture, read_state
from tools.render_preview import SilentSound


class RejectEmbedding:
    def __init__(self):
        self.host = create_host()

    def __getattr__(self, name):
        return getattr(self.host, name)

    def embedded(self):
        return False


def process_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        text = Path(f"/proc/{pid}/stat").read_text()
        return text[text.rfind(")") + 2:].split()[0] not in ("Z", "X")
    except OSError:
        return False


def owned_survivors(process, state_path):
    state = process.status()
    pids = {process.pid, read_state(state_path).get("pid"), state.get("app_pid"), state.get("server_pid")}
    marker = b"CONSOLE_APP_INSTANCE=" + process.desktop.encode("ascii")
    for path in Path("/proc").glob("[0-9]*/environ"):
        try:
            if marker in path.read_bytes().split(b"\0"):
                pids.add(int(path.parent.name))
        except OSError:
            continue
    return sorted(pid for pid in pids if process_alive(pid))


def fragmented_display(output, xephyr):
    wrapper = output / "fragmented-xephyr"
    wrapper.write_text("#!/usr/bin/env python3\n" + f"""import ctypes, os, signal, subprocess, sys, time
arguments = sys.argv[1:]
index = arguments.index('-displayfd') + 1
destination = int(arguments[index])
reader, writer = os.pipe()
arguments[index] = str(writer)
def protect_child():
    ctypes.CDLL(None).prctl(1, signal.SIGTERM, 0, 0, 0)
server = subprocess.Popen([{str(xephyr)!r}, *arguments], pass_fds=(writer,), preexec_fn=protect_child)
os.close(writer)
signal.signal(signal.SIGTERM, lambda signum, frame: server.terminate())
try:
    reply = b''
    while b'\\n' not in reply:
        chunk = os.read(reader, 16)
        if not chunk:
            raise OSError('The real display did not report readiness')
        reply += chunk
    os.write(destination, reply[:-1])
    time.sleep(.2)
    os.write(destination, reply[-1:])
    os.close(destination)
    raise SystemExit(server.wait())
finally:
    os.close(reader)
    if server.poll() is None:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)
""")
    wrapper.chmod(0o755)
    return wrapper


def check(directory, output, executable=None):
    output.mkdir(parents=True, exist_ok=True)
    executable = executable or build_fixture(output)
    configure_display()
    pygame.init()
    surface = pygame.display.set_mode((1280, 720), pygame.RESIZABLE)
    pygame.display.set_caption("Console Host Cleanup Check")
    downloads, clock = FixtureDownloads(directory, executable), pygame.time.Clock()
    report = {"ok": False, "driver": pygame.display.get_driver(),
              "native_modules": bool(os.environ.get("CONSOLE_CHECK_NATIVE_MODULES")), "checks": {}}
    view = None
    unrelated = subprocess.Popen(["/bin/sleep", "180"], start_new_session=True)

    def tick():
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                raise InterruptedError("Cleanup check was closed.")
        if view is not None:
            view.update(min(.1, clock.get_time() / 1000))
            view.render(surface)
        pygame.display.flip()
        clock.tick(60)

    def wait(predicate, seconds=15):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            tick()
            if predicate():
                return True
        return False

    def argument(path):
        return str(path)

    def new_view(state_path, arguments=(), rejected=False, xephyr=None):
        def launcher(path, apps, rect, cancel, args, **options):
            if xephyr is None:
                return launch_app(path, apps, rect, cancel, (argument(state_path), *arguments), **options)
            container, _ = _host_binaries()
            with patch("app_host._host_binaries", return_value=(container, xephyr)):
                return launch_app(path, apps, rect, cancel, (argument(state_path), *arguments), **options)
        screen = AppScreen(1280, 720, SilentSound(), downloads,
                            host_factory=RejectEmbedding if rejected else create_host,
                            launcher=launcher)
        screen.open("app_vlc")
        return screen

    def closed(process, state_path):
        temporary = process.status().get("tmpdir")
        return (process.poll() is not None and not owned_survivors(process, state_path)
                and (not temporary or not Path(temporary).exists()))

    try:
        state_path = output / "cancelled-start.json"
        view = new_view(state_path, ("1600",))
        if not wait(lambda: view.process is not None and read_state(state_path).get("pid")):
            raise OSError("The delayed fixture did not start.")
        process = view.process
        early_cancel = view.phase == "launching"
        view.close()
        cleaned = wait(lambda: closed(process, state_path))
        state = read_state(state_path)
        report["checks"]["cancelled_start"] = {"ok": early_cancel and cleaned and bool(state.get("exited")),
            "cancelled_before_ready": early_cancel, "normal_close": bool(state.get("close_requests")),
            "no_surviving_process": cleaned}

        state_path = output / "cancelled-display-start.json"
        view = new_view(state_path, ("1600",))
        if not wait(lambda: view.process is not None):
            raise OSError("The startup cancellation fixture did not begin.")
        process = view.process
        view.close()
        cleaned = wait(lambda: closed(process, state_path))
        report["checks"]["cancelled_display_start"] = {"ok": cleaned, "no_surviving_process": cleaned,
            "fixture_started": bool(read_state(state_path).get("pid"))}

        state_path = output / "fragmented-display.json"
        _, xephyr = _host_binaries()
        view = new_view(state_path, xephyr=fragmented_display(output, xephyr))
        hosted = wait(lambda: view.phase in ("running", "error")) and view.phase == "running"
        process = view.process
        normal_close = view.request_close() if hosted else False
        cleaned = bool(process and wait(lambda: closed(process, state_path)))
        view.close()
        report["checks"]["fragmented_display_reply"] = {"ok": hosted and normal_close and cleaned,
            "real_app_hosted_after_complete_reply": hosted, "no_surviving_process": cleaned}

        state_path = output / "failed-host.json"
        view = new_view(state_path, rejected=True)
        failed = wait(lambda: view.phase == "error")
        process = view.process
        view.close()
        cleaned = bool(process and wait(lambda: closed(process, state_path)))
        report["checks"]["failed_host"] = {"ok": failed and cleaned, "error_not_success": failed,
            "no_surviving_process": cleaned}

        state_path, launcher_path = output / "launcher-child.json", output / "launcher.json"
        view = new_view(state_path, ("--launch-child", argument(launcher_path)))
        hosted = wait(lambda: view.phase in ("running", "error")) and view.phase == "running"
        process, launcher = view.process, read_state(launcher_path)
        child = read_state(state_path)
        child_owned = bool(hosted and view.host.embedded() and launcher.get("child_pid") == child.get("pid")
                           and launcher.get("launcher_pid") != child.get("pid"))
        normal_close = view.request_close() if hosted else False
        cleaned = bool(process and wait(lambda: closed(process, state_path)))
        view.close()
        report["checks"]["launcher_child"] = {"ok": child_owned and normal_close and cleaned,
            "child_hosted": child_owned, "normal_close": normal_close, "no_surviving_process": cleaned}

        state_path = output / "server-loss.json"
        view = new_view(state_path)
        hosted = wait(lambda: view.phase in ("running", "error")) and view.phase == "running"
        process = view.process
        server = process.status().get("server_pid") if process else None
        if not hosted or not process_alive(server):
            raise OSError("The server-loss fixture did not become hosted.")
        os.kill(server, signal.SIGTERM)
        failed = wait(lambda: view.phase == "error")
        cleaned = wait(lambda: closed(process, state_path))
        view.close()
        report["checks"]["server_loss"] = {"ok": failed and cleaned,
            "error_not_success": failed, "no_surviving_process": cleaned}

        state_path = output / "abnormal-exit.json"
        view = new_view(state_path)
        hosted = wait(lambda: view.phase in ("running", "error")) and view.phase == "running"
        process, pid = view.process, read_state(state_path).get("pid")
        if not hosted or not process_alive(pid):
            raise OSError("The abnormal-exit fixture did not become hosted.")
        os.kill(pid, signal.SIGKILL)
        cleaned = wait(lambda: closed(process, state_path))
        view.close()
        report["checks"]["abnormal_exit"] = {"ok": cleaned, "no_surviving_process": cleaned}

        state_path = output / "interface-shutdown.json"
        view = new_view(state_path, ("--confirm-close",))
        hosted = wait(lambda: view.phase in ("running", "error")) and view.phase == "running"
        process = view.process
        view.close()
        cleaned = bool(process and wait(lambda: closed(process, state_path)))
        report["checks"]["interface_shutdown"] = {"ok": hosted and cleaned,
            "confirmation_app_was_hosted": hosted, "no_surviving_process": cleaned}
        report["checks"]["unrelated_process"] = {"ok": unrelated.poll() is None,
                                                  "unrelated_process_left_running": unrelated.poll() is None}
        report["ok"] = all(case["ok"] for case in report["checks"].values())
    except Exception as error:
        report["error"] = str(error)
    finally:
        if view is not None:
            view.close()
        unrelated.terminate()
        unrelated.wait(timeout=5)
        clear_renderer_cache()
        clear_art_cache()
        pygame.quit()
        (output / "cleanup-check.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2), flush=True)
    return report["ok"]


def main():
    parser = argparse.ArgumentParser(description="Check app and display cleanup.")
    parser.add_argument("--apps-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, default=ROOT / ".work/ps5-host-cleanup")
    parser.add_argument("--fixture", type=Path)
    args = parser.parse_args()
    raise SystemExit(0 if check(args.apps_dir.resolve(), args.output.resolve(),
                               args.fixture.resolve() if args.fixture else None) else 1)


if __name__ == "__main__":
    main()
