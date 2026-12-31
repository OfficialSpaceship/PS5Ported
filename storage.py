from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile


def atomic_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile("w", dir=path.parent, prefix=".save-", suffix=".json",
                                         encoding="utf-8", delete=False) as file:
            temporary = Path(file.name)
            json.dump(data, file, ensure_ascii=False, indent=2, allow_nan=False)
            file.write("\n")
            file.flush()
            os.fsync(file.fileno())
        temporary.replace(path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


class JSONStore:
    def __init__(self, path, default, validate=None):
        self.path = Path(path)
        self.data = deepcopy(default)
        self.load_error = None
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if validate and not validate(data):
                    raise ValueError("Invalid saved data")
                self.data = data
            except (OSError, ValueError, TypeError, KeyError) as error:
                self.load_error = str(error)

    def save(self):
        if self.load_error:
            raise ValueError("Saved data couldn't be read. Your original file has been kept.")
        atomic_json(self.path, self.data)
