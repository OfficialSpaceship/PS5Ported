from copy import deepcopy
import hashlib
from pathlib import Path
import re
import shutil

from app_host import external_environment, game_environment, is_wine_command
from storage import JSONStore
from wine_runtime import GameSetupError, NATIVE_OVERRIDES, WineProfiles, check_cancelled, safe_directory

FRAME_LIMITS = (0, 30, 60, 90, 120, 144, 165, 240)
DEFAULT_OPTIONS = {"display": "auto", "hud": False, "frame_limit": 0, "gamemode": True,
                   "wine_profile": "existing", "visual_cpp": False}


def game_key(game):
    return hashlib.sha256(str(game.get("id", game.get("cmd", ""))).encode()).hexdigest()[:24]


def valid_option(name, value):
    if name == "display":
        return value in ("auto", "gpu", "compat")
    if name == "wine_profile":
        return value in ("existing", "optimized")
    if name == "frame_limit":
        return type(value) is int and value in FRAME_LIMITS
    return name in ("hud", "gamemode", "visual_cpp") and type(value) is bool


def _valid_store(data):
    if (not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("defaults"), dict)
            or set(data["defaults"]) != set(DEFAULT_OPTIONS) or not isinstance(data.get("games"), dict)):
        return False
    if not all(valid_option(name, value) for name, value in data["defaults"].items()):
        return False
    if data["defaults"]["wine_profile"] != "existing" or data["defaults"]["visual_cpp"]:
        return False
    return all(isinstance(key, str) and re.fullmatch(r"[a-f0-9]{24}", key) and isinstance(options, dict)
               and all(valid_option(name, value) for name, value in options.items()) for key, options in data["games"].items())


class GamePerformance:
    def __init__(self, directory, profiles=None):
        self.directory = Path(directory).absolute()
        self.store = JSONStore(self.directory / "settings.json", {"version": 1, "defaults": DEFAULT_OPTIONS, "games": {}}, _valid_store)
        if self.directory.is_symlink() or self.store.path.is_symlink():
            self.store.load_error = "The game performance settings folder contains a link. It has been kept."
            self.store.data = {"version": 1, "defaults": dict(DEFAULT_OPTIONS), "games": {}}
        self.profiles = profiles or WineProfiles(self.directory)

    @property
    def load_error(self):
        return self.store.load_error

    def options(self, game=None):
        options = dict(self.store.data["defaults"])
        if game is not None:
            options.update(self.store.data["games"].get(game_key(game), {}))
        return options

    def set_option(self, name, value, game=None):
        if not valid_option(name, value):
            raise GameSetupError("Choose a supported game performance setting.")
        if game is None and name in ("wine_profile", "visual_cpp"):
            raise GameSetupError("Choose an individual game before changing its Wine profile.")
        safe_directory(self.directory, self.directory)
        previous = deepcopy(self.store.data)
        target = self.store.data["defaults"] if game is None else self.store.data["games"].setdefault(game_key(game), {})
        target[name] = value
        try:
            self.store.save()
        except (OSError, ValueError):
            self.store.data = previous
            raise

    def prepare_launch(self, game, arguments, environment, cancelled, parent, rect, progress=None):
        check_cancelled(cancelled)
        result = external_environment(environment)
        options = self.options(game)
        wine = is_wine_command(arguments)
        managed = False
        if wine and options["wine_profile"] == "optimized" and "WINEPREFIX" not in result:
            if self.load_error:
                raise GameSetupError("Game performance settings couldn't be read. Your saved settings have been kept.")
            prefix = self.profiles.ensure(game_key(game), arguments[0], result, parent, rect, cancelled, progress,
                                          visual_cpp=options["visual_cpp"])
            result["WINEPREFIX"] = str(prefix)
            managed = True
        result = game_environment(arguments, result)
        check_cancelled(cancelled)
        cache = safe_directory(self.directory / "cache" / game_key(game), self.directory)
        for key, folder in (("DXVK_SHADER_CACHE_PATH", "dxvk"), ("VKD3D_SHADER_CACHE_PATH", "vkd3d"),
                            ("MESA_SHADER_CACHE_DIR", "mesa"), ("__GL_SHADER_DISK_CACHE_PATH", "nvidia")):
            if key not in result:
                result[key] = str(safe_directory(cache / folder, self.directory))
        result.setdefault("__GL_SHADER_DISK_CACHE", "1")
        result.setdefault("PS5_GAME_DISPLAY_MODE", options["display"])
        if options["hud"]:
            result.setdefault("DXVK_HUD", "fps,frametimes,devinfo")
        if options["frame_limit"]:
            limit = str(options["frame_limit"])
            if "DXVK_CONFIG_FILE" not in result:
                result.setdefault("DXVK_CONFIG", "; ".join(f"{key} = {limit}" for key in
                                  ("dxvk.maxFrameRate", "dxgi.maxFrameRate", "d3d9.maxFrameRate")))
            result.setdefault("VKD3D_FRAME_RATE", limit)
        if wine:
            result.setdefault("WINEDEBUG", "-all")
            result.setdefault("WINEESYNC", "1")
            result.setdefault("WINEFSYNC", "1")
            result.setdefault("DXVK_LOG_LEVEL", "warn")
            if managed:
                result.setdefault("WINEDLLOVERRIDES", NATIVE_OVERRIDES)
        command = list(arguments)
        gamemode = shutil.which("gamemoderun", path=result.get("PATH")) if options["gamemode"] else None
        if gamemode and Path(command[0]).name != "gamemoderun":
            command.insert(0, gamemode)
        if progress:
            progress("Starting game…")
        return command, result
