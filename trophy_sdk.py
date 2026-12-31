import json
import os
from pathlib import Path
import re
import uuid


def unlock(trophy_id):
    token, directory = os.environ.get("PS5_TROPHY_TOKEN"), os.environ.get("PS5_TROPHY_EVENTS")
    if not token or not directory or not isinstance(trophy_id, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", trophy_id):
        return False
    path = Path(directory) / (uuid.uuid4().hex + ".json")
    temporary = path.with_suffix(".tmp")
    try:
        temporary.write_text(json.dumps({"token": token, "trophy_id": trophy_id}), encoding="utf-8")
        temporary.replace(path)
        return True
    except OSError:
        return False
    finally:
        if temporary.exists():
            temporary.unlink()


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Unlock a trophy from the current game session.")
    parser.add_argument("trophy_id")
    args = parser.parse_args()
    raise SystemExit(0 if unlock(args.trophy_id) else 1)
