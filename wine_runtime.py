from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import struct
import tempfile
import threading
import time
import uuid

from app_downloads import file_hash, open_download, safe_extract
from app_host import launch_profile_setup
from storage import atomic_json

DXVK_DLLS = ("d3d8", "d3d9", "d3d10core", "d3d11", "dxgi")
VKD3D_DLLS = ("d3d12", "d3d12core")
NATIVE_DLLS = (*DXVK_DLLS, *VKD3D_DLLS)
NATIVE_OVERRIDES = ",".join(NATIVE_DLLS) + "=n,b"
PACKAGES = {
    "dxvk": {"name": "DXVK 3.1.1", "filename": "dxvk-3.1.1.tar.gz", "folder": "dxvk-3.1.1",
             "url": "https://github.com/doitsujin/dxvk/releases/download/v3.1.1/dxvk-3.1.1.tar.gz",
             "hosts": ("github.com", "release-assets.githubusercontent.com"), "bytes": 18041512,
             "sha256": "40565b4a724aadc4433fa4e010b4b23916d9b1f1baeee64e17186db94f54e608"},
    "vkd3d": {"name": "VKD3D-Proton 3.1", "filename": "vkd3d-proton-3.1.tar.zst", "folder": "vkd3d-proton-3.1",
              "url": "https://github.com/HansKristian-Work/vkd3d-proton/releases/download/v3.1/vkd3d-proton-3.1.tar.zst",
              "hosts": ("github.com", "release-assets.githubusercontent.com"), "bytes": 5665978,
              "sha256": "b85ea8219b71093a3924913dd7aae6172333dc0c069983ed510816d67f02120b"},
    "vc64": {"name": "Microsoft Visual C++ x64", "filename": "VC_redist.x64.exe", "bytes": 25635768,
             "url": "https://download.visualstudio.microsoft.com/download/pr/e9604e21-4b79-4096-a4b3-1b63d4b55b4d/CC0FF0EB1DC3F5188AE6300FAEF32BF5BEEBA4BDD6E8E445A9184072096B713B/VC_redist.x64.exe",
             "hosts": ("download.visualstudio.microsoft.com",),
             "sha256": "cc0ff0eb1dc3f5188ae6300faef32bf5beeba4bdd6e8e445a9184072096b713b"},
    "vc32": {"name": "Microsoft Visual C++ x86", "filename": "VC_redist.x86.exe", "bytes": 13953392,
             "url": "https://download.visualstudio.microsoft.com/download/pr/e9604e21-4b79-4096-a4b3-1b63d4b55b4d/0C09F2611660441084CE0DF425C51C11E147E6447963C3690F97E0B25C55ED64/VC_redist.x86.exe",
             "hosts": ("download.visualstudio.microsoft.com",),
             "sha256": "0c09f2611660441084ce0df425c51c11e147e6447963c3690f97e0b25c55ed64"},
}
RECIPE = hashlib.sha256(json.dumps({name: PACKAGES[name]["sha256"] for name in ("dxvk", "vkd3d")},
                                   sort_keys=True).encode()).hexdigest()


class GameSetupError(ValueError):
    pass

def check_cancelled(cancelled):
    if cancelled is not None and cancelled.is_set():
        raise InterruptedError("Game setup cancelled")


def safe_directory(path, root):
    path, root = Path(os.path.abspath(path)), Path(os.path.abspath(root))
    if root.is_symlink() or not path.is_relative_to(root):
        raise GameSetupError("The game setup folder is unsafe. Its existing files have been kept.")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    current = root
    for part in path.relative_to(root).parts:
        current /= part
        if current.is_symlink():
            raise GameSetupError("The game setup folder is unsafe. Its existing files have been kept.")
        current.mkdir(exist_ok=True, mode=0o700)
    return path


@contextmanager
def setup_lock(directory, cancelled):
    descriptor = os.open(Path(directory) / ".setup.lock", os.O_CREAT | os.O_RDWR | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600)
    try:
        while True:
            check_cancelled(cancelled)
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if cancelled is not None:
                    cancelled.wait(.1)
                else:
                    time.sleep(.1)
        yield
    finally:
        os.close(descriptor)


def pe_machine(path):
    with Path(path).open("rb") as source:
        header = source.read(64)
        if len(header) != 64 or header[:2] != b"MZ":
            raise GameSetupError("A downloaded game runtime has an invalid format.")
        offset = struct.unpack_from("<I", header, 60)[0]
        if not 64 <= offset <= 1024 * 1024:
            raise GameSetupError("A downloaded game runtime has an invalid format.")
        source.seek(offset)
        signature = source.read(6)
        if len(signature) != 6 or signature[:4] != b"PE\0\0":
            raise GameSetupError("A downloaded game runtime has an invalid format.")
        return struct.unpack_from("<H", signature, 4)[0]


class WineProfiles:
    def __init__(self, directory, opener=open_download, setup_launcher=launch_profile_setup):
        self.directory = Path(directory).absolute()
        self.open, self.setup_launcher = opener, setup_launcher

    def download(self, identity, cancelled, progress=None):
        check_cancelled(cancelled)
        spec = PACKAGES[identity]
        directory = safe_directory(self.directory / "packages", self.directory)
        path = directory / spec["filename"]
        if path.exists() or path.is_symlink():
            if path.is_symlink() or not path.is_file() or path.stat().st_size != spec["bytes"] or file_hash(path) != spec["sha256"]:
                raise GameSetupError("A saved runtime failed verification. It was kept, not replaced.")
            check_cancelled(cancelled)
            return path
        with tempfile.NamedTemporaryFile(prefix=".runtime-", dir=directory, delete=False) as output:
            partial = Path(output.name)
            try:
                with self.open(spec["url"], spec["hosts"]) as response:
                    advertised = response.headers.get("Content-Length")
                    if advertised and (not advertised.isdecimal() or int(advertised) != spec["bytes"]):
                        raise GameSetupError("A runtime download reported an unexpected size.")
                    digest, size = hashlib.sha256(), 0
                    while chunk := response.read(128 * 1024):
                        check_cancelled(cancelled)
                        size += len(chunk)
                        if size > spec["bytes"] or size > 64 * 1024 * 1024:
                            raise GameSetupError("A runtime download exceeded its size limit.")
                        output.write(chunk)
                        digest.update(chunk)
                        if progress:
                            progress(f"Downloading {spec['name']}… {round(size / spec['bytes'] * 100)}%")
                output.flush()
                os.fsync(output.fileno())
                if size != spec["bytes"] or digest.hexdigest() != spec["sha256"]:
                    raise GameSetupError("A runtime download failed its publisher checksum check.")
                check_cancelled(cancelled)
                os.link(partial, path)
                return path
            finally:
                partial.unlink(missing_ok=True)

    def _run_setup(self, commands, folder, environment, parent, rect, cancelled, progress, label):
        check_cancelled(cancelled)
        if progress:
            progress(label)
        script = folder / (".setup-" + uuid.uuid4().hex + ".sh")
        status = script.with_suffix(".status")
        lines = ["#!/bin/sh", "set -u"]
        for command, accepted in commands:
            lines += [shlex.join(map(str, command)), "result=$?",
                      "case \"$result\" in " + "|".join(map(str, accepted)) + ") ;; *) exit \"$result\" ;; esac"]
        lines += ["printf 'ready\\n' > " + shlex.quote(str(status))]
        with script.open("x", encoding="utf-8") as output:
            output.write("\n".join(lines) + "\n")
        process, _ = self.setup_launcher(["/bin/sh", str(script)], environment, folder / "setup-hosts", rect, parent, cancelled)
        deadline = time.monotonic() + 240
        try:
            while process.poll() is None:
                check_cancelled(cancelled)
                if time.monotonic() >= deadline:
                    raise GameSetupError("Wine profile setup took too long. Your existing profiles were not changed.")
                if cancelled is not None:
                    cancelled.wait(.05)
                else:
                    time.sleep(.05)
            check_cancelled(cancelled)
            if process.returncode != 0 or not status.is_file() or status.read_text() != "ready\n":
                raise GameSetupError("Wine profile setup failed. Choose Existing Profile to keep using your original saves.")
        finally:
            if process.poll() is None:
                process.abort()
                process.wait(timeout=15)

    def _existing(self, game_directory):
        pointer = game_directory / "profile.json"
        if not pointer.exists() and not pointer.is_symlink():
            return None
        try:
            if pointer.is_symlink() or pointer.stat().st_size > 16384:
                raise ValueError("Invalid profile manifest")
            record = json.loads(pointer.read_text())
            if (record.get("version") != 1 or record.get("recipe") != RECIPE
                    or type(record.get("visual_cpp")) is not bool
                    or not isinstance(record.get("directory"), str)
                    or not re.fullmatch(r"profile-[a-f0-9]{32}", record["directory"])):
                raise ValueError("Invalid profile manifest")
            folder = game_directory / record["directory"]
            prefix = folder / "prefix"
            if (folder.is_symlink() or prefix.is_symlink() or not (prefix / "system.reg").is_file()
                    or not (prefix / "drive_c").is_dir()):
                raise ValueError("Invalid Wine profile")
            expected = {f"drive_c/windows/{architecture}/{name}.dll" for architecture in ("system32", "syswow64") for name in NATIVE_DLLS}
            if not isinstance(record.get("files"), dict) or set(record["files"]) != expected:
                raise ValueError("Invalid runtime manifest")
            for name, digest in record["files"].items():
                path = prefix / name
                if (path.is_symlink() or not path.resolve().is_relative_to(prefix.resolve())
                        or not path.is_file() or file_hash(path) != digest):
                    raise ValueError("Modified runtime")
            if record["visual_cpp"] and record.get("visual_cpp_packages") != {
                    name: PACKAGES[name]["sha256"] for name in ("vc64", "vc32")}:
                raise ValueError("Invalid Visual C++ runtime manifest")
            return folder, prefix, record
        except (OSError, ValueError, TypeError, AttributeError) as error:
            raise GameSetupError("The optimized profile couldn't be verified. It and its saves were kept; choose Existing Profile.") from error

    def status(self, identity):
        path = self.directory / "profiles" / identity / "profile.json"
        return "Ready" if path.is_file() and not path.is_symlink() else "Set up on next launch"

    def _install_dlls(self, prefix, packages, cancelled):
        installed = {}
        for identity, architectures, names in (("dxvk", ("x64", "x32"), DXVK_DLLS), ("vkd3d", ("x64", "x86"), VKD3D_DLLS)):
            with tempfile.TemporaryDirectory(prefix=".runtime-extract-", dir=self.directory / "packages") as temporary:
                safe_extract(packages[identity], temporary, cancelled or threading.Event())
                root = Path(temporary) / PACKAGES[identity]["folder"]
                for src_arch, dst_arch, machine in zip(architectures, ("system32", "syswow64"), (0x8664, 0x14c)):
                    directory = safe_directory(prefix / "drive_c/windows" / dst_arch, prefix)
                    for name in names:
                        check_cancelled(cancelled)
                        source, destination = root / src_arch / (name + ".dll"), directory / (name + ".dll")
                        if source.is_symlink() or pe_machine(source) != machine:
                            raise GameSetupError("A game runtime has the wrong architecture.")
                        backup = destination.with_suffix(".dll.console-wine")
                        if backup.exists() or backup.is_symlink():
                            raise GameSetupError("A new profile has conflicting runtime files. Its files were kept.")
                        if destination.exists() or destination.is_symlink():
                            destination.rename(backup)
                        with destination.open("xb") as output, source.open("rb") as input_file:
                            shutil.copyfileobj(input_file, output, 128 * 1024)
                        destination.chmod(0o644)
                        installed[destination.relative_to(prefix).as_posix()] = file_hash(destination)
        return installed

    def _visual_cpp(self, wine, folder, prefix, record, environment, parent, rect, cancelled, progress):
        directory = safe_directory(self.directory / "packages", self.directory)
        with setup_lock(directory, cancelled):
            packages = {identity: self.download(identity, cancelled, progress) for identity in ("vc64", "vc32")}
        for identity, machine in (("vc64", 0x8664), ("vc32", 0x14c)):
            if pe_machine(packages[identity]) not in (machine, 0x14c):
                raise GameSetupError("A Visual C++ installer has an unsupported format.")
        self._run_setup([([wine, str(packages[identity]), "/install", "/quiet", "/norestart"], (0, 194)) for identity in packages],
                        folder, self._setup_environment(folder, prefix, environment), parent, rect, cancelled, progress,
                        "Installing the requested Microsoft Visual C++ runtimes…")
        record["visual_cpp"] = True
        record["visual_cpp_packages"] = {identity: PACKAGES[identity]["sha256"] for identity in packages}

    def _setup_environment(self, folder, prefix, environment):
        result = {**environment, "WINEPREFIX": str(prefix), "WINEARCH": "win64", "WINEDEBUG": "-all",
                  "WINEDLLOVERRIDES": "mscoree,mshtml="}
        for key, relative in (("HOME", "home"), ("XDG_CONFIG_HOME", "xdg/config"), ("XDG_DATA_HOME", "xdg/data"),
                              ("XDG_CACHE_HOME", "xdg/cache"), ("XDG_STATE_HOME", "xdg/state")):
            result[key] = str(safe_directory(folder / relative, self.directory))
        return result

    def ensure(self, identity, wine, environment, parent, rect, cancelled=None, progress=None, visual_cpp=False):
        check_cancelled(cancelled)
        if not re.fullmatch(r"[a-f0-9]{24}", identity):
            raise GameSetupError("This game has no valid profile identity.")
        if environment.get("WINEARCH", "win64") != "win64":
            raise GameSetupError("An optimized profile needs win64 Wine. Your explicit WINEARCH was kept; choose Existing Profile.")
        game_directory = safe_directory(self.directory / "profiles" / identity, self.directory)
        with setup_lock(game_directory, cancelled):
            existing = self._existing(game_directory)
            if existing:
                folder, prefix, record = existing
                if visual_cpp and not record.get("visual_cpp"):
                    self._visual_cpp(wine, folder, prefix, record, environment, parent, rect, cancelled, progress)
                    check_cancelled(cancelled)
                    atomic_json(game_directory / "profile.json", record)
                return prefix
            pkg_dir = safe_directory(self.directory / "packages", self.directory)
            with setup_lock(pkg_dir, cancelled):
                packages = {name: self.download(name, cancelled, progress) for name in ("dxvk", "vkd3d")}
            folder = safe_directory(game_directory / ("profile-" + uuid.uuid4().hex), self.directory)
            prefix = folder / "prefix"
            setup_env = self._setup_environment(folder, prefix, environment)
            try:
                self._run_setup([([wine, "wineboot", "--init"], (0,))], folder, setup_env, parent, rect, cancelled,
                                progress, "Creating a separate optimized Wine profile…")
                if prefix.is_symlink() or not (prefix / "system.reg").is_file() or not (prefix / "drive_c").is_dir():
                    raise GameSetupError("Wine did not initialize the new profile. Your original profile was kept.")
                if progress:
                    progress("Installing verified DirectX 8–12 Vulkan runtimes…")
                files = self._install_dlls(prefix, packages, cancelled)
                registry = folder / "native-runtimes.reg"
                registry.write_text("Windows Registry Editor Version 5.00\n\n[HKEY_CURRENT_USER\\Software\\Wine\\DllOverrides]\n"
                                    + "\n".join(f'"{name}"="native,builtin"' for name in NATIVE_DLLS) + "\n", encoding="utf-8")
                self._run_setup([([wine, "reg", "import", str(registry)], (0,))], folder, setup_env,
                                parent, rect, cancelled, progress, "Finishing the optimized profile…")
                record = {"version": 1, "recipe": RECIPE, "directory": folder.name, "wine": str(wine), "files": files,
                          "visual_cpp": False, "runtimes": {name: PACKAGES[name]["name"] for name in ("dxvk", "vkd3d")}}
                if visual_cpp:
                    self._visual_cpp(wine, folder, prefix, record, setup_env, parent, rect, cancelled, progress)
                check_cancelled(cancelled)
                atomic_json(game_directory / "profile.json", record)
                return prefix
            except Exception as error:
                atomic_json(folder / "setup-result.json", {"ready": False, "cancelled": isinstance(error, InterruptedError),
                            "message": "Incomplete setup retained. Existing Wine profiles and game files were not changed."})
                raise
