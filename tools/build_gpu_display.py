#!/usr/bin/env python3
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app_downloads import file_hash, open_download, safe_extract, tree_hash
from storage import atomic_json

TAG = "xlibre-xserver-25.2.3"
SOURCE_URL = "https://codeload.github.com/X11Libre/xserver/tar.gz/refs/tags/" + TAG
SOURCE_SHA256 = "36f513390b777d6805d9bd7b4c72d376b1aaa01049dc7d8a37cbbd89eb862ec3"
OPTIONS = ["-Dxephyr=true", "-Dxorg=false", "-Dxnest=false", "-Dxvfb=false", "-Dxwin=false", "-Dxquartz=false",
           "-Dglamor=true", "-Dgbm=true", "-Dglx_dri=true", "-Ddri1=false", "-Ddri2=true", "-Ddri3=true",
           "-Dtests=false", "-Ddocs=false", "-Ddevel-docs=false", "-Ddocs-pdf=false", "-Dxselinux=false",
           "-Dseatd_libseat=false", "-Dsystemd_logind=false", "-Dsystemd_notify=false", "-Dudev=false",
           "-Dudev_kms=false", "-Dnamespace=false", "-Dxcsecurity=false", "-Dlisten_tcp=false",
           "-Dkdrive_evdev=false", "-Dkdrive_kbd=false", "-Dkdrive_mouse=false",
           "-Ddefault_font_path=/usr/share/fonts/misc", "-Dfontrootdir=/usr/share/fonts",
           "-Dxkb_dir=/usr/share/X11/xkb", "-Dxkb_bin_dir=/usr/bin", "-Dbuildtype=release", "-Db_lto=true", "-Dstrip=true"]


def build(directory, jobs=4):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    archive = directory / (TAG + ".tar.gz")
    if not archive.exists():
        with tempfile.NamedTemporaryFile(prefix=".gpu-source-", dir=directory, delete=False) as output:
            partial = Path(output.name)
            try:
                with open_download(SOURCE_URL, ("codeload.github.com",)) as source:
                    size = 0
                    while chunk := source.read(128 * 1024):
                        size += len(chunk)
                        if size > 32 * 1024 * 1024:
                            raise ValueError("GPU display source exceeds the size limit")
                        output.write(chunk)
                output.flush()
                if file_hash(partial) != SOURCE_SHA256:
                    raise ValueError("GPU display source checksum did not match")
                os.replace(partial, archive)
            finally:
                partial.unlink(missing_ok=True)
    if archive.is_symlink() or file_hash(archive) != SOURCE_SHA256:
        raise ValueError("The existing GPU source archive has been kept, but failed verification")
    patch = ROOT / "tools/native/xephyr-gpu.patch"
    recipe = hashlib.sha256(json.dumps({"source": SOURCE_SHA256, "patch": file_hash(patch),
                                       "options": OPTIONS}, sort_keys=True).encode()).hexdigest()
    workspace = directory / recipe[:24]
    source = workspace / ("xserver-" + TAG)
    marker = workspace / "source.json"
    if not source.exists():
        workspace.mkdir(parents=True, exist_ok=True)
        safe_extract(archive, workspace, threading.Event())
        subprocess.run(["patch", "--batch", "--forward", "--fuzz=0", "-p1", "-i", str(patch)], cwd=source, check=True)
        atomic_json(marker, {"recipe": recipe, "tree_sha256": tree_hash(source)})
    if (source.is_symlink() or not marker.is_file() or
            json.loads(marker.read_text()).get("tree_sha256") != tree_hash(source)):
        raise ValueError("The existing GPU source workspace was changed; it has been kept")
    build_dir = workspace / "build"
    binary = build_dir / "hw/kdrive/ephyr/Xephyr"
    report_path = workspace / "build.json"
    if report_path.is_file() and binary.is_file():
        report = json.loads(report_path.read_text())
        if report.get("recipe") == recipe and report.get("sha256") == file_hash(binary):
            return binary, source / "COPYING", report
    for program in ("meson", "ninja", "patch"):
        if not shutil.which(program):
            raise RuntimeError("Building the GPU display requires Meson, Ninja and patch, plus X11/EGL/DRM development libraries")
    subprocess.run(["meson", "setup", str(build_dir), str(source),
                    *(["--reconfigure"] if (build_dir / "build.ninja").is_file() else []), *OPTIONS], check=True)
    subprocess.run(["ninja", "-C", str(build_dir), "-j" + str(jobs), "hw/kdrive/ephyr/Xephyr"], check=True)
    report = {"recipe": recipe, "tag": TAG, "source": SOURCE_URL, "source_sha256": SOURCE_SHA256,
              "patch_sha256": file_hash(patch), "sha256": file_hash(binary), "bytes": binary.stat().st_size,
              "features": ["EGL glamor", "DRI3 DMA-BUF imports", "unpaced nested presentation"]}
    atomic_json(report_path, report)
    return binary, source / "COPYING", report
