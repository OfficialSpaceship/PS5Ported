import ctypes
import ctypes.util
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import tempfile
import uuid

import pygame

from app_downloads import file_hash, valid_executable
from runtime_paths import packaged, resource_root


def configure_display():
    if os.environ.get("DISPLAY"):
        os.environ.setdefault("SDL_VIDEODRIVER", "x11")


def external_environment(environment=None):
    result = dict(os.environ if environment is None else environment)
    original = result.pop("LD_LIBRARY_PATH_ORIG", None)
    if original is not None:
        if original:
            result["LD_LIBRARY_PATH"] = original
        else:
            result.pop("LD_LIBRARY_PATH", None)
    if packaged() and "LD_LIBRARY_PATH" in result:
        root = resource_root().absolute()
        entries = [entry for entry in result["LD_LIBRARY_PATH"].split(":")
                   if not entry or not Path(os.path.abspath(entry)).is_relative_to(root)]
        if entries:
            result["LD_LIBRARY_PATH"] = ":".join(entries)
        else:
            result.pop("LD_LIBRARY_PATH", None)
    for key in list(result):
        if (key.startswith("_PYI_") or key.startswith("CONSOLE_APP_")
                or key in ("PYTHONHOME", "PYTHONPATH", "APPIMAGE", "APPDIR", "OWD", "ARGV0")):
            result.pop(key, None)
    return result


def is_wine_command(arguments):
    wine_commands = ("wine", "wine64", "wine-stable", "wine64-stable", "wine-development", "wine64-development",
                     "wine-staging", "wine64-staging")
    return bool(arguments and Path(arguments[0]).name.casefold() in wine_commands)


def game_environment(arguments, environment=None):
    result = external_environment(environment)
    if is_wine_command(arguments):
        home = result.get("HOME") or str(Path.home())
        value = result.get("WINEPREFIX", str(Path(home) / ".wine"))
        if not isinstance(value, str) or "\0" in value:
            raise ValueError("Your existing Wine profile couldn't be opened.")
        prefix = Path(home) / value[2:] if value == "~" or value.startswith("~/") else Path(value).expanduser()
        if (not prefix.is_absolute() or not prefix.is_dir()
                or not (prefix / "system.reg").is_file() or not (prefix / "drive_c").is_dir()):
            raise ValueError("Your existing Wine profile isn't ready. Set up Wine or choose an existing WINEPREFIX first.")
        result["WINEPREFIX"] = str(prefix)
    return result


class _SDLX11Info(ctypes.Structure):
    _fields_ = [("display", ctypes.c_void_p), ("window", ctypes.c_ulong)]


class _SDLWindowInfo(ctypes.Union):
    _fields_ = [("x11", _SDLX11Info), ("padding", ctypes.c_uint8 * 64)]


class _SDLWMInfo(ctypes.Structure):
    _fields_ = [("version", ctypes.c_uint8 * 3), ("subsystem", ctypes.c_int), ("info", _SDLWindowInfo)]


class _XKeyEvent(ctypes.Structure):
    _fields_ = [("type", ctypes.c_int), ("serial", ctypes.c_ulong), ("send_event", ctypes.c_int),
                ("display", ctypes.c_void_p), ("window", ctypes.c_ulong), ("root", ctypes.c_ulong),
                ("subwindow", ctypes.c_ulong), ("time", ctypes.c_ulong), ("x", ctypes.c_int), ("y", ctypes.c_int),
                ("x_root", ctypes.c_int), ("y_root", ctypes.c_int), ("state", ctypes.c_uint),
                ("keycode", ctypes.c_uint), ("same_screen", ctypes.c_int)]


def native_window():
    if pygame.display.get_driver() != "x11":
        raise OSError("This display does not allow app window hosting")
    from pygame._sdl2 import Window
    sdl = ctypes.CDLL(pygame.display.__file__)
    sdl.SDL_GetWindowFromID.argtypes = [ctypes.c_uint32]
    sdl.SDL_GetWindowFromID.restype = ctypes.c_void_p
    sdl.SDL_GetWindowWMInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(_SDLWMInfo)]
    sdl.SDL_GetWindowWMInfo.restype = ctypes.c_int
    window = sdl.SDL_GetWindowFromID(Window.from_display_module().id)
    info = _SDLWMInfo()
    info.version[:] = pygame.get_sdl_version()
    if not window or not sdl.SDL_GetWindowWMInfo(window, ctypes.byref(info)) or info.subsystem != 2:
        raise OSError("The console's native app window could not be opened")
    return info.info.x11.window


class X11Host:
    def __init__(self, parent):
        library = ctypes.util.find_library("X11")
        if not library:
            raise OSError("App window hosting is unavailable")
        self.parent, self.window, self.process = parent, None, None
        self.shown = False
        self._geometry = None
        self.x = ctypes.CDLL(library)
        self.x.XOpenDisplay.argtypes = [ctypes.c_char_p]
        self.x.XOpenDisplay.restype = ctypes.c_void_p
        self.display = self.x.XOpenDisplay(None)
        if not self.display:
            raise OSError("The app display could not be opened")
        display, window = ctypes.c_void_p, ctypes.c_ulong
        self.x.XCloseDisplay.argtypes = [display]
        self.x.XMoveResizeWindow.argtypes = [display, window, ctypes.c_int, ctypes.c_int, ctypes.c_uint, ctypes.c_uint]
        for name in ("XMapWindow", "XMapRaised", "XUnmapWindow"):
            getattr(self.x, name).argtypes = [display, window]
        self.x.XFlush.argtypes = [display]
        self.x.XSync.argtypes = [display, ctypes.c_int]
        self.x.XQueryTree.argtypes = [display, window, ctypes.POINTER(window), ctypes.POINTER(window),
                                      ctypes.POINTER(ctypes.POINTER(window)), ctypes.POINTER(ctypes.c_uint)]
        self.x.XFree.argtypes = [ctypes.c_void_p]
        self.x.XSetInputFocus.argtypes = [display, window, ctypes.c_int, ctypes.c_ulong]
        self.error_callback_type = ctypes.CFUNCTYPE(ctypes.c_int, display, ctypes.c_void_p)
        self.errors = 0

        def record_error(connection, event):
            self.errors += 1
            return 0

        self.error_callback = self.error_callback_type(record_error)
        self.x.XSetErrorHandler.argtypes = [ctypes.c_void_p]
        self.x.XSetErrorHandler.restype = ctypes.c_void_p
        self.old_error_handler = self.x.XSetErrorHandler(ctypes.cast(self.error_callback, ctypes.c_void_p))
        self.x.XKeysymToKeycode.argtypes = [display, ctypes.c_ulong]
        self.x.XKeysymToKeycode.restype = ctypes.c_uint
        self.x.XGrabKey.argtypes = [display, ctypes.c_int, ctypes.c_uint, window, ctypes.c_int, ctypes.c_int, ctypes.c_int]
        self.x.XUngrabKey.argtypes = [display, ctypes.c_int, ctypes.c_uint, window]
        self.x.XCheckTypedWindowEvent.argtypes = [display, window, ctypes.c_int, ctypes.c_void_p]
        self.home_key = self.x.XKeysymToKeycode(self.display, 0xff50)
        self.home_modifiers = (12, 14, 28, 30)
        for modifiers in self.home_modifiers:
            self.x.XGrabKey(self.display, self.home_key, modifiers, self.parent, 0, 1, 1)
        self.x.XSync(self.display, 0)
        self.hotkey = self.errors == 0
        self.menu_key = self.x.XKeysymToKeycode(self.display, 0xff1b)
        self.menu_modifiers = (4, 6, 20, 22)
        before = self.errors
        for modifiers in self.menu_modifiers:
            self.x.XGrabKey(self.display, self.menu_key, modifiers, self.parent, 0, 1, 1)
        self.x.XSync(self.display, 0)
        self.menu_hotkey = self.errors == before
        self._shortcuts = set()

    def _shortcut_pressed(self, shortcut):
        event = (ctypes.c_long * 24)()
        while self.display and self.x.XCheckTypedWindowEvent(self.display, self.parent, 2, ctypes.byref(event)):
            key = ctypes.cast(ctypes.byref(event), ctypes.POINTER(_XKeyEvent)).contents
            if self.menu_hotkey and key.keycode == self.menu_key and key.state & 4:
                self._shortcuts.add("menu")
            elif self.hotkey and key.keycode == self.home_key and key.state & 12 == 12:
                self._shortcuts.add("home")
        pressed = shortcut in self._shortcuts
        self._shortcuts.discard(shortcut)
        return pressed

    def home_pressed(self):
        return self._shortcut_pressed("home")

    def menu_pressed(self):
        return self._shortcut_pressed("menu")

    def _tree(self, window):
        if not self.display or not window:
            return None, []
        root, parent, count = ctypes.c_ulong(), ctypes.c_ulong(), ctypes.c_uint()
        children = ctypes.POINTER(ctypes.c_ulong)()
        result = self.x.XQueryTree(self.display, window, ctypes.byref(root), ctypes.byref(parent),
                                  ctypes.byref(children), ctypes.byref(count))
        values = [children[index] for index in range(count.value)] if children else []
        if children:
            self.x.XFree(children)
        return (parent.value, values) if result else (None, [])

    def prepare(self, process, desktop, rect):
        self.process = process
        state = process.status()
        window = state.get("container")
        if state.get("phase") in ("failed", "exited"):
            return
        if (window and state.get("helper_pid") == process.pid and process.desktop == desktop
                and self.window != window):
            parent, _ = self._tree(window)
            if parent is None and state.get("phase") == "starting":
                return
            if parent != self.parent:
                raise OSError(f"The app container did not start inside the console "
                              f"(expected parent {self.parent}, found {parent}, state {state.get('phase')})")
            self.window = window
            self.attach(window, rect)
            self.hide()

    def find(self, process, desktop):
        state = process.status()
        if state.get("phase") == "failed":
            raise OSError("The native app did not open a hosted window: " + str(state.get("error", "")))
        if process.poll() is not None:
            if self.window:
                return None
            raise OSError("The app closed before it could be opened")
        if state.get("phase") in ("ready", "closing") and self.window and process.desktop == desktop:
            return self.window
        return None

    def attach(self, window, rect):
        if window != self.window or not self.display:
            raise OSError("An unrelated app window cannot be attached")
        geometry = (window, rect.x, rect.y, rect.width, rect.height)
        if geometry == self._geometry:
            return
        before = self.errors
        self.x.XMoveResizeWindow(self.display, window, rect.x, rect.y, rect.width, rect.height)
        self.x.XSync(self.display, 0)
        if self.errors != before:
            raise OSError("The app container could not be resized")
        self._geometry = geometry

    def embedded(self):
        return bool(self.window and self._tree(self.window)[0] == self.parent)

    def show(self):
        if self.window and not self.shown:
            self.x.XMapRaised(self.display, self.window)
            _, children = self._tree(self.window)
            self.x.XSetInputFocus(self.display, children[0] if children else self.window, 2, 0)
            self.x.XFlush(self.display)
            self.shown = True

    def hide(self):
        if self.window and self.shown:
            self.x.XUnmapWindow(self.display, self.window)
            self.x.XSetInputFocus(self.display, self.parent, 2, 0)
            self.x.XFlush(self.display)
        self.shown = False

    def alive(self):
        return bool(self.display and self.window and self._tree(self.window)[0] is not None)

    def close(self):
        if not self.display:
            return
        if self.alive():
            self.x.XUnmapWindow(self.display, self.window)
        for modifiers in self.home_modifiers:
            self.x.XUngrabKey(self.display, self.home_key, modifiers, self.parent)
        for modifiers in self.menu_modifiers:
            self.x.XUngrabKey(self.display, self.menu_key, modifiers, self.parent)
        self.x.XSync(self.display, 0)
        self.x.XCloseDisplay(self.display)
        self.x.XSetErrorHandler(self.old_error_handler)
        self.display = self.window = None
        self.shown = False
        self._geometry = None


def create_host():
    window = native_window()
    if not window:
        raise OSError("This display does not allow app window hosting")
    return X11Host(window)


class AppProcess:
    def __init__(self, process, desktop, runtime):
        self.process, self.desktop, self.runtime = process, desktop, Path(runtime)
        self.shutdown_requested = False
        self._state = {}

    def __getattr__(self, name):
        return getattr(self.process, name)

    def status(self):
        try:
            path = self.runtime / "state.json"
            if not path.is_symlink() and path.stat().st_size < 4096:
                state = json.loads(path.read_text())
                if isinstance(state, dict) and state.get("helper_pid") == self.pid:
                    self._state = state
        except (OSError, ValueError, TypeError):
            pass
        return dict(self._state)

    def _send(self, command):
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as channel:
                channel.sendto(command.encode("ascii"), b"\0ConsoleHost_" + self.desktop.encode("ascii"))
        except OSError:
            if self.process.poll() is None:
                self.process.send_signal(signal.SIGTERM)

    def request_close(self, detach=True):
        if self.shutdown_requested or self.process.poll() is not None:
            return
        self._send("shutdown" if detach else "close")
        self.shutdown_requested = detach

    def abort(self):
        if self.process.poll() is None:
            self._send("abort")
        self.shutdown_requested = True


def request_process_close(process, detach=True, abort=False):
    if process is None:
        return
    cancel = getattr(process, "abort", None)
    request = getattr(process, "request_close", None)
    if abort and callable(cancel):
        cancel()
    elif callable(request):
        request(detach=detach)
    elif process.poll() is None:
        process.terminate()


def _host_binaries():
    directory = resource_root() / "assets/linux"
    try:
        manifest = json.loads((directory / "host.json").read_text())
        paths = [directory / name for name in ("app-container", "Xephyr")]
        for path in paths:
            if (path.is_symlink() or not valid_executable(path)
                    or file_hash(path) != manifest["files"][path.name]):
                raise ValueError("Invalid native app host")
        if file_hash(directory / "launch-discord.sh") != manifest["files"]["launch-discord.sh"]:
            raise ValueError("Invalid native app launcher")
        return paths
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise OSError("The native console app container is unavailable") from error


def _gpu_binary():
    directory = resource_root() / "assets/linux"
    try:
        manifest = json.loads((directory / "host.json").read_text())
        path = directory / "Xephyr-gpu"
        if (path.is_symlink() or not valid_executable(path)
                or file_hash(path) != manifest["files"][path.name]):
            raise ValueError("Invalid accelerated display")
        return path
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise OSError("The accelerated game display is unavailable. Choose Compatibility in Game Performance.") from error


def _spawn_host(arguments, cwd, environment, runtime_root, rect, parent, cancelled, identity, display_mode="compat"):
    if cancelled is not None and cancelled.is_set():
        raise InterruptedError("Launch cancelled")
    parent = parent or native_window()
    if not parent:
        raise OSError("Window hosting is unavailable")
    container, xephyr = _host_binaries()
    environment = dict(environment)
    if display_mode not in ("auto", "gpu", "compat"):
        raise ValueError("Choose a supported game display mode.")
    environment["CONSOLE_APP_DISPLAY_MODE"] = display_mode
    if display_mode != "compat":
        try:
            environment["CONSOLE_APP_GPU_SERVER"] = str(_gpu_binary())
        except OSError:
            if display_mode == "gpu":
                raise
            environment["CONSOLE_APP_GPU_UNAVAILABLE"] = "1"
    runtime_root = Path(runtime_root)
    if runtime_root.is_symlink():
        raise OSError("The saved runtime folder could not be opened")
    runtime_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    desktop = "ConsoleApp_" + uuid.uuid4().hex
    bus = "/usr/bin/dbus-run-session"
    if Path(bus).is_file():
        arguments = [bus, "--", *arguments]
    runtime = Path(tempfile.mkdtemp(prefix=".host-", dir=runtime_root))
    if cancelled is not None and cancelled.is_set():
        runtime.rmdir()
        raise InterruptedError("Launch cancelled")
    command = [str(container), desktop, str(parent), str(rect.x), str(rect.y), str(rect.width), str(rect.height),
               str(runtime), str(xephyr), str(identity), "--", *map(str, arguments)]
    with (runtime / "host.log").open("xb") as output:
        process = subprocess.Popen(command, cwd=cwd, env=environment, start_new_session=True,
                                   stdout=output, stderr=subprocess.STDOUT)
    return AppProcess(process, desktop, runtime), desktop


def launch_game(arguments, cwd, runtime_root, rect, cancelled=None, parent=None, environment=None):
    if (not arguments or isinstance(arguments, str)
            or any(not isinstance(value, str) or not value or "\0" in value for value in arguments)):
        raise ValueError("This game has no supported launch command")
    if cancelled is not None and cancelled.is_set():
        raise InterruptedError("Launch cancelled")
    environment = game_environment(arguments, environment)
    if packaged():
        original = environment.get("LD_LIBRARY_PATH", "")
        environment["CONSOLE_APP_LD_LIBRARY_PATH"] = original
        environment["LD_LIBRARY_PATH"] = str(resource_root()) + (":" + original if original else "")
    mode = environment.get("PS5_GAME_DISPLAY_MODE", "auto")
    return _spawn_host(arguments, cwd, environment, runtime_root, rect, parent, cancelled, "imported-game", mode)


def launch_profile_setup(arguments, environment, runtime_root, rect, parent, cancelled=None):
    environment = external_environment(environment)
    if packaged():
        original = environment.get("LD_LIBRARY_PATH", "")
        environment["CONSOLE_APP_LD_LIBRARY_PATH"] = original
        environment["LD_LIBRARY_PATH"] = str(resource_root()) + (":" + original if original else "")
    return _spawn_host(arguments, None, environment, runtime_root, rect, parent, cancelled, "wine-profile-setup")


def launch_app(path, apps_directory, rect, cancelled=None, launch_args=(), parent=None):
    if cancelled is not None and cancelled.is_set():
        raise InterruptedError("App launch cancelled")
    path, apps_directory = Path(path).resolve(), Path(apps_directory).resolve()
    if not valid_executable(path):
        raise OSError("This is not a supported native Linux app")
    environment = external_environment()
    payload = next((p for p in path.parents if p.name == "payload" and p.parent.name == "linux"), None)
    app_root = payload.parent if payload is not None else apps_directory / ".fixture"
    user = app_root / "user"
    directories = {"HOME": user / "home", "XDG_CONFIG_HOME": user / "config", "XDG_DATA_HOME": user / "data",
                   "XDG_CACHE_HOME": user / "cache", "XDG_STATE_HOME": user / "state", "TMPDIR": user / "tmp"}
    for key, directory in directories.items():
        if directory.is_symlink() or not directory.resolve().is_relative_to(app_root.resolve()):
            raise OSError("The app's saved folders could not be opened")
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        environment["CONSOLE_APP_" + key] = str(directory)
    libraries = []
    if payload is not None:
        libraries = [str(payload / relative) for relative in ("usr/lib", "usr/lib/vlc", "usr/share/spotify", "Discord")
                     if (payload / relative).is_dir()]
        environment["XDG_DATA_DIRS"] = str(payload / "usr/share") + ":" + environment.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share")
        environment["VLC_PLUGIN_PATH"] = str(payload / "usr/lib/vlc/plugins")
        environment["VLC_DATA_PATH"] = str(payload / "usr/share/vlc")
    old_libs = environment.get("LD_LIBRARY_PATH", "")
    environment["CONSOLE_APP_LD_LIBRARY_PATH"] = ":".join([*libraries, *([old_libs] if old_libs else [])])
    if packaged():
        environment["LD_LIBRARY_PATH"] = str(resource_root()) + (":" + old_libs if old_libs else "")
    args = [str(path), *map(str, launch_args)]
    if payload is not None and path.name == "updater_bootstrap" and path.parent.name == "Discord":
        args = ["/bin/sh", str(resource_root() / "assets/linux/launch-discord.sh"), *args]
    return _spawn_host(args, path.parent, environment, directories["TMPDIR"], rect, parent, cancelled, app_root.parent.name)
