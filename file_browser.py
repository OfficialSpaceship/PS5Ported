import os
from pathlib import Path

import pygame

from app_downloads import valid_executable
from art import blur_surface
from constants import WHITE, TEXT_DIM
from renderer import (UILayout, draw_button, draw_focus_ring,
                       draw_nav_hints, draw_rounded_rect, draw_text)
from text_entry import TextEntry
from runtime_paths import game_drive, system_drive


class DiskFileBrowser:
    def __init__(self, width, height, sound_manager, on_import_callback=None):
        self.width, self.height = width, height
        self.ui = UILayout(width, height)
        self.sound, self.on_import = sound_manager, on_import_callback
        self.active = False
        self.input_mode = "keyboard"
        self.current_dir = str(game_drive())
        self.items, self.selected_idx = [], 0
        self.background = None
        self._dim_surface = None
        self.error = ""
        self.path_editing = False
        self.path_text = self.current_dir
        self.elapsed = 0.0
        self.last_click = (-1, -1000)
        self._hitboxes = []
        self.keyboard = TextEntry(width, height, sound_manager)
        self.pending_path = None
        self.scan_mode = False
        self._refresh_dir()

    def set_input_mode(self, mode):
        self.input_mode = mode
        self.keyboard.set_input_mode(mode)

    def resize(self, width, height):
        self.width, self.height = width, height
        self.ui = UILayout(width, height)
        self.keyboard.resize(width, height)
        self._dim_surface = None
        if self.background is not None:
            self.background = pygame.transform.smoothscale(self.background, (width, height))

    def open(self, background=None):
        self.active, self.path_editing = True, False
        self.keyboard.active, self.pending_path, self.scan_mode = False, None, False
        self.background = blur_surface(background, 30) if background is not None else None
        self._dim_surface = None
        if self.background is not None:
            tint = pygame.Surface((self.width, self.height))
            tint.fill((5, 7, 11))
            tint.set_alpha(175)
            self.background.blit(tint, (0, 0))
        self._refresh_dir()

    def open_candidates(self, candidates, background=None):
        self.open(background)
        self.scan_mode = True
        self.items = [{"name": Path(path).name, "raw_name": Path(path).name, "is_dir": False,
                       "path": str(path), "kind": self._file_kind(path)} for path in candidates]
        self.selected_idx = 0

    def close(self):
        self.active, self.path_editing = False, False
        self.keyboard.active, self.pending_path = False, None
        self.background = None
        self._dim_surface = None

    @staticmethod
    def _file_kind(path):
        suffix = Path(path).suffix.casefold()
        kinds = {".exe": "Game", ".sh": "Game", ".py": "Game",
                 ".desktop": "App", ".appimage": "Game"}
        return kinds.get(suffix, "Game" if valid_executable(path) else "File")

    @staticmethod
    def _can_import(path):
        suffix = Path(path).suffix.casefold()
        return suffix in (".exe", ".sh", ".py", ".desktop", ".appimage") or valid_executable(path)

    def _refresh_dir(self):
        self.error, self.items, self.selected_idx = "", [], 0
        if Path(self.current_dir).parent != Path(self.current_dir):
            self.items.append({"name": "Parent folder", "raw_name": "..", "is_dir": True,
                               "path": os.path.dirname(self.current_dir), "kind": "Go up one level"})
        try:
            with os.scandir(self.current_dir) as entries:
                entries = sorted((e for e in entries if not e.name.startswith(".")),
                                 key=lambda e: (not e.is_dir(), e.name.casefold()))
            for entry in entries:
                directory = entry.is_dir()
                self.items.append({"name": entry.name, "raw_name": entry.name, "is_dir": directory,
                                   "path": entry.path, "kind": "Folder" if directory else self._file_kind(entry.path)})
        except OSError:
            self.error = "This folder couldn't be opened. Try another location."
        self.path_text = self.current_dir

    def _change_dir(self, path):
        path = os.path.abspath(os.path.expanduser(path))
        if os.path.isdir(path):
            self.current_dir = path
            self.scan_mode = False
            self.path_editing = False
            self._refresh_dir()
            self.sound.play_select()
        else:
            self.error = "That folder could not be found."

    def _activate(self):
        if not self.items:
            return None
        item = self.items[self.selected_idx]
        if item["is_dir"]:
            self._change_dir(item["path"])
        elif not self._can_import(item["path"]):
            self.error = "Choose a supported game file."
        else:
            self.pending_path = item["path"]
            self.keyboard.open("Name your game", "Enter the full game name to find its artwork.\n" + item["name"],
                               placeholder="Game name", limit=80, validator=self._validate_title, button="Add Game")
            self.sound.play_select()
        return None

    @staticmethod
    def _validate_title(title):
        if not title.strip():
            return "Enter the game name to continue."
        if len(title.strip()) > 80 or any(not char.isprintable() for char in title):
            return "Use a game name with up to 80 characters."
        return ""

    def _name_result(self, result):
        if not result:
            return None
        if result["text_action"] == "cancel":
            self.pending_path = None
            return None
        title, path = result["value"], self.pending_path
        try:
            if not path or not os.path.isfile(path) or not self._can_import(path):
                raise ValueError("This game file is no longer available.")
            if self.on_import:
                self.on_import(title, path)
            self.close()
            return "game_imported"
        except (OSError, ValueError) as error:
            self.keyboard.open("Name your game", "Enter the full game name to find its artwork.", value=title,
                               placeholder="Game name", limit=80, validator=self._validate_title, button="Add Game")
            self.keyboard.error = "This game couldn't be added. " + (str(error) if isinstance(error, ValueError) else "Try again.")
        return None

    def handle_input(self, event):
        if not self.active:
            return None
        if self.keyboard.active:
            return self._name_result(self.keyboard.handle_input(event))
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            for rect, kind, value in reversed(self._hitboxes):
                if rect.collidepoint(event.pos):
                    if kind == "file":
                        self.selected_idx = value
                        now = pygame.time.get_ticks()
                        if self.last_click[0] == value and now - self.last_click[1] < 350:
                            self.last_click = (-1, -1000)
                            return self._activate()
                        self.last_click = (value, now)
                        self.path_editing = False
                        self.sound.play_navigate()
                    elif kind == "place":
                        self._change_dir(value)
                    elif kind == "path":
                        self.path_editing, self.path_text = True, self.current_dir
                    elif kind == "confirm":
                        return self._activate()
                    elif kind == "cancel":
                        self.close()
                        return "close_browser"
                    return None
        if event.type == pygame.MOUSEWHEEL and self.items:
            self.selected_idx = max(0, min(len(self.items) - 1, self.selected_idx - event.y * 3))
        if event.type != pygame.KEYDOWN:
            return None
        key = event.key
        if self.path_editing:
            if key == pygame.K_ESCAPE:
                self.path_editing = False
            elif key == pygame.K_RETURN:
                self._change_dir(self.path_text)
            elif key == pygame.K_BACKSPACE:
                self.path_text = self.path_text[:-1]
            elif key == pygame.K_l and getattr(event, "mod", 0) & pygame.KMOD_CTRL:
                self.path_text = ""
            elif getattr(event, "unicode", "").isprintable() and not getattr(event, "mod", 0) & (pygame.KMOD_CTRL | pygame.KMOD_ALT):
                self.path_text = (self.path_text + event.unicode)[:1024]
            return None
        if key == pygame.K_ESCAPE:
            self.sound.play_back()
            self.close()
            return "close_browser"
        if key == pygame.K_BACKSPACE:
            self._change_dir(os.path.dirname(self.current_dir))
        elif key == pygame.K_l and getattr(event, "mod", 0) & pygame.KMOD_CTRL:
            self.path_editing, self.path_text = True, ""
        elif key in (pygame.K_DOWN, pygame.K_s, pygame.K_UP, pygame.K_w) and self.items:
            self.selected_idx = (self.selected_idx + (1 if key in (pygame.K_DOWN, pygame.K_s) else -1)) % len(self.items)
            self.sound.play_navigate()
        elif key in (pygame.K_PAGEDOWN, pygame.K_PAGEUP) and self.items:
            self.selected_idx = max(0, min(len(self.items) - 1, self.selected_idx + (7 if key == pygame.K_PAGEDOWN else -7)))
        elif key in (pygame.K_RETURN, pygame.K_SPACE):
            return self._activate()
        return None

    def update(self, dt):
        self.elapsed += dt
        self.keyboard.update(dt)

    def render(self, surface):
        if not self.active:
            return
        if self.keyboard.active:
            self.keyboard.render(surface)
            return
        ui = self.ui
        if self.background is not None:
            surface.blit(self.background, (0, 0))
        else:
            if self._dim_surface is None:
                self._dim_surface = pygame.Surface((self.width, self.height))
                self._dim_surface.fill((5, 7, 11))
                self._dim_surface.set_alpha(175)
            surface.blit(self._dim_surface, (0, 0))
        modal = ui.rect(302, 124, 1316, 842)
        draw_rounded_rect(surface, (33, 36, 43, 251), modal, ui.px(21), 1, (255, 255, 255, 35))
        ui.icon(surface, "disc", 340, 164, 46)
        ui.text(surface, "Add a Game", 406, 160, 39, weight="light")
        ui.text(surface, "Choose a game to add to your collection.", 342, 229, 22, TEXT_DIM)
        self._hitboxes = []
        path = ui.rect(336, 284, 1248, 57)
        draw_rounded_rect(surface, (17, 19, 25), path, ui.px(8))
        if self.path_editing:
            draw_focus_ring(surface, path, ui.px(8))
        ui.icon(surface, "folder", 352, 299, 28, (181, 190, 205))
        cursor = "|" if self.path_editing and self.elapsed % 1 < .5 else ""
        ui.text(surface, ("Found Games" if self.scan_mode and not self.path_editing else self.path_text if self.path_editing else self.current_dir) + cursor,
                400, 311, 21, (215, 220, 231), anchor="midleft", max_width=1148)
        self._hitboxes.append((path, "path", None))
        places = [("Game Drive", str(game_drive())), ("Home", str(Path.home())), ("File System", str(system_drive()))]
        ui.text(surface, "LOCATIONS", 344, 379, 15, (148, 157, 176))
        for index, (name, location) in enumerate(places):
            rect = ui.rect(336, 419 + index * 65, 240, 54)
            if self.current_dir == location:
                draw_rounded_rect(surface, (255, 255, 255, 14), rect, ui.px(6))
            ui.icon(surface, "storage" if index == 0 else "home" if index == 1 else "folder", 350, 433 + index * 65, 26, TEXT_DIM)
            draw_text(surface, name, (rect.x + ui.px(52), rect.centery), ui.px(21), anchor="midleft")
            self._hitboxes.append((rect, "place", location))
        pygame.draw.line(surface, (57, 60, 69), ui.point(605, 380), ui.point(605, 839), ui.px(1))
        visible = 7
        start = max(0, min(self.selected_idx - visible // 2, len(self.items) - visible))
        ui.text(surface, "NAME", 662, 379, 15, (148, 157, 176))
        for slot, index in enumerate(range(start, min(len(self.items), start + visible))):
            item = self.items[index]
            rect = ui.rect(642, 417 + slot * 60, 930, 52)
            selected = index == self.selected_idx and not self.path_editing
            if selected:
                draw_rounded_rect(surface, (255, 255, 255, 17), rect, ui.px(6))
                draw_focus_ring(surface, rect, ui.px(6))
            ui.icon(surface, "folder" if item["is_dir"] else "disc" if self._can_import(item["path"]) else "file",
                    657, 430 + slot * 60, 27, WHITE if selected else TEXT_DIM)
            draw_text(surface, item["name"], (rect.x + ui.px(57), rect.centery), ui.px(22), WHITE if selected else (194, 198, 211), anchor="midleft", max_width=ui.px(850))
            self._hitboxes.append((rect, "file", index))
        if not self.items:
            ui.text(surface, "This folder is empty.", 664, 444, 25, TEXT_DIM)
        if len(self.items) > visible:
            track = ui.rect(1586, 417, 3, visible * 60 - 8)
            draw_rounded_rect(surface, (255, 255, 255, 14), track, ui.px(2))
            thumb = track.copy()
            thumb.height = max(ui.px(26), round(track.height * visible / len(self.items)))
            thumb.y += round((track.height - thumb.height) * start / (len(self.items) - visible))
            draw_rounded_rect(surface, (180, 187, 202), thumb, ui.px(2))
        ui.text(surface, self.error or "Select a game, or open a folder to keep browsing.", 344, 856, 18,
                (238, 170, 148) if self.error else TEXT_DIM, max_width=1230)
        cancel = ui.rect(1120, 897, 173, 47)
        confirm = ui.rect(1311, 897, 270, 47)
        draw_button(surface, cancel, "Cancel", font_size=ui.px(20))
        selected = self.items[self.selected_idx] if self.items else None
        label = "Open Folder" if selected and selected["is_dir"] else "Continue"
        draw_button(surface, confirm, label, primary=True, font_size=ui.px(20))
        self._hitboxes += [(cancel, "cancel", None), (confirm, "confirm", None)]
        ui.text(surface, "Ctrl + L  ·  Go to folder", 342, 921, 17, (161, 170, 188), anchor="midleft")
        draw_nav_hints(surface, self.width, self.height, [("cross", "Select"), ("circle", "Cancel")], self.input_mode)
