from copy import deepcopy
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re

from storage import JSONStore

GRADES = ("platinum", "gold", "silver", "bronze")
GRADE_COLORS = {"platinum": (177, 217, 235), "gold": (221, 186, 105),
                "silver": (194, 199, 207), "bronze": (192, 137, 108)}
POINTS = {"bronze": 15, "silver": 30, "gold": 90, "platinum": 300}
DEFAULT_TROPHIES = {"version": 1, "sets": {}, "players": {}}


def _valid_data(data):
    if not isinstance(data, dict) or data.get("version") != 1:
        return False
    if not isinstance(data.get("sets"), dict) or not isinstance(data.get("players"), dict):
        return False
    try:
        for entry in data["sets"].values():
            validate_definitions(entry["trophies"])
            if not isinstance(entry["title"], str):
                return False
        for player in data["players"].values():
            if not isinstance(player, dict) or not isinstance(player.get("earned", {}), dict) or not isinstance(player.get("play", {}), dict):
                return False
            for records in player.get("earned", {}).values():
                if not isinstance(records, dict) or any(not isinstance(stamp, str) for stamp in records.values()):
                    return False
            for play in player.get("play", {}).values():
                if (not isinstance(play, dict) or type(play.get("seconds", 0)) not in (int, float)
                        or not math.isfinite(play.get("seconds", 0)) or play.get("seconds", 0) < 0):
                    return False
                if type(play.get("sessions", 0)) is not int or play.get("sessions", 0) < 0:
                    return False
                if play.get("last_played") is not None and not isinstance(play.get("last_played"), str):
                    return False
    except (KeyError, TypeError, ValueError):
        return False
    return True


def validate_definitions(definitions):
    if not isinstance(definitions, list) or not 1 <= len(definitions) <= 192:
        raise ValueError("A trophy set must contain 1–192 trophies.")
    ids, result = set(), []
    for definition in definitions:
        if not isinstance(definition, dict):
            raise ValueError("Invalid trophy definition.")
        identity = definition.get("id", "")
        if not isinstance(identity, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", identity) or identity in ids:
            raise ValueError("Trophy IDs must be unique.")
        name, description = definition.get("name"), definition.get("description", "")
        grade = definition.get("grade", "bronze")
        if not isinstance(name, str) or not name.strip() or len(name) > 100 or not isinstance(description, str) or len(description) > 400 or grade not in GRADES:
            raise ValueError("Invalid trophy name, description or grade.")
        rule = definition.get("rule")
        if grade == "platinum":
            if rule not in (None, "all"):
                raise ValueError("Platinum is earned by completing the trophy set.")
            rule = "all"
        elif rule == "all":
            raise ValueError("Only platinum uses the complete-set rule.")
        if rule not in (None, "launch", "all") and (not isinstance(rule, dict) or set(rule) != {"play_seconds"}
                                                       or not isinstance(rule["play_seconds"], (int, float))
                                                       or isinstance(rule["play_seconds"], bool)
                                                       or not math.isfinite(rule["play_seconds"])
                                                       or not 0 < rule["play_seconds"] <= 315_360_000):
            raise ValueError("Invalid trophy unlock rule.")
        result.append({"id": identity, "name": name.strip(), "description": description, "grade": grade,
                       "hidden": bool(definition.get("hidden", False)), "rule": rule})
        ids.add(identity)
    if sum(trophy["grade"] == "platinum" for trophy in result) > 1:
        raise ValueError("A trophy set can contain one platinum trophy.")
    if len(result) == 1 and result[0]["grade"] == "platinum":
        raise ValueError("A platinum trophy requires other trophies to complete.")
    return result


def session_trophies():
    return [
        {"id": "first_session", "name": "First Steps", "description": "Start your first session.", "grade": "bronze", "rule": "launch"},
        {"id": "one_hour", "name": "Getting Into It", "description": "Spend one hour playing.", "grade": "silver", "rule": {"play_seconds": 3600}},
        {"id": "ten_hours", "name": "Time Well Spent", "description": "Spend ten hours playing.", "grade": "gold", "rule": {"play_seconds": 36000}},
        {"id": "platinum", "name": "All In", "description": "Earn all other trophies.", "grade": "platinum", "rule": "all"},
    ]


def trophy_level(points):
    level, remaining = 1, max(0, int(points))
    while level < 999:
        cost = 60 if level < 100 else 90 if level < 200 else 450 * (level // 100 - 1)
        if remaining < cost:
            return level, remaining / cost
        remaining -= cost
        level += 1
    return 999, 1.0


def play_time(seconds):
    minutes = int(max(0, seconds) // 60)
    return f"{minutes // 60} h {minutes % 60:02d} min" if minutes >= 60 else f"{minutes} min"


class TrophyManager:
    def __init__(self, path, on_unlock=None, now=None):
        self.store = JSONStore(path, DEFAULT_TROPHIES, _valid_data)
        self.on_unlock = on_unlock
        self.now = now or (lambda: datetime.now(timezone.utc).isoformat())
        self.dirty = False
        self.revision = 0
        if not self.store.load_error:
            for entry in self.store.data["sets"].values():
                entry["trophies"] = validate_definitions(entry["trophies"])
            for player in self.store.data["players"].values():
                player.setdefault("earned", {})
                player.setdefault("play", {})

    @property
    def load_error(self):
        return self.store.load_error

    def register_game(self, game, definitions=None, kind=None):
        identity = game.get("id")
        if not identity or game.get("type") == "app" or not game.get("cmd"):
            return None
        if identity in self.store.data["sets"]:
            return self.store.data["sets"][identity]
        kind = kind or ("game" if definitions is not None else "session")
        if definitions is None and isinstance(game.get("cmd"), str):
            executable = Path(game["cmd"]).expanduser()
            if executable.is_file():
                for manifest in (executable.with_suffix(".trophies.json"), executable.parent / "trophies.json"):
                    if manifest.is_file():
                        if manifest.stat().st_size > 256 * 1024:
                            raise ValueError("The trophy file is too large.")
                        data = json.loads(manifest.read_text(encoding="utf-8"))
                        definitions = data.get("trophies") if isinstance(data, dict) else data
                        kind = "game"
                        break
        entry = {"title": game["title"], "kind": kind,
                 "trophies": validate_definitions(definitions if definitions is not None else session_trophies())}
        self.store.data["sets"][identity] = entry
        try:
            self.store.save()
        except (OSError, ValueError):
            self.store.data["sets"].pop(identity, None)
            raise
        self.revision += 1
        return entry

    def _player(self, identity):
        return self.store.data["players"].setdefault(identity, {"earned": {}, "play": {}})

    def _play(self, player_id, game_id):
        record = self._player(player_id)["play"].setdefault(game_id, {})
        for field, default in (("seconds", 0.0), ("sessions", 0), ("last_played", None)):
            record.setdefault(field, default)
        return record

    def definitions(self, game_id):
        return self.store.data["sets"].get(game_id, {}).get("trophies", [])

    def unlock(self, player_id, game_id, trophy_id):
        if not player_id:
            return []
        definitions = self.definitions(game_id)
        target = next((trophy for trophy in definitions if trophy["id"] == trophy_id), None)
        if target is None:
            return []
        play = self.store.data["players"].get(player_id, {}).get("play", {}).get(game_id, {})
        if target["rule"] == "launch" and play.get("sessions", 0) < 1:
            return []
        if isinstance(target["rule"], dict) and play.get("seconds", 0) < target["rule"]["play_seconds"]:
            return []
        earned = self.store.data["players"].get(player_id, {}).get("earned", {}).get(game_id, {})
        if trophy_id in earned:
            return []
        others = [trophy for trophy in definitions if trophy["grade"] != "platinum"]
        if target["grade"] == "platinum" and (not others or not all(trophy["id"] in earned for trophy in others)):
            return []
        previous = deepcopy(self.store.data)
        earned = self._player(player_id)["earned"].setdefault(game_id, {})
        earned[trophy_id] = self.now()
        newly_earned = [target]
        for trophy in definitions:
            if trophy["grade"] == "platinum" and trophy["rule"] == "all" and trophy["id"] not in earned and others and all(other["id"] in earned for other in others):
                earned[trophy["id"]] = self.now()
                newly_earned.append(trophy)
        try:
            self.store.save()
        except (OSError, ValueError):
            self.store.data = previous
            raise
        self.dirty = False
        self.revision += 1
        events = [{**trophy, "player_id": player_id, "game_id": game_id,
                   "game_title": self.store.data["sets"][game_id]["title"], "earned_at": earned[trophy["id"]]}
                  for trophy in newly_earned]
        if self.on_unlock:
            for event in events:
                self.on_unlock(event)
        return events

    def _unlock_rules(self, player_id, game_id):
        record = self.store.data["players"].get(player_id, {}).get("play", {}).get(game_id, {})
        for trophy in self.definitions(game_id):
            rule = trophy["rule"]
            if (rule == "launch" and record.get("sessions", 0) >= 1
                    or isinstance(rule, dict) and record.get("seconds", 0) >= rule["play_seconds"]):
                self.unlock(player_id, game_id, trophy["id"])

    def record_launch(self, player_id, game_id, seconds=0):
        if not player_id or not self.definitions(game_id):
            return
        record = self._play(player_id, game_id)
        record["sessions"] += 1
        if isinstance(seconds, (int, float)) and math.isfinite(seconds) and seconds > 0:
            record["seconds"] += seconds
        record["last_played"] = self.now()
        self.dirty = True
        self.flush()

    def add_play_time(self, player_id, game_id, seconds):
        if not player_id or not self.definitions(game_id) or not math.isfinite(seconds) or seconds <= 0:
            return
        record = self._play(player_id, game_id)
        record["seconds"] += seconds
        record["last_played"] = self.now()
        self.dirty = True
        self._unlock_rules(player_id, game_id)

    def flush(self):
        if self.dirty:
            for player_id, player in list(self.store.data["players"].items()):
                for game_id in list(player["play"]):
                    self._unlock_rules(player_id, game_id)
            if self.dirty:
                self.store.save()
                self.dirty = False
                self.revision += 1

    def game_summary(self, player_id, game_id):
        definitions = self.definitions(game_id)
        player = self.store.data["players"].get(player_id, {})
        earned = player.get("earned", {}).get(game_id, {})
        counts = {grade: sum(trophy["grade"] == grade and trophy["id"] in earned for trophy in definitions) for grade in GRADES}
        total = len(definitions)
        play = player.get("play", {}).get(game_id, {})
        return {"counts": counts, "earned": sum(counts.values()), "total": total,
                "percent": round(sum(counts.values()) / total * 100) if total else 0,
                "seconds": play.get("seconds", 0), "sessions": play.get("sessions", 0), "last_played": play.get("last_played"),
                "records": dict(earned)}

    def summary(self, player_id):
        counts = {grade: 0 for grade in GRADES}
        for game_id in self.store.data["sets"]:
            for grade, count in self.game_summary(player_id, game_id)["counts"].items():
                counts[grade] += count
        points = sum(POINTS[grade] * count for grade, count in counts.items())
        level, progress = trophy_level(points)
        return {"counts": counts, "total": sum(counts.values()), "points": points, "level": level, "progress": progress}

    def recent(self, player_id):
        result = []
        for game_id, entry in self.store.data["sets"].items():
            records = self.game_summary(player_id, game_id)["records"]
            result += [{**trophy, "game_id": game_id, "game_title": entry["title"], "earned_at": records[trophy["id"]]}
                       for trophy in entry["trophies"] if trophy["id"] in records]
        return sorted(result, key=lambda trophy: trophy["earned_at"], reverse=True)
