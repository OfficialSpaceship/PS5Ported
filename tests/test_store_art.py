import os
import unittest

import pygame

from app_catalog import APPS, STORE_CATALOG, STORE_TABS
from art import clear_art_cache
from renderer import clear_renderer_cache
from store import AppStore
from store_art import app_art, app_badge, launcher_icon
from tools.render_preview import SilentSound


class StoreArtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
        os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
        pygame.init()
        pygame.display.set_mode((640, 360))

    @classmethod
    def tearDownClass(cls):
        clear_art_cache()
        clear_renderer_cache()
        pygame.quit()

    def test_each_app_has_its_own_badge(self):
        self.assertEqual(len({app["icon_type"] for app in APPS.values()}), len(APPS))
        for n in (24, 96, 256):
            marks = set()
            for app in APPS.values():
                with self.subTest(app=app["id"], size=n):
                    img = app_badge(app["icon_type"], n)
                    self.assertEqual(img.get_size(), (n, n))
                    self.assertLessEqual(img.get_at((0, 0)).a, 4)
                    self.assertEqual(img.get_at((n // 2, n // 2)).a, 255)
                    marks.add(pygame.image.tobytes(img, "RGBA"))
            self.assertEqual(len(marks), len(APPS))

    def test_art_sizes_and_generic_fallback(self):
        for size in ((40, 40), (160, 100), (100, 160)):
            img = app_art({}, size)
            self.assertEqual(img.get_size(), size)
            self.assertIs(img, app_art({"icon_type": "media"}, size))
            self.assertEqual(pygame.image.tobytes(img, "RGB"),
                             pygame.image.tobytes(app_art({"icon_type": "unknown"}, size), "RGB"))
        icon = launcher_icon(256)
        self.assertEqual((icon.size, icon.mode), ((256, 256), "RGBA"))
        self.assertEqual(icon.getpixel((0, 0))[3], 0)
        self.assertEqual(icon.getpixel((128, 128))[3], 255)

    def test_compact_and_ultrawide_store(self):
        view = AppStore(640, 360, SilentSound())
        for size in ((640, 360), (2560, 1080)):
            view.resize(*size)
            img = pygame.Surface(size)
            for i, tab in enumerate(STORE_TABS):
                with self.subTest(size=size, tab=tab):
                    view.open_tab(i)
                    view.render(img)
                    tabs = [r for r, kind, _ in view._hitboxes if kind == "tab"]
                    cards = [r for r, kind, _ in view._hitboxes if kind == "card"]
                    self.assertEqual(len(tabs), len(STORE_TABS))
                    self.assertEqual(len(cards), len(STORE_CATALOG[tab]))
                    self.assertTrue(all(img.get_rect().contains(r) for r in tabs + cards))
                    self.assertTrue(all(a.right < b.left for a, b in zip(tabs, tabs[1:])))
                    self.assertTrue(all(a.right < b.left for a, b in zip(cards, cards[1:])))
                    for j, (card, app) in enumerate(zip(cards, STORE_CATALOG[tab])):
                        x = card.left + card.width // 2
                        y = card.top + view.ui.px(90)
                        self.assertNotEqual(img.get_at((x, y)), img.get_at((x, card.bottom + 1)))
                        view.handle_input(pygame.event.Event(pygame.MOUSEBUTTONDOWN, button=1, pos=card.center))
                        self.assertEqual((view.view_state, view.selected_index), ("detail", j))
                        self.assertIs(view._get_current_catalog()[j], app)
                        view.render(img)
                        buttons = [r for r, kind, _ in view._hitboxes if kind == "confirm"]
                        self.assertEqual(len(buttons), 1)
                        self.assertTrue(img.get_rect().contains(buttons[0]))
                        view.handle_input(pygame.event.Event(pygame.KEYDOWN, key=pygame.K_ESCAPE))
                        self.assertEqual(view.view_state, "grid")
                        view.render(img)
