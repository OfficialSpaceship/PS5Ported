import os
import sys
from pathlib import Path


def packaged():
    return bool(getattr(sys, "frozen", False))


def resource_root():
    return Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))


def state_root():
    override = os.environ.get("PS5_STATE_ROOT")
    if override:
        return Path(override).expanduser().resolve()
    if packaged():
        appimage = os.environ.get("APPIMAGE")
        if appimage:
            return Path(appimage).expanduser().resolve().parent
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def console_root():
    override = os.environ.get("PS5_CONSOLE_ROOT")
    if override:
        return Path(override).expanduser().resolve()
    return state_root()


def game_drive():
    return console_root()


def system_drive():
    return Path("/")
