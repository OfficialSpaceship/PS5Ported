from contextlib import redirect_stderr
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tools import build_linux


ROOT = Path(__file__).resolve().parents[1]


class LinuxLauncherTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="console-launcher-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name) / "Console With Spaces"
        self.root.mkdir()
        shutil.copy2(ROOT / "run.sh", self.root / "run.sh")
        (self.root / "bin").mkdir()
        self.fake(self.root / "bin/python3", "source")

    def fake(self, path, label):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"#!/bin/sh\nprintf '%s\\n' '{label}'\nprintf '%s\\n' \"$@\"\n")
        path.chmod(0o755)

    def launch(self, source=False):
        environment = dict(os.environ, PATH=str(self.root / "bin") + ":" + os.environ["PATH"],
                           CONSOLE_UI_SOURCE="1" if source else "0")
        result = subprocess.run([str(self.root / "run.sh"), "--windowed", "--skip-boot"],
                                env=environment, capture_output=True, text=True, check=True, timeout=5)
        return result.stdout.splitlines()

    def test_existing_launch_command_prefers_the_native_linux_release(self):
        self.fake(self.root / "dist/linux/ConsoleUI", "native")
        self.assertEqual(self.launch(), ["native", "--windowed", "--skip-boot"])

    def test_native_release_is_preferred_and_an_unused_appimage_is_not_selected(self):
        self.fake(self.root / "dist/linux/ConsoleUI", "native")
        self.fake(self.root / "dist/linux/ConsoleUI-x86_64.AppImage", "appimage")
        self.assertEqual(self.launch(), ["native", "--windowed", "--skip-boot"])
        self.assertEqual(self.launch(source=True), ["source", "main.py", "--windowed", "--skip-boot"])

    def test_a_renamed_native_release_preserves_the_existing_launch_arguments(self):
        self.fake(self.root / "dist/linux/ps5", "renamed native")
        self.assertEqual(self.launch(), ["renamed native", "--windowed", "--skip-boot"])

    def test_an_appimage_alone_does_not_replace_the_requested_native_or_source_launch(self):
        self.fake(self.root / "dist/linux/ConsoleUI-x86_64.AppImage", "unused appimage")
        self.assertEqual(self.launch(), ["source", "main.py", "--windowed", "--skip-boot"])

    def test_a_missing_release_falls_back_to_source_without_changing_arguments(self):
        self.assertEqual(self.launch(), ["source", "main.py", "--windowed", "--skip-boot"])

    def test_development_can_explicitly_use_source_even_when_a_release_exists(self):
        self.fake(self.root / "dist/linux/ConsoleUI", "native")
        self.assertEqual(self.launch(source=True), ["source", "main.py", "--windowed", "--skip-boot"])

    def test_appimage_build_uses_the_prepared_interpreter_and_preserves_paths(self):
        tools, output = self.root / "Build Tools", self.root / "Native Release"
        with patch.object(build_linux, "build") as build, patch.object(build_linux, "run") as run, \
                patch.object(sys, "argv", ["build_linux.py", "--tools", str(tools), "--output", str(output),
                                          "--jobs", "4", "--appimage"]):
            build_linux.main()
        build.assert_called_once_with(tools.resolve(), output.resolve(), 4, None, compat=False)
        run.assert_called_once_with([tools.resolve() / "venv/bin/python", ROOT / "tools/build_appimage.py",
                                     "--release", output.resolve(), "--tools", tools.resolve(), "--jobs", 4])

    def test_compatibility_build_passes_the_stock_display_option(self):
        with patch.object(build_linux, "build_host") as host, \
                patch.object(sys, "argv", ["build_linux.py", "--tools", str(self.root), "--jobs", "2",
                                          "--host-only", "--compat-only"]):
            build_linux.main()
        host.assert_called_once_with(self.root.resolve(), None, 2, compat=True)

    def test_preparation_only_builds_cannot_claim_to_make_an_appimage(self):
        for option in ("--host-only", "--prepare-only"):
            with self.subTest(option=option), patch.object(build_linux, "build") as build, \
                    patch.object(build_linux, "build_host") as host, patch.object(build_linux, "prepare") as prepare, \
                    patch.object(sys, "argv", ["build_linux.py", option, "--appimage"]), \
                    redirect_stderr(io.StringIO()) as errors, self.assertRaises(SystemExit) as exit:
                build_linux.main()
            self.assertEqual(exit.exception.code, 2)
            self.assertIn("complete Linux build", errors.getvalue())
            build.assert_not_called()
            host.assert_not_called()
            prepare.assert_not_called()
