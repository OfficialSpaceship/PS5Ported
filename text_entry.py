import pygame

from art import ambient_wallpaper
from constants import WHITE, TEXT_DIM
from renderer import (UILayout, draw_button, draw_focus_ring, draw_nav_hints,
                      draw_rounded_rect, draw_text, draw_wrapped_text)


class TextEntry:
    def __init__(self, width, height, sound):
        self.width, self.height = width, height
        self.ui = UILayout(width, height)
        self.sound = sound
        self.input_mode = "keyboard"
        self.active = False
        self.elapsed = 0.0
        self._hitboxes = []

    def resize(self, width, height):
        self.width, self.height = width, height
        self.ui = UILayout(width, height)

    def set_input_mode(self, mode):
        self.input_mode = mode

    def open(self, title, subtitle="", value="", placeholder="", limit=80, validator=None,
             numeric=False, secure=False, button="Done"):
        self.title, self.subtitle, self.value = title, subtitle, value[:limit]
        self.placeholder, self.limit, self.validator = placeholder, limit, validator
        self.numeric, self.secure, self.button = numeric, secure, button
        self.active, self.shift, self.grid_focus = True, False, False
        self.row = self.column = 0
        self.error = ""
        self._hitboxes = []

    def _rows(self):
        if self.numeric:
            return [list("123"), list("456"), list("789"), ["Delete", "0", "Done"]]
        return [list("1234567890"), list("qwertyuiop"), list("asdfghjkl&"), list("zxcvbnm'.:"),
                ["Shift", "-", "_", "Space", "Delete", "Done"]]

    def _confirm(self):
        value = self.value.strip()
        error = self.validator(value) if self.validator else ""
        if error:
            self.error = error
            return None
        self.active = False
        self.sound.play_select()
        return {"text_action": "confirm", "value": value}

    def _key(self, key):
        self.error = ""
        if key == "Done":
            return self._confirm()
        if key == "Delete":
            self.value = self.value[:-1]
        elif key == "Shift":
            self.shift = not self.shift
        elif key == "Space":
            self.value = (self.value + " ")[:self.limit]
        else:
            self.value = (self.value + (key.upper() if self.shift else key))[:self.limit]
        self.sound.play_navigate()
        return None

    def handle_input(self, event):
        if not self.active:
            return None
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            for rect, action, value in reversed(self._hitboxes):
                if rect.collidepoint(event.pos):
                    if action == "key":
                        return self._key(value)
                    if action == "confirm":
                        return self._confirm()
                    if action == "cancel":
                        self.active = False
                        self.sound.play_back()
                        return {"text_action": "cancel"}
                    return None
        if event.type != pygame.KEYDOWN:
            return None
        key, text = event.key, getattr(event, "unicode", "")
        if key == pygame.K_ESCAPE:
            self.active = False
            self.sound.play_back()
            return {"text_action": "cancel"}
        if key in (pygame.K_BACKSPACE, pygame.K_F2):
            return self._key("Delete")
        if key in (pygame.K_BACKQUOTE, pygame.K_KP_ENTER):
            return self._confirm()
        if key == pygame.K_F1 and not self.numeric:
            return self._key("Shift")
        if text and text.isprintable() and not getattr(event, "mod", 0) & (pygame.KMOD_CTRL | pygame.KMOD_ALT):
            if not self.numeric or all(char in "0123456789" for char in text):
                self.value = (self.value + text)[:self.limit]
                self.error, self.grid_focus = "", False
            return None
        rows = self._rows()
        if key in (pygame.K_UP, pygame.K_DOWN):
            self.row = (self.row + (1 if key == pygame.K_DOWN else -1)) % len(rows)
            self.column = min(self.column, len(rows[self.row]) - 1)
            self.grid_focus = True
            self.sound.play_navigate()
        elif key in (pygame.K_LEFT, pygame.K_RIGHT):
            self.column = (self.column + (1 if key == pygame.K_RIGHT else -1)) % len(rows[self.row])
            self.grid_focus = True
            self.sound.play_navigate()
        elif key == pygame.K_RETURN:
            return self._key(rows[self.row][self.column]) if self.input_mode == "controller" or self.grid_focus else self._confirm()
        return None

    def update(self, dt):
        self.elapsed += dt

    def render(self, surface):
        if not self.active:
            return
        ui = self.ui
        surface.blit(ambient_wallpaper(self.width, self.height, "keyboard", (85, 112, 159)), (0, 0))
        modal = ui.rect(376, 115, 1168, 850)
        draw_rounded_rect(surface, (30, 34, 43, 246), modal, ui.px(22), 1, (255, 255, 255, 28))
        ui.text(surface, self.title, 424, 158, 42, weight="light", max_width=1065)
        draw_wrapped_text(surface, self.subtitle, ui.point(426, 228), ui.px(1050), ui.px(23), TEXT_DIM, max_lines=2)
        field = ui.rect(424, 314, 1072, 91)
        draw_rounded_rect(surface, (13, 17, 25), field, ui.px(9))
        draw_focus_ring(surface, field, ui.px(9), 200)
        cursor = "|" if self.elapsed % 1 < .5 and self.input_mode != "controller" else ""
        value = "•" * len(self.value) if self.secure else self.value
        shown = value + cursor if value else self.placeholder
        draw_text(surface, shown, (field.x + ui.px(27), field.centery), ui.px(32), WHITE if value else (136, 146, 165),
                  anchor="midleft", max_width=field.width - ui.px(105))
        ui.text(surface, f"{len(self.value)}/{self.limit}", 1470, 416, 16, (136, 146, 165), anchor="topright")
        ui.text(surface, self.error, 426, 416, 20, (247, 163, 151), max_width=940)
        self._hitboxes = []
        for row_index, row in enumerate(self._rows()):
            width = 94 if not self.numeric and row_index < 4 else 163 if not self.numeric else 190
            total = len(row) * width + (len(row) - 1) * 10
            start = 960 - total / 2
            for column, key in enumerate(row):
                rect = ui.rect(start + column * (width + 10), 464 + row_index * (72 if not self.numeric else 82), width, 60 if not self.numeric else 66)
                selected = row_index == self.row and column == self.column and (self.input_mode == "controller" or self.grid_focus)
                draw_rounded_rect(surface, (237, 241, 248, 255) if selected else (255, 255, 255, 11), rect, ui.px(7))
                if selected:
                    draw_focus_ring(surface, rect, ui.px(7))
                label = key.upper() if len(key) == 1 and self.shift else key
                draw_text(surface, label, rect.center, ui.px(27 if len(key) == 1 else 23), (20, 25, 34) if selected else WHITE, anchor="center")
                self._hitboxes.append((rect, "key", key))
        cancel, confirm = ui.rect(998, 859, 190, 59), ui.rect(1210, 859, 286, 59)
        draw_button(surface, cancel, "Cancel", font_size=ui.px(23))
        draw_button(surface, confirm, self.button, primary=True, font_size=ui.px(23))
        self._hitboxes += [(cancel, "cancel", None), (confirm, "confirm", None)]
        ui.text(surface, "Enter to continue · Backspace to delete" if self.input_mode == "keyboard" else "Choose a letter to type", 426, 883, 19, TEXT_DIM, anchor="midleft", max_width=530)
        hints = [("cross", "Type"), ("square", "Delete"), ("options", "Done"), ("circle", "Back")] if self.input_mode == "controller" else [("cross", "Done"), ("circle", "Back")]
        draw_nav_hints(surface, self.width, self.height, hints, self.input_mode)
