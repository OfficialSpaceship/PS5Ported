import os
import platform
import shutil
from pathlib import Path

import pygame
from runtime_paths import console_root, system_drive


def storage_stats(path=None):
    path = str(path if path is not None else console_root())
    path = path if os.path.isdir(path) else os.path.expanduser("~")
    try:
        total, used, free = shutil.disk_usage(path)
    except OSError:
        total = used = free = 0
    return {"path": path, "total": total, "used": used, "free": free,
            "percent": used / total if total else 0.0}


def format_bytes(value):
    if value >= 1024 ** 4:
        return f"{value / 1024 ** 4:.2f} TB"
    return f"{value / 1024 ** 3:,.0f} GB"


def snapshot():
    controllers = []
    if pygame.joystick.get_init():
        for index in range(pygame.joystick.get_count()):
            try:
                controllers.append(pygame.joystick.Joystick(index).get_name())
            except pygame.error:
                pass
    interfaces = []
    try:
        for interface in Path("/sys/class/net").iterdir():
            if interface.name != "lo" and (interface / "operstate").read_text().strip() == "up":
                interfaces.append(interface.name)
    except OSError:
        pass
    return {"storage": storage_stats(), "system_storage": storage_stats(system_drive()),
            "controllers": controllers, "interfaces": interfaces,
            "platform": f"{platform.system()} {platform.release()}",
            "architecture": platform.machine()}
