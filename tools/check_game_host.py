#!/usr/bin/env python3
import argparse
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
if os.environ.get("CONSOLE_CHECK_NATIVE_MODULES"):
    sys.path.insert(0, os.environ["CONSOLE_CHECK_NATIVE_MODULES"])
    sys._MEIPASS = str(ROOT)
os.environ.setdefault("SDL_VIDEODRIVER", "x11")

from release_check import run
from tools.check_host_lifecycle import build_fixture


def main():
    parser = argparse.ArgumentParser(description="Check hosted games with a native fixture.")
    parser.add_argument("--output", type=Path, default=ROOT / ".work/console-game-check")
    parser.add_argument("--fixture", type=Path, help="Existing compiled isolated native test game")
    parser.add_argument("--prepare-only", action="store_true", help="Build a fixture for packaged --check-game-fixture checks")
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    fixture = args.fixture.resolve() if args.fixture else build_fixture(output)
    if args.prepare_only:
        print("Isolated native test game:", fixture)
        return
    path = output / "game-hosting-check.json"
    ok = run(path, game_fixture=fixture)
    print(json.dumps(json.loads(path.read_text()), indent=2), flush=True)
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
