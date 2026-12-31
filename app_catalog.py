from linux_packages import VLC_COMPONENTS


def _app(identity, title, publisher, category, description, color, icon, url, filename, hosts,
         entry, package_kind, sha256=None, launch_args=()):
    return {"id": identity, "title": title, "publisher": publisher, "category": category,
            "desc": description, "gradient": (color, tuple(round(c * .35) for c in color)),
            "cmd": None, "icon_type": icon, "type": "app", "download_url": url,
            "filename": filename, "hosts": hosts, "entry": entry, "package_kind": package_kind,
            "sha256": sha256, "launch_args": list(launch_args), "platform": "linux"}


APPS = {
    "chiaki": _app("app_chiaki", "Chiaki-ng", "Chiaki-ng contributors", "Remote play",
        "Connect to your PlayStation and keep your next adventure close. Pair your console and start playing.",
        (28, 102, 193), "remoteplay",
        "https://github.com/chiaki-ng/chiaki-ng/releases/download/v1.10.1/chiaki-ng.AppImage_x86_64",
        "chiaki-ng.AppImage", ("github.com", "release-assets.githubusercontent.com", "objects.githubusercontent.com"),
        "chiaki-ng.AppImage", "appimage", "060a39ad0a3ab6948e7ed280e07532ecfc63a9c5fb806cdeaf2a9bf6c73741d6", ("--opengl",)),
    "spotify": _app("app_spotify", "Spotify", "Spotify AB", "Music & podcasts",
        "Find the soundtrack to your next session. Music, playlists and podcasts, all in one place.",
        (26, 119, 71), "spotify",
        "https://repository.spotify.com/pool/non-free/s/spotify-client/spotify-client_1.3.4.258.gc60b10b0946a_amd64.deb",
        "spotify-client.deb", ("repository.spotify.com",), "usr/share/spotify/spotify", "deb",
        "20f327441d11b202c82e65b69ec990ef631eb66605da15f41076c049acb718e4", ("--ozone-platform=x11",)),
    "discord": _app("app_discord", "Discord", "Discord Inc.", "Voice & chat",
        "Keep your community close. Talk, hang out and share your next adventure.",
        (76, 86, 181), "discord", "https://discord.com/api/download?platform=linux&format=tar.gz", "discord.tar.gz",
        ("discord.com", "stable.dl2.discordapp.net", "dl.discordapp.net", "discordapp.com"),
        "Discord/updater_bootstrap", "tar", launch_args=("--ozone-platform=x11", "--disable-gpu")),
    "steam": _app("app_steam", "Steam", "Valve Corporation", "Games & community",
        "Your collection, made for the big screen. Discover your next adventure and find your favourites.",
        (33, 71, 103), "steam", "https://repo.steampowered.com/steam/pool/steam/s/steam/steam-launcher_1.0.0.87_amd64.deb",
        "steam-launcher.deb", ("repo.steampowered.com",), "usr/lib/steam/bin_steam.sh", "deb",
        "765aba9a0ed339a50226ceb614fcc9879a991ba184098bc8de920efb12c714a4", ("-bigpicture",)),
    "vlc": _app("app_vlc", "VLC media player", "VideoLAN", "Media player",
        "Make time for your favourite films and videos. Play your media from your collection.",
        (172, 99, 32), "vlc",
        "https://archive.archlinux.org/packages/v/vlc/vlc-3.0.24-4-x86_64.pkg.tar.zst",
        "vlc-3.0.24-4-x86_64.pkg.tar.zst", ("archive.archlinux.org",), "usr/bin/vlc", "tar",
        "0c6ce96cc11104728d7c462da9f4daddcd003f0353feb9a1fae07c6371bc5541"),
}
APPS["vlc"]["components"] = VLC_COMPONENTS
for key, size in (("chiaki", 162654712), ("spotify", 179241028), ("steam", 20379390), ("vlc", 6708320)):
    APPS[key]["bytes"] = size
APPS["vlc"]["launch_args"] = ["--no-qt-privacy-ask", "--no-metadata-network-access",
                               "--no-one-instance", "--no-qt-system-tray", "--no-qt-video-autoresize"]
STORE_TABS = ["Featured", "Streaming & Apps", "Game Launchers", "Media"]
STORE_CATALOG = {
    "Featured": [APPS[key] for key in ("chiaki", "spotify", "vlc")],
    "Streaming & Apps": [APPS[key] for key in ("chiaki", "spotify", "discord", "vlc")],
    "Game Launchers": [APPS["steam"]],
    "Media": [APPS[key] for key in ("vlc", "spotify")],
}
BY_ID = {item["id"]: item for item in APPS.values()}
LEGACY_STORE_IDS = {"app_remoteplay": "app_chiaki"}
