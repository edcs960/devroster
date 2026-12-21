"""Places of the user's account that do not move with ``HOME`` or the management folder (T-182 D14).

The one-time launch keys of the local screens, and the record a second ``devroster app`` uses to
find the running one, live in one folder per account. Every process computes it the same way:
the app writing a key, the app reading it, and the process that builds an isolation hiding it,
even when their ``HOME`` or ``DEVROSTER_HOME`` differ. So the folder is derived from the account
database's home (POSIX) or ``%APPDATA%`` (Windows), never from the environment of one process.

It sits outside the default management folder, so moving the management folder never copies an
unused key to a place no isolation hides.

Tests change the account home here (``ACCOUNT_HOME``), or with ``DEVROSTER_TEST_ACCOUNT_HOME`` for
a smoke test that starts other processes. Neither is for users.
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path

if sys.platform != "win32":
    import pwd

TEST_HOME = "DEVROSTER_TEST_ACCOUNT_HOME"
ACCOUNT_HOME: Path | None = None  # tests in this process
# Relative to the account home: macOS, then Linux (and WSL).
LAUNCH_PLACES = ("Library/Application Support/DevRosterLaunch", ".local/share/devroster-launch")
WINDOWS_LAUNCH = "DevRosterLaunch"
# Default browser profiles, relative to a home (T-182 D3): their cookies open DevRoster's screens and
# other sites. macOS hides them by path rules, made or not. Linux makes the default and XDG ones of
# the account before an isolation starts and covers them, so a profile made later is hidden too;
# packaged browsers (snap, Flatpak) are hidden when there, never made. A profile elsewhere is a limit.
# Every release channel (beta, dev, canary) too; Firefox 147+ keeps a new profile in ~/.config/mozilla.
EDGE_CHANNELS = ("Microsoft Edge", "Microsoft Edge Beta", "Microsoft Edge Dev", "Microsoft Edge Canary")
BROWSERS_DARWIN = (
    *(f"Library/Application Support/{name}" for name in ("Google", "Chromium", "BraveSoftware", *EDGE_CHANNELS, "Arc", "Firefox")),
    "Library/Safari", "Library/Cookies", "Library/Containers/com.apple.Safari",
)  # fmt: skip
BROWSER_CONFIG = (
    "google-chrome", "google-chrome-beta", "google-chrome-unstable", "google-chrome-canary", "chromium", "BraveSoftware",
    "microsoft-edge", "microsoft-edge-beta", "microsoft-edge-dev", "mozilla",
)  # fmt: skip  # in ~/.config or $XDG_CONFIG_HOME
BROWSERS_LINUX = (*(f".config/{name}" for name in BROWSER_CONFIG), ".mozilla")
BROWSERS_PACKAGED = (
    "snap/chromium", "snap/firefox", "snap/brave", ".var/app/com.google.Chrome", ".var/app/org.chromium.Chromium",
    ".var/app/com.brave.Browser", ".var/app/com.microsoft.Edge", ".var/app/org.mozilla.firefox",
)  # fmt: skip
_REPARSE_POINT = 0x400  # FILE_ATTRIBUTE_REPARSE_POINT: a link or junction on Windows
OVERLAP = "관리 폴더와 겹침"
NOT_FOLDER = "폴더가 아님(링크 등)"
NOT_PRIVATE = "이 사용자만 쓰는 폴더(권한 0700)가 아님"
LINKED = "경로에 링크나 연결 지점이 있음"
MISSING = "없음"
UNREADY = "만들거나 확인할 수 없음(상위 폴더의 종류·권한을 확인)"


def account_home(environ=None) -> Path:
    """The account's own home folder, whatever ``HOME`` this process was given."""
    if ACCOUNT_HOME is not None:
        return Path(ACCOUNT_HOME)
    environ = os.environ if environ is None else environ
    given = environ.get(TEST_HOME)
    if given:
        return Path(given)
    if sys.platform != "win32":
        try:
            return Path(pwd.getpwuid(os.getuid()).pw_dir)
        except KeyError:
            pass
    return Path.home()


def launch_root(environ=None, platform: str | None = None) -> Path:
    """The folder of launch keys and running-app records (made and checked by its users)."""
    environ = os.environ if environ is None else environ
    platform = sys.platform if platform is None else platform
    if platform == "win32":
        overridden = ACCOUNT_HOME is not None or bool(environ.get(TEST_HOME))
        appdata = environ.get("APPDATA")
        base = Path(appdata) if appdata and not overridden else account_home(environ) / "AppData" / "Roaming"
        return base / WINDOWS_LAUNCH
    relative = LAUNCH_PLACES[0] if platform == "darwin" else LAUNCH_PLACES[1]
    return account_home(environ) / relative


def browser_profiles(environ=None, platform: str | None = None) -> tuple:
    """Linux: the default and XDG browser profile folders of the account, made (when missing) and
    covered before every isolated command. Nothing elsewhere: macOS hides them by path rules. A test
    account home (as launch_root does with APPDATA) leaves the process's XDG_CONFIG_HOME out."""
    environ = os.environ if environ is None else environ
    platform = sys.platform if platform is None else platform
    if not platform.startswith("linux"):
        return ()
    home = account_home(environ)
    found = [home / place for place in BROWSERS_LINUX]
    overridden = ACCOUNT_HOME is not None or bool(environ.get(TEST_HOME))  # tests: never the real XDG folder
    xdg = "" if overridden else environ.get("XDG_CONFIG_HOME", "")
    found += [Path(xdg) / name for name in BROWSER_CONFIG] if os.path.isabs(xdg) else []
    return tuple(dict.fromkeys(str(path) for path in found))


def reparse_free(path: Path, lstat=os.lstat) -> bool:
    """No link or junction anywhere on the way to ``path`` (Windows, D27)."""
    for part in (path, *path.parents):
        if getattr(lstat(part), "st_file_attributes", 0) & _REPARSE_POINT:
            return False
    return True


def prepare(root: Path, managed, *, create: bool = True) -> str:
    """Make the launch-key folder (0700) if missing and check it may hold keys; "" when it may,
    else why not (Korean). A real folder of this user only, never a link, and apart from the
    management folder ``managed`` in both directions (that folder can be moved, copying what is in
    it). The app checks this before writing a key and the maker of an isolation before hiding it."""
    root = Path(root)
    managed, real = Path(os.path.realpath(managed)), Path(os.path.realpath(root))
    if real.is_relative_to(managed) or managed.is_relative_to(real):
        return OVERLAP
    try:
        if not os.path.lexists(root):
            if not create:
                return MISSING
            root.parent.mkdir(parents=True, exist_ok=True)
            try:
                os.mkdir(root, 0o700)
            except FileExistsError:  # another process made it just now: checked below
                pass
        info = os.lstat(root)
        if not stat.S_ISDIR(info.st_mode):
            return NOT_FOLDER
        if sys.platform == "win32":
            return "" if reparse_free(root) else LINKED
        return "" if info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700 else NOT_PRIVATE
    except OSError:  # its text is the OS's (English): never shown
        return UNREADY
