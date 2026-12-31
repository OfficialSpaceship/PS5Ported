import logging
import math
import queue
import threading
import time

import pygame

from app_catalog import BY_ID
from app_downloads import file_hash, valid_executable
from app_host import create_host, launch_app, request_process_close
from art import ambient_wallpaper, blur_surface, game_cover
from constants import TEXT_DIM
from renderer import (UILayout, create_alpha_surface, draw_button,
                       draw_image, draw_rounded_rect, draw_text)
from wine_runtime import GameSetupError

log = logging.getLogger(__name__)


class AppScreen:
    def __init__(self, width, height, sound, downloads, host_factory=create_host, launcher=launch_app):
        self.width, self.height = width, height
        self.ui = UILayout(width, height)
        self.sound, self.downloads = sound, downloads
        self.host_factory, self.launcher = host_factory, launcher
        self.item, self.process, self.host = None, None, None
        self.phase, self.error = "idle", ""
        self.elapsed = self.check_timer = 0.0
        self.desktop = None
        self.background = None
        self.input_mode = "keyboard"
        self.started = None
        self._hitboxes = []
        self.visible = False
        self.launch_pending = False
        self.launch_results = queue.Queue()
        self.cancel_launch = threading.Event()
        self.launch_lock = threading.Lock()
        self.close_serial = 0
        self.menu_open = False
        self.menu_selected = 0
        self.menu_elapsed = 0.0
        self.menu_background = None
        self.source = "store"
        self.game_launcher = self.on_started = self.on_aborted = None
        self.preparation_status = "Starting…"
        self.preparation_updates = queue.Queue()
        self.preparation_timeout = 120

    def set_input_mode(self, mode):
        self.input_mode = mode

    def set_preparation_status(self, cancelled, message):
        if cancelled is self.cancel_launch and not cancelled.is_set():
            self.preparation_updates.put((cancelled, message))

    def content_rect(self):
        return pygame.Rect(0, 0, self.width, self.height)

    @property
    def native_visible(self):
        return bool(self.visible and not self.menu_open and self.phase in ("running", "closing")
                    and self.host and self.host.window and getattr(self.host, "shown", False))

    def resize(self, width, height):
        self.width, self.height = width, height
        self.ui = UILayout(width, height)
        if self.background is not None:
            self.background = pygame.transform.smoothscale(self.background, (width, height))
        if self.menu_background is not None:
            self.menu_background = pygame.transform.smoothscale(self.menu_background, (width, height))
        if self.host and self.host.alive():
            self.host.attach(self.host.window, self.content_rect())

    def open(self, identity, background=None):
        if identity not in BY_ID:
            raise ValueError("This app isn't available.")
        if self.source == "store" and self.item and self.item["id"] == identity and self.reopen():
            return
        self._open_item(BY_ID[identity], background, "store")

    @property
    def is_game(self):
        return bool(self.source == "game" and self.item and self.item.get("type") != "app")

    def reopen(self):
        if self.item and self.phase in ("launching", "running", "closing"):
            self.phase, self.elapsed = "closing" if self.phase == "closing" else "launching", 0.0
            self.visible = True
            self.menu_open = False
            self.menu_background = None
            self.started = time.monotonic()
            if self.host:
                self.host.hide()
            return True
        return False

    def open_game(self, game, launcher, background=None, on_started=None, on_aborted=None):
        if not game.get("cmd") or not callable(launcher):
            raise ValueError("This game isn't available.")
        if self.source == "game" and self.item and self.item.get("id") == game.get("id") and self.reopen():
            return
        self._open_item(dict(game), background, "game")
        self.game_launcher, self.on_started, self.on_aborted = launcher, on_started, on_aborted

    def _open_item(self, item, background, source):
        self.close()
        self.item, self.source = item, source
        self.visible = True
        self.background = blur_surface(background, 32) if background is not None else None
        self.phase, self.error = "launching", ""
        self.elapsed = self.check_timer = 0.0
        self.started = time.monotonic()
        self.close_serial = 0
        self.cancel_launch = threading.Event()
        self.launch_results = queue.Queue()
        self.preparation_updates = queue.Queue()
        self.preparation_status = "Starting…"
        self.preparation_timeout = 600 if source == "game" else 120
        self.sound.play_select()

    def _abort_preparation(self):
        callback = self.on_aborted
        self.on_started = self.on_aborted = None
        if callable(callback):
            callback()

    def _artwork(self, size):
        if self.source == "game":
            return game_cover(self.item, size)
        from store import app_art
        return app_art(self.item, size)

    def _start(self):
        self.host = self.host_factory()
        self.launch_pending = True
        item, source, launcher = self.item, self.source, self.game_launcher
        identity, cancel, results, rect, host = item["id"], self.cancel_launch, self.launch_results, self.content_rect(), self.host

        def prepare():
            try:
                if source == "store":
                    verify = getattr(self.downloads, "verify", None)
                    package = verify(identity, cancel) if callable(verify) else self.downloads.package_entry(identity)
                    manifest = self.downloads.manifests.get(identity, {})
                    if (not package or not valid_executable(package)
                            or file_hash(package) != manifest.get("entry_sha256")):
                        raise ValueError("The saved app package could not be verified")
                    if cancel.is_set():
                        return
                    process, desktop = self.launcher(package, self.downloads.directory, rect, cancel,
                                                    BY_ID[identity].get("launch_args", ()), parent=host.parent)
                else:
                    if cancel.is_set():
                        return
                    process, desktop = launcher(item, rect, cancel, parent=host.parent)
                with self.launch_lock:
                    if not cancel.is_set():
                        results.put((process, desktop, None))
                        return
                request_process_close(process, abort=True)
            except Exception as error:
                results.put((None, None, error))

        threading.Thread(target=prepare, name="console-app-start", daemon=True).start()

    def update(self, dt):
        while not self.preparation_updates.empty():
            try:
                cancel, message = self.preparation_updates.get_nowait()
            except queue.Empty:
                break
            if cancel is self.cancel_launch and isinstance(message, str):
                self.preparation_status = message[:120]
        if self.menu_open:
            self.menu_elapsed += dt
        if not self.item or self.phase in ("idle", "error"):
            return None
        self.elapsed += dt
        self.check_timer += dt
        try:
            if self.phase == "launching" and self.elapsed >= .65 and self.process is None and not self.launch_pending:
                self._start()
            if self.launch_pending:
                try:
                    self.process, self.desktop, error = self.launch_results.get_nowait()
                except queue.Empty:
                    if time.monotonic() - self.started > self.preparation_timeout:
                        self.cancel_launch.set()
                        raise OSError("The app took too long to prepare")
                    return None
                self.launch_pending = False
                if error:
                    raise OSError("App preparation failed") from error
                self.started = time.monotonic()
            if self.elapsed < 1.15:
                return None
            if self.host and self.process is not None and self.check_timer >= .3:
                self.check_timer = 0.0
                prepare_host = getattr(self.host, "prepare", None)
                if callable(prepare_host):
                    prepare_host(self.process, self.desktop, self.content_rect())
                window = self.host.find(self.process, self.desktop)
                if window:
                    self.host.attach(window, self.content_rect())
                    if not self.host.embedded():
                        raise OSError("The app window did not stay inside the console")
                    if self.visible and not self.menu_open:
                        self.host.show()
                    else:
                        self.host.hide()
                    if self.phase != "closing":
                        self.phase = "running"
                    if callable(self.on_started):
                        callback, self.on_started = self.on_started, None
                        self.on_aborted = None
                        callback(self.process)
                    status = getattr(self.process, "status", None)
                    if self.phase == "closing" and callable(status):
                        serial = status().get("close_cancelled", 0)
                        if isinstance(serial, int) and serial > self.close_serial:
                            self.close_serial = serial
                            self.phase = "running"
                            return "app_close_cancelled"
                elif self.phase in ("running", "closing"):
                    self.phase = "finished"
                    return "app_finished"
            if self.phase == "launching" and time.monotonic() - self.started > 120:
                raise OSError("The app did not open an embeddable window")
        except (OSError, ValueError, TypeError, AttributeError) as error:
            log.warning("Couldn't open %s in the console: %s", self.item["id"], error)
            if self.host:
                self.host.hide()
            try:
                request_process_close(self.process, abort=True)
            except OSError as close_error:
                log.warning("Couldn't request app closure: %s", close_error)
            self.phase = "error"
            self.menu_open = False
            self._abort_preparation()
            self.error = f"This {'game' if self.is_game else 'app'} couldn't be opened in your console. Additional setup may be needed."
            if isinstance(error.__cause__, GameSetupError):
                self.error = str(error.__cause__)
        return None

    def hide(self):
        self.visible = False
        self.menu_open = False
        self.menu_background = None
        if self.host:
            self.host.hide()

    def home_pressed(self):
        return bool(self.visible and self.host and self.host.home_pressed())

    def menu_pressed(self):
        pressed = getattr(self.host, "menu_pressed", None)
        return bool(self.visible and callable(pressed) and pressed())

    def toggle_menu(self):
        if not self.item or not self.visible:
            return
        if self.menu_open:
            self.resume()
            return
        self.menu_background = None
        if self.host and self.host.alive() and getattr(self.host, "shown", False):
            try:
                from x11_capture import window_surface
                self.menu_background = window_surface(self.host, self.host.window)
            except (OSError, ValueError, AttributeError, pygame.error):
                pass
        elif pygame.display.get_surface() is not None:
            self.menu_background = pygame.display.get_surface().copy()
        self.menu_open, self.menu_selected, self.menu_elapsed = True, 0, 0.0
        if self.host:
            self.host.hide()
        self.sound.play_select()

    def resume(self):
        self.menu_open = False
        self.menu_background = None
        if self.visible and self.host and self.host.alive() and self.phase in ("running", "closing"):
            self.host.show()
        self.sound.play_back()

    def request_close(self):
        if self.phase not in ("running", "closing") or self.process is None:
            return False
        if self.menu_open:
            self.resume()
        status = getattr(self.process, "status", None)
        if callable(status):
            self.close_serial = status().get("close_cancelled", 0)
        request_process_close(self.process, detach=False)
        self.phase = "closing"
        return True

    def handle_input(self, event):
        if event.type == pygame.KEYDOWN:
            key, modifiers = event.key, getattr(event, "mod", 0)
            if key in (pygame.K_TAB, pygame.K_BACKQUOTE) or (key == pygame.K_ESCAPE and modifiers & pygame.KMOD_CTRL):
                self.toggle_menu()
                return None
            if self.menu_open:
                if key in (pygame.K_ESCAPE, pygame.K_BACKSPACE):
                    self.resume()
                elif key in (pygame.K_UP, pygame.K_DOWN, pygame.K_w, pygame.K_s):
                    self.menu_selected = (self.menu_selected + (1 if key in (pygame.K_DOWN, pygame.K_s) else -1)) % 3
                    self.sound.play_navigate()
                elif key in (pygame.K_RETURN, pygame.K_SPACE):
                    return self._menu_action(self.menu_selected)
                return None
            if self.phase in ("launching", "error") and key == pygame.K_ESCAPE:
                return "close_app_view"
            if self.phase == "error" and key in (pygame.K_RETURN, pygame.K_SPACE):
                return "close_app_view"
        if event.type == pygame.MOUSEBUTTONDOWN and event.button == 1:
            for rect, action in self._hitboxes:
                if rect.collidepoint(event.pos):
                    if isinstance(action, int):
                        return self._menu_action(action)
                    return action
            if self.menu_open:
                self.resume()
        return None

    def _menu_action(self, index):
        if index == 0:
            self.resume()
            return None
        self.sound.play_select()
        return "close_app_view" if index == 1 else "close_store_app"

    def _render_menu(self, surface):
        if self.menu_background is not None:
            surface.blit(self.menu_background, (0, 0))
        progress = min(1.0, self.menu_elapsed / .18)
        ease = 1 - (1 - progress) ** 3
        dim = create_alpha_surface(self.width, self.height)
        dim.fill((4, 6, 10, round(130 * ease)))
        surface.blit(dim, (0, 0))
        ui = self.ui
        panel = create_alpha_surface(ui.px(490), ui.px(512))
        rect = panel.get_rect()
        draw_rounded_rect(panel, (28, 31, 38, 248), rect, ui.px(22), 1, (255, 255, 255, 35))
        art = pygame.Rect(ui.px(30), ui.px(33), ui.px(65), ui.px(65))
        draw_image(panel, self._artwork(art.size), art, ui.px(13))
        draw_text(panel, "Quick Menu", (ui.px(116), ui.px(32)), ui.px(18), TEXT_DIM)
        draw_text(panel, self.item["title"], (ui.px(116), ui.px(62)), ui.px(26), max_width=ui.px(345))
        left = ui.px(36) - round(rect.width * (1 - ease))
        top = (self.height - rect.height) // 2
        title = "Game" if self.is_game else "App"
        for index, (label, icon) in enumerate(((f"Resume {title}", "controller"), ("Return to Home", "home"),
                                             (f"Close {title}", "power"))):
            row = pygame.Rect(ui.px(24), ui.px(148 + index * 91), ui.px(442), ui.px(72))
            draw_button(panel, row, label, focused=index == self.menu_selected, icon=icon, font_size=ui.px(24))
            self._hitboxes.append((row.move(left, top), index))
        hint = "PS / Options  ·  Resume" if self.input_mode == "controller" else "Ctrl + Esc  ·  Resume"
        draw_text(panel, hint, (ui.px(38), ui.px(456)), ui.px(18), TEXT_DIM)
        panel.set_alpha(round(255 * ease))
        surface.blit(panel, (left, top))

    def render(self, surface):
        ui = self.ui
        self._hitboxes = []
        surface.fill((0, 0, 0))
        if not self.item:
            return
        if self.menu_open:
            self._render_menu(surface)
            return
        if self.phase in ("running", "closing"):
            return
        surface.blit(ambient_wallpaper(self.width, self.height, "app-launch", (59, 91, 137)), (0, 0))
        if self.phase == "launching":
            progress = min(1, self.elapsed / .7)
            ease = progress * progress * (3 - 2 * progress)
            if self.background is not None and progress < 1:
                background = self.background.copy()
                background.set_alpha(round(255 * (1 - progress)))
                surface.blit(background, (0, 0))
            size = 158 + ease * 96
            artwork = ui.rect(960 - size / 2, 410 - size / 2, size, size)
            draw_image(surface, self._artwork(artwork.size), artwork, ui.px(24))
            ui.text(surface, self.item["title"], 960, 602, 41, anchor="center", weight="light")
            ui.text(surface, self.preparation_status, 960, 689, 22, TEXT_DIM, anchor="center", max_width=1600)
            for index in range(3):
                alpha = round(90 + 165 * (.5 + .5 * math.sin(self.elapsed * 4 - index * .7)))
                draw_rounded_rect(surface, (232, 237, 246, alpha), ui.rect(925 + index * 29, 755, 9, 9), ui.px(5))
        else:
            if self.phase == "error":
                ui.text(surface, "Unable to open " + ("game" if self.is_game else "app"), 960, 459, 45, anchor="center", weight="light")
                ui.text(surface, self.error, 960, 544, 22, TEXT_DIM, anchor="center", max_width=1500)
        back = ui.rect(1562, 1004, 316, 51)
        draw_button(surface, back, "Return to Home", primary=True, font_size=ui.px(21))
        self._hitboxes.append((back, "close_app_view"))
        ui.text(surface, "Ctrl + Esc  ·  Quick Menu", 42, 1030, 18, TEXT_DIM, anchor="midleft")

    def close(self):
        self._abort_preparation()
        pending = []
        with self.launch_lock:
            self.cancel_launch.set()
            while True:
                try:
                    process, _, _ = self.launch_results.get_nowait()
                except queue.Empty:
                    break
                pending.append(process)
        for process in [self.process, *pending]:
            try:
                request_process_close(process, abort=self.phase != "finished")
            except OSError as error:
                log.warning("Couldn't request app closure: %s", error)
        if self.host:
            try:
                self.host.close()
            except OSError as error:
                log.warning("Couldn't close the app window: %s", error)
        self.item = self.process = self.host = None
        self.desktop = self.background = None
        self.menu_background = None
        self.game_launcher = None
        self.phase = "idle"
        self.visible = self.launch_pending = self.menu_open = False
