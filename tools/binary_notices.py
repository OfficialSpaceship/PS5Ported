import importlib.metadata
import importlib.util
import json
from pathlib import Path
import sys
import sysconfig


PACKAGES = ("numpy", "Pillow", "pygame-ce", "pyinstaller")


def collect():
    files, versions, missing = {}, {}, []
    stdlib = Path(sysconfig.get_path("stdlib"))
    python = next((p for p in (stdlib / "LICENSE.txt", stdlib / "LICENSE") if p.is_file()), None)
    versions["Python"] = sys.version.split()[0]
    if python:
        files[Path("Python") / python.name] = python
    else:
        missing.append("Python")
    for name in PACKAGES:
        dist = importlib.metadata.distribution(name)
        versions[name] = dist.version
        folder = Path(f"{name}-{dist.version}")
        for item in dist.files or ():
            rel = Path(item)
            if rel.is_absolute() or ".." in rel.parts:
                continue
            if rel.parts[0].endswith(".dist-info") and len(rel.parts) > 2 and rel.parts[1] == "licenses":
                src = Path(dist.locate_file(item))
                if src.is_file():
                    files[folder.joinpath(*rel.parts[2:])] = src
        if name == "pygame-ce":
            spec = importlib.util.find_spec("pygame")
            if spec and spec.origin:
                lgpl = Path(spec.origin).parent / "docs/generated/LGPL.txt"
                if lgpl.is_file():
                    files[folder / "LGPL.txt"] = lgpl
        if not any(p.parts[0] == str(folder) for p in files):
            missing.append(name)
    return {"files": {str(dst): str(src) for dst, src in files.items()}, "versions": versions, "missing": missing}


def inventory(executable):
    from PyInstaller.archive.readers import CArchiveReader

    archive = CArchiveReader(str(executable))
    entries = [{"path": p, "type": info[-1]} for p, info in sorted(archive.toc.items())]
    return {"format": "PyInstaller CArchive", "entries": entries}


if __name__ == "__main__":
    print(json.dumps(inventory(sys.argv[1]) if len(sys.argv) == 2 else collect()))
