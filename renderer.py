import os
import time
from collections import OrderedDict
from functools import lru_cache

import pygame

from constants import WHITE, BLACK, TEXT_DIM, TOGGLE_ON, TOGGLE_OFF
from icons import draw_avatar, draw_gamepad_btn, draw_system_icon
from runtime_paths import resource_root

_FONT_CACHE = {}
_TEXT_CACHE = OrderedDict()
_IMAGE_CACHE = OrderedDict()


class UILayout:
    def __init__(self, width, height):
        self.width, self.height = width, height
        self.scale = min(width / 1920, height / 1080)
        self.left = (width - 1920 * self.scale) / 2
        self.top = (height - 1080 * self.scale) / 2

    def px(self, value):
        return max(1, round(value * self.scale))

    def x(self, value):
        return round(self.left + value * self.scale)

    def y(self, value):
        return round(self.top + value * self.scale)

    def point(self, x, y):
        return self.x(x), self.y(y)

    def rect(self, x, y, width, height):
        return pygame.Rect(self.x(x), self.y(y), self.px(width), self.px(height))

    def text(self, surface, text, x, y, size=24, color=WHITE, **kwargs):
        if kwargs.get("max_width"):
            kwargs["max_width"] = self.px(kwargs["max_width"])
        return draw_text(surface, text, self.point(x, y), self.px(size), color, **kwargs)

    def icon(self, surface, name, x, y, size=32, color=WHITE, **kwargs):
        draw_system_icon(surface, name, self.rect(x, y, size, size), color, **kwargs)


def get_font(size, bold=False, weight=None):
    size = max(1, round(size))
    weight = weight or ("medium" if bold else "regular")
    key = size, weight
    if key not in _FONT_CACHE:
        suffix = {"light": "Light", "regular": "Regular", "medium": "Medium", "bold": "Bold"}.get(weight, "Regular")
        paths = [str(resource_root() / "assets/fonts" / f"NotoSans-{suffix}.ttf"),
                 f"/usr/share/fonts/noto/NotoSans-{suffix}.ttf",
                 f"/usr/share/fonts/truetype/noto/NotoSans-{suffix}.ttf",
                 "/usr/share/fonts/Adwaita/AdwaitaSans-Regular.ttf"]
        path = next((path for path in paths if os.path.isfile(path)), None)
        try:
            _FONT_CACHE[key] = pygame.font.Font(path, size) if path else pygame.font.SysFont("sans", size, bold=bold)
        except (pygame.error, OSError):
            _FONT_CACHE[key] = pygame.font.Font(None, size)
    return _FONT_CACHE[key]


def create_alpha_surface(width, height):
    return pygame.Surface((max(1, round(width)), max(1, round(height))), pygame.SRCALPHA)


@lru_cache(maxsize=96)
def _panel(size, color, radius, border, border_color):
    work = create_alpha_surface(size[0] * 2, size[1] * 2)
    pygame.draw.rect(work, color, work.get_rect(), border_radius=radius * 2)
    if border and border_color:
        pygame.draw.rect(work, border_color, work.get_rect(), width=border * 2, border_radius=radius * 2)
    return pygame.transform.smoothscale(work, size)


def draw_rounded_rect(surface, color, rect, radius=12, border=0, border_color=None):
    rect = pygame.Rect(rect)
    if rect.width <= 0 or rect.height <= 0:
        return
    image = _panel(rect.size, tuple(color), max(0, round(radius)), max(0, round(border)),
                   tuple(border_color) if border_color else None)
    surface.blit(image, rect.topleft)


@lru_cache(maxsize=48)
def _focus_edge(size, radius, stroke):
    work = create_alpha_surface(size[0] * 2, size[1] * 2)
    pygame.draw.rect(work, WHITE, work.get_rect(), stroke * 2, border_radius=radius * 2)
    edge = pygame.transform.smoothscale(work, size)
    ramp = create_alpha_surface(1, 3)
    for y, alpha in enumerate((255, 224, 116)):
        ramp.set_at((0, y), (*WHITE, alpha))
    edge.blit(pygame.transform.smoothscale(ramp, size), (0, 0), special_flags=pygame.BLEND_RGBA_MULT)
    return edge


def draw_focus_ring(surface, rect, radius=12, strength=255):
    scale = min(surface.get_width() / 1920, surface.get_height() / 1080)
    pad, stroke = max(3, round(6 * scale)), max(2, round(2.7 * scale))
    outer = pygame.Rect(rect).inflate(2 * pad, 2 * pad)
    edge = _focus_edge(outer.size, radius + pad, stroke)
    edge.set_alpha(strength)
    surface.blit(edge, outer)


def draw_text(surface, text, pos, font_size=18, color=WHITE, anchor="topleft", bold=False,
              max_width=None, weight=None):
    font = get_font(font_size, bold, weight)
    text = str(text)
    if max_width and font.size(text)[0] > max_width:
        low, high = 0, len(text)
        while low < high:
            middle = (low + high + 1) // 2
            if font.size(text[:middle] + "…")[0] <= max_width:
                low = middle
            else:
                high = middle - 1
        text = text[:low].rstrip() + "…"
    rgb = tuple(color[:3])
    key = (text, max(1, round(font_size)), bold, weight, rgb)
    if key not in _TEXT_CACHE:
        _TEXT_CACHE[key] = font.render(text, True, rgb)
        if len(_TEXT_CACHE) > 768:
            _TEXT_CACHE.popitem(last=False)
    image = _TEXT_CACHE[key]
    _TEXT_CACHE.move_to_end(key)
    image.set_alpha(max(0, min(255, round(color[3]))) if len(color) == 4 else 255)
    rect = image.get_rect()
    setattr(rect, anchor, (round(pos[0]), round(pos[1])))
    surface.blit(image, rect)
    image.set_alpha(255)
    return rect


def draw_wrapped_text(surface, text, pos, max_width, font_size=24, color=TEXT_DIM,
                      line_height=None, max_lines=3, weight=None):
    font = get_font(font_size, weight=weight)
    line_height = line_height or round(font_size * 1.5)
    words = str(text).split()
    lines, current = [], ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if current and font.size(candidate)[0] > max_width:
            lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    for index, line in enumerate(lines[:max_lines]):
        if index == max_lines - 1 and len(lines) > max_lines:
            line += "…"
        draw_text(surface, line, (pos[0], pos[1] + index * line_height), font_size, color,
                  max_width=max_width, weight=weight)
    return len(lines[:max_lines]) * line_height


@lru_cache(maxsize=64)
def _rounded_mask(size, radius):
    mask = create_alpha_surface(size[0] * 2, size[1] * 2)
    pygame.draw.rect(mask, WHITE, mask.get_rect(), border_radius=radius * 2)
    return pygame.transform.smoothscale(mask, size)


def draw_image(surface, image, rect, radius=12, shade=0):
    rect = pygame.Rect(rect)
    key = (image, rect.size, radius, shade)
    if key not in _IMAGE_CACHE:
        card = pygame.transform.smoothscale(image, rect.size).convert_alpha()
        if shade:
            card.fill((255 - shade, 255 - shade, 255 - shade), special_flags=pygame.BLEND_RGB_MULT)
        card.blit(_rounded_mask(rect.size, radius), (0, 0), special_flags=pygame.BLEND_RGBA_MULT)
        _IMAGE_CACHE[key] = card
        used = sum(value.get_width() * value.get_height() * 4 for value in _IMAGE_CACHE.values())
        while len(_IMAGE_CACHE) > 1 and (len(_IMAGE_CACHE) > 96 or used > 40 * 1024 * 1024):
            _, removed = _IMAGE_CACHE.popitem(last=False)
            used -= removed.get_width() * removed.get_height() * 4
    _IMAGE_CACHE.move_to_end(key)
    surface.blit(_IMAGE_CACHE[key], rect)


def clear_renderer_cache():
    _FONT_CACHE.clear()
    _TEXT_CACHE.clear()
    _IMAGE_CACHE.clear()
    _panel.cache_clear()
    _focus_edge.cache_clear()
    _rounded_mask.cache_clear()


def draw_button(surface, rect, label, focused=False, icon=None, primary=False, font_size=24):
    rect = pygame.Rect(rect)
    bright = primary or focused
    fill = (245, 246, 248, 255) if bright else (255, 255, 255, 24)
    ink = (22, 24, 29) if bright else WHITE
    draw_rounded_rect(surface, fill, rect, rect.height // 2,
                      0 if bright else 1, (255, 255, 255, 38))
    if focused:
        draw_focus_ring(surface, rect, rect.height // 2)
    if icon:
        size = round(rect.height * 0.40)
        draw_system_icon(surface, icon, (rect.x + round(rect.height * 0.32), rect.centery - size // 2, size, size), ink)
        text_x = rect.x + round(rect.height * 0.90)
        draw_text(surface, label, (text_x, rect.centery), font_size, ink, anchor="midleft", bold=True)
    else:
        draw_text(surface, label, rect.center, font_size, ink, anchor="center", bold=True)
    return rect


def draw_toggle(surface, pos, is_on, size=(54, 28)):
    width, height = size
    x, y = pos
    draw_rounded_rect(surface, (234, 236, 240) if is_on else (82, 85, 93), (x, y, width, height), height // 2)
    radius = max(2, (height - 6) // 2)
    cx = x + width - radius - 3 if is_on else x + radius + 3
    pygame.draw.circle(surface, (35, 38, 45) if is_on else (199, 202, 209), (cx, y + height // 2), radius)


def status_bar_positions(width, height):
    ui = UILayout(width, height)
    return {"games": ui.rect(72, 31, 166, 62), "media": ui.rect(270, 31, 156, 62),
            "search": ui.rect(1380, 32, 60, 60), "settings": ui.rect(1485, 32, 60, 60),
            "profile": ui.rect(1590, 32, 60, 60)}


def draw_status_bar(surface, width, active_tab="Games", focus=None, profile=None):
    ui = UILayout(width, surface.get_height())
    positions = status_bar_positions(width, surface.get_height())
    for tab, x in (("Games", 94), ("Media", 292)):
        selected = active_tab == tab
        if focus == tab.casefold():
            draw_rounded_rect(surface, (255, 255, 255, 19), positions[tab.casefold()], ui.px(28))
            draw_focus_ring(surface, positions[tab.casefold()], ui.px(28))
        ui.text(surface, tab, x, 61, 36, WHITE if selected else (198, 199, 205),
                anchor="midleft", weight="bold" if selected else "light")
    for name in ("search", "settings", "profile"):
        rect = positions[name]
        if focus == name:
            draw_rounded_rect(surface, (255, 255, 255, 20), rect, rect.height // 2)
            draw_focus_ring(surface, rect, rect.height // 2)
        if name == "profile":
            if profile:
                from profiles import avatar_for
                avatar = avatar_for(profile)
                draw_avatar(surface, rect.center, ui.px(24), avatar["color"], avatar["variant"])
            else:
                draw_avatar(surface, rect.center, ui.px(24))
        else:
            draw_system_icon(surface, name, rect.inflate(-ui.px(15), -ui.px(15)))
    ui.text(surface, time.strftime("%H:%M"), 1828, 61, 36, anchor="midright", weight="light")
    return positions


def draw_card(surface, x, y, width, height, game_data, selected=False, scale=1.0, alpha=255):
    from art import game_cover
    rect = pygame.Rect(x, y, round(width * scale), round(height * scale))
    draw_image(surface, game_cover(game_data, rect.size), rect, shade=0 if selected else 40)
    if selected:
        draw_focus_ring(surface, rect)


def draw_nav_hints(surface, width, height, hints=None, input_mode="keyboard", screen_type="home"):
    defaults = {
        "home": [("cross", "Select"), ("circle", "Back"), ("options", "Control Center"), ("triangle", "Settings")],
        "store": [("cross", "View App"), ("circle", "Back"), ("l1", "Previous Tab"), ("r1", "Next Tab")],
        "settings": [("cross", "Select"), ("circle", "Back")],
        "control_center": [("cross", "Select"), ("circle", "Close")],
        "browser": [("cross", "Open / Import"), ("circle", "Cancel")],
    }
    hints = hints if hints is not None else defaults.get(screen_type, defaults["home"])
    ui = UILayout(width, height)
    font_size = ui.px(19)
    font = get_font(font_size)
    key_names = {"cross": "Enter", "circle": "Esc", "options": "Tab", "triangle": "F1", "square": "F2", "l1": "Q", "r1": "E"}
    pieces = []
    for button, label in hints:
        key = key_names.get(button, button)
        badge_w = ui.px(28) if input_mode == "controller" else max(ui.px(32), font.size(key)[0] + ui.px(18))
        item_w = badge_w + ui.px(12) + font.size(label)[0] + ui.px(32)
        pieces.append((button, key, label, badge_w, item_w))
    x = ui.x(1828) - sum(piece[-1] for piece in pieces) + ui.px(32)
    cy = ui.y(1034)
    for button, key, label, badge_w, item_w in pieces:
        if input_mode == "controller":
            draw_gamepad_btn(surface, (x + badge_w // 2, cy), button, ui.px(14))
        else:
            draw_rounded_rect(surface, (255, 255, 255, 8), (x, cy - ui.px(16), badge_w, ui.px(32)),
                              ui.px(5), 1, (230, 231, 236, 100))
            draw_text(surface, key, (x + badge_w // 2, cy), ui.px(16), (223, 225, 231), anchor="center")
        draw_text(surface, label, (x + badge_w + ui.px(12), cy), font_size, (202, 204, 212), anchor="midleft")
        x += item_w
