import pygame

from art import ambient_wallpaper
from constants import APP_NAME, WHITE
from renderer import UILayout
from store_art import launcher_mark


def _ease(value):
    t = min(1.0, max(0.0, value))
    return t * t * (3 - 2 * t)


class ColdBootSequence:
    def __init__(self, width, height, sound_manager, welcome_text="Welcome."):
        self.sound = sound_manager
        self.welcome_text = welcome_text
        self.elapsed = 0.0
        self.duration = 4.0
        self.chimed = False
        self.transitioning = False
        self.transition_progress = 0.0
        self.resize(width, height)

    def resize(self, width, height):
        self.width, self.height = width, height
        self.ui = UILayout(width, height)

    def handle_input(self, event):
        if event.type == pygame.KEYDOWN or event.type == pygame.MOUSEBUTTONDOWN:
            return "boot_complete"
        return None

    def update(self, dt):
        self.elapsed += min(dt, .1)
        if self.elapsed > .3 and not self.chimed:
            self.chimed = True
            self.sound.play_boot()
        self.transition_progress = _ease((self.elapsed - (self.duration - .7)) / .7)
        self.transitioning = self.transition_progress > 0
        return "boot_complete" if self.elapsed >= self.duration else None

    def render(self, surface):
        ui = self.ui
        if self.transitioning:
            surface.blit(ambient_wallpaper(self.width, self.height, "accounts", (104, 126, 168)), (0, 0))
            level = round(255 * self.transition_progress)
            surface.fill((level, level, level), special_flags=pygame.BLEND_RGB_MULT)
        else:
            surface.fill((2, 3, 5))
        opacity = 1 - self.transition_progress
        alpha = round(255 * _ease((self.elapsed - .15) / .8) * opacity)
        mark = launcher_mark(ui.px(174)).copy()
        mark.set_alpha(alpha)
        surface.blit(mark, mark.get_rect(center=ui.point(960, 443)))
        ui.text(surface, APP_NAME, 960, 590, 62, (*WHITE, alpha), anchor="center", weight="light")
        if self.welcome_text and self.elapsed > 1.25:
            text_alpha = round(216 * _ease((self.elapsed - 1.25) / .65) * opacity)
            ui.text(surface, self.welcome_text, 960, 711, 31, (234, 237, 244, text_alpha),
                    anchor="center", weight="light")
