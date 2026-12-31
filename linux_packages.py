
def arch_package(name, size, digest):
    filename = name + "-3.0.24-4-x86_64.pkg.tar.zst"
    return {"url": f"https://archive.archlinux.org/packages/{name[0]}/{name}/{filename}",
            "filename": filename, "hosts": ("archive.archlinux.org",), "kind": "tar",
            "bytes": size, "sha256": digest}


VLC_COMPONENTS = [arch_package(*entry) for entry in (
    ("libvlc", 720035, "df88c400a4fce978a8252c123c448d72b87892da1555a835dd4334ddaf162a3e"),
    ("vlc-cli", 13488, "e7a2de8fd8374caca8386e9168d55facf5a16f48a3acf999b44fbf118c25b910"),
    ("vlc-gui-qt", 1259341, "6f8321662b89ce2b216b8856a012fcad2db7a5a8a8a60f99ff879c52647875ef"),
    ("vlc-plugins-base", 2130817, "6ca84c1708702c08435566cdc04848c7ad03f626e641f68ff22425ab30bf46b9"),
    ("vlc-plugins-video-output", 167832, "f955c74c7f45fa06efa2b9af443fe7f6fefcde0324f5ee1d120afc8a3df15488"),
    ("vlc-plugin-ffmpeg", 85288, "f9be1c7046278392a14b19e3ba0c3c887eed918aaf2e2e261753ead9b521af32"),
    ("vlc-plugin-pulse", 23370, "f6a32b37df3958fc93f23d70a7f27a089823103ff0202b13b24e44584cff0810"),
    ("vlc-plugin-lua", 314447, "48e3b50f5ce26eb295b2a51c63e703aef77eb0e616709c158a494a0ae7cf50db"),
    ("vlc-plugin-a52dec", 9347, "d8cced248b0012b5222d9a5fc50f3b36ac2c8ec45f14600cbedd1c1699162a1c"),
    ("vlc-plugin-alsa", 18995, "53c011f648cee29e838c5d52bc559432a79b0a11d25303d163c3c0e91410db8f"),
    ("vlc-plugin-archive", 12082, "b3564ac24d50bf7cce9f5871cdb94082cd8baa1b5fe96092e45621c372976a91"),
    ("vlc-plugin-dav1d", 9774, "534e81dbed839ce266552a646831809adf3332f27ebced6f140bfe2bd0ff1eec"),
    ("vlc-plugin-dbus", 39683, "549da2974abf3457e657bd8956704dca08e776ec744b57fc7f2a86db4ad54dd4"),
    ("vlc-plugin-dbus-screensaver", 8731, "780836c9822637d4eb3bb1140458ebe523c5ef54dedc7de8faf36a9cbea146c7"),
    ("vlc-plugin-faad2", 12191, "6cee5601b01cfcf593f1d1fd95017b28652cc7623a9e1068b82d4a2a0d5a9ae4"),
    ("vlc-plugin-flac", 13632, "3f423fe769e6db50c7dbd41e7dbdd95b41610dcead94b84e8fc0e6e0bd85ad50"),
    ("vlc-plugin-gnutls", 14990, "2f7512a23031ea12f5fff33b50422c6ffca30cd8d7b7e4e2d622dec48b5664d8"),
    ("vlc-plugin-inflate", 8371, "ee99584bbdb6163c78ded95a7c520d2085cc593fee6977e4a7a7dbb2791ba073"),
    ("vlc-plugin-journal", 7685, "3746a573750d2db208ae9da3451f2cebf3e04f83fa2221676eb48d9ffad78cc3"),
    ("vlc-plugin-jpeg", 12675, "830f07c3622406deb269ed0bf46fa76aba243b301fc338d06cbbc70ff8c3cb94"),
    ("vlc-plugin-matroska", 217552, "8b5ab0358a638972d233b87d834cf2cd7eafc7dcb4b6cb8aecdc6d3e7be15fbb"),
    ("vlc-plugin-mpg123", 9789, "3e7eb3e4fd61b2ae589d179dc9b5c973ee737277772242c7afacb5f475afaf08"),
    ("vlc-plugin-ogg", 64498, "e217a196ce4164994be9b96e07255b1e9ae27e65460cafe51c68f682bf1e0637"),
    ("vlc-plugin-opus", 16071, "a0b6734c7a0475ad062d28f92c3dd13e7b56860cf86c56f0dcdf78d408f372de"),
    ("vlc-plugin-png", 9982, "8ac0e693b6b49251017117b7f38b9cef90020596ed11e157b15944cd8f19f466"),
    ("vlc-plugin-shout", 10839, "1b53fb9dc34fcd31cab417cc899012893b60f58f72c7f5249d683d08bbd315e3"),
    ("vlc-plugin-speex", 19349, "ec9975db0e09627744411c250c75ae294dbb0117b7bab9aca8cb59a1347274a0"),
    ("vlc-plugin-tag", 41735, "7741db4272d928147345cdb2105fc405f56317a70148e3c711b109ae121e5ae0"),
    ("vlc-plugin-theora", 15234, "f54712515a0981832273cb189f1b4f5378092860252e81ee6622a6538866819b"),
    ("vlc-plugin-twolame", 9861, "a2665f18a143b70fe3fefcf0c6dca7d0fa8f3ce2a28a064a956da1b31da5790b"),
    ("vlc-plugin-vorbis", 16848, "1637fed3548f3266df05858001452548c2e9f52140d32b641a97cc07cba3c6bb"),
    ("vlc-plugin-vpx", 11056, "beed09ac81e8316ab248f4f96ac0354ddf58b5285419622a163b3271d5b871df"),
    ("vlc-plugin-xml", 8393, "78049cb496c0ece137bb3a2cee5127f9dc2c073c783d1fa8c2afbefed36243ae"),
)]
