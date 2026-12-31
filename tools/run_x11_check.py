#!/usr/bin/env python3
import argparse
import os
from pathlib import Path
import secrets
import select
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app_downloads import file_hash, open_download, safe_extract

PACKAGE = "xorg-server-xvfb-21.1.26-1-x86_64.pkg.tar.zst"
URL = "https://archive.archlinux.org/packages/x/xorg-server-xvfb/" + PACKAGE
DIGEST = "67fb3d52b7658bf610449cb83b97a224ea683d7486b612995b4d10ec26a1a9af"


def prepare(directory):
    directory.mkdir(parents=True, exist_ok=True)
    package = directory / PACKAGE
    if not package.is_file():
        partial = directory / (PACKAGE + ".part")
        with open_download(URL, ("archive.archlinux.org",)) as response, partial.open("xb") as output:
            size = 0
            while chunk := response.read(128 * 1024):
                size += len(chunk)
                if size > 8 * 1024 * 1024:
                    raise ValueError("The check display package exceeds its size limit")
                output.write(chunk)
        if file_hash(partial) != DIGEST:
            raise ValueError("The check display package did not match its signature-verified checksum")
        os.replace(partial, package)
    if file_hash(package) != DIGEST:
        raise ValueError("The existing check display package is incorrect and has been kept")
    binary = directory / "payload/usr/bin/Xvfb"
    if not binary.is_file():
        safe_extract(package, directory / "payload", threading.Event())
    return binary


def authority(path, number, cookie):
    def field(data):
        return struct.pack("!H", len(data)) + data

    path.write_bytes(struct.pack("!H", 65535) + field(b"") + field(number.encode("ascii"))
                     + field(b"MIT-MAGIC-COOKIE-1") + field(cookie))
    path.chmod(0o600)


def read_display_number(descriptor, timeout=15):
    reply = b""
    deadline = time.monotonic() + timeout
    while b"\n" not in reply:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([descriptor], [], [], remaining)[0]:
            raise OSError("The private check display did not finish starting")
        chunk = os.read(descriptor, 32 - len(reply))
        if not chunk:
            raise OSError("The private check display closed before its complete startup reply")
        reply += chunk
        if len(reply) >= 32:
            raise OSError("The private check display sent an invalid startup reply")
    number = reply.removesuffix(b"\n").removesuffix(b"\r")
    if not number or any(value < 48 or value > 57 for value in number):
        raise OSError("The private check display sent an invalid display number")
    return number.decode("ascii")


def run(command, binary, timeout=300):
    with tempfile.TemporaryDirectory(prefix="console-x11-check-") as temporary:
        directory = Path(temporary)
        cookie, auth = secrets.token_bytes(16), directory / "Xauthority"
        authority(auth, "", cookie)
        read_fd, write_fd = os.pipe()
        server = None
        try:
            with (directory / "display.log").open("wb") as output:
                server = subprocess.Popen([str(binary), "-screen", "0", "1920x1080x24", "-noreset",
                    "-nolisten", "tcp", "-auth", str(auth), "-displayfd", str(write_fd)],
                    pass_fds=(write_fd,), stdout=output, stderr=subprocess.STDOUT, start_new_session=True)
            os.close(write_fd)
            write_fd = None
            try:
                number = read_display_number(read_fd)
            except OSError as error:
                log = (directory / "display.log").read_text(errors="replace")
                raise OSError(str(error) + ("\n" + log if log else "")) from error
            authority(auth, number, cookie)
            environment = dict(os.environ, DISPLAY=":" + number, XAUTHORITY=str(auth), WAYLAND_DISPLAY="",
                               SDL_VIDEODRIVER="x11", SDL_AUDIODRIVER="dummy", PYTHONFAULTHANDLER="1",
                               PS5_CHECK_DISPLAY="1", PS5_STATE_ROOT=str(directory / "state"), PS5_CONSOLE_ROOT=str(directory / "console"))
            return subprocess.run(command, cwd=ROOT, env=environment, timeout=timeout).returncode
        finally:
            os.close(read_fd)
            if write_fd is not None:
                os.close(write_fd)
            if server is not None and server.poll() is None:
                server.terminate()
                try:
                    server.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait(timeout=5)


def main():
    parser = argparse.ArgumentParser(description="Run a check on a private X11 display.")
    parser.add_argument("--xvfb", type=Path, help="Use an existing native Xvfb binary")
    parser.add_argument("--tools", type=Path, default=ROOT / ".work/ps5-x11-check")
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    binary = args.xvfb or (Path(shutil.which("Xvfb")) if shutil.which("Xvfb") else prepare(args.tools))
    if args.prepare_only:
        print("Private check display:", binary)
        return
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("Supply a check command after --")
    raise SystemExit(run(command, binary.resolve(), args.timeout))


if __name__ == "__main__":
    main()
