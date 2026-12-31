import re
import time
import unicodedata

import pygame

from art import ambient_wallpaper, game_cover
from constants import APP_NAME, WHITE, TEXT_DIM
from icons import draw_avatar
from store_art import launcher_mark
from profiles import AVATARS, avatar_for
from renderer import (UILayout, draw_button, draw_focus_ring, draw_image, draw_nav_hints,
                      draw_rounded_rect, draw_text)
from text_entry import TextEntry
from trophies import GRADES, GRADE_COLORS, play_time


class AccountScreen:
    def __init__(self, width, height, sound, accounts, trophies, game_manager):
        self.width, self.height = width, height
        self.ui = UILayout(width, height)
        self.sound, self.accounts, self.trophies, self.game_mgr = sound, accounts, trophies, game_manager
        self.keyboard = TextEntry(width, height, sound)
        self.input_mode = "keyboard"
        self.selected = self.avatar_index = 0
        self._focus_progress = 1.0
        self.view, self.step = "welcome", ""
        self.error = ""
        self.can_close = False
        self.editing_avatar = False
        self.current_pin = ""
        self._hitboxes = []
        self.draft = {"name": "", "player_id": "", "avatar": 0, "pin": ""}

    def resize(self, width, height):
        self.width, self.height = width, height
        self.ui = UILayout(width, height)
        self.keyboard.resize(width, height)

    def set_input_mode(self, mode):
        self.input_mode = mode
        self.keyboard.set_input_mode(mode)

    def open_select(self, can_close=False):
        self.can_close = can_close
        self.editing_avatar, self.current_pin = False, ""
        self.keyboard.active = False
        self.view = "select" if self.accounts.profiles else "welcome"
        self.selected = next((i for i, profile in enumerate(self.accounts.profiles) if profile["id"] == self.accounts.last_user), 0)
        self._focus_progress = 1.0
        self.error = ""

    def open_profile(self):
        self.view, self.selected, self.error = "profile", 0, ""
        self.editing_avatar, self.current_pin = False, ""
        self.keyboard.active = False
        self.can_close = True

    def open_edit(self):
        self.view, self.selected, self.error = "edit", 0, ""
        self.keyboard.active = False
        self.editing_avatar, self.current_pin = False, ""
        self.can_close = True

    def _edit_field(self, field):
        profile = self.accounts.active_profile
        if not profile:
            self.open_select()
            return
        if field in ("name", "player_id"):
            self.step = "edit_" + field
            validator = self.accounts.validate_name if field == "name" else lambda value: self.accounts.validate_player_id(value, profile["id"])
            self.keyboard.open("Change your name" if field == "name" else "Change your player ID",
                               "Use up to 24 characters." if field == "name" else "Use 3–16 letters, numbers, underscores or hyphens.",
                               profile[field], limit=24 if field == "name" else 16,
                               validator=validator, button="Save")
        elif field == "avatar":
            self.view, self.avatar_index, self.editing_avatar = "avatar", profile["avatar"], True
        elif profile["locked"]:
            self.step = "current_pin"
            self.keyboard.open("Enter your current passcode", "Confirm your passcode before changing sign-in settings.",
                               limit=4, validator=self._check_current_pin, numeric=True, secure=True, button="Continue")
        else:
            self._edit_pin()

    def _check_current_pin(self, value):
        try:
            self.accounts.verify_passcode(self.accounts.active_id, value)
        except (OSError, ValueError) as error:
            return str(error)
        return ""

    def _edit_pin(self):
        self.step = "edit_pin"
        self.keyboard.open("Change your sign-in passcode", "Choose four digits, or leave this blank to remove your passcode.",
                           limit=4, validator=self.accounts.validate_pin, numeric=True, secure=True, button="Continue")

    def _save_edit(self, **fields):
        try:
            profile = self.accounts.update(**fields, current_pin=self.current_pin)
        except (OSError, ValueError) as error:
            self.view, self.error = "edit", "Your changes couldn't be saved. " + (str(error) if isinstance(error, ValueError) else "Try again.")
            return None
        self.open_edit()
        return {"action": "account_updated", "profile": profile}

    def begin_setup(self):
        self.editing_avatar, self.current_pin = False, ""
        self.draft = {"name": "", "player_id": "", "avatar": 0, "pin": ""}
        self.avatar_index = 0
        self.view, self.error = "welcome", ""

    def _name(self):
        self.view, self.step = "create", "name"
        self.keyboard.open("Enter your name", "This name appears on your profile and when you sign in.",
                           self.draft["name"], "Your name", 24, self.accounts.validate_name, button="Continue")

    def _player_id(self):
        self.view, self.step = "create", "player_id"
        if not self.draft["player_id"]:
            name = unicodedata.normalize("NFKD", self.draft["name"]).encode("ascii", "ignore").decode()
            suggestion = re.sub(r"[^A-Za-z0-9_-]", "", name).lstrip("_-")[:16] or "Player"
            suggestion = suggestion + "_" * max(0, 3 - len(suggestion))
            suffix = 1
            while self.accounts.validate_player_id(suggestion):
                suggestion = suggestion[:12] + str(suffix)
                suffix += 1
            self.draft["player_id"] = suggestion
        self.keyboard.open("Choose your player ID", "Use 3–16 letters, numbers, underscores or hyphens.",
                           self.draft["player_id"], "Player ID", 16, self.accounts.validate_player_id, button="Continue")

    def _pin(self):
        self.view, self.step = "create", "pin"
        self.keyboard.open("Set a sign-in passcode", "Enter four digits or leave this blank to skip.",
                           "", "Passcode (optional)", 4, self.accounts.validate_pin,
                           numeric=True, secure=True, button="Continue")

    def _confirm_pin(self):
        self.view, self.step = "create", "confirm_pin"
        self.keyboard.open("Confirm your passcode", "Enter the same four digits again.", "", "Confirm passcode", 4,
                           lambda value: "" if value == self.draft["pin"] else "The passcodes don't match.",
                           numeric=True, secure=True, button="Continue")

    def _sign_in(self, profile):
        if profile["locked"]:
            self.view, self.step, self.signin_profile = "select", "sign_in", profile
            self.keyboard.open("Enter your sign-in passcode", profile["name"], "", "Passcode", 4,
                               lambda value: "" if len(value) == 4 else "Enter your four-digit passcode.",
                               numeric=True, secure=True, button="Sign In")
            return None
        try:
            account = self.accounts.sign_in(profile["id"])
        except (OSError, ValueError) as error:
            self.error = str(error) if isinstance(error, ValueError) else "Your account couldn't be signed in. Try again."
            return None
        return {"action": "account_signed_in", "profile": account}

    def _text_result(self, result):
        if not result:
            return None
        if result["text_action"] == "cancel":
            if self.step.startswith("edit_") or self.step == "current_pin":
                self.open_edit()
            elif self.step == "name":
                self.view = "welcome"
            elif self.step == "player_id":
                self._name()
            elif self.step == "confirm_pin":
                self._pin()
            elif self.step == "pin":
                self.view = "avatar"
            return None
        value = result["value"]
        if self.step in ("edit_name", "edit_player_id"):
            return self._save_edit(**{self.step.removeprefix("edit_"): value})
        if self.step == "current_pin":
            self.current_pin = value
            self._edit_pin()
        elif self.step == "edit_pin":
            self.draft["pin"] = value
            if not value:
                return self._save_edit(pin="")
            self.step = "edit_confirm_pin"
            self.keyboard.open("Confirm your passcode", "Enter the same four digits again.", limit=4,
                               validator=lambda answer: "" if answer == self.draft["pin"] else "The passcodes don't match.",
                               numeric=True, secure=True, button="Save")
        elif self.step == "edit_confirm_pin":
            return self._save_edit(pin=value)
        elif self.step == "name":
            self.draft["name"] = value
            self._player_id()
        elif self.step == "player_id":
            self.draft["player_id"] = value
            self.view = "avatar"
        elif self.step == "pin":
            self.draft["pin"] = value
            if value:
                self._confirm_pin()
            else:
                self.view = "complete"
        elif self.step == "confirm_pin":
            self.view = "complete"
        elif self.step == "sign_in":
            try:
                profile = self.accounts.sign_in(self.signin_profile["id"], value)
            except (OSError, ValueError) as error:
                self._sign_in(self.signin_profile)
                self.keyboard.error = str(error) if isinstance(error, ValueError) else "Your account couldn't be signed in. Try again."
                return None
            return {"action": "account_signed_in", "profile": profile}
        return None

    def _confirm(self):
        self.sound.play_select()
        if self.view == "welcome":
            if self.accounts.load_error:
                self.error = "Your account data couldn't be read."
            else:
                self._name()
        elif self.view == "select":
            profiles = self.accounts.profiles
            if self.selected == len(profiles):
                self.begin_setup()
            else:
                return self._sign_in(profiles[self.selected])
        elif self.view == "avatar":
            if self.editing_avatar:
                return self._save_edit(avatar=self.avatar_index)
            self.draft["avatar"] = self.avatar_index
            self._pin()
        elif self.view == "complete":
            try:
                profile = self.accounts.create(**self.draft)
            except (OSError, ValueError) as error:
                self.error = str(error) if isinstance(error, ValueError) else "Your account couldn't be saved. Try again."
                return None
            return {"action": "account_created", "profile": profile}
        elif self.view == "profile":
            return ("open_trophies", "switch_user", "account_settings", "sign_out")[self.selected]
        elif self.view == "edit":
            if self.selected == 4:
                return "close_accounts"
            self._edit_field(("name", "player_id", "avatar", "pin")[self.selected])
        return None

    def _back(self):
        if self.view == "avatar":
            if self.editing_avatar:
                self.open_edit()
            else:
                self._player_id()
        elif self.view == "complete":
            self.view = "avatar"
        elif self.view == "welcome" and self.accounts.profiles:
            self.open_select(self.can_close)
        elif self.can_close and self.accounts.active_profile:
            return "close_accounts"
        return None

    def handle_input(self, event):
        if self.keyboard.active:
            return self._text_result(self.keyboard.handle_input(event))
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            for rect, kind, value in reversed(self._hitboxes):
                if rect.collidepoint(event.pos):
                    if kind == "profile":
                        self.selected = value
                    elif kind == "scroll":
                        self.selected = value
                        self._focus_progress = 0.0
                        self.sound.play_navigate()
                        return None
                    elif kind == "avatar":
                        self.avatar_index = value
                        return None
                    elif kind == "back":
                        return self._back()
                    return self._confirm()
        if event.type != pygame.KEYDOWN:
            return None
        key = event.key
        if key in (pygame.K_ESCAPE, pygame.K_BACKSPACE):
            self.sound.play_back()
            return self._back()
        if key in (pygame.K_RETURN, pygame.K_SPACE):
            return self._confirm()
        if key in (pygame.K_LEFT, pygame.K_RIGHT, pygame.K_UP, pygame.K_DOWN, pygame.K_a, pygame.K_d, pygame.K_w, pygame.K_s):
            direction = -1 if key in (pygame.K_LEFT, pygame.K_UP, pygame.K_a, pygame.K_w) else 1
            if self.view == "select":
                self.selected = (self.selected + direction) % (len(self.accounts.profiles) + 1)
                self._focus_progress = 0.0
            elif self.view == "avatar":
                step = 4 if key in (pygame.K_UP, pygame.K_DOWN, pygame.K_w, pygame.K_s) else 1
                self.avatar_index = (self.avatar_index + direction * step) % len(AVATARS)
            elif self.view in ("profile", "edit"):
                self.selected = (self.selected + direction) % (5 if self.view == "edit" else 4)
            self.sound.play_navigate()
        return None

    def update(self, dt):
        self.keyboard.update(dt)
        self._focus_progress = min(1.0, self._focus_progress + dt / .16)

    def _avatar(self, surface, profile, center, radius):
        avatar = avatar_for(profile)
        draw_avatar(surface, center, radius, avatar["color"], avatar["variant"])

    def _draw_avatar_ring(self, surface, center, radius):
        outer = radius + self.ui.px(11)
        ring = pygame.Rect(0, 0, outer * 2, outer * 2)
        ring.center = center
        draw_rounded_rect(surface, (0, 0, 0, 0), ring, outer, self.ui.px(3), WHITE)

    def _render_select(self, surface):
        ui = self.ui
        ui.text(surface, time.strftime("%H:%M"), 1828, 60, 29, (222, 226, 234), anchor="midright", weight="light")
        ui.text(surface, "Who's playing?", 960, 292, 56, anchor="center", weight="light")

        profiles = self.accounts.profiles
        names = [profile["name"].casefold() for profile in profiles]
        total = len(profiles) + 1
        shown = min(6, total)
        start = max(0, min(self.selected - 2, total - shown))
        spacing = 284 if shown == 6 else 332
        left = 960 - (shown - 1) * spacing / 2
        for slot in range(shown):
            index = start + slot
            profile = profiles[index] if index < len(profiles) else None
            focused = index == self.selected
            x = left + slot * spacing
            center = ui.point(x, 537)
            radius = ui.px(104 if focused else 92)
            if focused:
                inset = round(ui.px(7) * (1 - self._focus_progress) ** 3)
                self._draw_avatar_ring(surface, center, radius + inset)
            if profile:
                self._avatar(surface, profile, center, radius)
            else:
                circle = pygame.Rect(0, 0, 2 * radius, 2 * radius)
                circle.center = center
                draw_rounded_rect(surface, (219, 230, 255, 38), circle, radius)
                ui.icon(surface, "plus", x - 48, 489, 96, WHITE if focused else (215, 221, 231))

            ink = WHITE if focused else (198, 204, 216)
            locked = profile and profile["locked"]
            label = ui.text(surface, profile["name"] if profile else "Add User", x - 15 if locked else x, 698, 30, ink,
                            anchor="center", weight="regular" if focused else "light", max_width=spacing - 72)
            if locked:
                lock_x = label.right + ui.px(12)
                shackle = pygame.Rect(lock_x + ui.px(3), ui.y(687), ui.px(12), ui.px(16))
                body = pygame.Rect(lock_x, ui.y(696), ui.px(18), ui.px(13))
                draw_rounded_rect(surface, (0, 0, 0, 0), shackle, ui.px(6), ui.px(2), ink)
                draw_rounded_rect(surface, ink, body, ui.px(3))
            if profile and names.count(names[index]) > 1:
                ui.text(surface, profile["player_id"], x, 739, 21, TEXT_DIM, anchor="center", max_width=spacing - 32)
            self._hitboxes.append((ui.rect(x - spacing / 2 + 12, 408, spacing - 24, 346), "profile", index))

        for target, x, arrow in ((start - 1, 91, "‹"), (start + shown, 1829, "›")):
            if 0 <= target < total:
                ui.text(surface, arrow, x, 537, 56, TEXT_DIM, anchor="center", weight="light")
                self._hitboxes.append((ui.rect(x - 32, 489, 64, 96), "scroll", target))

    def render(self, surface):
        if self.keyboard.active:
            self.keyboard.render(surface)
            return
        ui = self.ui
        surface.blit(ambient_wallpaper(self.width, self.height, "accounts", (104, 126, 168)), (0, 0))
        self._hitboxes = []
        if self.view == "select":
            self._render_select(surface)
        elif self.view == "avatar":
            ui.text(surface, "Choose your avatar", 960, 178, 53, anchor="midtop", weight="light")
            for index, avatar in enumerate(AVATARS):
                x, y = 507 + index % 4 * 302, 338 + index // 4 * 235
                rect = ui.rect(x - 110, y - 20, 220, 211)
                focused = self.avatar_index == index
                center = ui.point(x, y + 65)
                radius = ui.px(76 if focused else 70)
                draw_avatar(surface, center, radius, avatar["color"], avatar["variant"])
                ui.text(surface, avatar["name"], x, y + 158, 23, WHITE if focused else TEXT_DIM, anchor="midtop")
                if focused:
                    self._draw_avatar_ring(surface, center, radius)
                self._hitboxes.append((rect, "avatar", index))
            button = ui.rect(815, 851, 290, 65)
            draw_button(surface, button, "Save" if self.editing_avatar else "Continue", primary=True, font_size=ui.px(24))
            self._hitboxes.append((button, "confirm", None))
        elif self.view == "profile":
            self._render_profile(surface)
        elif self.view == "edit":
            self._render_edit(surface)
        else:
            if self.view == "complete":
                self._avatar(surface, {"avatar": self.draft["avatar"]}, ui.point(960, 349), ui.px(100))
                ui.text(surface, self.draft["name"], 960, 511, 54, anchor="midtop", weight="light", max_width=1550)
                ui.text(surface, self.draft["player_id"], 960, 593, 27, TEXT_DIM, anchor="midtop")
                label = "Create User"
            else:
                mark = launcher_mark(ui.px(152))
                surface.blit(mark, mark.get_rect(center=ui.point(960, 326)))
                title = "Add User" if self.accounts.profiles else f"Welcome to {APP_NAME}"
                ui.text(surface, title, 960, 487, 58, anchor="midtop", weight="light")
                ui.text(surface, "Each user has their own play history and trophies.", 960, 579, 27, TEXT_DIM, anchor="midtop")
                label = "Get Started"
            button = ui.rect(782, 723, 356, 68)
            draw_button(surface, button, label, focused=True, primary=True, font_size=ui.px(25))
            self._hitboxes.append((button, "confirm", None))
        ui.text(surface, self.error, 960, 958, 22, (240, 168, 154), anchor="midtop", max_width=1510)
        hints = [("cross", "Select")]
        if self.can_close or self.view in ("avatar", "complete") or (self.view == "welcome" and self.accounts.profiles):
            hints.append(("circle", "Back"))
        draw_nav_hints(surface, self.width, self.height, hints, self.input_mode)

    def _render_edit(self, surface):
        ui = self.ui
        profile = self.accounts.active_profile
        if not profile:
            self.open_select()
            return
        ui.text(surface, "Account Settings", 92, 65, 44, weight="light")
        self._avatar(surface, profile, ui.point(960, 256), ui.px(80))
        ui.text(surface, profile["name"], 960, 371, 33, anchor="midtop", weight="light")
        rows = [("Name", profile["name"]), ("Player ID", profile["player_id"]),
                ("Avatar", avatar_for(profile)["name"]), ("Sign-in Passcode", "On" if profile["locked"] else "Off"),
                ("Done", "")]
        for index, (label, value) in enumerate(rows):
            rect = ui.rect(484, 467 + index * 88, 952, 70)
            draw_rounded_rect(surface, (255, 255, 255, 17 if self.selected == index else 6), rect, ui.px(8))
            if self.selected == index:
                draw_focus_ring(surface, rect, ui.px(8))
            draw_text(surface, label, (rect.x + ui.px(24), rect.centery), ui.px(25), anchor="midleft")
            draw_text(surface, value, (rect.right - ui.px(24), rect.centery), ui.px(23), TEXT_DIM, anchor="midright", max_width=rect.width // 2)
            self._hitboxes.append((rect, "profile", index))

    def _render_profile(self, surface):
        ui = self.ui
        profile = self.accounts.active_profile
        if not profile:
            self.open_select()
            return
        summary = self.trophies.summary(profile["id"])
        ui.text(surface, "Profile", 92, 65, 43, weight="light")
        self._avatar(surface, profile, ui.point(205, 276), ui.px(94))
        ui.text(surface, profile["name"], 347, 209, 56, weight="light")
        ui.text(surface, profile["player_id"], 350, 299, 27, TEXT_DIM)
        ui.text(surface, "Trophies", 92, 439, 31, weight="light")
        ui.text(surface, f"Level {summary['level']}", 1828, 440, 29, anchor="topright", weight="light")
        for index, grade in enumerate(GRADES):
            rect = ui.rect(92 + index * 443, 504, 407, 157)
            draw_rounded_rect(surface, (255, 255, 255, 9), rect, ui.px(15), 1, (255, 255, 255, 17))
            ui.icon(surface, "trophy", 120 + index * 443, 550, 54, GRADE_COLORS[grade])
            ui.text(surface, str(summary["counts"][grade]), 208 + index * 443, 526, 48, weight="light")
            ui.text(surface, grade.title(), 208 + index * 443, 592, 20, TEXT_DIM)
        ui.text(surface, "Recently played", 92, 710, 25, TEXT_DIM)
        played = [(game, self.trophies.game_summary(profile["id"], game["id"])) for game in self.game_mgr.games if game.get("id")]
        played = sorted((pair for pair in played if pair[1]["last_played"]), key=lambda pair: pair[1]["last_played"], reverse=True)[:3]
        for index, (game, progress) in enumerate(played):
            x = 92 + index * 585
            card = ui.rect(x, 767, 103, 103)
            draw_image(surface, game_cover(game), card, ui.px(9))
            ui.text(surface, game["title"], x + 125, 779, 23, max_width=425)
            ui.text(surface, play_time(progress["seconds"]) + " played", x + 125, 824, 19, TEXT_DIM)
        if not played:
            ui.text(surface, "No games played yet.", 92, 783, 29, weight="light")
        for index, label in enumerate(("Trophies", "Switch User", "Account Settings", "Sign Out")):
            rect = ui.rect(92 + index * 443, 920, 407, 63)
            draw_button(surface, rect, label, focused=index == self.selected, font_size=ui.px(24))
            self._hitboxes.append((rect, "profile", index))
