import shutil
from pathlib import Path

import pygame

from art import ambient_wallpaper
from constants import WHITE, TEXT_DIM
from hardware import format_bytes, snapshot
from game_performance import FRAME_LIMITS, game_key
from app_host import is_wine_command
from renderer import (UILayout, create_alpha_surface, draw_button, draw_focus_ring, draw_nav_hints, draw_rounded_rect,
                       draw_text, draw_toggle, draw_wrapped_text)


class RealSettingsScreen:
    def __init__(self, width, height, sound_manager, app_instance=None):
        self.width, self.height = width, height
        self.ui = UILayout(width, height)
        self.sound, self.app = sound_manager, app_instance
        self.cat_index = self.setting_index = 0
        self.pane = "sidebar"
        self.input_mode = "keyboard"
        self.stats_timer = 0.0
        self._hitboxes = []
        self.performance_game = None
        self.performance_is_windows = False
        self.performance_confirmation = None
        self.confirm_choice = 0
        self._refresh_real_hardware_stats()

    def set_input_mode(self, mode):
        self.input_mode = mode

    def resize(self, width, height):
        self.width, self.height = width, height
        self.ui = UILayout(width, height)

    def _refresh_real_hardware_stats(self):
        self.hardware = snapshot()
        self._build_categories()

    def _build_categories(self):
        def value(label, text):
            return {"label": label, "value": text, "type": "value"}

        def action(label, text, identity, kind="action"):
            return {"label": label, "value": text, "type": kind, "action_id": identity}

        disk, system = self.hardware["storage"], self.hardware["system_storage"]
        mixer = pygame.mixer.get_init()
        mode = "Windowed" if not pygame.display.get_surface() or not pygame.display.get_surface().get_flags() & pygame.FULLSCREEN else "Fullscreen"
        motion = self.app.home_screen.motion_enabled if self.app else True
        accounts = getattr(self.app, "accounts", None)
        profile = accounts.active_profile if accounts else None
        manager = getattr(self.app, "game_mgr", None)
        game_count = len([game for game in manager.games if not game.get("is_store") and not game.get("is_importer")]) if manager else 0
        performance = getattr(self.app, "game_performance", None)
        options = performance.options(self.performance_game) if performance else {}
        perf_items = [
            action("Display Acceleration", {"auto": "Automatic", "gpu": "GPU only", "compat": "Compatibility"}.get(options.get("display"), "Automatic"),
                   "performance_display", "cycle"),
            action("FPS & Frame Time Display", options.get("hud", False), "performance_hud", "toggle"),
            action("DirectX Frame Rate Limit", f"{options['frame_limit']} FPS" if options.get("frame_limit") else "Game default",
                   "performance_frame_limit", "cycle"),
            action("Use GameMode", options.get("gamemode", True), "performance_gamemode", "toggle"),
        ]
        if self.performance_game and self.performance_is_windows:
            perf_items += [action("Windows Profile", "Optimized Profile" if options.get("wine_profile") == "optimized" else "Existing Profile",
                                         "performance_wine_profile", "cycle")]
            if options.get("wine_profile") == "optimized":
                perf_items += [action("Install Visual C++ Runtimes", options.get("visual_cpp", False), "performance_visual_cpp", "toggle"),
                                      value("Optimized Profile", performance.profiles.status(game_key(self.performance_game)) if performance else "Not ready")]
        elif not self.performance_game:
            perf_items += [value("Windows Profiles", "Choose Game Performance in a game's tile options")]
        else:
            perf_items += [value("Windows Profile", "Not required for this game")]
        perf_note = ("Changes apply on the next launch. FPS display needs DXVK. GameMode is used only when installed. "
                            "Your original game files and Windows profiles are kept.")
        self.categories = [
            {"name": "Network", "icon": "network", "note": "Keep your console connected to find artwork for your games.",
             "items": [value("Connection Status", "Link active" if self.hardware["interfaces"] else "No active link"),
                       value("Active Connections", str(len(self.hardware["interfaces"]))),
                       action("Refresh Network Status", "Refresh", "refresh")]},
            {"name": "Users and Accounts", "icon": "profile", "note": "Your profile, avatar and sign-in settings. Every player has their own trophy collection.",
             "items": [value("Current User", profile["name"] if profile else "No user signed in"),
                       value("Player ID", profile["player_id"] if profile else "—"),
                       action("Account Settings", "Manage", "account_settings"), action("Switch User", "Choose a player", "switch_user"),
                       action("Sign Out", "Sign out", "sign_out")]},
            {"name": "Screen and Video", "icon": "display", "note": "Choose how your console appears on your display.",
             "items": [value("Resolution", f"{self.width} × {self.height}"), action("Display Mode", mode, "toggle_fullscreen"),
                       value("Menu Frame Rate", "Up to 60 FPS")]},
            {"name": "Sound", "icon": "sound", "note": "Set the volume for startup, navigation and trophy sounds.",
             "items": [action("Menu Sound Effects", self.sound.enabled, "toggle_sound", "toggle"),
                       action("Menu Volume", self.sound.volume, "volume", "slider"),
                       value("Audio Output", f"{mixer[0] // 1000} kHz · {'Stereo' if mixer[2] == 2 else 'Mono'}" if mixer else "Audio unavailable")]},
            {"name": "Storage", "icon": "storage", "note": "See the space available for your games, artwork and saved data.",
             "items": [value("Console Storage", f"{format_bytes(disk['free'])} free / {format_bytes(disk['total'])}"),
                       value("System Storage", f"{format_bytes(system['free'])} free / {format_bytes(system['total'])}"),
                       value("Games and Apps", str(game_count)), action("Refresh Storage", "Refresh", "refresh")]},
            {"name": "Accessories", "icon": "controller", "note": "Connect a USB or Bluetooth controller and make yourself comfortable.",
             "items": [value("Controllers", str(len(self.hardware["controllers"])) + " connected"),
                       value("Active Controller", self.hardware["controllers"][0] if self.hardware["controllers"] else "None detected"),
                       value("Keyboard & Mouse", "Available"), action("Refresh Accessories", "Refresh", "refresh")]},
            {"name": "Game Library", "icon": "disc", "note": "Choose a game, enter its name, and we'll look for its artwork.",
             "items": [action("Add a Game", "Browse", "open_browser"), action("Your Collection", "Open library", "open_library"),
                       value("Steam", "Available" if shutil.which("steam") else "Not installed"),
                        action("Find Games", "Search", "scan_games")]},
            {"name": "Game Performance", "icon": "controller", "note": perf_note, "items": perf_items},
            {"name": "Accessibility", "icon": "settings", "note": "Turn off home-screen animation for immediate focus changes and static backgrounds.",
             "items": [action("Motion Effects", motion, "toggle_motion", "toggle"), value("Navigation", "Keyboard, mouse & controller")]},
            {"name": "System Software", "icon": "system", "note": "Keep your console ready for your next session.",
             "items": [value("Version", "4.0"), action("Restart", "Restart", "restart_ui")]},
        ]
        self.setting_index = min(self.setting_index, len(self.categories[self.cat_index]["items"]) - 1)

    def open_category(self, name=None, game=None):
        self.performance_game = dict(game) if game else None
        self.performance_confirmation = None
        self.performance_is_windows = False
        if game:
            try:
                arguments, _ = self.app.game_mgr.launch_spec(game)
                self.performance_is_windows = is_wine_command(arguments)
            except (OSError, ValueError, TypeError):
                self.performance_is_windows = isinstance(game.get("cmd"), str) and Path(game["cmd"]).suffix.casefold() == ".exe"
        self._refresh_real_hardware_stats()
        if name:
            self.cat_index = next((i for i, cat in enumerate(self.categories) if cat["name"] == name), 0)
            self.pane = "content"
        else:
            self.pane = "sidebar"
        self.setting_index = 0

    def _activate(self):
        item = self.categories[self.cat_index]["items"][self.setting_index]
        action = item.get("action_id")
        if action and action.startswith("performance_"):
            return self._performance_action(action.removeprefix("performance_"))
        if action == "toggle_sound":
            self.sound.enabled = bool(self.sound.available and not self.sound.enabled)
            self.sound.play_toggle()
        elif action == "toggle_motion" and self.app:
            self.app.home_screen.motion_enabled = not self.app.home_screen.motion_enabled
            self.sound.play_toggle()
        elif action == "refresh":
            self._refresh_real_hardware_stats()
            self.sound.play_select()
        elif action and action != "volume":
            self.sound.play_select()
            return action
        self._build_categories()
        return "preferences_changed" if action in ("toggle_sound", "toggle_motion") else None

    def _performance_action(self, option, direction=1):
        performance = getattr(self.app, "game_performance", None)
        if not performance:
            return None
        current = performance.options(self.performance_game)[option]
        choices = {"display": ("auto", "gpu", "compat"), "frame_limit": FRAME_LIMITS,
                   "wine_profile": ("existing", "optimized")}.get(option)
        value = choices[(choices.index(current) + direction) % len(choices)] if choices else not current
        action = {"action": "game_performance_changed", "option": option, "value": value,
                  "game_id": self.performance_game.get("id") if self.performance_game else None}
        if option == "wine_profile" and value == "optimized" or option == "visual_cpp" and value:
            self.performance_confirmation, self.confirm_choice = action, 0
            self.sound.play_select()
            return None
        self.sound.play_toggle()
        return action

    def _confirm_performance(self, confirmed):
        action, self.performance_confirmation = self.performance_confirmation, None
        if confirmed and action:
            self.sound.play_select()
            return {**action, "confirmed": True}
        self.sound.play_back()
        return None

    def _confirmation_input(self, event):
        if event.type == pygame.KEYDOWN:
            if event.key in (pygame.K_ESCAPE, pygame.K_BACKSPACE):
                return self._confirm_performance(False)
            if event.key in (pygame.K_LEFT, pygame.K_RIGHT, pygame.K_a, pygame.K_d):
                self.confirm_choice = 1 - self.confirm_choice
                self.sound.play_navigate()
            elif event.key in (pygame.K_RETURN, pygame.K_SPACE):
                return self._confirm_performance(bool(self.confirm_choice))
        elif event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            for rect, kind, choice in self._hitboxes:
                if kind == "confirm" and rect.collidepoint(event.pos):
                    return self._confirm_performance(bool(choice))
        return None

    def handle_input(self, event):
        if self.performance_confirmation:
            return self._confirmation_input(event)
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            for rect, kind, index in reversed(self._hitboxes):
                if rect.collidepoint(event.pos):
                    if kind == "category":
                        self.cat_index, self.setting_index, self.pane = index, 0, "sidebar"
                        self.sound.play_navigate()
                    elif kind == "setting":
                        self.setting_index, self.pane = index, "content"
                        return self._activate()
                    elif kind == "volume":
                        self.sound.volume = max(0, min(1, (event.pos[0] - rect.x) / rect.width))
                        self._build_categories()
                        return "preferences_changed"
                    return None
        if event.type != pygame.KEYDOWN:
            return None
        key = event.key
        if key in (pygame.K_ESCAPE, pygame.K_BACKSPACE):
            self.sound.play_back()
            if self.pane == "content":
                self.pane = "sidebar"
            else:
                return "close_settings"
        elif self.pane == "sidebar":
            if key in (pygame.K_DOWN, pygame.K_s, pygame.K_UP, pygame.K_w):
                self.cat_index = (self.cat_index + (1 if key in (pygame.K_DOWN, pygame.K_s) else -1)) % len(self.categories)
                self.setting_index = 0
                self.sound.play_navigate()
            elif key in (pygame.K_RIGHT, pygame.K_d, pygame.K_RETURN, pygame.K_SPACE):
                self.pane = "content"
                self.sound.play_select()
        else:
            items = self.categories[self.cat_index]["items"]
            if key in (pygame.K_DOWN, pygame.K_s, pygame.K_UP, pygame.K_w):
                self.setting_index = (self.setting_index + (1 if key in (pygame.K_DOWN, pygame.K_s) else -1)) % len(items)
                self.sound.play_navigate()
            elif key in (pygame.K_LEFT, pygame.K_a, pygame.K_RIGHT, pygame.K_d):
                if items[self.setting_index]["type"] == "slider":
                    self.sound.volume = max(0, min(1, self.sound.volume + (.05 if key in (pygame.K_RIGHT, pygame.K_d) else -.05)))
                    self._build_categories()
                    self.sound.play_navigate()
                    return "preferences_changed"
                elif items[self.setting_index]["type"] == "cycle":
                    return self._performance_action(items[self.setting_index]["action_id"].removeprefix("performance_"),
                                                    1 if key in (pygame.K_RIGHT, pygame.K_d) else -1)
                elif key in (pygame.K_LEFT, pygame.K_a):
                    self.pane = "sidebar"
                    self.sound.play_back()
            elif key in (pygame.K_RETURN, pygame.K_SPACE):
                return self._activate()
        return None

    def update(self, dt):
        self.stats_timer += dt
        if self.stats_timer > 5:
            self.stats_timer = 0
            self._refresh_real_hardware_stats()
        else:
            self._build_categories()

    def render(self, surface):
        ui = self.ui
        surface.blit(ambient_wallpaper(self.width, self.height, "settings", (100, 108, 124)), (0, 0))
        self._hitboxes = []
        ui.text(surface, "Settings", 92, 63, 52, weight="light")
        ui.text(surface, "Make it yours.", 95, 145, 23, TEXT_DIM)
        for index, cat in enumerate(self.categories):
            row = ui.rect(92, 240 + index * 76, 489, 65)
            selected = index == self.cat_index
            if selected:
                draw_rounded_rect(surface, (255, 255, 255, 17), row, ui.px(7))
                if self.pane == "sidebar":
                    draw_focus_ring(surface, row, ui.px(7))
            ui.icon(surface, cat["icon"], 112, 256 + index * 76, 32, WHITE if selected else (175, 179, 190))
            draw_text(surface, cat["name"], (row.x + ui.px(74), row.centery), ui.px(25),
                      WHITE if selected else (182, 185, 197), anchor="midleft", max_width=row.width - ui.px(100))
            self._hitboxes.append((row, "category", index))
        cat = self.categories[self.cat_index]
        ui.text(surface, cat["name"], 674, 242, 36, weight="light")
        pygame.draw.line(surface, (48, 51, 59), ui.point(626, 240), ui.point(626, 964), ui.px(1))
        row_y = 327
        row_spacing = 80 if cat["name"] == "Game Performance" else 99
        if cat["name"] == "Game Performance":
            ui.text(surface, self.performance_game["title"] if self.performance_game else "Defaults for imported games", 678, 295, 19,
                    TEXT_DIM, max_width=1100)
        if cat["name"] == "Storage":
            disk = self.hardware["storage"]
            ui.text(surface, f"{format_bytes(disk['used'])} used", 678, 315, 24, TEXT_DIM)
            ui.text(surface, f"{round(disk['percent'] * 100)}%", 1822, 315, 24, TEXT_DIM, anchor="topright")
            bar = ui.rect(678, 367, 1144, 11)
            draw_rounded_rect(surface, (255, 255, 255, 23), bar, ui.px(6))
            fill = bar.copy()
            fill.width = max(1, round(bar.width * disk["percent"]))
            draw_rounded_rect(surface, (174, 192, 210), fill, ui.px(6))
            row_y = 423
        for index, item in enumerate(cat["items"]):
            row = ui.rect(674, row_y + index * row_spacing, 1154, 70 if row_spacing == 80 else 87)
            selected = self.pane == "content" and index == self.setting_index
            draw_rounded_rect(surface, (255, 255, 255, 14 if selected else 5), row, ui.px(7))
            if selected:
                draw_focus_ring(surface, row, ui.px(7))
            label = draw_text(surface, item["label"], (row.x + ui.px(25), row.centery), ui.px(25), anchor="midleft", max_width=ui.px(475))
            if item["type"] == "toggle":
                draw_toggle(surface, (row.right - ui.px(96), row.centery - ui.px(16)), bool(item["value"]), (ui.px(65), ui.px(33)))
            elif item["type"] == "slider":
                bar = ui.rect(1352, row_y + index * 99 + 40, 351, 8)
                draw_rounded_rect(surface, (255, 255, 255, 30), bar, ui.px(4))
                fill = bar.copy()
                fill.width = max(1, round(bar.width * self.sound.volume))
                draw_rounded_rect(surface, (235, 238, 243), fill, ui.px(4))
                pygame.draw.circle(surface, WHITE, (fill.right, fill.centery), ui.px(9))
                draw_text(surface, f"{round(self.sound.volume * 100)}%", (row.right - ui.px(29), row.centery), ui.px(23), TEXT_DIM, anchor="midright")
                self._hitboxes.append((bar.inflate(0, ui.px(38)), "volume", index))
            else:
                right = row.right - ui.px(30)
                if item["type"] in ("action", "cycle"):
                    ui.icon(surface, "chevron", 1780, row_y + index * row_spacing + 24, 27, TEXT_DIM)
                    right -= ui.px(30)
                draw_text(surface, item["value"], (right, row.centery), ui.px(22), TEXT_DIM, anchor="midright",
                          max_width=max(1, right - label.right - ui.px(32)))
            self._hitboxes.insert(0, (row, "setting", index))
        note_y = max(849, row_y + len(cat["items"]) * row_spacing + 10)
        draw_wrapped_text(surface, cat["note"], ui.point(678, note_y + 20), ui.px(1100), ui.px(22),
                          (158, 164, 181), ui.px(34), max_lines=2)
        draw_nav_hints(surface, self.width, self.height, [("cross", "Select"), ("circle", "Back")], self.input_mode)
        if self.performance_confirmation:
            self._render_confirmation(surface)

    def _render_confirmation(self, surface):
        ui = self.ui
        dim = create_alpha_surface(self.width, self.height)
        dim.fill((0, 0, 0, 185))
        surface.blit(dim, (0, 0))
        panel = ui.rect(470, 240, 980, 594)
        draw_rounded_rect(surface, (28, 31, 39), panel, ui.px(18), 1, (75, 81, 95))
        visual_cpp = self.performance_confirmation["option"] == "visual_cpp"
        title = "Install Microsoft Visual C++?" if visual_cpp else "Use a new optimized profile?"
        message = ("On the next launch, install Microsoft's x86 and x64 redistributables only in this game's optimized profile. "
                   "Choosing Install accepts Microsoft's redistributable licence terms. No system installation or reboot is performed. "
                   "The runtimes remain installed if this option is turned off."
                   if visual_cpp else
                   "On the next launch, create a separate Wine profile with verified DXVK 3.1.1 and VKD3D-Proton 3.1 for this game. "
                   "Your existing profile is untouched. Saves and dependencies inside it are not copied. "
                   "Choose Existing Profile to use your original profile again.")
        ui.text(surface, title, 524, 292, 37, weight="light", max_width=870)
        draw_wrapped_text(surface, message, ui.point(524, 389), ui.px(872), ui.px(24), TEXT_DIM, ui.px(37), max_lines=6)
        if visual_cpp:
            ui.text(surface, "Terms: visualstudio.microsoft.com/license-terms/vs2022-cruntime/", 524, 656, 18,
                    TEXT_DIM, max_width=872)
        buttons = [ui.rect(524, 724, 396, 62), ui.rect(970, 724, 426, 62)]
        self._hitboxes = []
        for index, (rect, label) in enumerate(zip(buttons, ("Cancel", "Install" if visual_cpp else "Use Optimized Profile"))):
            draw_button(surface, rect, label, focused=index == self.confirm_choice, primary=bool(index), font_size=ui.px(23))
            self._hitboxes.append((rect, "confirm", index))
