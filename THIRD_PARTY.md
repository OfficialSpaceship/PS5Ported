# Third-party notices

[LICENSE](LICENSE) and [NOTICE](NOTICE) cover the PS5Ported code and original artwork. The components below keep their own terms.

| Component | Source and terms |
| --- | --- |
| Noto Sans 2.015 Regular, Medium, Light and Bold | [The Noto Project](https://github.com/notofonts/latin-greek-cyrillic). [SIL Open Font License 1.1 and copyright](assets/fonts/OFL.txt). The fonts are unmodified. |
| Xephyr 21.1.26 | [Arch Linux package archive](https://archive.archlinux.org/packages/x/xorg-server-xephyr/). [Upstream copyright and license notices](assets/linux/COPYING.Xephyr). The build downloads a pinned package. |
| XLibre Xephyr 25.2.3 | [Upstream source](https://github.com/X11Libre/xserver/tree/xlibre-xserver-25.2.3) and [upstream copyright and license notices](assets/linux/COPYING.Xephyr-gpu). The build applies the PS5Ported changes in [xephyr-gpu.patch](tools/native/xephyr-gpu.patch). |
| pygame-ce | [Source and LGPL 2.1 terms](https://github.com/pygame-community/pygame-ce/blob/main/docs/LGPL.txt). The installed distribution can also include SDL and related libraries under their own terms. |
| NumPy | [Source and BSD 3-Clause terms](https://github.com/numpy/numpy/blob/main/LICENSE.txt). Wheels can include additional libraries and notices. |
| Pillow | [Source and MIT-CMU terms](https://github.com/python-pillow/Pillow/blob/main/LICENSE). Wheels can include additional libraries and notices. |
| Python | [Source and Python Software Foundation license](https://github.com/python/cpython/blob/3.14/LICENSE). The standalone build includes the Python runtime. |
| Cython and PyInstaller | Build tools. [Cython terms](https://github.com/cython/cython/blob/master/LICENSE.txt) and [PyInstaller terms and bootloader exception](https://github.com/pyinstaller/pyinstaller/blob/develop/COPYING.txt). |
| AppImage | The optional AppImage build downloads pinned [appimagetool](https://github.com/AppImage/appimagetool) and [type 2 runtime](https://github.com/AppImage/type2-runtime/tree/fedfad51acc2860b2916a1eef32ba4a500ff31ef). The generated image includes the runtime and its [upstream notice](assets/linux/appimage/LICENSE). The [pinned build recipe](https://github.com/AppImage/type2-runtime/tree/fedfad51acc2860b2916a1eef32ba4a500ff31ef/scripts) uses libfuse 3.15.0 with an upstream AppImage patch and squashfuse 0.5.2, alongside Alpine's musl, zstd, zlib and mimalloc. |

The source repo does not bundle Store downloads, Wine, games, game artwork or platform firmware. Store links and optional Steam artwork lookups point to third-party services. Their downloads, artwork, names and marks remain subject to their owners' terms. The App Store uses original category icons.

## Local builds

Builds collect the notices available from the Python installation and the build wheels in `licenses/`. `BUILD.json` lists those files and any notices the build could not find. `BUNDLE-CONTENTS.json` lists the files in the PyInstaller archive, including the native libraries it picked up from the build machine. The AppImage carries these records and notices in `usr/share/doc/console-ui/`.

These files are a starting point for a release review. Before publishing a binary, check the exact wheel and system libraries, bundled fonts such as pygame's FreeSans fallback, and the libraries linked into the AppImage runtime. Keep the required notices and provide matching source and relinking materials where the terms require them. The project's Apache 2.0 license does not change the terms on those dependencies.
