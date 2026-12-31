# PS5Ported

A console-style app for Linux with a game library, local profiles, trophies and an app store.

This is the first version. It may be buggy, and some things may not load correctly.

Linux x86-64 only for now. This repo has the app source. The OS isn't here, and the app doesn't run PS5 system software or PS5 game dumps.

## Release status

There isn't a public build yet. You can run it from source.

## Run it

You'll need Python 3.14 and a Linux desktop. If you haven't cloned the repo yet, run `git clone https://github.com/OfficialSpaceship/PS5Ported.git` and `cd PS5Ported`. Run the rest from the repo folder.

```sh
python3.14 -m venv .venv
source .venv/bin/activate
python -m pip install --no-cache-dir -r requirements.txt
python main.py --windowed
```

Leave out `--windowed` for fullscreen. Add `--skip-boot` to go straight to the profile screen. `bash run.sh` uses a local build if there is one. Set `CONSOLE_UI_SOURCE=1` to run the source every time.

- Use the arrow keys or a controller to move. Enter or the south face button selects. Esc or the east face button goes back.
- On the home screen, F1 opens Settings, F2 opens the App Store, F3 opens the game importer, and Tab opens Control Center.
- F11 switches between windowed and fullscreen. Ctrl+Q quits.

## Games and apps

Import a Linux executable, AppImage, desktop launcher, shell script or Python script from the game importer. Windows `.exe` files need Wine installed, and whether a game works depends on Wine and the game. Only run files you trust.

The App Store links to Linux downloads for Chiaki-ng, Spotify, Discord, Steam and VLC. Each app has its own system requirements, login and terms. Sony and the other publishers aren't affiliated with this project.

To open Store apps or host a game inside the console, you'll need X11 or Xwayland, X11 runtime libraries, and a native host build. The host uses `/tmp` by default. If you set `PS5_NATIVE_TMPDIR`, use a filesystem that supports Unix sockets and file permissions.

If you run the app from source and only need the host, use this.

```sh
python3.14 tools/build_linux.py --host-only --compat-only
```

## Build it

Use x86-64 Linux with glibc, Python 3.14 with `venv` and its development headers, a C compiler, binutils and the X11 development headers. Build on a filesystem that lets you run executables and create symlinks. The build sets up its own Python environment and downloads the build dependencies on the first run. You'll need internet access for that.

Start with the compatibility build. It uses the standard nested X11 display and skips the GPU display build.

```sh
mkdir -p .work/tmp .work/cache
TMPDIR="$PWD/.work/tmp" XDG_CACHE_HOME="$PWD/.work/cache" \
  python3.14 tools/build_linux.py --compat-only
./dist/linux/ConsoleUI --windowed
```

Leave out `--compat-only` for the GPU display. That build also needs Meson, Ninja, `patch`, `pkg-config`, and Xorg, Mesa, DRM and related development libraries.

Add `--appimage` to build `dist/linux/ConsoleUI-x86_64.AppImage` alongside `ConsoleUI`. If FUSE isn't available, run `./dist/linux/ConsoleUI-x86_64.AppImage --appimage-extract-and-run --windowed`. The binaries, checksums and build reports go in `dist/linux/`. Keep the generated files out of Git. See [Third-party notices](THIRD_PARTY.md#local-builds) before sharing binaries.

## Saves

By default, the library and profiles go in `games.json` and `data/` beside the source or executable. Store downloads go in `apps/`. Set `PS5_STATE_ROOT` to a writable folder to keep saves elsewhere. If you want downloads in a different place, set `PS5_CONSOLE_ROOT` too.

## Contributing

Keep changes focused on the Linux app. Leave personal saves, downloaded apps, generated builds, game files and publisher artwork out of pull requests. For UI changes, include a screenshot and say what resolution you tried.

```sh
SDL_VIDEODRIVER=dummy SDL_AUDIODRIVER=dummy python -m unittest discover -s tests
python tools/render_preview.py
```

## License

The project code and original icons are Apache 2.0. See [LICENSE](LICENSE), [NOTICE](NOTICE) and [Third-party notices](THIRD_PARTY.md).
