import pygame

from art import ambient_wallpaper
from app_catalog import STORE_CATALOG, STORE_TABS
from constants import WHITE, TEXT_DIM
from renderer import (UILayout, draw_button, draw_focus_ring, draw_image,
                      draw_nav_hints, draw_rounded_rect, draw_wrapped_text)
from store_art import app_art, clear_store_cache, store_banner


class AppStore:
    def __init__(self, width, height, sound_manager, game_manager=None, toast_manager=None, downloads=None):
        self.width, self.height = width, height
        self.ui = UILayout(width, height)
        self.sound, self.game_mgr, self.toast = sound_manager, game_manager, toast_manager
        self.downloads = downloads
        self.selected_index = self.current_tab = 0
        self.tabs = STORE_TABS
        self.view_state = "grid"
        self.input_mode = "keyboard"
        self._hitboxes = []

    def set_input_mode(self, mode):
        self.input_mode = mode

    def resize(self, width, height):
        self.width, self.height = width, height
        self.ui = UILayout(width, height)

    def _get_current_catalog(self):
        return STORE_CATALOG[self.tabs[self.current_tab]]

    def open_tab(self, index=0):
        self.current_tab = index % len(self.tabs)
        self.selected_index, self.view_state = 0, "grid"

    def open_item(self, identity):
        for tab_index, tab in enumerate(self.tabs):
            for index, item in enumerate(STORE_CATALOG[tab]):
                if item["id"] == identity:
                    self.current_tab, self.selected_index, self.view_state = tab_index, index, "detail"
                    return

    def _is_installed(self, item):
        return bool(self.downloads and self.downloads.installed_entry(item["id"]))

    def _status(self, item):
        return self.downloads.status(item["id"]) if self.downloads else {"phase": "available", "bytes": 0, "total": 0}

    def _button_label(self, item):
        state = self._status(item)
        if state["phase"] == "deleting":
            return "Deleting…"
        if state["phase"] in ("queued", "downloading", "preparing"):
            return "Cancel Download"
        if self._is_installed(item):
            return "Open App"
        return "Download"

    def _confirm(self):
        self.sound.play_select()
        if self.view_state == "grid":
            self.view_state = "detail"
        else:
            item = self._get_current_catalog()[self.selected_index]
            if not self.downloads:
                if self.toast:
                    self.toast.show("notifications", "Downloads aren't available right now. Try again.")
                return None
            if self._status(item)["phase"] == "deleting":
                return None
            if self._status(item)["phase"] in ("queued", "downloading", "preparing"):
                self.downloads.cancel(item["id"])
                return None
            if self.downloads.package_entry(item["id"]):
                return {"action": "launch_store_app", "id": item["id"]}
            try:
                if self.downloads.request(item["id"]) and self.toast:
                    self.toast.show("download", f"Downloading {item['title']}…")
            except (OSError, ValueError):
                if self.toast:
                    self.toast.show("notifications", "This app couldn't be downloaded. Try again.", 6)
        return None

    def handle_input(self, event):
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            for rect, kind, index in reversed(self._hitboxes):
                if rect.collidepoint(event.pos):
                    if kind == "tab":
                        self.open_tab(index)
                        self.sound.play_navigate()
                    elif kind == "card":
                        self.selected_index = index
                        return self._confirm()
                    elif kind == "confirm":
                        return self._confirm()
                    elif kind == "back":
                        if self.view_state == "detail":
                            self.view_state = "grid"
                        else:
                            return "exit_store"
                    return None
        if event.type != pygame.KEYDOWN:
            return None
        key = event.key
        if key in (pygame.K_ESCAPE, pygame.K_BACKSPACE):
            self.sound.play_back()
            if self.view_state == "detail":
                self.view_state = "grid"
            else:
                return "exit_store"
        elif key in (pygame.K_q, pygame.K_e, pygame.K_F1, pygame.K_F2, pygame.K_F3, pygame.K_F4):
            target = self.current_tab + (-1 if key == pygame.K_q else 1) if key in (pygame.K_q, pygame.K_e) else key - pygame.K_F1
            self.open_tab(target)
            self.sound.play_navigate()
        elif key in (pygame.K_RETURN, pygame.K_SPACE):
            return self._confirm()
        elif self.view_state == "grid" and key in (pygame.K_LEFT, pygame.K_RIGHT, pygame.K_a, pygame.K_d):
            self.selected_index = (self.selected_index + (1 if key in (pygame.K_RIGHT, pygame.K_d) else -1)) % len(self._get_current_catalog())
            self.sound.play_navigate()
        return None

    def update(self, dt):
        pass

    def render(self, surface):
        ui = self.ui
        surface.blit(ambient_wallpaper(self.width, self.height, "store", (48, 129, 223)), (0, 0))
        self._hitboxes = []
        ui.icon(surface, "store", 92, 50, 43)
        ui.text(surface, "App Store", 153, 49, 33, weight="light")
        x = 92
        for index, tab in enumerate(self.tabs):
            text = ui.text(surface, tab, x, 134, 26, WHITE if index == self.current_tab else TEXT_DIM)
            if index == self.current_tab:
                draw_rounded_rect(surface, WHITE, (text.x, text.bottom + ui.px(12), text.width, ui.px(3)), ui.px(2))
            self._hitboxes.append((text.inflate(ui.px(24), ui.px(20)), "tab", index))
            x += text.width / ui.scale + 56
        if self.view_state == "detail":
            self._render_detail(surface)
        else:
            self._render_grid(surface)
        draw_nav_hints(surface, self.width, self.height, [("cross", "Select"), ("circle", "Back"),
                                                        ("l1", "Previous Tab"), ("r1", "Next Tab")], self.input_mode)

    def _render_grid(self, surface):
        ui = self.ui
        banner = ui.rect(92, 219, 1736, 334)
        draw_image(surface, store_banner(banner.size), banner, ui.px(19))
        ui.text(surface, "LINUX APP CATALOG", 142, 277, 18, (162, 202, 239), weight="bold")
        ui.text(surface, "Apps for your console", 140, 322, 59, weight="light")
        ui.text(surface, "Remote play, music, voice chat and more", 144, 427, 25, (208, 224, 244))
        catalog = self._get_current_catalog()
        ui.text(surface, self.tabs[self.current_tab], 92, 594, 33, weight="light")
        n = len(catalog)
        ui.text(surface, f"{n} {'app' if n == 1 else 'apps'}", 1828, 604, 21, TEXT_DIM, anchor="topright")
        w = min(560, (1736 - 24 * (n - 1)) / n)
        for i, item in enumerate(catalog):
            x = 92 + i * (w + 24)
            rect = ui.rect(x, 664, w, 276)
            pic = ui.rect(x, 664, w, 183)
            draw_rounded_rect(surface, (20, 31, 50), rect, ui.px(14))
            draw_image(surface, app_art(item, pic.size), pic, ui.px(14))
            label = self._card_status(item)
            status_ink = (146, 226, 182) if label == "Ready to open" else (160, 185, 215)
            ui.text(surface, item["title"], x + 20, 860, 25, weight="medium", max_width=w - 40)
            ui.text(surface, label, x + 20, 902, 18, status_ink, max_width=w - 40)
            if i == self.selected_index:
                draw_focus_ring(surface, rect, ui.px(14))
            self._hitboxes.append((rect, "card", i))

    def _card_status(self, item):
        phase = self._status(item)["phase"]
        if phase in ("queued", "downloading"):
            return "Downloading…"
        if phase == "preparing":
            return "Preparing…"
        if phase == "deleting":
            return "Deleting…"
        return "Ready to open" if self._is_installed(item) else item["category"]

    def _render_detail(self, surface):
        ui = self.ui
        item = self._get_current_catalog()[self.selected_index]
        art = ui.rect(1054, 244, 774, 670)
        draw_image(surface, app_art(item, art.size), art, ui.px(18))
        ui.text(surface, item["category"].upper(), 92, 267, 18, (172, 190, 213))
        draw_wrapped_text(surface, item["title"], ui.point(92, 322), ui.px(830), ui.px(58), WHITE,
                          ui.px(78), max_lines=2, weight="light")
        ui.text(surface, item["publisher"], 94, 505, 26, (195, 205, 222))
        draw_wrapped_text(surface, item["desc"], ui.point(94, 572), ui.px(792), ui.px(25), TEXT_DIM,
                          ui.px(39), max_lines=4)
        button = ui.rect(92, 773, 288, 66)
        draw_button(surface, button, self._button_label(item), focused=True, primary=True, font_size=ui.px(24))
        self._hitboxes.append((button, "confirm", None))
        state = self._status(item)
        if state["phase"] in ("queued", "downloading", "preparing"):
            total, received = state["total"], state["bytes"]
            label = "Waiting to download…" if state["phase"] == "queued" else "Preparing your app…" if state["phase"] == "preparing" else f"{received / 1024 ** 2:.1f} MB downloaded"
            if total and state["phase"] == "downloading":
                label += f" · {min(100, round(received / total * 100))}%"
            ui.text(surface, label, 94, 866, 20, (211, 222, 239))
            draw_rounded_rect(surface, (255, 255, 255, 28), ui.rect(94, 913, 710, 4), ui.px(2))
            if total:
                draw_rounded_rect(surface, (228, 236, 247), ui.rect(94, 913, max(1, 710 * min(1, received / total)), 4), ui.px(2))
        elif state["phase"] == "deleting":
            ui.text(surface, "Deleting your app. Saved data will be kept.", 94, 883, 21, TEXT_DIM)
        else:
            ui.text(surface, "Downloaded to Console Storage." if self.downloads and self.downloads.package_entry(item["id"]) else "Free · Download to Console Storage", 94, 883, 21, (173, 184, 202))
