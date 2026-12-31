from datetime import datetime, timezone
from difflib import SequenceMatcher
import gzip
import io
import json
import os
from pathlib import Path
import queue
import re
import shutil
import struct
import subprocess
import threading
import unicodedata
from urllib.parse import urlencode, urlparse
import urllib.request
import zlib

from art import ASSETS, CATALOG, game_visual
from storage import atomic_json

MAX_IMAGE_BYTES = 8 * 1024 * 1024
BOUNDS = {"cover": (600, 900), "hero": (1920, 1080), "gallery": (1280, 720), "logo": (800, 240)}


def normalise(name):
    name = unicodedata.normalize("NFKD", str(name).casefold()).replace("&", "and")
    return "".join(char for char in name if char.isalnum() and not unicodedata.combining(char))


def choose_match(name, items):
    target = normalise(name)
    if not target:
        return None
    matches = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or type(item.get("id")) is not int or item["id"] <= 0 or not isinstance(item.get("name"), str):
            continue
        candidate = normalise(item["name"])
        if candidate == target:
            return item
        if re.findall(r"\d+", target) != re.findall(r"\d+", candidate):
            continue
        score = SequenceMatcher(None, target, candidate).ratio()
        if score >= .92:
            matches.append((score, item))
    matches.sort(key=lambda pair: pair[0], reverse=True)
    return matches[0][1] if matches and (len(matches) == 1 or matches[0][0] - matches[1][0] >= .04) else None


def _allowed_url(url):
    try:
        parsed = urlparse(url)
        return bool(parsed.scheme == "https" and parsed.hostname and parsed.port in (None, 443)
                    and parsed.username is None and parsed.password is None and any(
                        parsed.hostname == domain or parsed.hostname.endswith("." + domain)
                        for domain in ("steampowered.com", "steamstatic.com", "steamusercontent.com")))
    except (TypeError, ValueError):
        return False


class _SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, file, code, message, headers, new_url):
        if not _allowed_url(new_url):
            raise ValueError("Unexpected artwork redirect")
        return super().redirect_request(request, file, code, message, headers, new_url)


def fetch(url, max_bytes=MAX_IMAGE_BYTES):
    if not _allowed_url(url):
        raise ValueError("Unexpected artwork source")
    opener = urllib.request.build_opener(_SafeRedirect())
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json,image/*"})
    with opener.open(request, timeout=6) as response:
        data = response.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise ValueError("Artwork exceeds the download limit")
        return data


def bitmap_bytes(data, role):
    if not (data.startswith(b"\x89PNG\r\n\x1a\n") or data.startswith(b"\xff\xd8\xff")
            or data[:4] == b"RIFF" and data[8:12] == b"WEBP"):
        raise ValueError("Unsupported artwork image")
    if data.startswith(b"\x89PNG"):
        if len(data) < 24:
            raise ValueError("Invalid artwork image")
        width, height = struct.unpack("!II", data[16:24])
        if not 0 < width * height <= 32_000_000:
            raise ValueError("Artwork dimensions exceed the limit")
    bounds = BOUNDS[role]
    try:
        from PIL import Image
    except ImportError:
        Image = None
    if Image:
        with Image.open(io.BytesIO(data)) as source:
            if source.width * source.height > 32_000_000:
                raise ValueError("Artwork dimensions exceed the limit")
            image = source.convert("RGBA" if role == "logo" else "RGB")
            if role == "logo":
                box = image.getchannel("A").getbbox()
                if box:
                    image = image.crop(box)
            image.thumbnail(bounds, Image.Resampling.LANCZOS)
            if role != "logo":
                output = io.BytesIO()
                image.save(output, format="BMP")
                return output.getvalue()
            pixels = image.transpose(Image.Transpose.FLIP_TOP_BOTTOM).tobytes("raw", "BGRA")
            dib = struct.pack("<IiiHHIIiiII", 108, image.width, image.height, 1, 32, 3, len(pixels), 0, 0, 0, 0)
            dib += struct.pack("<5I", 0x00ff0000, 0x0000ff00, 0x000000ff, 0xff000000, 0x73524742)
            dib += bytes(48)
            return struct.pack("<2sIHHI", b"BM", 122 + len(pixels), 0, 0, 122) + dib + pixels
    executable = shutil.which("magick")
    if not executable:
        raise ValueError("No image decoder available")
    command = [executable, "-limit", "memory", "128MiB", "-limit", "map", "128MiB", "-limit", "disk", "0", "-", "-strip", "-auto-orient"]
    if role == "logo":
        command += ["-trim", "+repage", "-alpha", "on"]
    command += ["-resize", f"{bounds[0]}x{bounds[1]}>", "BMP:-" if role == "logo" else "BMP3:-"]
    result = subprocess.run(command, input=data, capture_output=True, check=True, timeout=12,
                            env={**os.environ, "MAGICK_THREAD_LIMIT": "1"})
    if not result.stdout.startswith(b"BM"):
        raise ValueError("Invalid artwork conversion")
    return result.stdout


class ArtworkLookup:
    def __init__(self, directory, fetcher=fetch):
        self.directory = Path(directory)
        self.fetch = fetcher

    def _bundled(self, name):
        key = game_visual({"title": name})["key"]
        if key not in CATALOG:
            return {}
        return {f"{role}_path": str(ASSETS / f"{key}-{role}.bmp.gz") for role in BOUNDS
                if (ASSETS / f"{key}-{role}.bmp.gz").is_file()}

    @staticmethod
    def _valid_cached_paths(paths, directory):
        if not isinstance(paths, dict) or not paths or not set(paths) <= {role + "_path" for role in BOUNDS}:
            return False
        for key, value in paths.items():
            if not isinstance(value, str):
                return False
            path = Path(value)
            if not path.resolve().is_relative_to(directory.resolve()) or not path.is_file():
                return False
            role = key.removesuffix("_path")
            limit = BOUNDS[role][0] * BOUNDS[role][1] * 4 + 512
            try:
                with gzip.open(path, "rb") as file:
                    raw = file.read(limit + 1)
                if not raw.startswith(b"BM") or len(raw) < 54 or len(raw) > limit:
                    return False
                width, height = struct.unpack_from("<ii", raw, 18)
                if not 0 < width <= BOUNDS[role][0] or not 0 < abs(height) <= BOUNDS[role][1]:
                    return False
            except (OSError, EOFError, zlib.error, struct.error):
                return False
        return True

    def lookup(self, name):
        import hashlib
        key = hashlib.sha256(normalise(name).encode("utf-8")).hexdigest()[:24]
        directory = self.directory / key
        manifest = directory / "artwork.json"
        if manifest.is_file():
            try:
                cached = json.loads(manifest.read_text(encoding="utf-8"))
                paths = cached.get("paths", {})
                if self._valid_cached_paths(paths, directory):
                    return paths
            except (OSError, ValueError, AttributeError):
                pass
        try:
            search = "https://store.steampowered.com/api/storesearch/?" + urlencode({"term": name, "l": "english", "cc": "US"})
            results = json.loads(self.fetch(search, 2 * 1024 * 1024))
            match = choose_match(name, results.get("items", []) if isinstance(results, dict) else [])
            if match is None:
                return self._bundled(name)
            app_id = match["id"]
            details = json.loads(self.fetch(f"https://store.steampowered.com/api/appdetails?appids={app_id}&l=english", 2 * 1024 * 1024))
            entry = details.get(str(app_id), {}) if isinstance(details, dict) else {}
            if not isinstance(entry, dict):
                return self._bundled(name)
            data = entry.get("data", {})
            if (not entry.get("success") or not isinstance(data, dict) or data.get("type") != "game"
                    or choose_match(name, [{"id": app_id, "name": data.get("name", match["name"])}]) is None):
                return self._bundled(name)
            base = f"https://cdn.akamai.steamstatic.com/steam/apps/{app_id}"
            screenshots = data.get("screenshots", [])
            if not isinstance(screenshots, list):
                screenshots = []
            urls = {
                "cover": [f"{base}/library_600x900_2x.jpg", data.get("capsule_image"), data.get("header_image")],
                "hero": [f"{base}/library_hero.jpg", data.get("background_raw"), data.get("header_image")],
                "logo": [f"{base}/logo.png"],
                "gallery": [screenshots[0].get("path_full") if screenshots and isinstance(screenshots[0], dict) else None],
            }
            paths, sources = {}, {}
            directory.mkdir(parents=True, exist_ok=True)
            for role, candidates in urls.items():
                for url in dict.fromkeys(url for url in candidates if isinstance(url, str) and url):
                    try:
                        raw = bitmap_bytes(self.fetch(url), role)
                        path = directory / f"{role}.bmp.gz"
                        temporary = path.with_suffix(".tmp")
                        temporary.write_bytes(gzip.compress(raw, compresslevel=6))
                        temporary.replace(path)
                        paths[f"{role}_path"] = str(path.resolve())
                        sources[role] = url
                        break
                    except (OSError, ValueError, struct.error, subprocess.SubprocessError):
                        continue
            if paths:
                atomic_json(manifest, {"name": name, "match": data.get("name", match["name"]), "steam_id": app_id,
                                       "checked_at": datetime.now(timezone.utc).isoformat(), "paths": paths, "sources": sources})
                return paths
        except (OSError, ValueError, TypeError, AttributeError):
            pass
        return self._bundled(name)


class ArtworkDownloads:
    def __init__(self, directory, enabled=True):
        self.lookup = ArtworkLookup(directory)
        self.jobs, self.results = queue.Queue(), queue.Queue()
        self.pending = {}
        self.enabled = enabled
        self.closed = threading.Event()
        self.thread = None

    def request(self, game):
        if not self.enabled or self.closed.is_set() or game["id"] in self.pending:
            return
        self.pending[game["id"]] = game["title"]
        self.jobs.put((game["id"], game["title"]))
        if self.thread is None:
            self.thread = threading.Thread(target=self._work, name="artwork-downloads", daemon=True)
            self.thread.start()

    def _work(self):
        while not self.closed.is_set():
            job = self.jobs.get()
            if job is None:
                return
            identity, title = job
            try:
                paths = self.lookup.lookup(title)
            except Exception:
                paths = {}
            if not self.closed.is_set():
                self.results.put((identity, title, paths))

    def take_results(self):
        result = []
        while True:
            try:
                item = self.results.get_nowait()
            except queue.Empty:
                return result
            self.pending.pop(item[0], None)
            result.append(item)

    def close(self):
        self.closed.set()
        self.jobs.put(None)
