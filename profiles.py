from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import hmac
import re
import secrets
import time
import uuid

from storage import JSONStore

AVATARS = [
    {"name": "Starlight", "color": (65, 86, 108), "variant": 0},
    {"name": "Ocean", "color": (28, 103, 151), "variant": 1},
    {"name": "Sunset", "color": (154, 62, 72), "variant": 2},
    {"name": "Nebula", "color": (105, 73, 158), "variant": 3},
    {"name": "Forest", "color": (50, 116, 99), "variant": 4},
    {"name": "Ember", "color": (158, 104, 48), "variant": 5},
    {"name": "Frost", "color": (88, 121, 142), "variant": 6},
    {"name": "Midnight", "color": (65, 65, 98), "variant": 7},
]
DEFAULT_ACCOUNTS = {"version": 1, "profiles": [], "last_user": None}
PIN_ITERATIONS = 310_000


def _valid_accounts(data):
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("profiles"), list):
        return False
    if len(data["profiles"]) > 12:
        return False
    ids, handles = set(), set()
    for profile in data["profiles"]:
        if not isinstance(profile, dict) or not all(isinstance(profile.get(key), str) for key in ("id", "name", "player_id")):
            return False
        if not profile["id"] or profile["id"] in ids or profile["player_id"].casefold() in handles:
            return False
        if ProfileManager.validate_name(profile["name"]) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{2,15}", profile["player_id"]):
            return False
        if not isinstance(profile.get("avatar", 0), int) or not 0 <= profile.get("avatar", 0) < len(AVATARS):
            return False
        if ("pin_hash" in profile or "pin_salt" in profile) and (
                not isinstance(profile.get("pin_hash"), str)
                or not re.fullmatch(r"[a-f0-9]{64}", profile["pin_hash"])
                or not isinstance(profile.get("pin_salt"), str)
                or not re.fullmatch(r"[a-f0-9]{32}", profile["pin_salt"])):
            return False
        ids.add(profile["id"])
        handles.add(profile["player_id"].casefold())
    last_user = data.get("last_user")
    return last_user is None or isinstance(last_user, str) and last_user in ids


def _public(profile):
    return {key: value for key, value in profile.items() if not key.startswith("pin_")} | {"locked": bool(profile.get("pin_hash"))}


class ProfileManager:
    def __init__(self, path, clock=time.monotonic):
        self.store = JSONStore(path, DEFAULT_ACCOUNTS, _valid_accounts)
        self.active_id = None
        self.clock = clock
        self._failed_signins = {}

    @property
    def load_error(self):
        return self.store.load_error

    @property
    def profiles(self):
        return [_public(profile) for profile in self.store.data["profiles"]]

    @property
    def active_profile(self):
        profile = self._find(self.active_id)
        return _public(profile) if profile else None

    @property
    def last_user(self):
        return self.store.data.get("last_user")

    def _find(self, identity):
        return next((profile for profile in self.store.data["profiles"] if profile["id"] == identity), None)

    @staticmethod
    def validate_name(name):
        if not isinstance(name, str) or not name.strip():
            return "Enter your name."
        if len(name.strip()) > 24 or any(not char.isprintable() for char in name):
            return "Use a name with up to 24 characters."
        return ""

    def validate_player_id(self, value, excluding=None):
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{2,15}", value.strip()):
            return "Use 3–16 letters, numbers, underscores or hyphens."
        if any(profile["player_id"].casefold() == value.strip().casefold() and profile["id"] != excluding
               for profile in self.store.data["profiles"]):
            return "That player ID is already in use."
        return ""

    @staticmethod
    def validate_pin(pin):
        return "" if isinstance(pin, str) and (not pin or re.fullmatch(r"[0-9]{4}", pin)) else "Enter a four-digit passcode."

    @staticmethod
    def _hash_pin(pin, salt):
        return hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), bytes.fromhex(salt), PIN_ITERATIONS).hex()

    def create(self, name, player_id, avatar=0, pin=""):
        error = self.validate_name(name) or self.validate_player_id(player_id) or self.validate_pin(pin)
        if error:
            raise ValueError(error)
        name, player_id = name.strip(), player_id.strip()
        try:
            avatar = int(avatar) % len(AVATARS)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("Choose an avatar.") from None
        if len(self.profiles) >= 12:
            raise ValueError("This console already has 12 accounts.")
        profile = {"id": uuid.uuid4().hex, "name": name, "player_id": player_id,
                   "avatar": avatar, "created_at": datetime.now(timezone.utc).isoformat()}
        if pin:
            profile["pin_salt"] = secrets.token_hex(16)
            profile["pin_hash"] = self._hash_pin(pin, profile["pin_salt"])
        previous = deepcopy(self.store.data)
        self.store.data["profiles"].append(profile)
        self.store.data["last_user"] = profile["id"]
        try:
            self.store.save()
        except (OSError, ValueError):
            self.store.data = previous
            raise
        self.active_id = profile["id"]
        return _public(profile)

    def verify_passcode(self, identity, pin=""):
        profile = self._find(identity)
        if profile is None:
            raise ValueError("This account couldn't be found.")
        attempts, until = self._failed_signins.get(identity, (0, 0))
        if self.clock() < until:
            raise ValueError("Too many attempts. Try again in a moment.")
        if profile.get("pin_hash"):
            actual = self._hash_pin(pin if isinstance(pin, str) else "", profile["pin_salt"])
            if not hmac.compare_digest(actual, profile["pin_hash"]):
                attempts = attempts + 1 if not until else 1
                self._failed_signins[identity] = (attempts, self.clock() + 30 if attempts >= 5 else 0)
                raise ValueError("Incorrect passcode. Try again.")
        self._failed_signins.pop(identity, None)
        return _public(profile)

    def sign_in(self, identity, pin=""):
        profile = self.verify_passcode(identity, pin)
        previous = self.store.data.get("last_user")
        self.store.data["last_user"] = identity
        try:
            self.store.save()
        except (OSError, ValueError):
            self.store.data["last_user"] = previous
            raise
        self.active_id = identity
        return profile

    def update(self, name=None, player_id=None, avatar=None, pin=None, current_pin=""):
        profile = self._find(self.active_id)
        if profile is None:
            raise ValueError("Sign in to change your account.")
        error = (self.validate_name(name) if name is not None else "") or (
            self.validate_player_id(player_id, self.active_id) if player_id is not None else "") or (
            self.validate_pin(pin) if pin is not None else "")
        if error:
            raise ValueError(error)
        if avatar is not None:
            try:
                avatar = int(avatar) % len(AVATARS)
            except (TypeError, ValueError, OverflowError):
                raise ValueError("Choose an avatar.") from None
        if pin is not None:
            self.verify_passcode(self.active_id, current_pin)
        previous = deepcopy(profile)
        if name is not None:
            profile["name"] = name.strip()
        if player_id is not None:
            profile["player_id"] = player_id.strip()
        if avatar is not None:
            profile["avatar"] = avatar
        if pin is not None:
            profile.pop("pin_salt", None)
            profile.pop("pin_hash", None)
            if pin:
                profile["pin_salt"] = secrets.token_hex(16)
                profile["pin_hash"] = self._hash_pin(pin, profile["pin_salt"])
        try:
            self.store.save()
        except (OSError, ValueError):
            profile.clear()
            profile.update(previous)
            raise
        return _public(profile)

    def sign_out(self):
        self.active_id = None


def avatar_for(profile):
    return AVATARS[int((profile or {}).get("avatar", 0)) % len(AVATARS)]
