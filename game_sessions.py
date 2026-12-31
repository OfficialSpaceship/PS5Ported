import json
import os
from pathlib import Path
import re
import secrets
import time


def process_group_alive(pid):
    if not isinstance(pid, int) or pid <= 0 or not Path("/proc").is_dir():
        return False
    try:
        for path in Path("/proc").iterdir():
            if not path.name.isdecimal():
                continue
            try:
                text = (path / "stat").read_text()
                fields = text[text.rfind(")") + 2:].split()
                if len(fields) > 3 and fields[0] not in ("Z", "X") and int(fields[2]) == pid:
                    return True
            except (OSError, ValueError):
                continue
    except OSError:
        pass
    return False


class GameSessions:
    def __init__(self, trophies, events_dir, clock=time.monotonic, group_alive=process_group_alive):
        self.trophies = trophies
        self.events_dir = Path(events_dir).resolve()
        self.clock = clock
        self.group_alive = group_alive
        self.sessions = {}
        self._event_timer = self._save_timer = 0.0

    def prepare(self, player_id, game, waiting_for_host=False):
        if not player_id or game.get("type") == "app" or not game.get("cmd"):
            return None, None
        self.trophies.register_game(game)
        self.events_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        token = secrets.token_hex(32)
        self.sessions[token] = {"player_id": player_id, "game_id": game["id"], "process": None,
                                "last": self.clock(), "age": 0.0, "started": False, "ended": None,
                                "group_checked": None, "group_running": False, "waiting_for_host": waiting_for_host}
        environment = {**os.environ, "PS5_PLAYER_ID": player_id, "PS5_GAME_ID": game["id"],
                       "PS5_TROPHY_TOKEN": token, "PS5_TROPHY_EVENTS": str(self.events_dir)}
        return token, environment

    def attach(self, token, process):
        if token not in self.sessions:
            return
        if process is None:
            self.sessions.pop(token, None)
            return
        self.sessions[token]["process"] = process
        self.sessions[token]["waiting_for_host"] = False
        self.sessions[token]["last"] = self.clock()

    def discard(self, token):
        self.sessions.pop(token, None)

    def _running(self, session):
        process = session["process"]
        if process is None:
            return False
        if process.poll() is None:
            return True
        now = self.clock()
        if session["group_checked"] is None or now - session["group_checked"] >= .5:
            session["group_running"] = self.group_alive(getattr(process, "pid", None))
            session["group_checked"] = now
        return session["group_running"]

    def is_running(self, game_id):
        return any(session["game_id"] == game_id and session["ended"] is None and self._running(session)
                   for session in self.sessions.values())

    def consume_events(self):
        if not self.events_dir.is_dir():
            return
        handled = 0
        for path in self.events_dir.iterdir():
            if handled >= 100:
                break
            if not re.fullmatch(r"[a-f0-9]{32}\.json", path.name) or path.is_symlink() or not path.is_file():
                continue
            handled += 1
            delete = True
            try:
                if path.stat().st_size > 8192:
                    continue
                event = json.loads(path.read_text(encoding="utf-8"))
                if not isinstance(event, dict) or not isinstance(event.get("token"), str):
                    continue
                session = self.sessions.get(event["token"])
                if session and session.get("waiting_for_host") and session["process"] is None:
                    delete = False
                    continue
                if session and session["process"] is not None and isinstance(event.get("trophy_id"), str) and (
                        session["ended"] is None or self.clock() - session["ended"] < 30):
                    try:
                        self.trophies.unlock(session["player_id"], session["game_id"], event["trophy_id"])
                    except (OSError, ValueError):
                        delete = False
                        raise
            except (OSError, ValueError):
                pass
            finally:
                if delete:
                    try:
                        path.unlink()
                    except OSError:
                        pass

    def update(self, dt):
        now = self.clock()
        self._event_timer += dt
        self._save_timer += dt
        if self._event_timer >= .25:
            self._event_timer = 0.0
            self.consume_events()
        for token, session in list(self.sessions.items()):
            process = session["process"]
            if process is None:
                continue
            if self._running(session):
                elapsed = max(0.0, now - session["last"])
                session["age"] += elapsed
                session["last"] = now
                if not session["started"] and session["age"] >= 2:
                    session["started"] = True
                    self.trophies.record_launch(session["player_id"], session["game_id"], session["age"])
                elif session["started"]:
                    self.trophies.add_play_time(session["player_id"], session["game_id"], elapsed)
            elif session["ended"] is None:
                session["ended"] = now
                self.consume_events()
                self.trophies.flush()
            elif now - session["ended"] >= 30:
                self.sessions.pop(token, None)
        if self._save_timer >= 15:
            self._save_timer = 0.0
            self.trophies.flush()

    def close(self):
        self.consume_events()
        self.trophies.flush()
        for session in self.sessions.values():
            release = getattr(session["process"], "release_tracking", None)
            if callable(release):
                release()
