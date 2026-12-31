import math
import time
from collections import deque

import pygame

from art import (ambient_wallpaper, cinematic_shade, create_hero_wallpaper,
                 gallery_art, game_cover, game_logo, game_visual, has_art, hero_art, tile_material)
from constants import WHITE, TEXT_DIM
from hardware import format_bytes, snapshot
from icons import draw_grade_trophy, draw_system_icon, draw_three_dots
from renderer import (UILayout, create_alpha_surface, draw_button, draw_focus_ring,
                      draw_image, draw_nav_hints, draw_rounded_rect, draw_status_bar,
                      draw_text, draw_wrapped_text, get_font)
from trophies import GRADES, GRADE_COLORS, play_time

CONFIRM = (pygame.K_RETURN, pygame.K_SPACE)
BACK = (pygame.K_ESCAPE, pygame.K_BACKSPACE)
LEFT = (pygame.K_LEFT, pygame.K_a)
RIGHT = (pygame.K_RIGHT, pygame.K_d)
UP = (pygame.K_UP, pygame.K_w)
DOWN = (pygame.K_DOWN, pygame.K_s)


class NotificationToast:
    def __init__(self):
        self.visible = False
        self.message = ""
        self.icon_type = "notifications"
        self.timer = self.duration = 0.0
        self.slide_x = 1.0
        self.heading, self.detail, self.color = "", "", WHITE
        self.queue = deque(maxlen=32)
        self.history = deque(maxlen=100)

    def show(self, icon_type, message, duration=3.5, heading="", detail="", color=WHITE):
        notification = {"icon": icon_type, "message": message, "duration": duration,
                        "heading": heading, "detail": detail, "color": color, "time": time.time()}
        self.history.appendleft(notification)
        if self.visible:
            self.queue.append(notification)
        else:
            self._start(notification)

    def _start(self, notification):
        self.icon_type, self.message = notification["icon"], notification["message"]
        self.heading, self.detail, self.color = notification["heading"], notification["detail"], notification["color"]
        self.timer = self.duration = notification["duration"]
        self.visible, self.slide_x = True, 1.0

    def show_trophy(self, trophy):
        self.show("trophy", trophy["name"], 5, "Trophy earned!", trophy["game_title"], GRADE_COLORS[trophy["grade"]])

    def clear(self):
        self.visible = False
        self.queue.clear()
        self.history.clear()

    def update(self, dt):
        if not self.visible:
            return
        self.timer -= dt
        target = 1.0 if self.timer < 0.3 else 0.0
        self.slide_x += (target - self.slide_x) * (1 - math.exp(-dt * 17))
        self.visible = self.timer > 0
        if not self.visible and self.queue:
            self._start(self.queue.popleft())

    def render(self, surface, screen_width):
        if not self.visible:
            return
        ui = UILayout(screen_width, surface.get_height())
        rect = ui.rect(92 - 740 * self.slide_x, 42, 608, 121 if self.detail else 100)
        draw_rounded_rect(surface, (23, 25, 31, 246), rect, ui.px(17))
        icon = self.icon_type if self.icon_type in ("controller", "disc", "download", "trophy", "profile", "search") else "notifications"
        draw_system_icon(surface, icon, (rect.x + ui.px(24), rect.y + ui.px(28), ui.px(44), ui.px(44)), self.color)
        titles = {"controller": "Accessories", "disc": "Game Library", "download": "Library", "trophy": "Trophies", "search": "Search"}
        draw_text(surface, self.heading or titles.get(self.icon_type, "System"), (rect.x + ui.px(88), rect.y + ui.px(18)), ui.px(19), TEXT_DIM)
        draw_text(surface, self.message, (rect.x + ui.px(88), rect.y + ui.px(46)), ui.px(23), WHITE, max_width=ui.px(495))
        if self.detail:
            draw_text(surface, self.detail, (rect.x + ui.px(88), rect.y + ui.px(84)), ui.px(17), TEXT_DIM, max_width=ui.px(495))


class HomeScreen:
    LONG_PRESS_THRESHOLD = 0.55
    TILE_SCALE = 1.60
    WALLPAPERS = (("welcome", "Flow"), ("horizon", "Horizon Forbidden West"),
                  ("gt7", "Gran Turismo 7"), ("ratchet", "Ratchet & Clank: Rift Apart"),
                  ("gowr", "God of War Ragnarök"), ("returnal", "Returnal"))

    def __init__(self, width, height, sound_manager, game_manager, toast_manager=None, accounts=None, trophies=None):
        self.width, self.height = width, height
        self.ui = UILayout(width, height)
        self.sound, self.game_mgr, self.toast = sound_manager, game_manager, toast_manager
        self.accounts, self.trophies = accounts, trophies
        self.selected_index = 0
        self.current_tab = "Games"
        self.input_mode = "keyboard"
        self.focus = "ribbon"
        self.top_bar_options = ["games", "media", "search", "settings", "profile"]
        self.top_bar_selected = 0
        self.top_bar_focus = None
        self.welcome_widget_idx = 0
        self.wallpaper = "welcome"
        self.wallpaper_index = None
        self.media_index = 0
        self.activity_index = self.play_index = 0
        self.scroll_x = self.target_scroll_x = 0.0
        self.depth_level = self.target_depth = 0.0
        self.card_scales = []
        self.motion_enabled = True
        self.elapsed = self.selection_elapsed = self.stats_timer = 0.0
        self._cached_items = self._cached_games_id = None
        self.hero_current = self.hero_previous = None
        self.hero_key = None
        self.hero_mix = 1.0
        self.press_tile_index = -1
        self.press_library_index = -1
        self.press_hold_time = 0.0
        self.gamepad_cross_held = False
        self.context_menu_open = False
        self.context_menu_sel = 0
        self.context_menu_target = None
        self.context_menu_options = []
        self.delete_target = None
        self.delete_choice = 0
        self.library_open = self.search_editing = False
        self.library_index = 0
        self.search_query = ""
        self.gallery_open = False
        self.gallery_index = 0
        self.info_panel = None
        self.info_import = False
        self._hitboxes = []
        self._refresh_hardware_stats()

    def set_input_mode(self, mode):
        self.input_mode = mode

    def resize(self, width, height):
        ratio = min(width / 1920, height / 1080) / max(0.01, self.ui.scale)
        self.width, self.height = width, height
        self.ui = UILayout(width, height)
        self.scroll_x *= ratio
        self.hero_key = None
        self.hero_current = self.hero_previous = None

    def _refresh_hardware_stats(self):
        self.hardware = snapshot()
        storage = self.hardware["storage"]
        self.free_gb, self.total_gb = storage["free"] // 1024 ** 3, storage["total"] // 1024 ** 3
        self.used_pct = round(storage["percent"] * 100)

    def _ribbon_metrics(self):
        return self.ui.px(105), self.ui.px(10), self.ui.x(172)

    @staticmethod
    def _is_media(item):
        title = item.get("title", "").casefold()
        return item.get("type") == "app" or any(name in title for name in ("youtube", "spotify", "twitch", "discord", "plex", "media player"))

    def _get_items(self):
        revision = (self.current_tab, tuple((g.get("id"), g.get("title"), g.get("cmd")) for g in self.game_mgr.games))
        if self._cached_items is not None and revision == self._cached_games_id:
            return self._cached_items
        games = self.game_mgr.games
        if self.current_tab == "Media":
            items = [{"id": "media_home", "title": "Media", "is_media": True, "color": (38, 59, 86)}]
            items += [g for g in games if self._is_media(g)]
            items += [{"id": "all_apps", "title": "All Apps", "is_store": True, "color": (22, 84, 145)}]
        else:
            items = [{"id": "welcome_hub", "title": "Welcome", "is_welcome": True, "color": (42, 54, 66)}]
            items += [{"id": "store", "title": "App Store", "is_store": True,
                       "subtitle": "Games and Apps", "color": (17, 83, 146)}]
            items += [g for g in games if not g.get("is_store") and not g.get("is_importer") and not self._is_media(g)]
            items += [{"id": "disc_import", "title": "Add Game", "is_importer": True,
                       "subtitle": "Your collection", "color": (55, 65, 85)}]
            items += [{"id": "game_library", "title": "Game Library", "is_library": True, "color": (53, 55, 61)}]
        self.card_scales = self.card_scales[:len(items)] + [1.0] * max(0, len(items) - len(self.card_scales))
        self._cached_items, self._cached_games_id = items, revision
        return items

    def selected_item(self):
        items = self._get_items()
        self.selected_index = max(0, min(self.selected_index, len(items) - 1))
        return items[self.selected_index]

    def cancel_press(self):
        self.press_tile_index, self.press_hold_time = -1, 0.0
        self.press_library_index = -1
        self.gamepad_cross_held = False

    def update_gamepad_press(self, pressed, dt):
        if pressed != self.gamepad_cross_held:
            self.gamepad_cross_held = pressed
            event = pygame.event.Event(pygame.KEYDOWN if pressed else pygame.KEYUP, key=pygame.K_RETURN)
            return self.handle_input(event)
        return None

    def _select(self, index):
        self.selected_index = index % len(self._get_items())
        self.selection_elapsed = 0.0
        self.target_depth = 0.0
        self.cancel_press()
        self.sound.play_navigate()

    def _switch_tab(self, tab):
        self.focus, self.top_bar_focus, self.target_depth = "ribbon", None, 0.0
        if tab != self.current_tab:
            self.current_tab, self.selected_index = tab, 0
            self.selection_elapsed = self.scroll_x = 0.0
            self.card_scales = [self.TILE_SCALE]
            self.cancel_press()
            self.sound.play_navigate()

    def open_library(self, search=False):
        self.cancel_press()
        self.library_open, self.search_editing = True, search
        self.library_index, self.search_query = 0, ""
        self.context_menu_open = False

    def open_profile(self):
        return "open_profile"

    def _trophy_summary(self, game_id=None):
        player_id = self.accounts.active_id if self.accounts else None
        if self.trophies:
            return self.trophies.game_summary(player_id, game_id) if game_id else self.trophies.summary(player_id)
        return {"counts": {grade: 0 for grade in GRADES}, "total": 0, "earned": 0, "percent": 0,
                "seconds": 0, "level": 1, "progress": 0}

    def _library_games(self):
        query = "".join(c for c in self.search_query.casefold() if c.isalnum())
        return [g for g in self.game_mgr.games if not g.get("is_store") and not g.get("is_importer")
                and (not query or query in "".join(c for c in game_visual(g)["title"].casefold() if c.isalnum()))]

    def _activate(self, item=None):
        item = item or self.selected_item()
        self.sound.play_select()
        if item.get("is_welcome"):
            self.focus, self.welcome_widget_idx = "widgets", 3
        elif item.get("is_media"):
            self.focus, self.media_index = "media_apps", 0
        elif item.get("is_store"):
            return "open_media_store" if self.current_tab == "Media" else "open_store"
        elif item.get("is_importer"):
            return "open_browser"
        elif item.get("is_library"):
            self.open_library()
        elif not item.get("cmd"):
            self.info_import = True
            self.info_panel = (game_visual(item)["title"], "Game information",
                               "Add this game to your collection to start playing.")
        else:
            return {"action": "launch_real_game", "game": item}
        return None

    def _widget_action(self, index):
        self.sound.play_select()
        self.info_import = False
        if index == 0:
            return "open_trophies"
        elif index in (1, 2):
            return {"action": "settings_category", "category": "Storage" if index == 1 else "Accessories"}
        elif index == 3:
            return "open_browser"
        elif index == 4:
            return "open_store"
        else:
            self.open_library()
        return None

    def _open_wallpapers(self):
        self.cancel_press()
        self.wallpaper_index = next((i for i, (key, _) in enumerate(self.WALLPAPERS)
                                     if key == self.wallpaper), 0)
        self.sound.play_select()

    def _wallpaper_input(self, event):
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            for rect, kind, index in self._hitboxes:
                if not rect.collidepoint(event.pos):
                    continue
                if kind == "wallpaper":
                    self.wallpaper_index = index
                    self.sound.play_navigate()
                    return None
                if kind == "wallpaper_apply":
                    return self._apply_wallpaper()
                if kind == "wallpaper_cancel":
                    self.wallpaper_index = None
                    self.sound.play_back()
                    return None
            else:
                self.wallpaper_index = None
                self.sound.play_back()
                return None
        elif event.type == pygame.KEYDOWN:
            if event.key in LEFT + RIGHT:
                self.wallpaper_index = (self.wallpaper_index + (1 if event.key in RIGHT else -1)) % len(self.WALLPAPERS)
                self.sound.play_navigate()
                return None
            if event.key in BACK:
                self.wallpaper_index = None
                self.sound.play_back()
                return None
            if event.key not in CONFIRM:
                return None
        else:
            return None
        return self._apply_wallpaper()

    def _apply_wallpaper(self):
        self.wallpaper = self.WALLPAPERS[self.wallpaper_index][0]
        self.wallpaper_index = None
        self.sound.play_select()
        return "preferences_changed"

    def _open_context_menu(self, item):
        self.cancel_press()
        self.context_menu_target = item
        system = any(item.get(k) for k in ("is_welcome", "is_store", "is_importer", "is_library", "is_media"))
        first = "Open" if system else "Open App" if item.get("type") == "app" else "Play Game" if item.get("cmd") else "View Game"
        self.context_menu_options = [(first, "launch"), ("Game Library", "library"), ("Information", "info")]
        if item.get("is_welcome"):
            self.context_menu_options.insert(1, ("Change Background", "background"))
        if not system and item.get("type") != "app" and item.get("cmd"):
            self.context_menu_options.insert(1, ("Trophies", "trophies"))
            self.context_menu_options.insert(2, ("Game Performance", "performance"))
        if not system and item.get("type") == "app" and any(game.get("id") == item.get("id") for game in self.game_mgr.games):
            self.context_menu_options.append(("Delete App", "delete_app"))
        self.context_menu_sel, self.context_menu_open = 0, True
        self.sound.play_select()

    def _context_action(self):
        target = self.context_menu_target
        action = self.context_menu_options[self.context_menu_sel][1]
        self.context_menu_open = False
        if action == "launch":
            return self._activate(target)
        if action == "background":
            self._open_wallpapers()
        elif action == "library":
            self.open_library()
        elif action == "trophies":
            return {"action": "open_trophies", "game_id": target.get("id")}
        elif action == "performance":
            return {"action": "settings_category", "category": "Game Performance", "game_id": target.get("id")}
        elif action == "delete_app":
            self.delete_target, self.delete_choice = dict(target), 0
        else:
            self.info_import = not bool(target.get("cmd")) and target.get("type") == "game"
            summary = self._trophy_summary(target.get("id"))
            description = (f"{play_time(summary.get('seconds', 0))} played. {summary.get('earned', 0)} of {summary['total']} trophies earned."
                           if summary.get("total") else target.get("subtitle") or "View games and apps in Game Library.")
            if self.info_import:
                description = "Add this game to your collection to start playing."
            self.info_panel = (game_visual(target)["title"], "Game information",
                               description)
        return None

    def _finish_delete(self, confirmed):
        target = self.delete_target
        self.delete_target = None
        self.cancel_press()
        self.sound.play_select() if confirmed else self.sound.play_back()
        if confirmed and target:
            return {"action": "delete_app", "id": target.get("id"), "confirmed": True}
        return None

    def _delete_input(self, event):
        if event.type == pygame.KEYDOWN:
            if event.key in BACK:
                return self._finish_delete(False)
            if event.key in LEFT + RIGHT:
                self.delete_choice = 1 - self.delete_choice
                self.sound.play_navigate()
            elif event.key in CONFIRM:
                return self._finish_delete(self.delete_choice == 1)
        elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            for rect, kind, choice in self._hitboxes:
                if kind == "delete_choice" and rect.collidepoint(event.pos):
                    return self._finish_delete(choice == 1)
        return None

    def handle_input(self, event):
        if self.wallpaper_index is not None:
            return self._wallpaper_input(event)
        if self.delete_target is not None:
            return self._delete_input(event)
        if event.type == pygame.MOUSEBUTTONDOWN:
            if event.button == 3:
                if self.library_open:
                    games = self._library_games()
                    for rect, kind, value in self._hitboxes:
                        if kind == "library_game" and rect.collidepoint(event.pos):
                            self.library_index = value
                    if games:
                        self._open_context_menu(games[min(self.library_index, len(games) - 1)])
                elif not (self.context_menu_open or self.gallery_open or self.info_panel):
                    for rect, kind, value in self._hitboxes:
                        if kind == "tile" and rect.collidepoint(event.pos):
                            self.focus = "ribbon"
                            self._select(value)
                            break
                    self._open_context_menu(self.selected_item())
                return None
            if event.button != 1:
                return None
            for rect, kind, value in reversed(self._hitboxes):
                if rect.collidepoint(event.pos):
                    if kind == "tile":
                        if value == self.selected_index:
                            return self._activate()
                        self.focus = "ribbon"
                        self._select(value)
                    elif kind == "top":
                        if value in ("games", "media"):
                            self._switch_tab(value.title())
                        elif value == "profile":
                            return "open_profile"
                        elif value == "search":
                            self.open_library(True)
                        else:
                            return "open_settings"
                    elif kind == "widget":
                        self.welcome_widget_idx, self.focus = value, "widgets"
                        return self._widget_action(value)
                    elif kind == "background":
                        self._open_wallpapers()
                    elif kind == "play":
                        self.focus, self.play_index, self.target_depth = "play", value, 0.0
                        if value == 1:
                            self._open_context_menu(self.selected_item())
                        else:
                            return self._activate()
                    elif kind == "activity":
                        self.activity_index, self.focus, self.target_depth = value, "activities", 1.0
                        return self._activity_action()
                    elif kind == "details":
                        self._show_activities(value)
                    elif kind == "back_to_game":
                        self.focus, self.target_depth = "play", 0.0
                        self.sound.play_back()
                    elif kind == "library_game":
                        self.library_index = value
                        return self._activate(self._library_games()[value])
                    elif kind == "search_field":
                        self.search_editing = True
                    elif kind == "menu":
                        self.context_menu_sel = value
                        return self._context_action()
                    elif kind == "close":
                        self.gallery_open = False
                        self.info_panel = None
                    elif kind == "import":
                        self.info_panel = None
                        return "open_browser"
                    elif kind == "media_app":
                        return {"action": "view_store_item", "id": value}
                    return None
            return None
        if event.type == pygame.MOUSEWHEEL:
            if self.library_open:
                games = self._library_games()
                self.library_index = max(0, min(max(0, len(games) - 1), self.library_index - event.y * 6))
            elif not (self.context_menu_open or self.info_panel or self.gallery_open):
                self.focus = "ribbon"
                self._select(self.selected_index - event.y)
            return None
        if event.type == pygame.KEYUP and event.key in CONFIRM:
            if self.library_open and not self.context_menu_open and self.press_library_index == self.library_index:
                games = self._library_games()
                index = self.press_library_index
                self.cancel_press()
                return self._activate(games[index]) if 0 <= index < len(games) else None
            if self.press_tile_index == self.selected_index and self.focus == "ribbon" and not self.context_menu_open:
                self.cancel_press()
                return self._activate()
            self.cancel_press()
            return None
        if event.type != pygame.KEYDOWN:
            return None
        key = event.key
        if self.info_panel or self.gallery_open:
            if self.info_panel and self.info_import and key in CONFIRM + (pygame.K_F3,):
                self.info_panel = None
                return "open_browser"
            if key in BACK or (self.info_panel and key in CONFIRM):
                self.info_panel, self.gallery_open = None, False
                self.sound.play_back()
            elif self.gallery_open and key in LEFT + RIGHT:
                self.gallery_index = 1 - self.gallery_index
                self.sound.play_navigate()
            return None
        if self.context_menu_open:
            if key in BACK:
                self.context_menu_open = False
                self.sound.play_back()
            elif key in UP + DOWN:
                self.context_menu_sel = (self.context_menu_sel + (1 if key in DOWN else -1)) % len(self.context_menu_options)
                self.sound.play_navigate()
            elif key in CONFIRM:
                return self._context_action()
            return None
        if self.library_open:
            return self._library_input(event)
        shortcuts = {pygame.K_F1: "open_settings", pygame.K_F2: "open_store", pygame.K_F3: "open_browser",
                     pygame.K_TAB: "open_cc", pygame.K_BACKQUOTE: "open_cc"}
        if key in shortcuts:
            self.cancel_press()
            self.sound.play_select()
            return shortcuts[key]
        if key in BACK:
            self.cancel_press()
            self.focus, self.top_bar_focus, self.target_depth = "ribbon", None, 0.0
            self.sound.play_back()
            return None
        if key in (pygame.K_q, pygame.K_e):
            self._switch_tab("Media" if key == pygame.K_e else "Games")
            return None
        if self.focus == "top":
            if key in LEFT + RIGHT:
                self.top_bar_selected = (self.top_bar_selected + (1 if key in RIGHT else -1)) % len(self.top_bar_options)
                self.sound.play_navigate()
            elif key in DOWN:
                self.focus, self.top_bar_focus = "ribbon", None
            elif key in CONFIRM:
                name = self.top_bar_options[self.top_bar_selected]
                if name in ("games", "media"):
                    self._switch_tab(name.title())
                    self.focus, self.top_bar_focus = "ribbon", None
                elif name == "search":
                    self.open_library(True)
                elif name == "profile":
                    return "open_profile"
                else:
                    return "open_settings"
            return None
        if self.focus == "background":
            if key in CONFIRM:
                self._open_wallpapers()
            elif key in DOWN + UP:
                self.focus = "widgets" if key in DOWN else "ribbon"
                self.sound.play_navigate()
            return None
        if self.focus == "widgets":
            index = self.welcome_widget_idx
            if key in LEFT + RIGHT:
                self.welcome_widget_idx = (index + (2 if key in RIGHT else -2)) % 6
                self.sound.play_navigate()
            elif key in DOWN:
                self.welcome_widget_idx = index | 1
                self.sound.play_navigate()
            elif key in UP:
                if index % 2:
                    self.welcome_widget_idx = index - 1
                elif index == 4:
                    self.focus = "background"
                else:
                    self.focus = "ribbon"
                self.sound.play_navigate()
            elif key in CONFIRM:
                return self._widget_action(index)
            return None
        if self.focus == "media_apps":
            from store import STORE_CATALOG
            apps = STORE_CATALOG["Streaming & Apps"]
            if key in LEFT + RIGHT:
                self.media_index = (self.media_index + (1 if key in RIGHT else -1)) % len(apps)
                self.sound.play_navigate()
            elif key in UP:
                self.focus = "ribbon"
                self.sound.play_back()
            elif key in CONFIRM:
                self.sound.play_select()
                return {"action": "view_store_item", "id": apps[self.media_index]["id"]}
            return None
        if self.focus in ("play", "activities"):
            if key in LEFT + RIGHT:
                direction = 1 if key in RIGHT else -1
                if self.focus == "play":
                    self.play_index = (self.play_index + direction) % 2
                else:
                    self.activity_index = (self.activity_index + direction) % 4
                self.sound.play_navigate()
            elif key in DOWN and self.focus == "play" and self.selected_item().get("type") == "game":
                self._show_activities(0)
            elif key in UP:
                self.focus = "play" if self.focus == "activities" else "ribbon"
                self.target_depth = 0.0
                self.sound.play_back()
            elif key in CONFIRM:
                if self.focus == "activities":
                    return self._activity_action()
                if self.play_index == 1:
                    self._open_context_menu(self.selected_item())
                else:
                    return self._activate()
            return None
        if key in LEFT + RIGHT:
            self._select(self.selected_index + (1 if key in RIGHT else -1))
        elif key in UP:
            self.focus = "top"
            self.top_bar_selected = 0 if self.current_tab == "Games" else 1
            self.cancel_press()
            self.sound.play_navigate()
        elif key in DOWN:
            item = self.selected_item()
            self.cancel_press()
            if item.get("is_welcome"):
                self.focus, self.welcome_widget_idx = "widgets", 0
            elif item.get("is_media"):
                self.focus, self.media_index = "media_apps", 0
            else:
                self.focus, self.play_index = "play", 0
            self.sound.play_navigate()
        elif key in CONFIRM and self.press_tile_index == -1:
            self.press_tile_index, self.press_hold_time = self.selected_index, 0.0
        return None

    def _library_input(self, event):
        key = event.key
        games = self._library_games()
        if key == pygame.K_F3:
            self.library_open = False
            return "open_browser"
        if key == pygame.K_ESCAPE:
            self.library_open = False
            self.sound.play_back()
        elif self.search_editing:
            if key == pygame.K_BACKSPACE:
                self.search_query = self.search_query[:-1]
                self.library_index = 0
            elif key == pygame.K_RETURN or key == pygame.K_DOWN:
                self.search_editing = False
            elif getattr(event, "unicode", "").isprintable() and not getattr(event, "mod", 0) & (pygame.KMOD_CTRL | pygame.KMOD_ALT):
                self.search_query = (self.search_query + event.unicode)[:60]
                self.library_index = 0
        elif key == pygame.K_SLASH:
            self.search_editing = True
        elif key in LEFT + RIGHT + UP + DOWN and games:
            self.cancel_press()
            direction = -1 if key in LEFT else 1 if key in RIGHT else -6 if key in UP else 6
            self.library_index = max(0, min(len(games) - 1, self.library_index + direction))
            self.sound.play_navigate()
        elif key in CONFIRM and games:
            if self.press_library_index == -1:
                self.press_library_index = min(self.library_index, len(games) - 1)
                self.press_hold_time = 0.0
        elif key in CONFIRM and not games:
            return "open_browser"
        elif key == pygame.K_BACKSPACE:
            self.library_open = False
        return None

    def _show_activities(self, index):
        self.focus, self.activity_index, self.target_depth = "activities", index, 1.0
        self.sound.play_whoosh()

    def _activity_action(self):
        item = self.selected_item()
        self.info_import = False
        if self.activity_index == 0:
            return self._activate(item)
        if self.activity_index == 1:
            return {"action": "open_trophies", "game_id": item.get("id")}
        elif self.activity_index == 2:
            if has_art(item):
                self.gallery_open, self.gallery_index = True, 0
            else:
                self.info_panel = ("Artwork", game_visual(item)["title"], "No artwork is available for this game.")
        else:
            self.open_library()
        self.sound.play_select()
        return None

    def update(self, dt):
        dt = min(dt, 0.1)
        self.elapsed += dt
        self.selection_elapsed += dt
        self.stats_timer += dt
        if self.stats_timer >= 10:
            self._refresh_hardware_stats()
            self.stats_timer = 0.0
        items = self._get_items()
        item = self.selected_item()
        amount = 1 - math.exp(-dt * 20) if self.motion_enabled and self.hero_current is not None else 1.0
        for index in range(len(items)):
            target = self.TILE_SCALE if index == self.selected_index else 1.0
            self.card_scales[index] += (target - self.card_scales[index]) * amount
        tile, gap, _ = self._ribbon_metrics()
        self.target_scroll_x = self.selected_index * (tile + gap)
        if abs(self.target_scroll_x - self.scroll_x) > 3 * (tile + gap):
            self.scroll_x = self.target_scroll_x
        self.scroll_x += (self.target_scroll_x - self.scroll_x) * amount
        self.depth_level += (self.target_depth - self.depth_level) * amount
        self.hero_mix = min(1.0, self.hero_mix + dt / .32) if self.motion_enabled else 1.0
        background = item
        if item.get("is_welcome"):
            key = self.wallpaper if self.wallpaper_index is None else self.WALLPAPERS[self.wallpaper_index][0]
            background = {"id": key, "title": "Welcome"}
        hero_key = (background.get("id"), background.get("title"), background.get("hero_path"), self.width, self.height)
        if hero_key != self.hero_key:
            if self.hero_current is not None and self.motion_enabled:
                self.hero_previous = self._background_frame()
            self.hero_current = create_hero_wallpaper(background, self.width, self.height)
            self.hero_mix = 0.0 if self.hero_previous is not None and self.motion_enabled else 1.0
            self.hero_key = hero_key
        if self.hero_mix >= 1:
            self.hero_previous = None
        if self.press_tile_index != -1 and self.focus == "ribbon":
            self.press_hold_time += dt
            if self.press_hold_time >= self.LONG_PRESS_THRESHOLD:
                self._open_context_menu(item)
        elif self.library_open and self.press_library_index != -1:
            self.press_hold_time += dt
            games = self._library_games()
            if self.press_hold_time >= self.LONG_PRESS_THRESHOLD and self.press_library_index < len(games):
                self._open_context_menu(games[self.press_library_index])
        return None

    def _draw_background(self, surface):
        if self.hero_previous is None or self.hero_mix >= 1:
            surface.blit(self.hero_current, (0, 0))
            return
        surface.blit(self.hero_previous, (0, 0))
        ease = self.hero_mix * self.hero_mix * (3 - 2 * self.hero_mix)
        self.hero_current.set_alpha(round(ease * 255))
        surface.blit(self.hero_current, (0, 0))
        self.hero_current.set_alpha(None)

    def _background_frame(self):
        if self.hero_previous is None or self.hero_mix >= 1:
            return self.hero_current
        result = pygame.Surface((self.width, self.height))
        self._draw_background(result)
        return result

    def render(self, surface):
        item = self.selected_item()
        if self.hero_current is None:
            self.update(0)
        self._draw_background(surface)
        self._hitboxes = []
        if self.wallpaper_index is not None:
            self._render_wallpapers(surface)
            return
        self.top_bar_focus = self.top_bar_options[self.top_bar_selected] if self.focus == "top" else None
        if self.depth_level < .12:
            positions = draw_status_bar(surface, self.width, self.current_tab, self.top_bar_focus,
                                        self.accounts.active_profile if self.accounts else None)
            self._hitboxes += [(rect, "top", name) for name, rect in positions.items()]
        self._render_ribbon(surface)
        if item.get("is_welcome"):
            self._render_welcome_hub(surface)
        elif item.get("is_media"):
            self._render_media_hub(surface)
        else:
            self._render_game_hub(surface, item)
        if self.library_open:
            self._hitboxes = []
            self._render_library(surface)
        if self.context_menu_open:
            self._hitboxes = []
            self._render_context_menu(surface)
        if self.gallery_open:
            self._hitboxes = []
            self._render_gallery(surface)
        if self.info_panel:
            self._hitboxes = []
            self._render_info(surface)
        if self.delete_target is not None:
            self._hitboxes = []
            self._render_delete(surface)

    def _render_ribbon(self, surface):
        if self.depth_level > .96:
            return
        ui = self.ui
        tile, gap, start = self._ribbon_metrics()
        x = start - round(self.scroll_x)
        y = ui.y(126 - self.depth_level * 330)
        selected_rect = None
        for index, item in enumerate(self._get_items()):
            size = round(tile * self.card_scales[index])
            rect = pygame.Rect(x, y, size, size)
            x += size + gap
            if rect.right < 0 or rect.left > self.width:
                continue
            selected = index == self.selected_index
            radius = round(size * .14)
            system = {"welcome_hub": "welcome", "store": "store", "disc_import": "add_game",
                      "game_library": "library", "media_home": "media", "all_apps": "all_apps"}.get(item.get("id"))
            shade = 0 if selected or index > self.selected_index else 39
            if system:
                draw_image(surface, tile_material(), rect, radius, 0 if selected else 65)
                inset = round(size * (.26 if system == "store" else .20))
                draw_system_icon(surface, system, rect.inflate(-inset * 2, -inset * 2), (239, 240, 243))
            else:
                draw_image(surface, game_cover(item, rect.size) if item.get("icon_type") else game_cover(item), rect, radius, shade)
            if selected:
                if self.focus == "ribbon":
                    draw_focus_ring(surface, rect, radius)
                selected_rect = rect
            if self.depth_level < .12:
                self._hitboxes.append((rect, "tile", index))
        if selected_rect:
            title = game_visual(self.selected_item())["title"]
            opacity = max(0, min(1, (self.card_scales[self.selected_index] - 1.40) / .18))
            name_x = selected_rect.right + ui.px(18)
            draw_text(surface, title, (name_x, y + round(tile * 1.30)), ui.px(29),
                      (*WHITE, round(255 * opacity)), anchor="midleft", weight="light", max_width=ui.px(1200))

    def _render_wallpapers(self, surface):
        ui = self.ui
        surface.blit(cinematic_shade(self.width, self.height, "dock"), (0, 0))
        ui.text(surface, "Change Background", 94, 65, 36, weight="light", anchor="midleft")
        ui.text(surface, self.WALLPAPERS[self.wallpaper_index][1], 172, 762, 32, weight="light")
        for index, (key, _) in enumerate(self.WALLPAPERS):
            rect = ui.rect(172 + index * 266, 832, 246, 138)
            image = ambient_wallpaper(*rect.size) if key == "welcome" else hero_art({"id": key}, rect.size)
            draw_image(surface, image, rect, ui.px(12))
            if index == self.wallpaper_index:
                draw_focus_ring(surface, rect, ui.px(12))
            self._hitboxes.append((rect, "wallpaper", index))
        self._hitboxes.extend(((ui.rect(1500, 1000, 160, 70), "wallpaper_apply", None),
                               (ui.rect(1680, 1000, 180, 70), "wallpaper_cancel", None)))
        draw_nav_hints(surface, self.width, self.height, [("cross", "Apply"), ("circle", "Cancel")], self.input_mode)

    def _render_welcome_hub(self, surface):
        ui = self.ui
        profile = self.accounts.active_profile if self.accounts else None
        if profile:
            ui.text(surface, f"Welcome back, {profile['name']}.", 176, 462, 34, weight="light",
                    anchor="midleft", max_width=1120)
        background = ui.rect(1687, 434, 58, 58)
        draw_rounded_rect(surface, (15, 18, 26, 170), background, ui.px(29))
        ui.icon(surface, "gallery", 1698, 445, 36)
        if self.focus == "background":
            draw_focus_ring(surface, background, ui.px(29))
            ui.text(surface, "Change Background", 1662, 462, 22, anchor="midright")
        self._hitboxes.append((background, "background", None))
        widgets = (ui.rect(176, 527, 504, 326), ui.rect(176, 877, 504, 152),
                   ui.rect(708, 527, 504, 152), ui.rect(708, 703, 504, 326),
                   ui.rect(1240, 527, 504, 326), ui.rect(1240, 877, 504, 152))
        for index, rect in enumerate(widgets):
            draw_rounded_rect(surface, (28, 30, 36, 231), rect, ui.px(16))
            self._hitboxes.append((rect, "widget", index))
        for index, source in ((3, "Astro's Playroom"), (4, "Horizon Forbidden West")):
            rect = widgets[index]
            draw_image(surface, hero_art(source, rect.size), rect, ui.px(16))
            draw_image(surface, cinematic_shade(*rect.size, "widget"), rect, ui.px(16))
        if self.focus == "widgets":
            draw_focus_ring(surface, widgets[self.welcome_widget_idx], ui.px(16))

        def heading(x, y, icon, label):
            ui.icon(surface, icon, x + 19, y + 18, 32)
            ui.text(surface, label, x + 60, y + 34, 22, weight="bold", anchor="midleft")

        heading(176, 527, "trophy", "Trophies")
        summary = self._trophy_summary()
        ui.text(surface, f"Total: {summary['total']}", 658, 561, 22, anchor="midright", weight="medium")
        for index, grade in enumerate(GRADES):
            xx = 254 + index * 116
            draw_grade_trophy(surface, grade, ui.rect(xx - 46, 618, 92, 92))
            ui.text(surface, str(summary["counts"][grade]), xx, 743, 25, anchor="center", weight="medium")
        ui.icon(surface, "trophy", 193, 783, 33, GRADE_COLORS["bronze"])
        ui.text(surface, f"Level {summary['level']}", 234, 800, 22, anchor="midleft", weight="light")
        ui.text(surface, f"{round(summary['progress'] * 100)}%", 661, 800, 22, anchor="midright", weight="light")
        draw_rounded_rect(surface, (255, 255, 255, 41), ui.rect(195, 830, 466, 5), ui.px(3))
        if summary["progress"]:
            draw_rounded_rect(surface, WHITE, ui.rect(195, 830, 466 * summary["progress"], 5), ui.px(3))

        heading(176, 877, "storage", "Console Storage")
        disk = self.hardware["storage"]
        ui.text(surface, f"{format_bytes(disk['free'])} free", 198, 952, 24, anchor="midleft", weight="light")
        ui.text(surface, format_bytes(disk["total"]), 655, 952, 21, (203, 206, 215), anchor="midright", weight="light")
        draw_rounded_rect(surface, (255, 255, 255, 41), ui.rect(198, 989, 458, 10), ui.px(5))
        if disk["percent"]:
            draw_rounded_rect(surface, (148, 200, 250), ui.rect(198, 989, 458 * disk["percent"], 10), ui.px(5))

        heading(708, 527, "controller", "Accessories")
        connected = self.hardware["controllers"]
        ui.text(surface, connected[0] if connected else "No controller connected", 729, 627, 22,
                anchor="midleft", weight="light", max_width=320)
        rim = (25, 217, 154) if connected else (84, 89, 99)
        pygame.draw.circle(surface, rim, ui.point(1129, 603), ui.px(56), ui.px(4))
        ui.icon(surface, "controller", 1096, 568, 66)
        heading(708, 703, "add_game", "Add Game")
        ui.text(surface, "Browse files", 730, 986, 24, anchor="midleft", weight="light")
        ui.icon(surface, "chevron", 1155, 970, 32)
        heading(1240, 527, "store", "App Store")
        ui.text(surface, "Featured apps", 1262, 810, 24, anchor="midleft", weight="light")
        ui.icon(surface, "chevron", 1687, 794, 32)
        heading(1240, 877, "library", "Game Library")
        games = self.game_mgr.games
        for index, game in enumerate(games[:3]):
            card = ui.rect(1502 + index * 57, 902 + index * 4, 94, 94)
            draw_image(surface, game_cover(game), card, ui.px(10))
        ui.text(surface, f"{len(games)} games and apps" if games else "No games or apps", 1262, 974, 22,
                anchor="midleft", weight="light", max_width=230)

    def _render_media_hub(self, surface):
        from store import STORE_CATALOG, app_art
        ui = self.ui
        featured = STORE_CATALOG["Streaming & Apps"][self.media_index]
        ui.text(surface, featured["title"], 172, 582, 57, weight="light", max_width=1300)
        ui.text(surface, featured["category"], 174, 674, 27, (210, 214, 226), weight="light")
        ui.text(surface, "Streaming & Apps", 172, 764, 26, weight="medium")
        for index, item in enumerate(STORE_CATALOG["Streaming & Apps"]):
            rect = ui.rect(172 + index * 402, 820, 374, 210)
            draw_image(surface, app_art(item, rect.size), rect, ui.px(14))
            if self.focus == "media_apps" and self.media_index == index:
                draw_focus_ring(surface, rect, ui.px(14))
            draw_text(surface, item["title"], (rect.x + ui.px(18), rect.bottom - ui.px(37)), ui.px(20), weight="medium")
            self._hitboxes.append((rect, "media_app", item["id"]))

    def _render_game_hub(self, surface, item):
        ui, depth = self.ui, self.depth_level
        visual = game_visual(item)
        game = item.get("type") == "game"
        summary = self._trophy_summary(item.get("id")) if game else None
        if depth < .98:
            slide = round(960 * depth)
            label = "Play Game" if item.get("cmd") else "View Game"
            subtitle = item.get("subtitle", "")
            if subtitle.casefold() in ("game", "app", "system", "executable"):
                subtitle = ""
            if item.get("is_store"):
                label = "Explore Store" if self.current_tab == "Games" else "View All Apps"
                subtitle = "Browse apps and game launchers"
            elif item.get("is_importer"):
                label, subtitle = "Browse Files", "Choose a game file to add to your library."
            elif item.get("is_library"):
                label = "View Library"
                subtitle = f"{len(self.game_mgr.games)} games and apps" if self.game_mgr.games else "Your collection is empty."
            elif item.get("type") == "app":
                label = "Open App"
            if game and summary.get("seconds"):
                subtitle = f"{play_time(summary['seconds'])} played"
            logo = game_logo(item, (ui.px(555), ui.px(205))) if game else None
            y = (687 if subtitle else 733) - slide
            if logo:
                surface.blit(logo, logo.get_rect(bottomleft=ui.point(172, y)))
            else:
                title = visual["title"]
                font_size = ui.px(64)
                lines = 2 if get_font(font_size, weight="light").size(title)[0] > ui.px(850) else 1
                draw_wrapped_text(surface, title, ui.point(172, y - 78 * lines), ui.px(850), font_size,
                                  WHITE, ui.px(78), max_lines=2, weight="light")
            if subtitle:
                ui.text(surface, subtitle, 174, 751 - slide, 28, (234, 236, 241), anchor="midleft", max_width=810, weight="light")
            if not game:
                self._render_hub_art(surface, item)
            play = ui.rect(172, 845 - slide, 376, 72)
            more = ui.rect(565, 845 - slide, 72, 72)
            for i, button in enumerate((play, more)):
                focused = self.focus == "play" and self.play_index == i
                if not focused:
                    draw_rounded_rect(surface, (9, 12, 18, 142), button, button.height // 2)
                draw_button(surface, button, label if i == 0 else "", focused, font_size=ui.px(27))
                if i == 1:
                    draw_three_dots(surface, more.center, ui.px(3.5), ui.px(13), (25, 27, 32) if focused else WHITE)
                if depth < .12:
                    self._hitboxes.append((button, "play", i))
            if game and depth < .12:
                self._render_game_stats(surface, summary)
        if game and depth >= .12:
            self._render_activities(surface, item, summary, depth)

    def _render_hub_art(self, surface, item):
        ui = self.ui
        if item.get("is_library"):
            for i, entry in enumerate(self.game_mgr.games[:6]):
                rect = ui.rect(1064 + (i % 3) * 235, 392 + (i // 3) * 235, 219, 219)
                draw_image(surface, game_cover(entry), rect, ui.px(20))
        elif item.get("type") == "app":
            draw_image(surface, game_cover(item, (512, 512)), ui.rect(1170, 367, 465, 465), ui.px(62))
        elif item.get("is_store"):
            ui.icon(surface, "store", 168, 448, 127)

    def _render_game_stats(self, surface, summary):
        ui = self.ui
        total = summary["total"]
        if total:
            rect = ui.rect(1595, 851, 152, 60)
            draw_rounded_rect(surface, (0, 0, 0, 135), rect, ui.px(12))
            ui.icon(surface, "trophy", 1614, 864, 34)
            ui.text(surface, f"{summary['percent']}%", 1724, 881, 23, anchor="midright", weight="medium")
            self._hitboxes.append((rect, "activity", 1))
        for i, (title, icon, target) in enumerate((("Trophies", "trophy", 1), ("Activities", "controller", 0))):
            x = 172 + i * 535
            rect = ui.rect(x, 980, 504, 184)
            draw_rounded_rect(surface, (30, 33, 40, 221), rect, ui.px(17))
            if i == 0 and total:
                for j, grade in enumerate(GRADES):
                    draw_grade_trophy(surface, grade, ui.rect(x + 20 + j * 92, 997, 35, 35))
                    ui.text(surface, str(summary["counts"][grade]), x + 62 + j * 92, 1017, 21, anchor="midleft")
            else:
                ui.icon(surface, icon, x + 22, 997, 37)
            ui.text(surface, title, x + 23, 1050, 26, weight="medium")
            self._hitboxes.append((rect, "details", target))

    def _render_activities(self, surface, item, summary, depth):
        ui = self.ui
        offset = (1 - depth) * 880
        self._dim(surface, round(164 * depth))
        if depth > .8:
            cover = ui.rect(49, 46, 80, 80)
            draw_image(surface, game_cover(item), cover, ui.px(11))
            ui.text(surface, game_visual(item)["title"], 172, 86, 30, anchor="midleft", weight="light", max_width=1430)
            self._hitboxes.append((ui.rect(46, 40, 800, 94), "back_to_game", None))
        ui.text(surface, "Activities", 172, 218 + offset, 28, weight="light")
        total, earned = summary["total"], summary.get("earned", 0)
        entries = (("Play Game" if item.get("cmd") else "View Game", game_visual(item)["title"], "controller"),
                   ("Trophies", f"{earned} of {total} earned" if total else "No trophies yet", "trophy"),
                   ("Artwork", "View gallery" if has_art(item) else "No artwork available", "gallery"),
                   ("Game Library", "Your collection", "library"))
        for index, (title, subtitle, icon) in enumerate(entries):
            x, y = 172 + index * 402, 283 + offset
            rect = ui.rect(x, y, 370, 474)
            if index in (0, 2):
                image = (gallery_art if index == 0 else hero_art)(item, rect.size)
                draw_image(surface, image, rect, ui.px(15))
                draw_image(surface, cinematic_shade(*rect.size, "widget"), rect, ui.px(15))
            else:
                draw_image(surface, tile_material(), rect, ui.px(15))
                if index == 1:
                    for j, grade in enumerate(GRADES):
                        draw_grade_trophy(surface, grade, ui.rect(x + 22 + j * 82, y + 147, 78, 78))
                        ui.text(surface, str(summary["counts"][grade]), x + 61 + j * 82, y + 254, 26, anchor="center")
                else:
                    ui.icon(surface, "library", x + 111, y + 126, 148, (222, 227, 239))
            ui.icon(surface, icon, x + 20, y + 20, 39)
            ui.text(surface, title, x + 24, y + 370, 29, weight="medium", max_width=322)
            ui.text(surface, subtitle, x + 24, y + 417, 21, (220, 223, 230), max_width=322)
            if self.focus == "activities" and self.activity_index == index:
                draw_focus_ring(surface, rect, ui.px(15))
            self._hitboxes.append((rect, "activity", index))
        if depth > .92:
            draw_nav_hints(surface, self.width, self.height, [("cross", "Select"), ("circle", "Back")], self.input_mode)

    def _dim(self, surface, alpha=175):
        dim = create_alpha_surface(self.width, self.height)
        dim.fill((5, 7, 11, alpha))
        surface.blit(dim, (0, 0))

    def _render_context_menu(self, surface):
        self._dim(surface, 105)
        ui = self.ui
        rect = ui.rect(92, 343, 550, 136 + len(self.context_menu_options) * 72)
        draw_rounded_rect(surface, (35, 38, 44, 250), rect, ui.px(16), 1, (255, 255, 255, 32))
        ui.text(surface, game_visual(self.context_menu_target)["title"], 122, 370, 25, max_width=490)
        for index, (label, _) in enumerate(self.context_menu_options):
            row = ui.rect(110, 426 + index * 72, 514, 62)
            if index == self.context_menu_sel:
                draw_rounded_rect(surface, (255, 255, 255, 22), row, ui.px(8))
                draw_focus_ring(surface, row, ui.px(8))
            draw_text(surface, label, (row.x + ui.px(20), row.centery), ui.px(25), anchor="midleft")
            self._hitboxes.append((row, "menu", index))
        draw_nav_hints(surface, self.width, self.height, [("cross", "Select"), ("circle", "Close")], self.input_mode)

    def _render_delete(self, surface):
        from app_catalog import BY_ID, LEGACY_STORE_IDS
        self._dim(surface)
        ui, target = self.ui, self.delete_target
        rect = ui.rect(535, 298, 850, 460)
        draw_rounded_rect(surface, (34, 37, 44, 250), rect, ui.px(20), 1, (255, 255, 255, 28))
        ui.text(surface, "Delete App", 583, 338, 38, weight="light")
        ui.text(surface, game_visual(target)["title"], 583, 409, 27, max_width=748)
        native = target.get("store_app") or target.get("store_id") in BY_ID or target.get("id") in BY_ID or target.get("id") in LEGACY_STORE_IDS
        description = ("Remove this app from your library and delete its console download? Saved app data, games and other files will be kept."
                       if native else "Remove this app from your library? Its original files and saved data will stay where they are.")
        draw_wrapped_text(surface, description, ui.point(583, 476), ui.px(748), ui.px(24), TEXT_DIM, max_lines=4)
        for index, label in enumerate(("Cancel", "Delete")):
            button = ui.rect(583 + index * 390, 663, 358, 58)
            draw_button(surface, button, label, focused=index == self.delete_choice, font_size=ui.px(23))
            self._hitboxes.append((button, "delete_choice", index))

    def _render_library(self, surface):
        surface.blit(ambient_wallpaper(self.width, self.height, "library"), (0, 0))
        ui = self.ui
        ui.text(surface, "Game Library", 92, 65, 44, weight="light")
        ui.text(surface, "Your collection", 94, 137, 25, TEXT_DIM)
        search = ui.rect(1180, 65, 648, 66)
        draw_rounded_rect(surface, (255, 255, 255, 10), search, ui.px(33), 1, (255, 255, 255, 45))
        if self.search_editing:
            draw_focus_ring(surface, search, ui.px(33))
        ui.icon(surface, "search", 1200, 82, 30)
        query = self.search_query + ("|" if self.search_editing and self.elapsed % 1 < 0.5 else "")
        ui.text(surface, query or "Search your collection", 1247, 97, 22, WHITE if self.search_query else TEXT_DIM, anchor="midleft", max_width=550)
        self._hitboxes.append((search, "search_field", None))
        games = self._library_games()
        self.library_index = max(0, min(self.library_index, max(0, len(games) - 1)))
        ui.text(surface, f"{len(games)} games and apps", 1828, 157, 20, TEXT_DIM, anchor="topright")
        start_row = max(0, self.library_index // 6 - 1)
        for index in range(start_row * 6, min(len(games), (start_row + 2) * 6)):
            game = games[index]
            col, row = index % 6, index // 6 - start_row
            rect = ui.rect(92 + col * 295, 235 + row * 370, 260, 322)
            art = pygame.Rect(rect.x, rect.y, rect.width, ui.px(260))
            draw_image(surface, game_cover(game), art, ui.px(13), 0 if index == self.library_index else 20)
            if index == self.library_index and not self.search_editing:
                draw_focus_ring(surface, art, ui.px(13))
            draw_text(surface, game_visual(game)["title"], (rect.x, art.bottom + ui.px(15)), ui.px(21), max_width=rect.width)
            draw_text(surface, "App" if game.get("type") == "app" else "Ready to play" if game.get("cmd") else "Add to play",
                      (rect.x, art.bottom + ui.px(48)), ui.px(16), TEXT_DIM)
            self._hitboxes.append((rect, "library_game", index))
        if not games:
            ui.icon(surface, "search" if self.search_query else "library", 922, 407, 76, (137, 148, 169))
            ui.text(surface, "No games found" if self.search_query else "Your collection is empty", 960, 526, 38, anchor="midtop", weight="light")
            ui.text(surface, "Try another title or add a game." if self.search_query else "Choose a game file to add it to your library.", 960, 585, 23, TEXT_DIM, anchor="midtop")
            button = ui.rect(815, 669, 290, 64)
            draw_button(surface, button, "Add Game", focused=not self.search_editing, primary=True, font_size=ui.px(24))
            self._hitboxes.append((button, "import", None))
        if self.input_mode == "keyboard":
            ui.text(surface, "/  Search collection", 92, 1035, 19, TEXT_DIM, anchor="midleft")
        draw_nav_hints(surface, self.width, self.height, [("cross", "Select"), ("circle", "Back")], self.input_mode)

    def _render_gallery(self, surface):
        item = self.selected_item()
        source = gallery_art(item, (self.width, self.height)) if self.gallery_index == 0 else hero_art(item, (self.width, self.height))
        surface.blit(source, (0, 0))
        surface.blit(cinematic_shade(self.width, self.height), (0, 0))
        self.ui.text(surface, "Artwork", 92, 69, 35, weight="light")
        self.ui.text(surface, game_visual(item)["title"], 92, 126, 24, TEXT_DIM)
        self._hitboxes.append((surface.get_rect(), "close", None))
        draw_nav_hints(surface, self.width, self.height, [("circle", "Back")], self.input_mode)

    def _render_info(self, surface):
        self._dim(surface)
        ui = self.ui
        title, subtitle, description = self.info_panel
        rect = ui.rect(535, 298, 850, 450)
        draw_rounded_rect(surface, (34, 37, 44, 250), rect, ui.px(20), 1, (255, 255, 255, 28))
        ui.text(surface, title, 583, 344, 38, weight="light", max_width=750)
        ui.text(surface, subtitle, 583, 407, 22, TEXT_DIM, max_width=750)
        draw_wrapped_text(surface, description, ui.point(583, 462), ui.px(748), ui.px(25), (214, 217, 225), max_lines=4)
        button = ui.rect(583, 652, 228, 57)
        draw_button(surface, button, "Add Game" if self.info_import else "Close", focused=True, font_size=ui.px(23))
        self._hitboxes.append((button, "import" if self.info_import else "close", None))
        if self.info_import:
            close = ui.rect(833, 652, 166, 57)
            draw_button(surface, close, "Close", font_size=ui.px(23))
            self._hitboxes.append((close, "close", None))


class ControlCenterScreen:
    ITEMS = [("Home", "home"), ("Library", "library"), ("Notifications", "notifications"),
             ("Game Base", "users"), ("Music", "music"), ("Sound", "sound"),
             ("Microphone", "mic"), ("Accessories", "controller"), ("Downloads", "download"),
             ("Network", "network"), ("Power", "power")]

    CARDS = ("library", "trophy", "store", "download", "notifications")

    def __init__(self, width, height, sound_manager, toast_manager=None, accounts=None, downloads=None, trophies=None):
        self.width, self.height = width, height
        self.ui = UILayout(width, height)
        self.sound, self.toast = sound_manager, toast_manager
        self.accounts, self.downloads = accounts, downloads
        self.trophies = trophies
        self.selected_tile = 0
        self.card_index = None
        self.motion_enabled = True
        self.visible = False
        self.anim_y = 1.0
        self.input_mode = "keyboard"
        self.popover = None
        self.popover_anim = 0.0
        self.power_selection = 0
        self.background = None
        self.current_game = None
        self.hardware = snapshot()
        self._hitboxes = []

    def resize(self, width, height):
        self.width, self.height = width, height
        self.ui = UILayout(width, height)
        if self.background:
            self.background = pygame.transform.smoothscale(self.background, (width, height))

    def set_input_mode(self, mode):
        self.input_mode = mode

    def show(self, background=None, item=None, motion=True):
        self.motion_enabled = motion
        self.visible, self.anim_y, self.popover = True, float(motion), None
        self.card_index, self.power_selection = None, 0
        self._hitboxes = []
        self.current_game = item
        self.hardware = snapshot()
        self.background = (background.copy() if background is not None else
                           ambient_wallpaper(self.width, self.height).copy())
        self.background.blit(cinematic_shade(self.width, self.height, "dock"), (0, 0))

    def hide(self):
        self.visible, self.popover, self.background = False, None, None

    def _open_card(self):
        icon = self.CARDS[self.card_index]
        if icon in ("download", "notifications"):
            self.selected_tile = next(i for i, (_, name) in enumerate(self.ITEMS) if name == icon)
            return self._open()
        self.sound.play_select()
        item = self.current_game or {}
        if icon == "library":
            if item.get("cmd"):
                return {"action": "launch_real_game", "game": item}
            return "open_library"
        if icon == "trophy":
            if item.get("type") == "game":
                return {"action": "open_trophies", "game_id": item.get("id")}
            return "open_trophies"
        return "open_media_store"

    def _open(self):
        self.card_index, self.popover = None, None
        label = self.ITEMS[self.selected_tile][0]
        self.sound.play_select()
        if label == "Home":
            return "close_cc"
        if label == "Library":
            return "open_library"
        if label == "Game Base":
            return "open_profile"
        self.popover, self.popover_anim = label, 0.0 if self.motion_enabled else 1.0
        return None

    def handle_input(self, event):
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            for rect, kind, index in reversed(self._hitboxes):
                if rect.collidepoint(event.pos):
                    if kind == "card":
                        self.card_index = index
                        return self._open_card()
                    if kind == "icon":
                        self.selected_tile = index
                        return self._open()
                    if kind == "action":
                        if self.popover == "Power":
                            self.power_selection = index
                        return self._popover_action()
                    if kind == "volume":
                        self.sound.volume = max(0, min(1, (event.pos[0] - rect.x) / rect.width))
                        return "preferences_changed"
                    return None
            if self.popover:
                self.popover = None
            else:
                return "close_cc"
        if event.type != pygame.KEYDOWN:
            return None
        key = event.key
        if key in BACK + (pygame.K_TAB, pygame.K_BACKQUOTE):
            self.sound.play_back()
            if self.popover:
                self.popover = None
            else:
                return "close_cc"
        elif self.popover:
            if self.popover == "Sound" and key in LEFT + RIGHT:
                self.sound.volume = max(0, min(1, self.sound.volume + (0.05 if key in RIGHT else -0.05)))
                self.sound.play_navigate()
                return "preferences_changed"
            elif self.popover == "Power" and key in UP + DOWN + LEFT + RIGHT:
                self.power_selection = (self.power_selection + (1 if key in DOWN + RIGHT else -1)) % 3
                self.sound.play_navigate()
            elif key in CONFIRM:
                return self._popover_action()
        elif key in UP and self.card_index is None:
            self.card_index = 0
            self.sound.play_navigate()
        elif key in DOWN and self.card_index is not None:
            self.card_index = None
            self.sound.play_navigate()
        elif self.card_index is not None:
            if key in LEFT + RIGHT:
                self.card_index = (self.card_index + (1 if key in RIGHT else -1)) % len(self.CARDS)
                self.sound.play_navigate()
            elif key in CONFIRM:
                return self._open_card()
        elif key in LEFT + RIGHT:
            self.selected_tile = (self.selected_tile + (1 if key in RIGHT else -1)) % len(self.ITEMS)
            self.sound.play_navigate()
        elif key in CONFIRM:
            return self._open()
        return None

    def _popover_action(self):
        if self.popover == "Sound":
            self.sound.enabled = bool(self.sound.available and not self.sound.enabled)
            self.sound.play_toggle()
            return "preferences_changed"
        elif self.popover == "Power":
            return ("enter_rest_mode", "quit_app", "restart_ui")[self.power_selection]
        elif self.popover == "Music":
            return "open_media_store"
        elif self.popover == "Accessories":
            return {"action": "settings_category", "category": "Accessories"}
        elif self.popover == "Network":
            return {"action": "settings_category", "category": "Network"}
        return None

    def update(self, dt):
        target = 0 if self.visible else 1
        if self.motion_enabled:
            self.anim_y += (target - self.anim_y) * (1 - math.exp(-min(dt, 0.1) * 18))
            self.popover_anim = min(1, self.popover_anim + dt * 8)
        else:
            self.anim_y, self.popover_anim = target, 1.0

    def render(self, surface):
        if not self.visible:
            return
        ui = self.ui
        surface.blit(self.background, (0, 0))
        ui.text(surface, time.strftime("%H:%M"), 1828, 61, 36, anchor="midright", weight="light")
        self._hitboxes = []
        offset = self.anim_y * 600
        self._render_cards(surface, offset)
        for index, (label, icon) in enumerate(self.ITEMS):
            cx = 400 + index * 112
            selected = index == self.selected_tile and self.card_index is None
            rect = ui.rect(cx - 35, 976 + offset, 70, 70)
            if selected:
                draw_rounded_rect(surface, (255, 255, 255, 32), rect, rect.height // 2)
                draw_focus_ring(surface, rect, rect.height // 2)
                ui.text(surface, label, cx, 945 + offset, 23, anchor="center", weight="light")
            if icon == "switcher" and self.current_game and self.current_game.get("type") in ("game", "app"):
                draw_image(surface, game_cover(self.current_game), ui.rect(cx - 26, 985 + offset, 52, 52), ui.px(7))
            else:
                ui.icon(surface, icon, cx - 21, 990 + offset, 42,
                        active=self.sound.enabled if icon == "sound" else icon != "mic")
            if icon == "notifications" and self.toast and self.toast.history:
                pygame.draw.circle(surface, (58, 156, 255), ui.point(cx + 21, 990 + offset), ui.px(5))
            self._hitboxes.append((rect, "icon", index))
        if self.popover:
            self._render_popover(surface, offset)

    def _render_cards(self, surface, offset):
        ui, item = self.ui, self.current_game or {}
        game_id = item.get("id") if item.get("type") == "game" else None
        player = self.accounts.active_id if self.accounts else None
        for i, icon in enumerate(self.CARDS):
            focused = self.card_index == i
            x, y = 60 + i * 370, 490 + offset - (14 if focused else 0)
            rect = ui.rect(x, y, 360, 400)
            radius = ui.px(16)
            if icon == "library":
                launch = bool(item.get("cmd"))
                title = ("Open App" if item.get("type") == "app" else "Play Game") if launch else "Game Library"
                note = game_visual(item)["title"] if launch else "Your collection"
                image = gallery_art(item if launch else "Gran Turismo 7", rect.size)
                draw_image(surface, image, rect, radius)
            elif icon == "store":
                title, note = "Streaming & Apps", "App Store"
                draw_image(surface, hero_art("Astro's Playroom", rect.size), rect, radius)
            elif icon == "trophy":
                title, note = "Trophies", "Your collection"
                draw_image(surface, tile_material(), rect, radius)
                counts = {}
                if self.trophies:
                    stats = self.trophies.game_summary(player, game_id) if game_id else self.trophies.summary(player)
                    counts = stats["counts"]
                    note = f"{stats['earned']} of {stats['total']} earned" if game_id else f"Level {stats['level']}"
                for j, grade in enumerate(GRADES):
                    cx = x + 54 + 84 * j
                    draw_grade_trophy(surface, grade, ui.rect(cx - 40, y + 102, 80, 80))
                    ui.text(surface, str(counts.get(grade, 0)), cx, y + 211, 26, anchor="center")
            else:
                if icon == "download":
                    pending = self.downloads.pending if self.downloads else {}
                    title, note = "Downloads", next(iter(pending.values()), "No active downloads")
                    color = (19, 84, 187)
                else:
                    title = "Notifications"
                    note = self.toast.history[0]["message"] if self.toast and self.toast.history else "No new notifications"
                    color = (63, 68, 84)
                draw_image(surface, tile_material(color), rect, radius)
                ui.icon(surface, icon, x + 112, y + 104, 136, (229, 237, 253))
            draw_image(surface, cinematic_shade(*rect.size, "widget"), rect, radius)
            if icon in ("library", "trophy") and game_id:
                draw_image(surface, game_cover(item), ui.rect(x + 17, y + 17, 48, 48), ui.px(7))
            else:
                ui.icon(surface, icon, x + 19, y + 18, 42)
            ui.text(surface, note, x + 24, y + 316, 21, (217, 221, 232), anchor="midleft", max_width=312, weight="light")
            ui.text(surface, title, x + 24, y + 359, 29, anchor="midleft", weight="medium", max_width=312)
            if focused:
                draw_focus_ring(surface, rect, radius)
            if not self.popover:
                self._hitboxes.append((rect, "card", i))

    def _render_popover(self, surface, offset):
        ui = self.ui
        height = 405 if self.popover == "Power" else 292
        x = 400 + self.selected_tile * 112 - 270
        y = 902 - height + offset + (1 - self.popover_anim) * 20
        rect = ui.rect(x, y, 540, height)
        self._hitboxes.append((rect, "panel", None))
        draw_rounded_rect(surface, (39, 42, 49, 253), rect, ui.px(17), 1, (255, 255, 255, 36))
        ui.text(surface, self.popover, x + 30, y + 27, 31, weight="light")
        if self.popover == "Power":
            for index, (label, note) in enumerate((("Enter Rest Mode", "Press a button to resume."), ("Turn Off", "Close the console window."), ("Restart", "Return to the startup screen."))):
                row = ui.rect(x + 20, y + 90 + index * 98, 500, 82)
                if index == self.power_selection:
                    draw_rounded_rect(surface, (255, 255, 255, 18), row, ui.px(9))
                    draw_focus_ring(surface, row, ui.px(9))
                draw_text(surface, label, (row.x + ui.px(15), row.y + ui.px(6)), ui.px(24))
                draw_text(surface, note, (row.x + ui.px(15), row.y + ui.px(40)), ui.px(17), TEXT_DIM)
                self._hitboxes.append((row, "action", index))
        elif self.popover == "Sound":
            ui.text(surface, "Menu sound effects", x + 30, y + 91, 22, TEXT_DIM)
            ui.text(surface, f"{round(self.sound.volume * 100)}%", x + 508, y + 91, 22, anchor="topright")
            bar = ui.rect(x + 30, y + 150, 478, 9)
            draw_rounded_rect(surface, (255, 255, 255, 33), bar, ui.px(5))
            fill = bar.copy()
            fill.width = max(1, round(bar.width * self.sound.volume))
            draw_rounded_rect(surface, (226, 230, 236), fill, ui.px(5))
            pygame.draw.circle(surface, WHITE, (fill.right, bar.centery), ui.px(10))
            self._hitboxes.append((bar.inflate(0, ui.px(36)), "volume", None))
            self._hitboxes.append((ui.rect(x + 22, y + 189, 490, 64), "action", None))
            ui.text(surface, "Sound on" if self.sound.enabled else "Muted", x + 30, y + 196, 23)
            ui.text(surface, "Left / Right: volume   ·   Select: mute", x + 30, y + 245, 18, TEXT_DIM)
        else:
            pending = list(self.downloads.pending.values()) if self.downloads else []
            notifications = list(self.toast.history) if self.toast else []
            profile = self.accounts.active_profile if self.accounts else None
            data = {
                "Accessories": ("Controller connected" if self.hardware["controllers"] else "No controller connected", self.hardware["controllers"][0] if self.hardware["controllers"] else "Use a USB or Bluetooth controller. Keyboard navigation is always available."),
                "Network": ("Network link active" if self.hardware["interfaces"] else "No active network link", "Select to view Network settings."),
                "Music": ("Music and podcasts", "Select to browse media apps."),
                "Notifications": (f"{len(notifications)} recent notifications" if notifications else "No new notifications",
                                  " · ".join(notification["message"] for notification in notifications[:2]) if notifications else "Your latest updates will appear here."),
                "Downloads": ("Finding game artwork" if pending else "No active downloads", " · ".join(pending[:3])),
                "Game Base": (profile["name"] if profile else "Your account", profile["player_id"] if profile else "Choose your player."),
                "Microphone": ("No input device selected", ""),
            }
            title, note = data.get(self.popover, ("Ready", ""))
            if self.popover in ("Network", "Music", "Accessories"):
                self._hitboxes.append((rect, "action", None))
            ui.text(surface, title, x + 30, y + 94, 25, max_width=475)
            draw_wrapped_text(surface, note, ui.point(x + 30, y + 145), ui.px(478), ui.px(21), TEXT_DIM, max_lines=3)
