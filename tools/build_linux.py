#!/usr/bin/env python3
import argparse
import ast
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app_downloads import file_hash, open_download, safe_extract
from storage import atomic_json
from tools.build_gpu_display import build as build_gpu_display

XEPHYR_PACKAGE = "xorg-server-xephyr-21.1.26-1-x86_64.pkg.tar.zst"
XEPHYR_URL = "https://archive.archlinux.org/packages/x/xorg-server-xephyr/" + XEPHYR_PACKAGE
XEPHYR_SHA256 = "599d85569d0a99c83b2e4529c009f03c6921db428aa14f28aecc36cf7362f714"
BUILD_REQUIREMENTS = ["pyinstaller==6.22.3", "Pillow==13.0.0", "Cython==3.3.1", "pygame-ce==2.5.8", "numpy==2.5.1"]
MODULES = (
    "account_screen", "app_catalog", "app_downloads", "app_host", "app_screen", "art", "artwork_lookup",
    "boot", "constants", "file_browser", "game_manager", "game_performance", "game_sessions", "hardware",
    "icons", "linux_packages", "main", "preferences", "profiles", "release_check", "renderer", "runtime_paths",
    "screens", "settings_screen", "sound", "storage", "store", "store_art", "text_entry", "trophies",
    "trophy_screen", "trophy_sdk", "wine_runtime", "x11_capture",
)
NOTICES = ("LICENSE", "NOTICE", "THIRD_PARTY.md", "assets/fonts/OFL.txt", "assets/linux/COPYING.Xephyr",
           "assets/linux/COPYING.Xephyr-gpu", "tools/native/xephyr-gpu.patch")
INVENTORY = "BUNDLE-CONTENTS.json"
RESOURCES = (*NOTICES, "assets/linux/host.json", "assets/linux/launch-discord.sh",
             *(f"assets/fonts/NotoSans-{style}.ttf" for style in ("Bold", "Light", "Medium", "Regular")))


def run(command, env=None, cwd=None):
    subprocess.run([str(part) for part in command], env=env, cwd=cwd, check=True)


def replace_resource(source, destination, mode=0o755):
    if destination.is_file() and not destination.is_symlink() and file_hash(source) == file_hash(destination):
        return
    descriptor, name = tempfile.mkstemp(prefix="." + destination.name + "-", dir=destination.parent)
    os.close(descriptor)
    temporary = Path(name)
    try:
        shutil.copyfile(source, temporary)
        temporary.chmod(mode)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def build_host(directory, package=None, jobs=4, *, compat=False):
    directory.mkdir(parents=True, exist_ok=True)
    package = package or directory / XEPHYR_PACKAGE
    if not package.is_file():
        with tempfile.TemporaryDirectory(prefix="host-download-", dir=directory) as tmp:
            partial = Path(tmp) / XEPHYR_PACKAGE
            with open_download(XEPHYR_URL, ("archive.archlinux.org",)) as source, partial.open("xb") as target:
                size = 0
                while chunk := source.read(128 * 1024):
                    size += len(chunk)
                    if size > 8 * 1024 * 1024:
                        raise ValueError("Native display package exceeds the size limit")
                    target.write(chunk)
            if file_hash(partial) != XEPHYR_SHA256:
                raise ValueError("Native display package did not match its verified checksum")
            os.replace(partial, package)
    if package.is_symlink() or file_hash(package) != XEPHYR_SHA256:
        raise ValueError("Existing native display package has been kept, but its checksum is incorrect")
    target = ROOT / "assets/linux"
    target.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="host-package-", dir=directory) as temporary:
        safe_extract(package, temporary, threading.Event())
        unpacked = Path(temporary)
        replace_resource(unpacked / "usr/bin/Xephyr", target / "Xephyr")
        replace_resource(unpacked / "usr/share/licenses/xorg-server-xephyr/COPYING", target / "COPYING.Xephyr", 0o644)
    compiler = shutil.which("cc") or shutil.which("gcc")
    if not compiler:
        raise RuntimeError("A native C compiler and X11 development headers are required")
    source = ROOT / "tools/native/linux_container.c"
    binary = target / "app-container"
    with tempfile.TemporaryDirectory(prefix="host-compile-", dir=directory) as temporary:
        built = Path(temporary) / "app-container"
        run([compiler, "-O2", "-s", "-fno-ident", "-fstack-protector-strong", "-fPIE", "-pie", "-Wall", "-Wextra",
             "-Wl,-z,relro,-z,now", source, "-o", built, "-lX11"])
        replace_resource(built, binary)
    bins = ["app-container", "Xephyr"]
    gpu_report = None
    if not compat:
        gpu, lic, gpu_report = build_gpu_display(directory / "gpu-display", jobs=jobs)
        replace_resource(gpu, target / "Xephyr-gpu")
        replace_resource(lic, target / "COPYING.Xephyr-gpu", 0o644)
        bins.append("Xephyr-gpu")
    manifest = {"platform": "linux-x86_64", "source_sha256": file_hash(source),
                "xephyr_source": XEPHYR_URL, "xephyr_package_sha256": XEPHYR_SHA256,
                "gpu_display": gpu_report,
                "files": {name: file_hash(target / name) for name in (*bins, "launch-discord.sh")}}
    atomic_json(target / "host.json", manifest)
    print("Built native Linux app host:", binary, flush=True)
    return tuple(bins)


def prepare(directory):
    directory.mkdir(parents=True, exist_ok=True)
    python = directory / "venv/bin/python"
    if not python.is_file():
        run([sys.executable, "-m", "venv", "--system-site-packages", directory / "venv"])
    marker = directory / "prepared.json"
    if not marker.is_file() or json.loads(marker.read_text()).get("requirements") != BUILD_REQUIREMENTS:
        run([python, "-m", "pip", "install", "--disable-pip-version-check", "--only-binary=:all:", *BUILD_REQUIREMENTS])
        marker.write_text(json.dumps({"python": sys.version, "requirements": BUILD_REQUIREMENTS}, indent=2))
    return python


def build(directory, output, jobs, package=None, *, compat=False):
    bins = build_host(directory, package, jobs, compat=compat)
    python = prepare(directory)
    stage = directory / "native"
    stage.mkdir(exist_ok=True)
    compiler = shutil.which("cc") or shutil.which("gcc")
    configuration = json.loads(subprocess.check_output([str(python), "-c",
        "import json,sys,sysconfig; print(json.dumps({'python':sys.version,"
        "'suffix':sysconfig.get_config_var('EXT_SUFFIX'),'include':sysconfig.get_path('include')}))"], text=True))
    ext_suffix = configuration["suffix"]
    sources = [ROOT / f"{name}.py" for name in MODULES]
    imports = {"PIL.Image", "PIL.ImageDraw", "PIL.BmpImagePlugin", "PIL.PngImagePlugin", "PIL.JpegImagePlugin", "numpy", "pygame",
               "pygame._sdl2.controller", "pygame._sdl2.video", "compression.zstd", "tarfile", "socket", "ctypes.util"}
    for source in sources:
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                imports.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.add(node.module)
        imports.add(source.stem)

    def compile_source(source):
        generated = stage / (source.stem + ".c")
        extension = stage / (source.stem + ext_suffix)
        marker = stage / (source.stem + ".build-sha256")
        source_digest = file_hash(source)
        digest = hashlib.sha256(json.dumps({"source": source_digest, "configuration": configuration,
            "requirements": BUILD_REQUIREMENTS, "compiler": compiler, "recipe": 2}, sort_keys=True).encode()).hexdigest()
        if extension.is_file() and marker.is_file() and marker.read_text().strip() == digest:
            return
        run([python, "-m", "cython", "-3", "--no-docstrings", "-X", "emit_code_comments=False", "-o", generated, source])
        run([compiler, "-shared", "-fPIC", "-O2", "-s", "-fno-ident", "-fvisibility=hidden", "-fstack-protector-strong",
             "-Wno-unused-function", "-Wl,-z,relro,-z,now", "-I", configuration["include"], generated, "-o", extension])
        if file_hash(source) != source_digest:
            raise RuntimeError(f"{source.name} changed during compilation. Run the build again.")
        marker.write_text(digest + "\n")
        print("Compiled:", source.name, flush=True)

    with ThreadPoolExecutor(max_workers=jobs) as pool:
        list(pool.map(compile_source, sources))
    launcher = stage / "launch_console.py"
    launcher.write_text("from main import start\nif __name__ == '__main__':\n    start()\n")
    binaries = [(str(ROOT / "assets/linux" / name), "assets/linux") for name in bins]
    data = [(str(ROOT / name), str(Path(name).parent)) for name in RESOURCES]
    notice_tool = ROOT / "tools/binary_notices.py"
    bundled = json.loads(subprocess.check_output([python, notice_tool], text=True))
    notices = {Path("licenses") / name: Path(src) for name, src in bundled["files"].items()}
    data.extend((str(src), str(dst.parent)) for dst, src in notices.items())
    spec = stage / "ConsoleUI.spec"
    spec.write_text(
        f"a = Analysis([{str(launcher)!r}], pathex={[str(stage)]!r}, binaries={binaries!r}, datas={data!r},\n"
        f"    hiddenimports={sorted(imports)!r}, excludes=['tkinter', 'unittest', 'pytest', 'Cython', 'app_windows', 'windows_process'],\n"
        "    noarchive=False, optimize=1)\n"
        "pyz = PYZ(a.pure)\n"
        "exe = EXE(pyz, a.scripts, a.binaries, a.datas, [], name='ConsoleUI',\n"
        "    debug=False, strip=False, upx=False, console=True)\n")
    output.mkdir(parents=True, exist_ok=True)
    run([python, "-m", "PyInstaller", "--noconfirm", "--distpath", output,
         "--workpath", directory / "package", spec], cwd=stage)
    executable = output / "ConsoleUI"
    for name, src in {**{name: ROOT / name for name in NOTICES}, **notices}.items():
        dst = output / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        replace_resource(src, dst, 0o644)
    inventory = json.loads(subprocess.check_output([python, notice_tool, executable], text=True))
    atomic_json(output / INVENTORY, inventory)
    if bundled["missing"]:
        print("Could not locate installed notices for", ", ".join(bundled["missing"]), flush=True)
    digest = file_hash(executable)
    (output / "ConsoleUI.sha256").write_text(f"{digest}  ConsoleUI\n")
    (output / "BUILD.json").write_text(json.dumps({"platform": platform.platform(), "python": configuration["python"],
        "requirements": BUILD_REQUIREMENTS, "native_modules": [path.stem for path in sources], "sha256": digest,
        "bundled_versions": bundled["versions"], "missing_installed_notices": bundled["missing"],
        "license_files": {str(p): file_hash(output / p) for p in sorted(notices)},
        "bundle_inventory_sha256": file_hash(output / INVENTORY),
        "modules": "Native Cython modules",
        "store_platform": "linux", "app_host": "private native X11 desktop",
        "game_display": "compatibility" if compat else "GPU-accelerated DRI3 with compatibility fallback",
        "wine_profiles": "existing by default; opt-in per-game DXVK/VKD3D profiles"}, indent=2))
    print("Standalone Linux executable:", executable, flush=True)


def main():
    parser = argparse.ArgumentParser(description="Build the Linux app and native host.")
    parser.add_argument("--tools", type=Path, default=ROOT / ".work/ps5-linuxbuild")
    parser.add_argument("--output", type=Path, default=ROOT / "dist/linux")
    parser.add_argument("--jobs", type=int, default=min(4, os.cpu_count() or 1))
    parser.add_argument("--host-package", type=Path, help="Reuse the already downloaded, pinned Xephyr package")
    parser.add_argument("--host-only", action="store_true")
    parser.add_argument("--compat-only", action="store_true", help="Build the standard display without the GPU display")
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--appimage", action="store_true", help="Also produce an executable, self-contained Linux AppImage")
    args = parser.parse_args()
    if platform.system() != "Linux" or platform.machine() not in ("x86_64", "AMD64"):
        parser.error("This release targets x86-64 Linux")
    if not 1 <= args.jobs <= 16:
        parser.error("Choose between 1 and 16 compiler jobs")
    if args.appimage and (args.host_only or args.prepare_only):
        parser.error("Use --appimage with a complete Linux build, not a preparation-only build")
    if args.host_only:
        build_host(args.tools.resolve(), args.host_package.resolve() if args.host_package else None,
                   args.jobs, compat=args.compat_only)
    elif args.prepare_only:
        prepare(args.tools.resolve())
    else:
        build(args.tools.resolve(), args.output.resolve(), args.jobs,
              args.host_package.resolve() if args.host_package else None, compat=args.compat_only)
        if args.appimage:
            run([args.tools.resolve() / "venv/bin/python", ROOT / "tools/build_appimage.py",
                 "--release", args.output.resolve(), "--tools", args.tools.resolve(), "--jobs", args.jobs])


if __name__ == "__main__":
    main()
