import errno
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


class NativeTemporaryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        compiler = shutil.which("cc") or shutil.which("gcc")
        if not compiler:
            raise unittest.SkipTest("Native C compiler is unavailable")
        cls.workspace = tempfile.TemporaryDirectory(prefix="console-native-temp-test-")
        directory = Path(cls.workspace.name)
        source = directory / "probe.c"
        source.write_text(f'#define main container_entry_point\n#include "{ROOT / "tools/native/linux_container.c"}"\n#undef main\n' + r'''
int main(int argc, char **argv) {
    if (argc != 3 || !prepare_temporary()) return 2;
    struct stat attributes;
    lstat(app_tmp, &attributes);
    int private = (attributes.st_mode & 0777) == 0700 && attributes.st_uid == getuid();
    imported_game = !strncmp(argv[1], "game", 4);
    if (!strcmp(argv[1], "game-default")) {
        unsetenv("QSG_RHI_BACKEND"); unsetenv("GSK_RENDERER"); unsetenv("QT_QUICK_BACKEND");
    }
    app_environment();
    int environment = !strcmp(getenv("TMPDIR"), app_tmp) && !strcmp(getenv("TMP"), app_tmp)
        && !strcmp(getenv("TEMP"), app_tmp) && !strcmp(getenv("XDG_SESSION_TYPE"), "x11")
        && !getenv("KDE_FULL_SESSION") && !getenv("DESKTOP_SESSION");
    int renderer_environment = !strcmp(argv[1], "game-default") ?
        !getenv("QSG_RHI_BACKEND") && !getenv("GSK_RENDERER") && !getenv("QT_QUICK_BACKEND") :
        imported_game ? !strcmp(getenv("QSG_RHI_BACKEND"), "vulkan") && !strcmp(getenv("GSK_RENDERER"), "gl")
            && !strcmp(getenv("QT_QUICK_BACKEND"), "explicit-custom-backend") :
        !strcmp(getenv("QSG_RHI_BACKEND"), "opengl") && !strcmp(getenv("GSK_RENDERER"), "cairo")
            && !getenv("QT_QUICK_BACKEND");
    char child[128], path[160];
    snprintf(child, sizeof child, "%s/.com.valvesoftware.Steam.AAAAAA", app_tmp);
    mkdir(child, 0700);
    snprintf(path, sizeof path, "%s/SingletonSocket", child);
    int channel = socket(AF_UNIX, SOCK_STREAM, 0);
    struct sockaddr_un address = {.sun_family = AF_UNIX};
    int short_path = strlen(path) < sizeof address.sun_path;
    if (short_path) memcpy(address.sun_path, path, strlen(path) + 1);
    int bound = short_path && !bind(channel, (struct sockaddr *)&address, sizeof address);
    close(channel);
    snprintf(path, sizeof path, "%s/saved-data-link", child);
    symlink(argv[2], path);
    int replacement_preserved = 1;
    if (!strcmp(argv[1], "replaced")) {
        char owned[80]; snprintf(owned, sizeof owned, "%s.owned", app_tmp);
        rename(app_tmp, owned);
        mkdir(app_tmp, 0700);
        cleanup_temporary();
        replacement_preserved = !access(app_tmp, F_OK);
        rmdir(app_tmp);
        snprintf(app_tmp, sizeof app_tmp, "%s", owned);
    }
    cleanup_temporary();
    printf("{\"path\":\"%s\",\"private\":%d,\"environment\":%d,\"socket_bound\":%d,"
           "\"removed\":%d,\"replacement_preserved\":%d,\"renderer_environment\":%d}\n", app_tmp, private, environment, bound,
           access(app_tmp, F_OK) != 0, replacement_preserved, renderer_environment);
    return 0;
}
''')
        cls.executable = directory / "probe"
        result = subprocess.run([compiler, "-O2", str(source), "-o", str(cls.executable), "-lX11"],
                                capture_output=True, text=True)
        if result.returncode:
            cls.workspace.cleanup()
            raise unittest.SkipTest("Native X11 development headers are unavailable: " + result.stderr[:300])

    @classmethod
    def tearDownClass(cls):
        cls.workspace.cleanup()

    def probe(self, mode):
        with tempfile.TemporaryDirectory(prefix="console-native-saved-test-") as temporary:
            saved = Path(temporary) / "keep.txt"
            saved.write_text("Do not follow the app's temporary symlink")
            environment = dict(os.environ, CONSOLE_APP_TMPDIR="/a/very/long/library/path/" + "x" * 120,
                               KDE_FULL_SESSION="true", DESKTOP_SESSION="plasma", XDG_SESSION_TYPE="wayland",
                               QSG_RHI_BACKEND="vulkan", GSK_RENDERER="gl", QT_QUICK_BACKEND="explicit-custom-backend")
            result = subprocess.run([str(self.executable), mode, str(saved)], env=environment,
                                    capture_output=True, text=True, check=True, timeout=10)
            self.assertEqual(saved.read_text(), "Do not follow the app's temporary symlink")
            return json.loads(result.stdout)

    def test_vendor_unix_socket_paths_fit_even_with_a_long_library_and_tmpdir(self):
        report = self.probe("normal")
        self.assertTrue(report["environment"])
        self.assertLess(len(os.fsencode(report["path"])), 50)
        self.assertTrue(report["removed"])
        root = Path(report["path"]).parent
        with tempfile.TemporaryDirectory(prefix="sock-", dir=root) as tmp, socket.socket(socket.AF_UNIX) as sock:
            try:
                sock.bind(str(Path(tmp) / "s"))
            except OSError as err:
                if err.errno in (errno.EPERM, errno.EACCES, errno.EOPNOTSUPP):
                    self.skipTest(f"{root} does not allow filesystem Unix sockets: {err.strerror}")
                raise
        self.assertTrue(report["socket_bound"])

    def test_native_temporary_mode_on_posix_storage(self):
        root = Path(os.environ.get("PS5_NATIVE_TMPDIR") or "/tmp")
        with tempfile.TemporaryDirectory(dir=root) as probe:
            if Path(probe).stat().st_mode & 0o777 != 0o700:
                self.skipTest("Temporary filesystem does not preserve POSIX modes")
        self.assertTrue(self.probe("normal")["private"])

    def test_native_teardown_does_not_follow_links_to_original_saved_files(self):
        self.assertTrue(self.probe("normal")["removed"])

    def test_a_replacement_directory_is_not_mistaken_for_the_owned_temporary(self):
        report = self.probe("replaced")
        self.assertTrue(report["replacement_preserved"])
        self.assertTrue(report["removed"])

    def test_native_games_keep_explicit_renderer_overrides(self):
        self.assertTrue(self.probe("game")["renderer_environment"])

    def test_native_games_do_not_receive_store_renderer_settings(self):
        self.assertTrue(self.probe("game-default")["renderer_environment"])

    def test_store_apps_retain_the_tested_qt_and_gtk_compatibility_settings(self):
        self.assertTrue(self.probe("normal")["renderer_environment"])
