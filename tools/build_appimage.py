#!/usr/bin/env python3
import argparse
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app_downloads import file_hash, open_download
from storage import atomic_json
from store_art import launcher_icon
from tools.build_linux import INVENTORY, NOTICES, replace_resource

RUNTIME_NOTICE = Path("assets/linux/appimage/LICENSE")

TOOLCHAIN = {
    "appimagetool": {"filename": "appimagetool-x86_64.AppImage", "bytes": 15133176,
        "url": "https://github.com/AppImage/appimagetool/releases/download/continuous/appimagetool-x86_64.AppImage",
        "commit": "11d54c9acc7f246df1398050a4b880314ac76862", "release": 435944148,
        "sha256": "e8c1169c4af66c3184d7ee110713d4be04befe671fa358e2c1591ee840553b03"},
    "runtime": {"filename": "runtime-x86_64", "bytes": 944632,
        "url": "https://github.com/AppImage/type2-runtime/releases/download/continuous/runtime-x86_64",
        "commit": "fedfad51acc2860b2916a1eef32ba4a500ff31ef", "release": 417724209,
        "sha256": "617aa77314d57c8b8e4fae9c3f0b35af7b30d5529cb69e98f64f92510ed98a46"},
}
HOSTS = ("github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com")
APP_RUN = '''#!/bin/sh
set -eu
if [ -z "${APPDIR:-}" ]; then
    APPDIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
    export APPDIR
fi
exec "$APPDIR/usr/bin/ConsoleUI" "$@"
'''
DESKTOP = '''[Desktop Entry]
Type=Application
Name=PS5Ported
Exec=ConsoleUI
Icon=console-ui
Terminal=false
Categories=Game;
StartupNotify=true
StartupWMClass=PS5Ported
'''


def prepare_tools(directory):
    directory.mkdir(parents=True, exist_ok=True)
    result = {}
    for name, spec in TOOLCHAIN.items():
        target = directory / spec["filename"]
        if target.exists() or target.is_symlink():
            if target.is_symlink() or not target.is_file() or file_hash(target) != spec["sha256"]:
                raise ValueError(f"The existing {name} tool was preserved, but its checksum is incorrect")
        else:
            descriptor, temporary_name = tempfile.mkstemp(prefix=".download-", dir=directory)
            temporary = Path(temporary_name)
            try:
                with os.fdopen(descriptor, "wb") as output, open_download(spec["url"], HOSTS) as response:
                    count = 0
                    while chunk := response.read(128 * 1024):
                        count += len(chunk)
                        if count > spec["bytes"]:
                            raise ValueError(f"The {name} download exceeds its pinned size")
                        output.write(chunk)
                if count != spec["bytes"] or file_hash(temporary) != spec["sha256"]:
                    raise ValueError(f"The {name} download did not match its pinned checksum")
                temporary.chmod(0o755)
                os.replace(temporary, target)
            finally:
                temporary.unlink(missing_ok=True)
        result[name] = target
    atomic_json(directory / "toolchain.json", TOOLCHAIN)
    return result


def verify_release(release):
    binary = release / "ConsoleUI"
    metadata = json.loads((release / "BUILD.json").read_text())
    required = {"main", "app_screen", "app_host", "game_manager", "game_sessions", "release_check"}
    if (binary.is_symlink() or not binary.is_file() or not os.access(binary, os.X_OK)
            or file_hash(binary) != metadata.get("sha256")
            or metadata.get("store_platform") != "linux"
            or not required.issubset(metadata.get("native_modules", []))):
        raise ValueError("Build the current native Linux release before making its AppImage")
    return metadata


def write_appdir(release, target):
    metadata = json.loads((release / "BUILD.json").read_text())
    target.mkdir(parents=True)
    binary = target / "usr/bin/ConsoleUI"
    binary.parent.mkdir(parents=True)
    shutil.copyfile(release / "ConsoleUI", binary)
    binary.chmod(0o755)
    (target / "AppRun").write_text(APP_RUN)
    (target / "AppRun").chmod(0o755)
    (target / "console-ui.desktop").write_text(DESKTOP)
    launcher_icon(256).save(target / "console-ui.png", "PNG", optimize=True)
    (target / ".DirIcon").symlink_to("console-ui.png")
    documentation = target / "usr/share/doc/console-ui"
    documentation.mkdir(parents=True)
    shutil.copyfile(release / "BUILD.json", documentation / "BUILD.json")
    for name in NOTICES:
        src = release / name
        if not src.is_file():
            src = ROOT / name
        dst = documentation / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
    if "bundle_inventory_sha256" in metadata:
        copy_build_doc(release, documentation, Path(INVENTORY), metadata["bundle_inventory_sha256"])
    for name, digest in metadata.get("license_files", {}).items():
        rel = Path(name)
        if not rel.parts or rel.parts[0] != "licenses" or ".." in rel.parts or len(rel.parts) < 3:
            raise ValueError(f"Invalid bundled notice path: {name}")
        copy_build_doc(release, documentation, rel, digest)
    runtime = documentation / RUNTIME_NOTICE
    runtime.parent.mkdir(parents=True)
    shutil.copyfile(ROOT / RUNTIME_NOTICE, runtime)


def copy_build_doc(release, documentation, rel, digest):
    src = release / rel
    if src.is_symlink() or not src.is_file() or file_hash(src) != digest:
        raise ValueError(f"Missing or changed build document: {rel}")
    dst = documentation / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)


def build_appimage(release, tools_directory, jobs=4):
    metadata = verify_release(release)
    tools_directory.mkdir(parents=True, exist_ok=True)
    tools = prepare_tools(tools_directory / "appimage")
    image = release / "ConsoleUI-x86_64.AppImage"
    with tempfile.TemporaryDirectory(prefix="appimage-build-", dir=tools_directory) as temporary:
        temporary = Path(temporary)
        appdir = temporary / "ConsoleUI.AppDir"
        write_appdir(release, appdir)
        built = temporary / image.name
        environment = dict(os.environ, ARCH="x86_64", APPIMAGE_EXTRACT_AND_RUN="1")
        subprocess.run([str(tools["appimagetool"]), "--runtime-file", str(tools["runtime"]), "--no-appstream",
                        "--comp", "zstd", "--mksquashfs-opt=-processors", f"--mksquashfs-opt={jobs}",
                        str(appdir), str(built)], env=environment, check=True)
        if file_hash(release / "ConsoleUI") != metadata["sha256"]:
            raise RuntimeError("The standalone release changed while packaging; build the AppImage again")
        replace_resource(built, image)
    digest = file_hash(image)
    (release / (image.name + ".sha256")).write_text(f"{digest}  {image.name}\n")
    atomic_json(release / "APPIMAGE-BUILD.json", {"platform": "linux-x86_64", "format": "AppImage type 2",
        "filename": image.name, "sha256": digest, "bytes": image.stat().st_size,
        "console_sha256": metadata["sha256"], "toolchain": TOOLCHAIN,
        "squashfs_compression": "zstd",
        "saves": "Existing console storage, PS5_STATE_ROOT, or beside the AppImage; never inside the image",
        "includes_user_data": False})
    print("Linux AppImage:", image, flush=True)
    return image


def main():
    parser = argparse.ArgumentParser(description="Package the Linux executable as an AppImage.")
    parser.add_argument("--release", type=Path, default=ROOT / "dist/linux", help="Existing verified standalone release")
    parser.add_argument("--tools", type=Path, default=ROOT / ".work/ps5-linuxbuild")
    parser.add_argument("--jobs", type=int, default=min(4, os.cpu_count() or 1))
    args = parser.parse_args()
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        parser.error("This AppImage targets x86-64 Linux")
    if not 1 <= args.jobs <= 16:
        parser.error("Choose between 1 and 16 compression jobs")
    build_appimage(args.release.resolve(), args.tools.resolve(), args.jobs)


if __name__ == "__main__":
    main()
