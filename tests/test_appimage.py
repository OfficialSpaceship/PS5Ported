import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import runtime_paths
from tools.build_appimage import RUNTIME_NOTICE, prepare_tools, verify_release, write_appdir
from tools.build_linux import INVENTORY, NOTICES


class AppImageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="console-appimage-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.release = self.root / "Release With Spaces"
        self.release.mkdir()
        binary = self.release / "ConsoleUI"
        binary.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n')
        binary.chmod(0o755)
        self.metadata = {"sha256": hashlib.sha256(binary.read_bytes()).hexdigest(), "store_platform": "linux",
                         "native_modules": ["main", "app_screen", "app_host", "game_manager", "game_sessions", "release_check"]}
        (self.release / "BUILD.json").write_text(json.dumps(self.metadata))

    def test_only_the_native_release_and_public_packaging_files_enter_the_image(self):
        for name in ("games.json", "accounts.json", "private_source.py", "vendor-download.exe"):
            (self.release / name).write_text("PRIVATE USER DATA")
        target = self.root / "Console AppDir"
        self.assertEqual(verify_release(self.release), self.metadata)
        write_appdir(self.release, target)
        names = {str(path.relative_to(target)) for path in target.rglob("*") if path.is_file()}
        doc = "usr/share/doc/console-ui/"
        self.assertEqual(names, {"AppRun", ".DirIcon", "console-ui.desktop", "console-ui.png", "usr/bin/ConsoleUI",
                                 doc + "BUILD.json", doc + str(RUNTIME_NOTICE), *(doc + name for name in NOTICES)})
        self.assertIn("StartupWMClass=PS5Ported", (target / "console-ui.desktop").read_text())
        self.assertTrue(os.access(target / "AppRun", os.X_OK))
        self.assertEqual((target / ".DirIcon").readlink(), Path("console-ui.png"))
        self.assertTrue((target / "console-ui.png").read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))

    def test_build_notices_and_inventory_are_checked_and_copied(self):
        rel = "licenses/numpy-1/LICENSE"
        notice = self.release / rel
        notice.parent.mkdir(parents=True)
        notice.write_text("Upstream notice")
        inventory = self.release / INVENTORY
        inventory.write_text('{"entries": []}')
        self.metadata.update(license_files={rel: hashlib.sha256(notice.read_bytes()).hexdigest()},
                             bundle_inventory_sha256=hashlib.sha256(inventory.read_bytes()).hexdigest())
        (self.release / "BUILD.json").write_text(json.dumps(self.metadata))
        target = self.root / "AppDir"
        write_appdir(self.release, target)
        doc = target / "usr/share/doc/console-ui"
        self.assertEqual((doc / rel).read_bytes(), notice.read_bytes())
        self.assertEqual((doc / INVENTORY).read_bytes(), inventory.read_bytes())
        notice.write_text("Changed notice")
        with self.assertRaisesRegex(ValueError, "Missing or changed build document"):
            write_appdir(self.release, self.root / "Invalid AppDir")

    def test_appdir_rejects_notice_paths_outside_the_license_folder(self):
        self.metadata["license_files"] = {"licenses/../accounts.json": "0" * 64}
        (self.release / "BUILD.json").write_text(json.dumps(self.metadata))
        with self.assertRaisesRegex(ValueError, "Invalid bundled notice path"):
            write_appdir(self.release, self.root / "AppDir")

    def test_apprun_forwards_all_arguments_without_shell_interpretation(self):
        target = self.root / "Console AppDir"
        write_appdir(self.release, target)
        arguments = ["--windowed", "--skip-boot", "argument with spaces", "value ; $(not a command)"]
        environment = dict(os.environ)
        environment.pop("APPDIR", None)
        result = subprocess.run([str(target / "AppRun"), *arguments], env=environment, cwd=self.root,
                                text=True, capture_output=True, check=True, timeout=5)
        self.assertEqual(result.stdout.splitlines(), arguments)

    def test_corrupt_or_non_native_releases_are_preserved_and_rejected(self):
        binary = self.release / "ConsoleUI"
        binary.write_text("User's altered executable")
        with self.assertRaises(ValueError):
            verify_release(self.release)
        self.assertEqual(binary.read_text(), "User's altered executable")

    def test_pinned_packaging_downloads_verify_bytes_and_reuse_the_same_file(self):
        data = b"isolated packager fixture"
        spec = {"filename": "packager.AppImage", "url": "https://github.com/example/packager",
                "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        with patch("tools.build_appimage.TOOLCHAIN", {"appimagetool": spec}), \
                patch("tools.build_appimage.open_download", return_value=io.BytesIO(data)) as download:
            first = prepare_tools(self.root / "tools")
            second = prepare_tools(self.root / "tools")
        download.assert_called_once()
        self.assertEqual(first, second)
        self.assertEqual(first["appimagetool"].read_bytes(), data)

    def test_a_changed_packaging_tool_is_not_redownloaded_over_the_existing_file(self):
        directory = self.root / "tools"
        directory.mkdir()
        target = directory / "packager.AppImage"
        target.write_text("Keep this existing tool")
        spec = {"filename": target.name, "sha256": "0" * 64}
        with patch("tools.build_appimage.TOOLCHAIN", {"appimagetool": spec}), \
                patch("tools.build_appimage.open_download") as download, self.assertRaises(ValueError):
            prepare_tools(directory)
        download.assert_not_called()
        self.assertEqual(target.read_text(), "Keep this existing tool")

    def test_portable_appimage_saves_live_beside_the_image_not_its_mount(self):
        image = self.root / "Portable Console.AppImage"
        image.write_text("artifact fixture")
        with patch("runtime_paths.packaged", return_value=True), \
                patch.dict(os.environ, {"APPIMAGE": str(image), "APPDIR": "/read-only/mount"}, clear=True):
            self.assertEqual(runtime_paths.state_root(), self.root)

    def test_explicit_appimage_save_overrides_are_respected(self):
        selected = self.root / "Selected Saves"
        with patch("runtime_paths.packaged", return_value=True), \
                patch.dict(os.environ, {"APPIMAGE": "/portable/ConsoleUI.AppImage", "PS5_STATE_ROOT": str(selected)}):
            self.assertEqual(runtime_paths.state_root(), selected)


if __name__ == "__main__":
    unittest.main()
