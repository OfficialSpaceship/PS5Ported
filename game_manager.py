import os
import configparser
import json
import logging
import shutil
import shlex
import subprocess
import sys
import uuid
from pathlib import Path
from storage import atomic_json
from runtime_paths import packaged, state_root
from app_host import game_environment, launch_game

GAMES_DB_PATH = str(state_root() / "games.json")

class GameManager:
    def __init__(self, db_path=None):
        self.db_path = str(db_path or GAMES_DB_PATH)
        self.load_error = None
        self.last_process = None
        self.games = []
        self.load_games()

    def load_games(self):
        self.load_error = None
        if os.path.exists(self.db_path):
            try:
                with open(self.db_path, "r", encoding="utf-8") as f:
                    self.games = json.load(f)
                if not isinstance(self.games, list) or any(not isinstance(g, dict) or not isinstance(g.get("title"), str) for g in self.games):
                    raise ValueError("Expected a list of game entries")
            except (OSError, ValueError) as error:
                self.load_error = str(error)
                self.games = []
        else:
            self.games = []
            self.save_games()

    def save_games(self):
        if self.load_error:
            raise ValueError("Your library couldn't be read. Your original saved data has been kept.")
        atomic_json(self.db_path, self.games)

    def add_game(self, title, cmd_or_path, subtitle="Game", color=(40, 90, 160),
                 entry_type="game", identity=None, metadata=None):
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > 80 or any(not char.isprintable() for char in title):
            raise ValueError("Enter a game name with up to 80 characters.")
        title = title.strip()
        for game in self.games:
            if (identity and game.get("id") == identity) or (cmd_or_path and game.get("cmd") == cmd_or_path):
                return game
        new_entry = {
            "id": identity or f"custom_{uuid.uuid4().hex[:12]}",
            "title": title,
            "type": entry_type,
            "subtitle": subtitle,
            "progress": "",
            "icon": "game",
            "color": list(color),
            "cmd": cmd_or_path,
            **{key: value for key, value in (metadata or {}).items() if key not in ("id", "title", "type", "cmd")}
        }
        self.games.insert(0, new_entry)
        try:
            self.save_games()
        except (OSError, ValueError):
            self.games.remove(new_entry)
            raise
        return new_entry

    def update_artwork(self, identity, paths):
        game = next((entry for entry in self.games if entry.get("id") == identity), None)
        if game is None:
            return False
        fields = {key: path for key, path in paths.items()
                  if key in ("cover_path", "hero_path", "logo_path", "gallery_path") and isinstance(path, str)}
        if not fields:
            return False
        previous = dict(game)
        game.update(fields)
        try:
            self.save_games()
        except (OSError, ValueError):
            game.clear()
            game.update(previous)
            raise
        return True

    def remove_game(self, identity):
        previous = list(self.games)
        remaining = [game for game in previous if game.get("id") != identity]
        if len(remaining) == len(previous):
            return False
        self.games[:] = remaining
        try:
            self.save_games()
        except (OSError, ValueError):
            self.games[:] = previous
            raise
        return True

    @staticmethod
    def _desktop_command(path):
        parser = configparser.ConfigParser(interpolation=None, strict=True)
        if Path(path).stat().st_size > 65536:
            raise ValueError("This launcher file is too large.")
        parser.read(path, encoding="utf-8")
        if not parser.has_section("Desktop Entry"):
            raise ValueError("This launcher has no application entry.")
        entry = parser["Desktop Entry"]
        if entry.get("Type", "Application") != "Application" or entry.getboolean("Terminal", False):
            raise ValueError("This launcher needs additional setup before it can be played.")
        arguments = []
        for argument in shlex.split(entry.get("Exec", "")):
            if argument in ("%f", "%F", "%u", "%U"):
                continue
            if argument == "%i":
                if entry.get("Icon"):
                    arguments.extend(("--icon", entry["Icon"]))
                continue
            argument = argument.replace("%%", "\0").replace("%c", entry.get("Name", "Game")).replace("%k", path)
            if "%" in argument:
                raise ValueError("This launcher uses an unsupported argument.")
            arguments.append(argument.replace("\0", "%"))
        cwd = os.path.expanduser(entry.get("Path", "")) or os.path.dirname(path)
        if not arguments or not os.path.isdir(cwd):
            raise ValueError("This launcher couldn't be opened.")
        return arguments, cwd

    def launch_spec(self, game_entry):
        cmd = game_entry.get("cmd")
        if not cmd:
            raise ValueError("Add this game to start playing.")
        if (not isinstance(cmd, (str, list, tuple)) or
                (isinstance(cmd, str) and "\0" in cmd)):
            raise ValueError("This game has no supported launch command.")
        path = os.path.expanduser(cmd) if isinstance(cmd, str) else ""
        cwd = None
        needs_lookup = False
        if os.path.isfile(path):
            path = os.path.abspath(path)
            cwd = os.path.dirname(path)
            suffix = Path(path).suffix.casefold()
            if suffix == ".exe":
                wine = shutil.which("wine") or shutil.which("wine64")
                if not wine:
                    raise ValueError("This game needs additional setup before it can be played.")
                args = [wine, path]
            elif suffix == ".py":
                python = (shutil.which("python") or shutil.which("python3")) if packaged() else sys.executable
                if not python:
                    raise ValueError("This game needs additional setup before it can be played.")
                args = [python, path]
            elif suffix == ".sh":
                args = [shutil.which("bash") or "/bin/sh", path]
            elif suffix == ".desktop":
                try:
                    args, cwd = self._desktop_command(path)
                except (configparser.Error, UnicodeError) as error:
                    raise ValueError("This launcher couldn't be opened. Check the game file.") from error
                needs_lookup = True
            elif not os.access(path, os.X_OK):
                raise ValueError("This game couldn't be started. Check the game file.")
            else:
                args = [path]
        else:
            if path.startswith(("/", "~")) and not os.path.exists(path):
                raise ValueError("This game couldn't be found. Try adding it again.")
            args = shlex.split(cmd) if isinstance(cmd, str) else list(cmd)
            if not args or any(not isinstance(arg, str) or not arg or "\0" in arg for arg in args):
                raise ValueError("This game isn't ready to play.")
            args[0] = os.path.expanduser(args[0])
            needs_lookup = True
        if any(not isinstance(arg, str) or not arg or "\0" in arg for arg in args):
            raise ValueError("This game has no supported launch command.")
        if needs_lookup and not shutil.which(args[0]):
            raise ValueError(f"{game_entry['title']} isn't available right now.")
        return args, cwd

    def launch_hosted(self, game_entry, runtime_root, rect, cancelled=None, parent=None, environment=None,
                      performance=None, progress=None):
        arguments, cwd = self.launch_spec(game_entry)
        if performance is not None:
            arguments, environment = performance.prepare_launch(game_entry, arguments, environment, cancelled, parent, rect, progress)
        return launch_game(arguments, cwd, runtime_root, rect, cancelled, parent, environment)

    def launch(self, game_entry, environment=None):
        self.last_process = None
        try:
            args, cwd = self.launch_spec(game_entry)
            self.last_process = subprocess.Popen(args, cwd=cwd, start_new_session=True, env=game_environment(args, environment))
            return True, f"Launched {game_entry['title']}"
        except ValueError as error:
            return False, str(error)
        except (OSError, TypeError, configparser.Error) as e:
            logging.getLogger(__name__).warning("Couldn't start %r: %s", game_entry.get("title"), e)
            return False, "This game couldn't be started. Try again."
