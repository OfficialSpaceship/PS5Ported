import gzip
import io
import json
import math
import os
import zlib
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path

import numpy as np
import pygame
from runtime_paths import resource_root

ROOT = resource_root()
ASSETS = ROOT / "assets"
try:
    CATALOG = json.loads((ASSETS / "catalog.json").read_text())
except (OSError, ValueError):
    CATALOG = {}

_HERO_CACHE = OrderedDict()
_COVER_CACHE = OrderedDict()
_GALLERY_CACHE = OrderedDict()


def _normalise(text):
    return "".join(char for char in str(text).casefold() if char.isalnum())


def game_visual(item):
    title = item.get("title", "Game") if isinstance(item, dict) else str(item)
    identity = item.get("id") if isinstance(item, dict) else None
    if identity in CATALOG:
        return {"key": identity, **CATALOG[identity]}
    name = _normalise(title)
    for key, data in CATALOG.items():
        if name in {_normalise(value) for value in [data["title"], *data.get("aliases", [])]}:
            return {"key": key, **data}
    color = item.get("color", (95, 127, 161)) if isinstance(item, dict) else (95, 127, 161)
    return {"key": name, "title": title, "accent": color, "tagline": "", "publisher": ""}


def load_art(path):
    path = Path(path)
    if not path.is_absolute():
        path = ROOT / path
    return _load_art(str(path))


@lru_cache(maxsize=40)
def _load_art(path):
    path = Path(path)
    try:
        if str(path).endswith(".gz"):
            image = pygame.image.load(io.BytesIO(gzip.decompress(path.read_bytes())), "image.bmp")
        else:
            image = pygame.image.load(str(path))
        if pygame.display.get_surface() is not None:
            return image.convert_alpha() if image.get_flags() & pygame.SRCALPHA else image.convert()
        return image
    except (pygame.error, OSError, EOFError, ValueError, zlib.error):
        return None


def _asset_path(item, role):
    if isinstance(item, dict):
        custom = item.get(f"{role}_path") or item.get(role)
        if isinstance(custom, str):
            return os.path.expanduser(custom)
    return str(ASSETS / f"{game_visual(item)['key']}-{role}.bmp.gz")


def has_art(item):
    return any(load_art(_asset_path(item, role)) is not None for role in ("cover", "hero", "gallery"))


def clear_art_cache():
    _load_art.cache_clear()
    _logo.cache_clear()
    _HERO_CACHE.clear()
    _COVER_CACHE.clear()
    _GALLERY_CACHE.clear()
    ambient_wallpaper.cache_clear()
    cinematic_shade.cache_clear()
    tile_material.cache_clear()
    from icons import clear_icon_cache
    from store import clear_store_cache
    clear_icon_cache()
    clear_store_cache()


def fit_image(image, size, position=(0.5, 0.5)):
    width, height = (max(1, round(value)) for value in size)
    ratio = max(width / image.get_width(), height / image.get_height())
    scaled = pygame.transform.smoothscale(image, (max(width, math.ceil(image.get_width() * ratio)),
                                                 max(height, math.ceil(image.get_height() * ratio))))
    x = round((scaled.get_width() - width) * position[0])
    y = round((scaled.get_height() - height) * position[1])
    return scaled.subsurface((x, y, width, height)).copy()


def _remember(cache, key, surface, count, budget=80 * 1024 * 1024):
    cache[key] = surface
    cache.move_to_end(key)
    used = sum(value.get_width() * value.get_height() * 4 for value in cache.values())
    while len(cache) > 1 and (len(cache) > count or used > budget):
        _, removed = cache.popitem(last=False)
        used -= removed.get_width() * removed.get_height() * 4
    return surface


@lru_cache(maxsize=5)
def ambient_wallpaper(width, height, theme="welcome", accent=(108, 130, 158)):
    w, h = min(width, 1280), min(height, 720)
    x = np.linspace(0, 1, w, dtype=np.float32)[:, None]
    y = np.linspace(0, 1, h, dtype=np.float32)[None, :]
    welcome = theme == "welcome"
    tint = np.array((22, 104, 244) if welcome else accent, np.float32)
    strength = .58 if welcome else .44 if theme in ("accounts", "media", "store") else .24
    base = np.zeros((w, h, 3), dtype=np.float32)
    base[:] = (5, 7, 15) if welcome else (7, 9, 14)
    field = (0.10 + .76 * x) * np.exp(-((y - .28) / .44) ** 2)
    base += field[..., None] * tint * (.43 * strength)
    spine = .35 + .12 * np.sin(5.9 * x - 1.86) - .08 * x
    for i, (offset, slope, power) in enumerate(((-.21, .30, .26), (-.12, .22, .36),
                                               (.12, -.25, .52), (.19, -.32, .76), (.32, -.41, .44))):
        d = y - (spine + offset + slope * x + .06 * np.sin(x * 7 + i * .48))
        spread = .025 + .115 * (x - .37) ** 2
        face = np.exp(-np.abs(d) / spread) * np.where(d < 0, 1., .16).astype(np.float32)
        edge = np.exp(-np.abs(d) * (145 + i * 35))
        light = strength * power * (.12 + .88 * np.sin(x * 3.5 - i * .4) ** 2)
        base += (light * face)[..., None] * tint
        base += (light * edge)[..., None] * (tint * .40 + 66)
    base *= (1 - .79 * np.clip((y - .34) / .66, 0, 1))[..., None]
    rng = np.random.default_rng(214)
    base += rng.normal(0, .16, (w, h, 1)).astype(np.float32)
    result = pygame.surfarray.make_surface(np.clip(base, 0, 255).astype(np.uint8))
    return pygame.transform.smoothscale(result, (width, height))


@lru_cache(maxsize=24)
def tile_material(color=(41, 43, 49)):
    x = np.linspace(0, 1, 256, dtype=np.float32)[:, None]
    y = x.T
    ramp = (1.18 - .46 * x - .33 * y + .12 * np.sin(4 * y + x))
    pixels = ramp[..., None] * np.array(color, np.float32)
    return pygame.surfarray.make_surface(np.clip(pixels, 0, 255).astype(np.uint8))


@lru_cache(maxsize=6)
def cinematic_shade(width, height, mode="hero"):
    x = np.linspace(0, 1, width, dtype=np.float32)[:, None]
    y = np.linspace(0, 1, height, dtype=np.float32)[None, :]
    if mode == "hero":
        left = np.clip(1.0 - x / .70, 0, 1) ** 1.3 * .81
        top = np.clip(1.0 - y / .33, 0, 1) ** 1.6 * .76
        bottom = np.clip((y - .49) / .51, 0, 1) ** 1.45 * .98
        opacity = 1 - (1 - left) * (1 - top) * (1 - bottom)
    elif mode == "dock":
        opacity = np.broadcast_to(.64 * np.clip(1 - y / .28, 0, 1) ** 2 +
                                  np.clip((y - .44) / .41, 0, 1) ** 2, (width, height))
    elif mode == "widget":
        opacity = np.broadcast_to(.68 * np.clip(1 - y / .46, 0, 1) ** 2 +
                                  .91 * np.clip((y - .40) / .6, 0, 1), (width, height))
    else:
        opacity = np.broadcast_to(np.clip((y - 0.20) / 0.8, 0, 1) ** 1.2 * 0.88, (width, height))
    shade = pygame.Surface((width, height), pygame.SRCALPHA)
    shade.fill((4, 6, 9, 0))
    pixels = pygame.surfarray.pixels_alpha(shade)
    pixels[:] = np.clip(opacity * 255, 0, 255).astype(np.uint8)
    del pixels
    return shade


def create_hero_wallpaper(title, width, height):
    path = _asset_path(title, "hero")
    visual = game_visual(title)
    key = (path, width, height, tuple(visual["accent"]))
    if key in _HERO_CACHE:
        _HERO_CACHE.move_to_end(key)
        return _HERO_CACHE[key]
    source = load_art(path)
    if isinstance(title, dict) and (title.get("is_store") or title.get("is_importer")):
        theme = "store" if title.get("is_store") else "importer"
        accent = (27, 95, 205) if theme == "store" else (56, 92, 131)
        result = ambient_wallpaper(width, height, theme, accent).copy()
        from icons import draw_system_icon
        icon = "store" if theme == "store" else "add_game"
        size = round(min(width, height) * .30)
        rect = pygame.Rect(0, 0, size, size)
        rect.center = (round(width * .79), round(height * .44))
        draw_system_icon(result, icon, rect, (234, 241, 252))
    elif source is None:
        theme = "welcome" if visual["title"] in ("Welcome", "Welcome Hub") else visual["key"]
        accent = (108, 130, 158) if theme == "welcome" else tuple(visual["accent"])
        result = ambient_wallpaper(width, height, theme, accent)
    else:
        result = fit_image(source, (width, height))
        result.blit(cinematic_shade(width, height), (0, 0))
    return _remember(_HERO_CACHE, key, result, 6)


def game_cover(item, size=(256, 256)):
    path = _asset_path(item, "cover")
    fallback = _asset_path(item, "hero")
    size = tuple(max(1, round(value)) for value in size)
    identity = str(item.get("id", game_visual(item)["key"])) if isinstance(item, dict) else game_visual(item)["key"]
    key = (path, fallback, size, identity)
    if key in _COVER_CACHE:
        _COVER_CACHE.move_to_end(key)
        return _COVER_CACHE[key]
    if isinstance(item, dict) and item.get("icon_type"):
        from store_art import app_art
        return _remember(_COVER_CACHE, key, app_art(item, size), 80, 20 * 1024 * 1024)
    source = load_art(path) or load_art(fallback)
    if source:
        result = fit_image(source, size)
    else:
        visual = game_visual(item)
        from renderer import draw_text, get_font
        palette = ((159, 51, 45), (41, 104, 140), (41, 113, 98), (104, 68, 138), (148, 92, 44))
        color = palette[zlib.crc32(visual["key"].encode()) % len(palette)]
        result = pygame.transform.smoothscale(tile_material(color), size)
        words = visual["title"].upper().split() or ["?"]
        lines = words if len(words) <= 2 else ["".join(word[0] for word in words[:4])]
        unit = min(size)
        size_pt = max(1, round(unit * .30))
        longest = max(get_font(size_pt, weight="bold").size(line)[0] for line in lines)
        size_pt = max(round(unit * .14), round(size_pt * min(1, size[0] * .86 / max(1, longest))))
        for i, line in enumerate(lines):
            center = (size[0] // 2, size[1] / 2 + (i - (len(lines) - 1) * .5) * size_pt * 1.08)
            draw_text(result, line, center, size_pt, anchor="center", weight="bold", max_width=round(size[0] * .90))
    return _remember(_COVER_CACHE, key, result, 80, 20 * 1024 * 1024)


@lru_cache(maxsize=24)
def _logo(path, bounds):
    source = load_art(path)
    if source is None:
        return None
    ratio = min(bounds[0] / source.get_width(), bounds[1] / source.get_height())
    result = pygame.transform.smoothscale(source, (max(1, round(source.get_width() * ratio)),
                                                   max(1, round(source.get_height() * ratio))))
    if result.get_flags() & pygame.SRCALPHA:
        pixels = pygame.surfarray.pixels3d(result)
        neutral = pixels.max(axis=2).astype(np.int16) - pixels.min(axis=2) < 32
        pixels[neutral] = (248, 249, 252)
        del pixels
    return result


def game_logo(item, bounds=(600, 180)):
    return _logo(_asset_path(item, "logo"), tuple(bounds))


def game_art(item, role, size):
    path, fallback = _asset_path(item, role), _asset_path(item, "hero")
    size = tuple(size)
    key = (path, fallback, size)
    if key in _GALLERY_CACHE:
        _GALLERY_CACHE.move_to_end(key)
        return _GALLERY_CACHE[key]
    source = load_art(path) or load_art(fallback)
    return _remember(_GALLERY_CACHE, key, fit_image(source, size) if source else game_cover(item, size),
                     32, 40 * 1024 * 1024)


def gallery_art(item, size):
    return game_art(item, "gallery", size)


def hero_art(item, size):
    return game_art(item, "hero", size)


def blur_surface(surface, strength=48):
    small = (max(1, surface.get_width() // strength), max(1, surface.get_height() // strength))
    return pygame.transform.smoothscale(pygame.transform.smoothscale(surface, small), surface.get_size())
