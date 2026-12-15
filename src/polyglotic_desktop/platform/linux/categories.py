"""Linux app categories and local display names (polyglotic-hq 546, 561).

The sound server's executable name (`application.process.binary`) is
stable across languages. The picker can use a shared label such as
Discord or a Linux-specific one such as Videos for `totem`. All labels
stay on the device, including when usage statistics are enabled (#304).

The executables' names are from knowledge, not each checked on a desktop
(2026-11-20): a wrong one is never matched, so the app is "other" with its
own name. Add apps as testers use them. Games not on the list are told by
where they're installed (Steam's library, Proton and the launchers'
folders), from the process's own executable.
"""

from polyglotic_desktop.ports.capture import CommonApp, SourceCategory

# executable (lower case) -> (category, local label, also on the Windows list)
_KNOWN_APPS: dict[str, tuple[SourceCategory, str, bool]] = {
    # browsers
    "firefox": (SourceCategory.BROWSER, "Firefox", True),
    "firefox-bin": (SourceCategory.BROWSER, "Firefox", True),
    "firefox-esr": (SourceCategory.BROWSER, "Firefox", True),
    "chrome": (SourceCategory.BROWSER, "Google Chrome", True),
    "google-chrome": (SourceCategory.BROWSER, "Google Chrome", True),
    "chromium": (SourceCategory.BROWSER, "Chromium", True),
    "chromium-browser": (SourceCategory.BROWSER, "Chromium", True),
    "msedge": (SourceCategory.BROWSER, "Microsoft Edge", True),
    "brave": (SourceCategory.BROWSER, "Brave", True),
    "opera": (SourceCategory.BROWSER, "Opera", True),
    "vivaldi-bin": (SourceCategory.BROWSER, "Vivaldi", True),
    "librewolf": (SourceCategory.BROWSER, "LibreWolf", True),
    "waterfox": (SourceCategory.BROWSER, "Waterfox", True),
    "zen": (SourceCategory.BROWSER, "Zen Browser", True),
    "zen-bin": (SourceCategory.BROWSER, "Zen Browser", True),
    "epiphany": (SourceCategory.BROWSER, "GNOME Web", False),
    "falkon": (SourceCategory.BROWSER, "Falkon", False),
    # video
    "vlc": (SourceCategory.VIDEO, "VLC", True),
    "mpv": (SourceCategory.VIDEO, "mpv", True),
    "kodi": (SourceCategory.VIDEO, "Kodi", True),
    "kodi.bin": (SourceCategory.VIDEO, "Kodi", True),
    "plex": (SourceCategory.VIDEO, "Plex", True),
    "totem": (SourceCategory.VIDEO, "Videos", False),
    "celluloid": (SourceCategory.VIDEO, "Celluloid", False),
    "haruna": (SourceCategory.VIDEO, "Haruna", False),
    "smplayer": (SourceCategory.VIDEO, "SMPlayer", False),
    "showtime": (SourceCategory.VIDEO, "Showtime", False),
    # calls
    "discord": (SourceCategory.CALL, "Discord", True),
    "zoom": (SourceCategory.CALL, "Zoom", True),
    "slack": (SourceCategory.CALL, "Slack", True),
    "telegram-desktop": (SourceCategory.CALL, "Telegram", True),
    "telegram": (SourceCategory.CALL, "Telegram", True),
    "signal-desktop": (SourceCategory.CALL, "Signal", True),
    "skypeforlinux": (SourceCategory.CALL, "Skype", True),
    "wechat": (SourceCategory.CALL, "WeChat", True),
    "viber": (SourceCategory.CALL, "Viber", True),
    "mumble": (SourceCategory.CALL, "Mumble", True),
    "ts3client_linux_amd64": (SourceCategory.CALL, "TeamSpeak 3", True),
    "teamspeak": (SourceCategory.CALL, "TeamSpeak", True),
    # music
    "spotify": (SourceCategory.MUSIC, "Spotify", True),
    "netease-cloud-music": (SourceCategory.MUSIC, "NetEase Cloud Music", True),
    "qqmusic": (SourceCategory.MUSIC, "QQ Music", True),
    "rhythmbox": (SourceCategory.MUSIC, "Rhythmbox", False),
    "elisa": (SourceCategory.MUSIC, "Elisa", False),
    "strawberry": (SourceCategory.MUSIC, "Strawberry", False),
    "amberol": (SourceCategory.MUSIC, "Amberol", False),
    # games
    "steam": (SourceCategory.GAME, "Steam", True),
    "steamwebhelper": (SourceCategory.GAME, "Steam", True),
}

COMMON_APPS = tuple(
    CommonApp(executable, title)
    for executable, title in (
        # the browsers (as Windows' list: polyglotic-hq 249, F12)
        ("firefox", "Firefox"),
        ("chrome", "Google Chrome"),
        ("chromium", "Chromium"),
        ("brave", "Brave"),
        # the main apps
        ("Discord", "Discord"),
        ("zoom", "Zoom"),
        ("spotify", "Spotify"),
        ("vlc", "VLC"),
        ("mpv", "mpv"),
    )
)
"""Listed in a caption window's settings before they play, in this order,
by the name an app has once it plays (`PlayingApp.name`: its executable's,
as the sound server reports it - Discord's has a capital)."""

_GAME_FOLDERS = (
    "/steamapps/common/",
    "/steam/compatibilitytools.d/",
    "/games/heroic/",
    "/heroic/",
    "/lutris/",
    "/games/",
)


def _key(executable: str | None) -> str:
    return (executable or "").lower()


def category_of(executable: str | None, path: str | None = None) -> SourceCategory:
    """The category of the app whose executable is `executable`, at `path`
    (its full path, from the process) if known."""
    known = _KNOWN_APPS.get(_key(executable))
    if known is not None:
        return known[0]
    if path and any(folder in path.lower() for folder in _GAME_FOLDERS):
        return SourceCategory.GAME
    return SourceCategory.OTHER


def known_name(executable: str | None) -> str | None:
    """The shared label for apps also on the Windows list, otherwise None."""
    known = _KNOWN_APPS.get(_key(executable))
    return known[1] if known is not None and known[2] else None


def shown_name(executable: str | None) -> str | None:
    """The local label, including platform-specific names such as Videos."""
    known = _KNOWN_APPS.get(_key(executable))
    return known[1] if known is not None else None
