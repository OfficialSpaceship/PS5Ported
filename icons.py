from collections import OrderedDict
from functools import lru_cache
import math

import numpy as np
import pygame

WHITE = (255, 255, 255)
BLACK = (0, 0, 0)
PS_BLUE = (0, 112, 209)
PS_CYAN = (0, 190, 255)
GOLD = (255, 215, 0)
PLATINUM = (180, 230, 255)
SILVER = (205, 210, 220)
BRONZE = (205, 127, 50)
GREEN = (40, 220, 120)
RED = (235, 60, 60)
TEXT_DIM = (165, 165, 185)

_BADGE_CACHE = OrderedDict()


def _contour(start, *segments):
    points = [start]
    for segment in segments:
        if len(segment) == 2:
            points.append(segment)
            continue
        x0, y0 = points[-1]
        x1, y1, x2, y2, x3, y3 = segment
        for i in range(1, 17):
            t = i / 16
            u = 1 - t
            points.append((u**3*x0 + 3*u*u*t*x1 + 3*u*t*t*x2 + t**3*x3,
                           u**3*y0 + 3*u*u*t*y1 + 3*u*t*t*y2 + t**3*y3))
    return points


class _Glyph:
    def __init__(self, pixels, color=WHITE):
        self.scale = pixels / 48
        self.ink = tuple(color)
        self.cut = (*self.ink[:3], 0)
        self.image = pygame.Surface((pixels, pixels), pygame.SRCALPHA)
        self.image.fill(self.cut)

    def point(self, x, y):
        return round(x * self.scale), round(y * self.scale)

    def box(self, x, y, w, h):
        left, top = self.point(x, y)
        right, bottom = self.point(x + w, y + h)
        return pygame.Rect(left, top, right - left, bottom - top)

    def rect(self, x, y, w, h, radius=0, stroke=0, ink=None):
        pygame.draw.rect(self.image, ink or self.ink, self.box(x, y, w, h),
                         round(stroke * self.scale), border_radius=round(radius * self.scale))

    def circle(self, x, y, radius, stroke=0, ink=None):
        pygame.draw.circle(self.image, ink or self.ink, self.point(x, y),
                           round(radius * self.scale), round(stroke * self.scale))

    def oval(self, x, y, w, h, ink=None):
        pygame.draw.ellipse(self.image, ink or self.ink, self.box(x, y, w, h))

    def shape(self, *nodes, ink=None):
        pygame.draw.polygon(self.image, ink or self.ink, [self.point(*p) for p in _contour(*nodes)])

    def bar(self, a, b, width, ink=None):
        x, y = a
        u, v = b
        half = width / (2 * math.hypot(u - x, v - y))
        dx, dy = (y - v) * half, (u - x) * half
        self.shape((x + dx, y + dy), (u + dx, v + dy), (u - dx, v - dy), (x - dx, y - dy), ink=ink)

    def arc(self, x, y, radius, start, end, width):
        angles = [math.radians(start + (end - start) * i / 48) for i in range(49)]
        outer = [(x + radius * math.cos(a), y + radius * math.sin(a)) for a in angles]
        inner = [(x + (radius - width) * math.cos(a), y + (radius - width) * math.sin(a)) for a in reversed(angles)]
        self.shape(*outer, *inner)

    def finish(self, size):
        return pygame.transform.smoothscale(self.image, (size, size))


def _face_cutout(g, name, x, y, span, weight, tilt=0):
    r = span / 2
    if name == 'circle':
        g.circle(x, y, r, weight, g.cut)
    elif name == 'square':
        g.rect(x - r, y - r, span, span, stroke=weight, ink=g.cut)
    elif name == 'cross':
        r -= weight * 0.35
        for d in (-r, r):
            g.bar((x - r, y - d), (x + r, y + d), weight, g.cut)
    elif name == 'triangle':
        c, s = math.cos(tilt), math.sin(tilt)
        for side, ink in ((span, g.cut), (span - 2 * math.sqrt(3) * weight, g.ink)):
            h = side * math.sqrt(3) / 2
            vertices = ((0, -2*h/3), (-side/2, h/3), (side/2, h/3))
            g.shape(*[(x + c*u - s*v, y + s*u + c*v) for u, v in vertices], ink=ink)


def _face_mark(g, name, x, y, span, weight):
    r = span / 2
    if name == 'circle':
        g.circle(x, y, r, weight)
    elif name == 'square':
        g.rect(x - r, y - r, span, span, stroke=weight)
    elif name == 'cross':
        for diagonal in (-r, r):
            g.bar((x - r, y - diagonal), (x + r, y + diagonal), weight)
    elif name == 'triangle':
        h = span * math.sqrt(3) / 2
        vertices = ((0, -2*h/3), (-span/2, h/3), (span/2, h/3))
        g.shape(*[(x + u, y + v) for u, v in vertices])
        inner = span - 2 * math.sqrt(3) * weight
        h = inner * math.sqrt(3) / 2
        vertices = ((0, -2*h/3), (-inner/2, h/3), (inner/2, h/3))
        g.shape(*[(x + u, y + v) for u, v in vertices], ink=g.cut)


def get_anti_aliased_btn_badge(btn_type, size=26):
    btn_type = {'x': 'cross', 'o': 'circle', 'y': 'triangle', 'sq': 'square'}.get(btn_type, btn_type)
    key = (btn_type, size)
    if key in _BADGE_CACHE:
        _BADGE_CACHE.move_to_end(key)
        return _BADGE_CACHE[key]

    g = _Glyph(max(192, size * 4), (243, 244, 246))
    if btn_type in ('l1', 'r1'):
        rim = (243, 244, 246, 80)
        g.rect(1, 9, 46, 30, 7, stroke=1.5, ink=rim)
        if btn_type == 'l1':
            g.shape((11, 15), (15, 15), (15, 29), (24, 29), (24, 33), (11, 33))
        else:
            g.shape((10, 33), (10, 15), (19, 15), (27, 15, 27, 24, 21, 26),
                    (26, 33), (21, 33), (17, 27), (14, 27), (14, 33))
            g.rect(14, 18.5, 7, 5, 2)
        g.shape((28, 18), (33, 15), (36, 15), (36, 33), (32, 33), (32, 20), (28, 22))
    elif btn_type == 'options':
        g.rect(12, 3, 24, 42, 12, stroke=3.5)
        for y in (17, 24, 31):
            g.rect(18, y - 1.5, 12, 3, 1)
    else:
        g.circle(24, 24, 22, 1.35, (243, 244, 246, 63))
        spans = {'circle': 25, 'cross': 23, 'square': 21, 'triangle': 28}
        _face_mark(g, btn_type, 24, 24, spans.get(btn_type, 26), 3.1)

    badge = g.finish(size)
    _BADGE_CACHE[key] = badge
    while len(_BADGE_CACHE) > 32:
        _BADGE_CACHE.popitem(last=False)
    return badge

def draw_gamepad_btn(surface, center, btn_type, radius=13):
    size = radius * 2
    badge = get_anti_aliased_btn_badge(btn_type, size=size)
    cx, cy = center
    surface.blit(badge, (cx - radius, cy - radius))

def draw_three_dots(surface, center, radius=3, spacing=7, color=WHITE):
    cx, cy = center
    pygame.draw.circle(surface, color, (cx - spacing, cy), radius)
    pygame.draw.circle(surface, color, (cx, cy), radius)
    pygame.draw.circle(surface, color, (cx + spacing, cy), radius)

def draw_gear(surface, center, radius=12, color=WHITE):
    cx, cy = center
    num_teeth = 6
    for i in range(num_teeth):
        angle = i * (2 * math.pi / num_teeth)
        tx = cx + math.cos(angle) * radius
        ty = cy + math.sin(angle) * radius
        pygame.draw.circle(surface, color, (int(tx), int(ty)), max(2, int(radius * 0.35)))
    pygame.draw.circle(surface, color, (cx, cy), int(radius * 0.85))
    pygame.draw.circle(surface, (15, 15, 25), (cx, cy), int(radius * 0.38))

def draw_search(surface, center, radius=11, color=WHITE):
    cx, cy = center
    r = int(radius * 0.65)
    pygame.draw.circle(surface, color, (cx - 2, cy - 2), r, width=2)
    start_x = cx - 2 + int(math.cos(math.pi / 4) * r)
    start_y = cy - 2 + int(math.sin(math.pi / 4) * r)
    end_x = start_x + int(radius * 0.6)
    end_y = start_y + int(radius * 0.6)
    pygame.draw.line(surface, color, (start_x, start_y), (end_x, end_y), 3)

def draw_store_bag(surface, rect, color=WHITE, bag_color=PS_BLUE):
    x, y, w, h = rect
    bag_rect = pygame.Rect(x + w * 0.15, y + h * 0.3, w * 0.7, h * 0.65)
    pygame.draw.rect(surface, bag_color, bag_rect, border_radius=6)

    handle_rect = pygame.Rect(x + w * 0.28, y + h * 0.1, w * 0.44, h * 0.4)
    pygame.draw.arc(surface, color, handle_rect, 0, math.pi, 2)

    bcx = bag_rect.centerx
    bcy = bag_rect.centery
    pygame.draw.line(surface, WHITE, (bcx - 6, bcy), (bcx + 6, bcy), 2)
    pygame.draw.line(surface, WHITE, (bcx, bcy - 6), (bcx, bcy + 6), 2)

def draw_wifi(surface, center, radius=12, color=WHITE, strength=3):
    cx, cy = center
    pygame.draw.circle(surface, color, (cx, cy + radius - 2), 2)
    for i in range(1, strength + 1):
        r = int(radius * (i / strength))
        arc_rect = pygame.Rect(cx - r, (cy + radius - 2) - r, r * 2, r * 2)
        pygame.draw.arc(surface, color, arc_rect, math.pi * 0.25, math.pi * 0.75, 2)

def draw_battery(surface, rect, percent=85, color=GREEN):
    x, y, w, h = rect
    pygame.draw.rect(surface, (200, 200, 210), (x, y, w - 3, h), width=1, border_radius=3)
    pygame.draw.rect(surface, (200, 200, 210), (x + w - 3, y + h // 4, 3, h // 2), border_top_right_radius=2, border_bottom_right_radius=2)
    fill_w = max(0, int((w - 7) * (percent / 100.0)))
    if fill_w > 0:
        fill_col = color if percent > 25 else RED
        pygame.draw.rect(surface, fill_col, (x + 2, y + 2, fill_w, h - 4), border_radius=2)

def draw_trophy(surface, rect, color=GOLD):
    x, y, w, h = rect
    cx = x + w // 2
    cup_rect = pygame.Rect(x + w * 0.25, y + h * 0.15, w * 0.5, h * 0.42)
    pygame.draw.arc(surface, color, cup_rect, math.pi, 2 * math.pi, int(w * 0.25))
    pygame.draw.rect(surface, color, (x + w * 0.25, y + h * 0.15, w * 0.5, h * 0.22))

    handle_l = pygame.Rect(x + w * 0.12, y + h * 0.18, w * 0.25, h * 0.25)
    handle_r = pygame.Rect(x + w * 0.63, y + h * 0.18, w * 0.25, h * 0.25)
    pygame.draw.arc(surface, color, handle_l, math.pi * 0.5, math.pi * 1.5, 2)
    pygame.draw.arc(surface, color, handle_r, -math.pi * 0.5, math.pi * 0.5, 2)

    pygame.draw.rect(surface, color, (cx - 2, y + h * 0.55, 4, h * 0.2))
    base_rect = pygame.Rect(x + w * 0.2, y + h * 0.75, w * 0.6, h * 0.15)
    pygame.draw.rect(surface, color, base_rect, border_radius=2)

def draw_mini_trophy(surface, center, tier="gold", size=18):
    cx, cy = center
    half = size // 2
    colors = {
        "platinum": PLATINUM,
        "gold": GOLD,
        "silver": SILVER,
        "bronze": BRONZE
    }
    col = colors.get(tier.lower(), GOLD)
    draw_trophy(surface, (cx - half, cy - half, size, size), color=col)


_METALS = {
    'gold': ('351c0b', '744316', 'ae752e', 'd9a951', 'ffe897', 'fffef1'),
    'silver': ('141820', '3b4049', '666c75', '999fa8', 'd3dae1', 'ffffff'),
    'bronze': ('37171a', '73352c', 'ac6050', 'd68870', 'ffc8aa', 'fff9f2'),
    'platinum': ('15212a', '444f56', '81898d', 'b7c0c4', 'e1f3f4', 'ffffff'),
}


def _cup(g, polish, grade):
    thickness = {'gold': 2.6, 'silver': 2.2, 'bronze': 1.9}[grade]
    for side in (-1, 1):
        outer = 24 + side * 19.5
        inner = outer - side * thickness
        grip = 24 + side * 8
        g.shape((grip, 3.6), (24 + side * 16.5, 3.6), (outer, 3.6, outer, 5.5, outer, 7),
                (outer, 16, 24 + side * 13, 25, 24 + side * 2, 28),
                (24 + side * 11, 23, inner, 16, inner, 8.2),
                (inner, 7.2, inner, 6.5, inner - side * 1.4, 6.5), (grip, 6.5))

    def handles(x, y):
        edge = np.abs(x) + 0.031 * (y - 7)**2
        return (0.29 + 0.09 * np.cos(edge * 2.7) + 0.36 * np.exp(-((y - 4) / .55)**2)
                + 0.23 * np.exp(-((edge - 19) / .48)**2) - .07 * x / 20)

    polish(handles)
    g.shape((20, 26), (24, 29, 24, 39, 15.8, 45.5), (15.4, 46.4),
            (18, 47.3, 30, 47.3, 32.6, 46.4), (32.2, 45.5), (24, 39, 24, 29, 28, 26))

    def foot(x, y):
        u = x / (1.4 + 0.05 * (y - 34)**2)
        return (np.interp(u, [-1, -.72, -.42, -.06, .34, .71, 1], [.32, .72, .98, .53, .17, .84, .27])
                + np.interp(y, [26, 31, 37, 42, 43, 44, 45.5, 46.8], [-.4, -.12, 0, .06, -.2, .04, .13, -.33]))

    polish(foot)
    g.shape((14, 3.4), (16, 2.7, 32, 2.7, 34, 3.4), (34, 16, 33, 23, 25.2, 29),
            (24.6, 29.4, 23.4, 29.4, 22.8, 29), (15, 23, 14, 16, 14, 3.4))

    def bowl(x, y):
        u = x / (10 - .0005 * (y - 3)**3)
        base = np.interp(u, [-1, -.96, -.83, -.65, -.42, .03, .42, .74, .90, .98],
                         [.28, .65, .22, .39, .59, .45, .53, .30, .21, .53])
        highlight = .5 * np.exp(-((u + .44) / .14)**2 - ((y - 7) / 8)**2)
        rim = .26 * np.exp(-((y - 3.4 - x**2 * .004) / .43)**2)
        return base + highlight + rim - .006 * (y - 9) + .07 * np.cos(y / 3.7)

    polish(bowl)


def _platinum_crest(g, polish):
    for side in (-1, 1):
        def p(x, y):
            return 24 + side * x, y

        g.shape(p(0, 18), (*p(10, 21), *p(14.7, 15), *p(13.6, 8)),
                (*p(18.5, 16), *p(14, 22), *p(9, 26)),
                (*p(4, 31), *p(3, 39), *p(10.5, 45.8)), p(0, 46.5))
        g.shape(p(14.6, 22.4), (*p(4, 29), *p(7, 38), *p(11, 46)), p(7.1, 45),
                (*p(4, 34), *p(3.2, 28), *p(14.6, 22.4)))
    g.oval(13.3, 44.3, 21.4, 2.9)

    def blades(x, y):
        u = x / (4.1 + .031 * (y - 35)**2)
        return (np.interp(u, [-1.65, -1.45, -1.2, -.96, -.67, -.18, .18, .59, .96, 1.23, 1.46, 1.68],
                          [.31, .93, .22, .51, .78, .95, .47, .15, .63, .29, .87, .17])
                + np.interp(y, [9, 24, 34, 43.5, 45.5, 47], [-.18, .26, 0, -.18, .19, -.22]))

    polish(blades)
    g.circle(24, 13.5, 12.5)
    polish(lambda x, y: .65 - .24 * np.cos(np.arctan2(y - 13.5, x) * 3))
    g.circle(24, 13.5, 11.8)

    def enamel(x, y):
        radius = np.hypot(x, y - 13.5)
        return (.22 + (y / 28)**2 + .16 * np.cos(.26 * x + .21 * y)
                + .55 * np.exp(-((x + 5) / 3.3)**2 - ((y - 5) / 3.7)**2)
                + .36 * np.exp(-((radius - 11) / .68)**2))

    polish(enamel, ('041444', '163ba0', '267ada', '4dc9f5', '9ffaff', 'f1ffff'))


@lru_cache(maxsize=4)
def _trophy_art(grade):
    g = _Glyph(288)
    result = pygame.Surface(g.image.get_size(), pygame.SRCALPHA)

    def polish(light, colors=_METALS[grade]):
        i, j = np.nonzero(pygame.surfarray.pixels_alpha(g.image))
        t = light(i / g.scale - 24, j / g.scale)
        stops = np.linspace(0, 1, len(colors))
        channels = zip(*(bytes.fromhex(c) for c in colors))
        pygame.surfarray.pixels3d(result)[i, j] = np.column_stack([np.interp(t, stops, c) for c in channels])
        pygame.surfarray.pixels_alpha(result)[i, j] = 255
        g.image.fill((0, 0, 0, 0))

    platinum = grade == 'platinum'
    if platinum:
        _platinum_crest(g, polish)
    else:
        _cup(g, polish, grade)

    g.ink = (0, 0, 0, 0)
    g.cut = (236, 253, 255, 240) if platinum else (34, 17, 8, 105)
    _face_cutout(g, 'square', 20.4, 10.3, 5.8, 1)
    _face_cutout(g, 'triangle', 27.6, 11.2, 7.2, 1)
    _face_cutout(g, 'cross', 20.4, 17.5, 5.9, 1.1)
    _face_cutout(g, 'circle', 27.6, 17.5, 6.4, 1.1)
    result.blit(g.image, (0, 0))
    return result


@lru_cache(maxsize=64)
def _grade_image(grade, size):
    scale = {'silver': .95, 'bronze': .90}.get(grade, 1)
    side = max(1, round(size * scale))
    return pygame.transform.smoothscale(_trophy_art(grade), (side, side))


def draw_grade_trophy(surface, grade, rect):
    rect = pygame.Rect(rect)
    size = min(rect.size)
    if size > 0:
        image = _grade_image(grade, size)
        surface.blit(image, image.get_rect(midbottom=(rect.centerx, rect.centery + size - size // 2)))


def draw_sound(surface, rect, color=WHITE, active=True):
    x, y, w, h = rect
    cx = x + w // 2
    cy = y + h // 2
    cone_pts = [
        (x + w * 0.2, cy - h * 0.15),
        (x + w * 0.4, cy - h * 0.15),
        (x + w * 0.65, cy - h * 0.38),
        (x + w * 0.65, cy + h * 0.38),
        (x + w * 0.4, cy + h * 0.15),
        (x + w * 0.2, cy + h * 0.15)
    ]
    pygame.draw.polygon(surface, color, cone_pts)
    if active:
        pygame.draw.arc(surface, color, (cx, cy - h * 0.25, w * 0.4, h * 0.5), -math.pi * 0.35, math.pi * 0.35, 2)
        pygame.draw.arc(surface, color, (cx + w * 0.1, cy - h * 0.4, w * 0.55, h * 0.8), -math.pi * 0.35, math.pi * 0.35, 2)
    else:
        pygame.draw.line(surface, RED, (x + w * 0.15, y + h * 0.85), (x + w * 0.85, y + h * 0.15), 2)

def draw_mic(surface, rect, color=WHITE, muted=False):
    x, y, w, h = rect
    cx = x + w // 2
    cy = y + h * 0.4
    capsule = pygame.Rect(cx - w * 0.12, cy - h * 0.22, w * 0.24, h * 0.44)
    pygame.draw.rect(surface, color, capsule, border_radius=int(w * 0.12))
    cradle = pygame.Rect(cx - w * 0.22, cy - h * 0.1, w * 0.44, h * 0.4)
    pygame.draw.arc(surface, color, cradle, math.pi, 2 * math.pi, 2)
    pygame.draw.line(surface, color, (cx, cy + h * 0.3), (cx, y + h * 0.78), 2)
    pygame.draw.line(surface, color, (cx - w * 0.18, y + h * 0.78), (cx + w * 0.18, y + h * 0.78), 2)
    if muted:
        pygame.draw.line(surface, RED, (x + w * 0.15, y + h * 0.85), (x + w * 0.85, y + h * 0.15), 2)

def draw_controller(surface, rect, color=WHITE):
    x, y, w, h = rect
    cx = x + w // 2
    cy = y + h // 2
    body_rect = pygame.Rect(x + w * 0.15, y + h * 0.25, w * 0.7, h * 0.5)
    pygame.draw.rect(surface, color, body_rect, border_radius=int(w * 0.12))
    left_grip = [(x + w * 0.15, cy), (x + w * 0.08, y + h * 0.85), (x + w * 0.3, y + h * 0.82), (x + w * 0.32, cy + h * 0.15)]
    right_grip = [(x + w * 0.85, cy), (x + w * 0.92, y + h * 0.85), (x + w * 0.7, y + h * 0.82), (x + w * 0.68, cy + h * 0.15)]
    pygame.draw.polygon(surface, color, left_grip)
    pygame.draw.polygon(surface, color, right_grip)
    touch_rect = pygame.Rect(cx - w * 0.16, y + h * 0.28, w * 0.32, h * 0.22)
    pygame.draw.rect(surface, (20, 20, 32), touch_rect, border_radius=3)
    pygame.draw.circle(surface, (20, 20, 32), (int(cx - w * 0.14), int(cy + h * 0.2)), int(w * 0.08))
    pygame.draw.circle(surface, (20, 20, 32), (int(cx + w * 0.14), int(cy + h * 0.2)), int(w * 0.08))

def draw_power(surface, center, radius=12, color=WHITE):
    cx, cy = center
    r = int(radius * 0.8)
    rect = pygame.Rect(cx - r, cy - r, r * 2, r * 2)
    pygame.draw.arc(surface, color, rect, math.pi * 0.7, math.pi * 2.3, 2)
    pygame.draw.line(surface, color, (cx, cy - r - 2), (cx, cy), 2)

def draw_download(surface, rect, color=WHITE):
    x, y, w, h = rect
    cx = x + w // 2
    pygame.draw.line(surface, color, (cx, y + h * 0.18), (cx, y + h * 0.62), 2)
    pygame.draw.polygon(surface, color, [
        (cx - w * 0.22, y + h * 0.5),
        (cx + w * 0.22, y + h * 0.5),
        (cx, y + h * 0.72)
    ])
    pygame.draw.line(surface, color, (x + w * 0.18, y + h * 0.82), (x + w * 0.82, y + h * 0.82), 2)
    pygame.draw.line(surface, color, (x + w * 0.18, y + h * 0.7), (x + w * 0.18, y + h * 0.82), 2)
    pygame.draw.line(surface, color, (x + w * 0.82, y + h * 0.7), (x + w * 0.82, y + h * 0.82), 2)


_SYSTEM_ICON_CACHE = {}


def clear_icon_cache():
    _SYSTEM_ICON_CACHE.clear()
    _BADGE_CACHE.clear()
    _grade_image.cache_clear()
    _trophy_art.cache_clear()


def _pad(g, x, y, width, ink=None):
    path = _contour((0, 21.8), (1.2, 11.8, 1.2, 0, 9, 0),
                    (13.6, 0, 14.5, 3, 20, 3), (25.5, 3, 26.4, 0, 31, 0),
                    (38.8, 0, 38.8, 11.8, 40, 21.8), (40.5, 27, 34, 28, 31, 24),
                    (27.7, 19.6), (26.7, 18, 26.3, 18, 24, 18), (16, 18),
                    (13.7, 18, 13.3, 18, 12.3, 19.6), (9, 24), (6, 28, -.5, 27, 0, 21.8))
    g.shape(*[(x + u * width / 40, y + v * width / 40) for u, v in path], ink=ink)


def _notes(g, x, y, width):
    def note(u, v):
        return x + u * width, y + v * width

    g.shape(note(.22, .2), note(1, .1), note(1, .88), note(.91, .88), note(.91, .30),
            note(.31, .38), note(.31, .96), note(.22, .96))
    for u, v in ((.16, .96), (.85, .88)):
        g.circle(*note(u, v), .155 * width)


def _welcome(g):
    for x, y in ((4.5, 9), (4.5, 27.5), (23, 27.5)):
        g.rect(x, y, 16, 16)
    _face_cutout(g, 'square', 12.5, 17, 11.5, 1.8)
    _face_cutout(g, 'cross', 12.5, 35.5, 12.2, 2.1)
    _face_cutout(g, 'circle', 31, 35.5, 13, 1.9)
    tilt = math.radians(-15)
    c, s = math.cos(tilt), math.sin(tilt)
    g.shape(*[(34 + c*x - s*y, 14 + s*x + c*y) for x, y in ((-8, -8), (8, -8), (8, 8), (-8, 8))])
    _face_cutout(g, 'triangle', 34 - 2*s, 14 + 2*c, 14.2, 1.9, tilt)


def _library(g, apps):
    for x in (3.5, 16, 28.5):
        for y in (4.5, 17):
            g.rect(x, y, 9, 9)
    if apps:
        g.shape((21.5, 18.7), (44, 31), (44, 46), (21.5, 46), ink=g.cut)
        g.shape((25, 24), (44.5, 34), (25, 44))
    else:
        _pad(g, 13.5, 20.2, 35, g.cut)
        _pad(g, 17, 24, 27.5)


def _gear(g):
    g.circle(24, 24, 15.6)
    for i in range(8):
        angle = i * math.pi / 4
        c, s = math.cos(angle), math.sin(angle)
        tooth = ((14, -4.4), (19.6, -3.2), (20, -2.7), (20, 2.7), (19.6, 3.2), (14, 4.4))
        g.shape(*[(24 + c*x - s*y, 24 + s*x + c*y) for x, y in tooth])
    g.circle(24, 24, 8, ink=g.cut)


def _trophy_glyph(g):
    g.shape((4, 7), (44, 7), (44, 18, 37, 27, 27, 29),
            (25, 34, 28, 38, 31, 40), (31, 42), (17, 42), (17, 40),
            (20, 38, 23, 34, 21, 29), (11, 27, 4, 18, 4, 7))
    g.shape((8, 10.5), (14.5, 10.5), (14.5, 17, 16, 21, 18, 24.4), (12, 21, 9, 16, 8, 10.5), ink=g.cut)
    g.shape((40, 10.5), (33.5, 10.5), (33.5, 17, 32, 21, 30, 24.4), (36, 21, 39, 16, 40, 10.5), ink=g.cut)


def draw_system_icon(surface, name, rect, color=WHITE, active=True):
    rect = pygame.Rect(rect)
    size = max(1, min(rect.width, rect.height))
    key = (name, size, tuple(color), active)
    if key not in _SYSTEM_ICON_CACHE:
        g = _Glyph(max(192, size * 4), color)
        if name == "search":
            g.circle(19.8, 19.8, 14.8, 5.2)
            g.bar((28.2, 28.2), (41.2, 41.2), 6.6)
        elif name in ("settings", "system", "gear"):
            _gear(g)
        elif name == "home":
            g.shape((6, 23), (24, 6), (42, 23), (42, 42), (30, 42), (30, 31),
                    (30, 22.5, 18, 22.5, 18, 31), (18, 42), (6, 42))
        elif name in ("controller", "accessories", "game"):
            _pad(g, 3, 10, 42)
            if name == "game":
                g.rect(7, 19, 10, 2.7, ink=g.cut)
                g.rect(10.7, 15.4, 2.7, 10, ink=g.cut)
                for x, y in ((36, 17), (36, 24), (32.5, 20.5), (39.5, 20.5)):
                    g.circle(x, y, 1.6, ink=g.cut)
        elif name == "switcher":
            g.rect(2.5, 13, 19, 26, 2.5, stroke=3)
            g.rect(14.5, 6, 20, 29, 2.5, stroke=3)
            g.rect(27, 12, 19, 27, 2.5, stroke=3)
            for x, width in ((5, 11), (17, 12), (30, 10)):
                g.rect(x, 17, width, 2.5)
        elif name == "add_game":
            _pad(g, 4, 18, 40)
            g.shape((6.8, 40), (8, 29, 8, 20.8, 13.2, 20.8), (17, 20.8, 18, 24, 24, 24),
                    (30, 24, 31, 20.8, 34.8, 20.8), (40, 20.8, 40, 29, 41.2, 40),
                    (41.4, 42.8, 37.8, 42.8, 35.8, 40), (32, 35), (30.6, 33, 29.6, 33, 27, 33),
                    (21, 33), (18.4, 33, 17.4, 33, 16, 35), (12.2, 40), (10.2, 42.8, 6.6, 42.8, 6.8, 40), ink=g.cut)
            if name == "add_game":
                g.rect(22.3, 2, 3.4, 14)
                g.rect(17, 7.3, 14, 3.4)
        elif name in ("disc", "import"):
            g.circle(24, 24, 19, 3.2)
            g.circle(24, 24, 6, 2.8)
            for angle in (-60, 120):
                g.arc(24, 24, 13, angle, angle + 50, 2.5)
        elif name in ("welcome", "grid"):
            _welcome(g)
        elif name in ("library", "all_apps"):
            _library(g, name == "all_apps")
        elif name == "media":
            g.rect(3, 5, 38, 20)
            g.rect(14, 7.2, 16, 15.6, ink=g.cut)
            for x in (5.8, 32.8):
                for y in (7.2, 13, 18.8):
                    g.rect(x, y, 5.4, 4, ink=g.cut)
            g.shape((22.5, 16.5), (44, 14.5), (44, 27), (22.5, 27), ink=g.cut)
            _notes(g, 19, 15.5, 25.5)
        elif name == "clock":
            g.circle(24, 24, 20)
            g.rect(22, 8, 4, 18, 1, ink=g.cut)
            g.bar((13.5, 17.5), (25, 25), 4, g.cut)
        elif name == "gallery":
            g.rect(2, 8, 41, 25, 1, stroke=2.7)
            g.rect(16, 20, 28, 18, ink=g.cut)
            g.rect(23, 15, 12, 10, 3)
            g.rect(19, 20, 25, 19, 2.5)
            g.circle(32, 29.5, 5.1, 3.0, g.cut)
        elif name in ("store", "bag"):
            g.rect(9, 15, 30, 27, 3, stroke=3)
            g.arc(24, 15, 9, 180, 360, 3)
            for x in (17, 25.5):
                for y in (23, 31.5):
                    g.rect(x, y, 5.5, 5.5, 1)
        elif name == "profile":
            g.circle(24, 15, 9)
            g.shape((7, 41), (7, 21, 41, 21, 41, 41))
        elif name in ("users", "game base"):
            g.shape((10, 24), (-1, 39, 49, 39, 38, 24), (62, 44, -14, 44, 10, 24))
            g.circle(20, 14, 6)
            g.shape((10, 28), (10, 18, 30, 18, 30, 28))
            g.shape((29, 14), (37, 13, 37, 23, 29, 22), (27, 21), (29, 19, 30, 17, 29, 14))
            g.shape((30, 23), (33, 23, 37, 25, 37, 28), (33, 28))
        elif name in ("notifications", "bell"):
            g.circle(24, 8, 3.5)
            g.shape((8, 34), (12, 29), (15, 25, 8, 8, 24, 8), (40, 8, 33, 25, 36, 29),
                    (40, 34), (40, 35.5), (8, 35.5))
            g.shape((19, 38.5), (19.5, 44.5, 28.5, 44.5, 29, 38.5))
        elif name in ("download", "downloads"):
            g.circle(24, 6, 2.8)
            g.circle(24, 16, 2.8)
            g.shape((12, 23), (36, 23), (24, 44))
            g.shape((18, 26.5), (30, 26.5), (24, 37), ink=g.cut)
        elif name == "music":
            _notes(g, 6, 2, 36)
        elif name == "sound":
            g.shape((4, 16), (14, 16), (24, 6), (24, 42), (14, 32), (4, 32))
            if active:
                for radius in (12, 20):
                    g.arc(23, 24, radius, -45, 45, 3.5)
            else:
                g.bar((31, 18), (43, 30), 3.5)
                g.bar((43, 18), (31, 30), 3.5)
        elif name == "mic":
            g.rect(18, 4, 12, 24, 5)
            g.rect(10, 17, 28, 19, 9, stroke=3.5)
            g.rect(10, 17, 28, 5, ink=g.cut)
            g.rect(10, 18, 5, 10)
            g.rect(33, 18, 5, 10)
            g.rect(18, 11, 12, 12)
            g.rect(22, 35, 4, 7)
            g.rect(16, 40, 16, 3.5)
            if not active:
                g.bar((8, 40), (40, 8), 8, g.cut)
                g.bar((8, 40), (40, 8), 3.5)
        elif name in ("network", "wifi"):
            for radius in (12, 20, 28):
                g.arc(24, 37, radius, -138, -42, 4)
            g.circle(24, 37, 3.5)
        elif name == "power":
            g.arc(24, 26, 18.5, -63, 243, 3.7)
            g.rect(22, 3, 4, 22, 2)
        elif name in ("display", "video"):
            g.rect(4, 8, 40, 27, 2, stroke=3.5)
            g.rect(21, 34, 6, 6)
            g.rect(14, 39, 20, 3)
        elif name == "storage":
            g.rect(4, 10, 40, 28, 4)
            g.rect(8, 22, 32, 2.5, ink=g.cut)
            g.circle(35, 31, 2.5, ink=g.cut)
        elif name == "folder":
            g.shape((4, 10), (19, 10), (24, 15), (44, 15), (44, 39), (4, 39))
        elif name == "file":
            g.shape((10, 5), (28, 5), (39, 16), (39, 43), (10, 43))
            g.shape((26, 8), (26, 18), (36, 18), ink=g.cut)
            for y in (24, 31):
                g.rect(16, y, 17, 3, ink=g.cut)
        elif name == "trophy":
            _trophy_glyph(g)
        elif name == "plus":
            g.rect(22, 8, 4, 32)
            g.rect(8, 22, 32, 4)
        elif name == "chevron":
            g.shape((16, 11), (19, 8), (35, 24), (19, 40), (16, 37), (29, 24))
        else:
            g.circle(24, 24, 18, 3)
            g.rect(22, 13, 4, 14, 2)
            g.circle(24, 33, 2.2)
        _SYSTEM_ICON_CACHE[key] = g.finish(size)
        if len(_SYSTEM_ICON_CACHE) > 256:
            _SYSTEM_ICON_CACHE.pop(next(iter(_SYSTEM_ICON_CACHE)))
    image = _SYSTEM_ICON_CACHE[key]
    surface.blit(image, image.get_rect(center=rect.center))


def draw_avatar(surface, center, radius=24, color=(65, 86, 108), variant=0):
    size = radius * 2
    key = ("avatar", size, tuple(color), variant)
    if key not in _SYSTEM_ICON_CACHE:
        image = pygame.Surface((size * 3, size * 3), pygame.SRCALPHA)
        r = radius * 3
        pygame.draw.circle(image, color, (r, r), r)
        pygame.draw.ellipse(image, (225, 232, 240), (r * 0.34, r * 0.40, r * 1.32, r * 1.10))
        pygame.draw.rect(image, (13, 29, 44), (r * 0.51, r * 0.69, r * 0.98, r * 0.50), border_radius=max(1, r // 5))
        for x in (0.80, 1.20):
            eye = (128, 222, 255) if variant % 2 == 0 else (220, 237, 255)
            pygame.draw.ellipse(image, eye, (r * x - r * 0.07, r * 0.80, r * 0.14, r * 0.23))
        if variant in (2, 5):
            pygame.draw.arc(image, (159, 220, 250), (r * .70, r * .94, r * .6, r * .25), math.pi, math.tau, max(1, r // 25))
        if variant in (3, 7):
            pygame.draw.line(image, color, (r * .38, r * .54), (r * 1.62, r * .54), max(1, r // 15))
        pygame.draw.line(image, (222, 229, 238), (r, r * 0.42), (r, r * 0.23), max(1, r // 15))
        pygame.draw.circle(image, (159, 220, 250), (r, round(r * 0.20)), max(1, r // 10))
        _SYSTEM_ICON_CACHE[key] = pygame.transform.smoothscale(image, (size, size))
    surface.blit(_SYSTEM_ICON_CACHE[key], (center[0] - radius, center[1] - radius))
