from functools import lru_cache

import numpy as np
import pygame
from PIL import Image, ImageDraw


PALETTES = {
    "remoteplay": ((38, 111, 167), (12, 35, 70), (125, 213, 255)),
    "spotify": ((25, 102, 77), (9, 44, 39), (131, 240, 182)),
    "discord": ((80, 73, 163), (37, 30, 83), (198, 178, 255)),
    "steam": ((38, 84, 123), (16, 35, 63), (123, 207, 240)),
    "vlc": ((150, 77, 42), (67, 31, 32), (255, 184, 125)),
    "media": ((49, 74, 109), (20, 34, 57), (150, 211, 244)),
}


class Pen:
    def __init__(self, img, light):
        self.d = ImageDraw.Draw(img)
        self.n = img.width / 96
        self.light = light
        self.ink = (248, 250, 255)

    def pts(self, values):
        return tuple(round(v * self.n) for v in values)

    def box(self, xy, r, fill=None, line=None, w=4):
        self.d.rounded_rectangle(self.pts(xy), round(r * self.n), fill=fill, outline=line,
                                 width=max(1, round(w * self.n)))

    def dot(self, x, y, r, fill):
        self.d.ellipse(self.pts((x - r, y - r, x + r, y + r)), fill=fill)

    def line(self, xy, ink, w=4):
        self.d.line([self.pts(p) for p in xy], fill=ink, width=max(1, round(w * self.n)), joint="curve")
        for x, y in xy:
            self.dot(x, y, (w - .35) / 2, ink)

    def shape(self, xy, ink):
        self.d.polygon([self.pts(p) for p in xy], fill=ink)


def remote(g):
    g.box((18, 24, 73, 60), 6, line=g.ink)
    g.line(((34, 69), (57, 69)), g.ink)
    g.line(((45.5, 60), (45.5, 69)), g.ink)
    g.box((55, 41, 78, 73), 5, fill=(18, 44, 76), line=g.light)
    g.line(((63, 65), (70, 65)), g.light, 2)


def music(g):
    g.line(((35, 62), (35, 32), (65, 25), (65, 55)), g.ink, 4.5)
    g.line(((35, 41), (65, 34)), g.ink, 4)
    g.d.ellipse(g.pts((20, 56, 37, 70)), fill=g.light)
    g.d.ellipse(g.pts((50, 49, 67, 63)), fill=g.light)


def chat(g):
    g.box((18, 23, 78, 63), 12, line=g.ink)
    g.shape(((29, 60), (48, 60), (29, 75)), g.ink)
    g.shape(((33, 59), (43, 59), (33, 67)), (46, 37, 99))
    for x, h in ((34, 7), (43, 15), (52, 22), (61, 10)):
        g.line(((x, 43 - h / 2), (x, 43 + h / 2)), g.light, 3.5)


def library(g):
    for x in (22, 52):
        for y in (22, 52):
            edge = g.light if (x, y) == (52, 22) else g.ink
            g.box((x, y, x + 22, y + 22), 4, line=edge, w=3.5)
    g.shape(((60, 27), (60, 39), (69, 33)), g.light)


def video(g):
    g.box((17, 25, 79, 71), 7, line=g.ink)
    g.box((35, 25, 61, 71), 0, line=g.ink, w=3)
    for x in (26, 70):
        for y in (36, 48, 60):
            g.line(((x - 1, y), (x + 1, y)), g.ink, 2.5)
    g.shape(((43, 39), (43, 57), (56, 48)), g.light)


def brand(g):
    g.box((18, 22, 78, 65), 8, line=g.ink, w=5)
    g.line(((39, 75), (57, 75)), g.ink, 4)
    g.line(((31, 43), (46, 43)), g.light, 4)
    g.line(((38.5, 35.5), (38.5, 50.5)), g.light, 4)
    g.dot(63, 43, 3.5, g.light)


GLYPHS = {"remoteplay": remote, "spotify": music, "discord": chat, "steam": library,
          "vlc": video, "media": video}


@lru_cache(maxsize=32)
def app_badge(kind, size):
    top, bottom, accent = PALETTES.get(kind, PALETTES["media"])
    n = size * 3
    img = Image.new("RGBA", (n, n))
    d = ImageDraw.Draw(img)
    for y in range(n):
        t = y / max(1, n - 1)
        rgb = tuple(round(a + (b - a) * t) for a, b in zip(top, bottom))
        d.line((0, y, n, y), fill=rgb)
    g = Pen(img, accent)
    edge = tuple(round(.63 * a + .37 * b) for a, b in zip(top, accent))
    g.box((1.5, 1.5, 94.5, 94.5), 19, line=edge, w=1.2)
    GLYPHS.get(kind, video)(g)
    mask = Image.new("L", img.size)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, n - 1, n - 1), round(n * .218), fill=255)
    img.putalpha(mask)
    return _surface(img, (size, size))


@lru_cache(maxsize=12)
def launcher_icon(size):
    img = Image.new("RGBA", (size * 3, size * 3))
    g = Pen(img, (133, 207, 255))
    g.box((5, 5, 91, 91), 22, fill=(18, 35, 61), line=(69, 119, 167), w=1.5)
    brand(g)
    return img.resize((size, size), Image.Resampling.LANCZOS)


@lru_cache(maxsize=12)
def launcher_mark(size):
    return pygame.image.frombytes(launcher_icon(size).tobytes(), (size, size), "RGBA")


def _surface(img, size):
    img = img.resize(size, Image.Resampling.LANCZOS)
    return pygame.image.frombytes(img.tobytes(), size, "RGBA")


def _gradient(size, top, bottom, at=(.53, .39), glow=15):
    w, h = size
    x = np.linspace(0, 1, w, dtype=np.float32)[:, None]
    y = np.linspace(0, 1, h, dtype=np.float32)[None, :]
    t = (.26 * x + .74 * y)[:, :, None]
    a, b = np.array(top, dtype=np.float32), np.array(bottom, dtype=np.float32)
    light = np.exp(-(((x - at[0]) / .36) ** 2 + ((y - at[1]) / .59) ** 2))
    rgb = a + (b - a) * t + light[:, :, None] * glow
    return pygame.surfarray.make_surface(rgb.clip(0, 255).astype(np.uint8))


@lru_cache(maxsize=36)
def _app_art(kind, size):
    w, h = size
    top, bottom, _ = PALETTES.get(kind, PALETTES["media"])
    bg = _gradient(size, tuple(round(c * .63) for c in top), bottom)
    n = max(1, round(min(w, h) * (.65 if w == h else .69)))
    mark = app_badge(kind, n)
    bg.blit(mark, mark.get_rect(center=(w // 2, h // 2)))
    return bg


def app_art(item, size=(640, 360)):
    w, h = size
    return _app_art(item.get("icon_type", "media"), (max(1, w), max(1, h)))


@lru_cache(maxsize=8)
def store_banner(size):
    w, h = size
    bg = _gradient(size, (19, 37, 62), (17, 28, 53), (.83, .52), 21)
    for kind, x, y in (("remoteplay", .672, .31), ("spotify", .771, .32), ("discord", .87, .31),
                       ("steam", .722, .70), ("vlc", .821, .69)):
        badge = app_badge(kind, max(1, round(h * .36)))
        bg.blit(badge, badge.get_rect(center=(round(w * x), round(h * y))))
    return bg


def clear_store_cache():
    for fn in (_app_art, app_badge, launcher_mark, store_banner):
        fn.cache_clear()
