from datetime import datetime

import pygame

from art import ambient_wallpaper, game_cover
from constants import WHITE, TEXT_DIM
from icons import draw_system_icon
from renderer import (UILayout, create_alpha_surface, draw_button, draw_focus_ring,
                      draw_image, draw_nav_hints, draw_rounded_rect, draw_text, draw_wrapped_text)
from trophies import GRADES, GRADE_COLORS, play_time


def earned_date(stamp):
    try:
        return datetime.fromisoformat(stamp).astimezone().strftime("%b %d, %Y · %H:%M")
    except (TypeError, ValueError):
        return "Earned"


class TrophyScreen:
    FILTERS = ("All", "Earned", "Not Earned")

    def __init__(self, width, height, sound, accounts, trophies, game_manager):
        self.width, self.height = width, height
        self.ui = UILayout(width, height)
        self.sound, self.accounts, self.trophies, self.game_mgr = sound, accounts, trophies, game_manager
        self.input_mode = "keyboard"
        self.view, self.game_id = "games", None
        self.selected = self.game_index = self.filter_index = 0
        self.detail = None
        self._hitboxes = []

    def resize(self, width, height):
        self.width, self.height = width, height
        self.ui = UILayout(width, height)

    def set_input_mode(self, mode):
        self.input_mode = mode

    def open(self, game_id=None):
        self.game_id = game_id if self.trophies.definitions(game_id) else None
        self.view = "list" if self.game_id else "games"
        self.selected = self.game_index = self.filter_index = 0
        self.detail = None

    def _games(self):
        player = self.accounts.active_id
        return [{"id": identity, **entry, "summary": self.trophies.game_summary(player, identity)}
                for identity, entry in self.trophies.store.data["sets"].items()]

    def _items(self):
        items = self._games() if self.view == "games" else self.trophies.definitions(self.game_id)
        if self.view == "list" and self.filter_index:
            records = self.trophies.game_summary(self.accounts.active_id, self.game_id)["records"]
            items = [item for item in items if (item["id"] in records) == (self.filter_index == 1)]
        return items

    def _confirm(self):
        items = self._items()
        if not items:
            return None
        self.selected = min(self.selected, len(items) - 1)
        self.sound.play_select()
        if self.view == "games":
            self.game_index = self.selected
            self.game_id = items[self.selected]["id"]
            self.view, self.selected, self.filter_index = "list", 0, 0
        else:
            self.detail = items[self.selected]
        return None

    def _back(self):
        self.sound.play_back()
        if self.detail:
            self.detail = None
        elif self.view == "list":
            self.view, self.selected = "games", self.game_index
        else:
            return "close_trophies"
        return None

    def handle_input(self, event):
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            for rect, kind, value in reversed(self._hitboxes):
                if rect.collidepoint(event.pos):
                    if kind == "back":
                        return self._back()
                    if kind == "filter":
                        self.filter_index, self.selected = value, 0
                        self.sound.play_navigate()
                    elif kind == "item":
                        self.selected = value
                        return self._confirm()
                    return None
        if event.type == pygame.MOUSEWHEEL and not self.detail:
            self.selected = max(0, min(max(0, len(self._items()) - 1), self.selected - event.y * 3))
        if event.type != pygame.KEYDOWN:
            return None
        key = event.key
        if key in (pygame.K_ESCAPE, pygame.K_BACKSPACE):
            return self._back()
        if self.detail:
            if key in (pygame.K_RETURN, pygame.K_SPACE):
                self.detail = None
            return None
        if key in (pygame.K_RETURN, pygame.K_SPACE):
            return self._confirm()
        if key in (pygame.K_UP, pygame.K_w, pygame.K_DOWN, pygame.K_s, pygame.K_PAGEUP, pygame.K_PAGEDOWN):
            step = 5 if key in (pygame.K_PAGEUP, pygame.K_PAGEDOWN) else 1
            step *= -1 if key in (pygame.K_UP, pygame.K_w, pygame.K_PAGEUP) else 1
            self.selected = max(0, min(max(0, len(self._items()) - 1), self.selected + step))
            self.sound.play_navigate()
        elif self.view == "list" and key in (pygame.K_q, pygame.K_e, pygame.K_LEFT, pygame.K_RIGHT):
            self.filter_index = (self.filter_index + (-1 if key in (pygame.K_q, pygame.K_LEFT) else 1)) % len(self.FILTERS)
            self.selected = 0
            self.sound.play_navigate()
        return None

    def update(self, dt):
        pass

    def render(self, surface):
        ui = self.ui
        surface.blit(ambient_wallpaper(self.width, self.height, "trophies", (100, 123, 148)), (0, 0))
        self._hitboxes = []
        profile = self.accounts.active_profile
        summary = self.trophies.summary(self.accounts.active_id)
        ui.text(surface, "Trophies", 92, 64, 45, weight="light")
        ui.text(surface, profile["name"] if profile else "Your collection", 1828, 83, 25, TEXT_DIM, anchor="midright")
        if self.view == "games":
            ui.text(surface, f"Level {summary['level']}", 92, 161, 30, weight="light")
            ui.text(surface, f"{summary['total']} earned", 1828, 165, 25, TEXT_DIM, anchor="topright")
            track = ui.rect(92, 216, 324, 5)
            draw_rounded_rect(surface, (255, 255, 255, 24), track, ui.px(3))
            if summary["progress"]:
                draw_rounded_rect(surface, WHITE, ui.rect(92, 216, max(1, 324 * summary["progress"]), 5), ui.px(3))
            for index, grade in enumerate(GRADES):
                x = 590 + index * 287
                ui.icon(surface, "trophy", x, 162, 39, GRADE_COLORS[grade])
                ui.text(surface, str(summary["counts"][grade]), x + 62, 161, 30, weight="light")
                ui.text(surface, grade.title(), x + 62, 205, 17, TEXT_DIM)
            ui.text(surface, "Your games", 92, 278, 26, TEXT_DIM)
        else:
            entry = self.trophies.store.data["sets"][self.game_id]
            progress = self.trophies.game_summary(self.accounts.active_id, self.game_id)
            ui.text(surface, entry["title"], 92, 150, 38, weight="light", max_width=1350)
            ui.text(surface, "Play Session Trophies" if entry.get("kind") == "session" else "Game Trophies", 94, 211, 21, TEXT_DIM)
            ui.text(surface, f"{progress['earned']} / {progress['total']} earned · {progress['percent']}%", 1828, 163, 26, anchor="topright")
            for index, label in enumerate(self.FILTERS):
                rect = ui.rect(92 + index * 247, 265, 226, 52)
                draw_button(surface, rect, label, focused=index == self.filter_index, font_size=ui.px(21))
                self._hitboxes.append((rect, "filter", index))
            ui.text(surface, play_time(progress["seconds"]) + " played", 1828, 289, 21, TEXT_DIM, anchor="midright")
        items = self._items()
        self.selected = max(0, min(self.selected, max(0, len(items) - 1)))
        start = max(0, min(self.selected - 2, len(items) - 5))
        for slot, index in enumerate(range(start, min(len(items), start + 5))):
            rect = ui.rect(92, 349 + slot * 122, 1736, 109)
            draw_rounded_rect(surface, (255, 255, 255, 13 if index == self.selected else 5), rect, ui.px(11))
            if index == self.selected:
                draw_focus_ring(surface, rect, ui.px(11))
            if self.view == "games":
                self._render_game(surface, rect, items[index])
            else:
                self._render_trophy(surface, rect, items[index])
            self._hitboxes.append((rect, "item", index))
        if not items:
            ui.icon(surface, "trophy", 915, 445, 90, (147, 164, 181))
            ui.text(surface, "Your trophy collection starts here." if self.view == "games" else "No trophies here yet.",
                    960, 591, 38, anchor="midtop", weight="light")
            ui.text(surface, "Add a game, then start your first session." if self.view == "games" else "Try a different filter.",
                    960, 656, 24, TEXT_DIM, anchor="midtop")
        if len(items) > 5:
            ui.text(surface, f"{self.selected + 1} / {len(items)}", 1828, 979, 19, TEXT_DIM, anchor="topright")
        draw_nav_hints(surface, self.width, self.height, [("cross", "Select"), ("circle", "Back")], self.input_mode)
        if self.detail:
            self._render_detail(surface)

    def _render_game(self, surface, rect, entry):
        ui = self.ui
        game = next((game for game in self.game_mgr.games if game.get("id") == entry["id"]), entry)
        art = pygame.Rect(rect.x + ui.px(13), rect.y + ui.px(13), ui.px(83), ui.px(83))
        draw_image(surface, game_cover(game), art, ui.px(7))
        progress = entry["summary"]
        draw_text(surface, entry["title"], (rect.x + ui.px(121), rect.y + ui.px(17)), ui.px(27), max_width=ui.px(925))
        draw_text(surface, "Play Session Trophies" if entry.get("kind") == "session" else "Game Trophies",
                  (rect.x + ui.px(123), rect.y + ui.px(62)), ui.px(19), TEXT_DIM)
        draw_text(surface, f"{progress['earned']} / {progress['total']}", (rect.right - ui.px(279), rect.centery), ui.px(24), TEXT_DIM, anchor="midright")
        draw_text(surface, f"{progress['percent']}%", (rect.right - ui.px(30), rect.centery), ui.px(31), anchor="midright", weight="light")

    def _render_trophy(self, surface, rect, trophy):
        ui = self.ui
        record = self.trophies.game_summary(self.accounts.active_id, self.game_id)["records"].get(trophy["id"])
        hidden = trophy["hidden"] and not record
        color = GRADE_COLORS[trophy["grade"]] if record else (123, 131, 145)
        draw_system_icon(surface, "trophy", (rect.x + ui.px(25), rect.y + ui.px(27), ui.px(55), ui.px(55)), color)
        draw_text(surface, "Hidden Trophy" if hidden else trophy["name"], (rect.x + ui.px(116), rect.y + ui.px(17)), ui.px(26), max_width=ui.px(940))
        draw_text(surface, "Keep playing to discover this trophy." if hidden else trophy["description"],
                  (rect.x + ui.px(118), rect.y + ui.px(62)), ui.px(19), TEXT_DIM, max_width=ui.px(1070))
        draw_text(surface, earned_date(record) if record else "Not earned", (rect.right - ui.px(28), rect.centery), ui.px(20),
                  color if record else TEXT_DIM, anchor="midright", max_width=ui.px(470))

    def _render_detail(self, surface):
        ui, trophy = self.ui, self.detail
        progress = self.trophies.game_summary(self.accounts.active_id, self.game_id)
        stamp = progress["records"].get(trophy["id"])
        hidden = trophy["hidden"] and not stamp
        dim = create_alpha_surface(self.width, self.height)
        dim.fill((4, 7, 12, 190))
        surface.blit(dim, (0, 0))
        rect = ui.rect(505, 260, 910, 550)
        draw_rounded_rect(surface, (33, 37, 45, 250), rect, ui.px(19), 1, (255, 255, 255, 25))
        ui.icon(surface, "trophy", 548, 301, 77, GRADE_COLORS[trophy["grade"]] if stamp else (140, 149, 163))
        ui.text(surface, "Hidden Trophy" if hidden else trophy["name"], 656, 303, 35, weight="light", max_width=710)
        ui.text(surface, trophy["grade"].title(), 660, 359, 22, TEXT_DIM)
        draw_wrapped_text(surface, "Keep playing to discover this trophy." if hidden else trophy["description"],
                          ui.point(553, 434), ui.px(811), ui.px(27), WHITE, max_lines=3)
        ui.text(surface, earned_date(stamp) if stamp else "Not earned", 553, 574, 24, TEXT_DIM)
        rule = trophy["rule"]
        if not stamp and not hidden and isinstance(rule, dict):
            target = rule["play_seconds"]
            ui.text(surface, play_time(progress["seconds"]) + " / " + play_time(target), 1360, 574, 24, TEXT_DIM, anchor="topright")
            draw_rounded_rect(surface, (255, 255, 255, 24), ui.rect(553, 625, 811, 6), ui.px(3))
            if progress["seconds"]:
                draw_rounded_rect(surface, WHITE, ui.rect(553, 625, max(1, 811 * min(1, progress["seconds"] / target)), 6), ui.px(3))
        button = ui.rect(553, 704, 228, 58)
        draw_button(surface, button, "Close", focused=True, font_size=ui.px(23))
        self._hitboxes = [(button, "back", None)]
