from copy import deepcopy
import math

from storage import JSONStore

DEFAULT_SETTINGS = {"version": 1, "sound": True, "volume": .75, "motion": True}


def _valid_settings(data):
    return (isinstance(data, dict) and data.get("version") == 1
            and isinstance(data.get("sound"), bool) and isinstance(data.get("motion"), bool)
            and isinstance(data.get("volume"), (int, float)) and math.isfinite(data["volume"])
            and 0 <= data["volume"] <= 1)


class ConsolePreferences:
    def __init__(self, path):
        self.store = JSONStore(path, DEFAULT_SETTINGS, _valid_settings)

    @property
    def load_error(self):
        return self.store.load_error

    def apply(self, sound, home):
        settings = self.store.data
        sound.enabled = bool(sound.available and settings["sound"])
        sound.volume = settings["volume"]
        home.motion_enabled = settings["motion"]
        selected = settings.get("wallpaper")
        home.wallpaper = next((key for key, _ in home.WALLPAPERS if key == selected), "welcome")

    def save(self, sound, home):
        previous = deepcopy(self.store.data)
        data = {"version": 1, "sound": bool(sound.enabled) if sound.available else previous["sound"], "volume": sound.volume,
                "motion": bool(home.motion_enabled)}
        if home.wallpaper != "welcome":
            data["wallpaper"] = home.wallpaper
        if data == previous and self.store.path.is_file():
            return
        self.store.data = data
        try:
            self.store.save()
        except (OSError, ValueError):
            self.store.data = previous
            raise
