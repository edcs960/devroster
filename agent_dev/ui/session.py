"""One browser session for every local screen of this process (audit S-03, S-05).

The screens listen on 127.0.0.1, but any program or any other user on the computer can
connect to a loopback port. Checking ``Host`` and ``Origin`` stops other web sites; it
does not stop a local program that simply sends the right headers. So a request is served
only when it carries this process's session cookie, and the cookie is handed out only
through a one-time launch address that the app itself opens (or prints in its terminal).

- ``launch_url`` is ``/launch?n=<random>&next=<page>#k=<one-time key>``: the key rides in the
  fragment, which no request carries (T-182 D39). ``screen_gate`` answers the requests: the start
  page, the one-time ``POST /launch/redeem`` and the check in front of every handler.
- T-182 D22: a page address (``shared_assets.PAGE_PATHS``) needs the cookie; every other request
  needs the cookie and this tab's key too (``has_tab``). Without either only the listed static
  files (no data), the two launch routes and what the server itself declares open
  (``public_routes``: on the app, Studio and setup servers ``OPEN_GETS`` — ``/api/app/status``,
  then only what a second ``devroster app`` needs to find the running one, and the OAuth
  callback, protected by its own ``state``) are served.

The secret lives in memory and changes with every start. The cookie name carries the
port because browsers do not separate cookies by port: two DevRoster processes on one
computer would otherwise overwrite each other's cookie. For the same reason a server
this process opens for another project (``workspace_sessions``) accepts the cookie the
first one set.

Known limit: because cookies ignore the port, another local user who runs a listener
on 127.0.0.1 and gets this user to open it in the same browser receives the cookie.
"""

from __future__ import annotations

import atexit
import base64
import contextlib
import hashlib
import hmac
import html
import json
import os
import platform
import re
import secrets
import sys
import threading
import time
import webbrowser
from pathlib import Path
from urllib.parse import quote, urlsplit

from agent_dev.adapters import launch_hold
from agent_dev.core import user_places
from agent_dev.core.cli_home import app_home
from agent_dev.core.io import locked
from agent_dev.ui import launch_records
from agent_dev.ui.launch_text import BUSY, NO_KEYS

SECRET = secrets.token_urlsafe(32)
# T-182 D16·D25: each screen tab's key, derived per port from a root made fresh in every process.
# ``POST /launch/redeem`` hands it to the tab (screen_gate); every request but a page address
# must carry it (``has_tab``, PR④b).
TAB_ROOT = secrets.token_bytes(32)
TAB_HEADER = "X-DevRoster-Tab"


def tab_for(port: int) -> str:
    """base64url (no padding) of HMAC-SHA256(TAB_ROOT, "devroster-tab:<port>")."""
    digest = hmac.new(TAB_ROOT, b"devroster-tab:%d" % int(port), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


COOKIE_PREFIX = "devroster_session_"
COOKIE_SECONDS = 30 * 24 * 3600  # Useless anyway once this process (and its secret) ends.
OPEN_GETS = frozenset({"/api/app/status", "/api/integrations/callback"})
TICKET_SECONDS = 600
OPENER_SECONDS = 120
FALLBACK_SECONDS = 8
PRINTED_LOCK_SECONDS = 2  # A start never hangs on another process holding the printed-key lock.
RETRY_SECONDS = 60  # a printed opener file that could not be removed is tried again (T-182 D59)
LAST_SECONDS = 30  # a batch gives out no new key this close to its end: printed, it would not last (④d)
_NEXT = re.compile(r"/(?!/)[A-Za-z0-9._~/?&=%+,:@-]*\Z")

_lock = threading.RLock()  # re-entered: a printed key holds it from its last check to publishing (④d)
# key -> (port of the listener that accepts it, deadline, batch). Keys of one start share a batch:
# once one of them is used, the others stop working (T-182 D42).
_keys: dict[str, tuple[int, float, str]] = {}
# port -> (the key last printed for it when no ticket could be written, when it was issued)
_printed: dict[int, tuple[str, float]] = {}
# port -> when the last memory printed key was issued, also once it was used (④d): a printed ticket
# issued before it stays refused.
_memory_issued: dict[int, float] = {}
# batch -> when its record may go: a batch one key of which was used takes no second one (T-182 ④d).
# Kept until every key of it has expired, also one an older DevRoster gave out a little later.
_used: dict[str, float] = {}
LAUNCH_ROOT: Path | None = None  # tests: the launch-key folder (else ``user_places.launch_root()``)
STDIN_BROWSER: bool | None = None  # tests: whether the default browser takes the address on stdin
_TICKET = re.compile(r"[0-9a-f]{64}\Z")
_OPENER = re.compile(r"open-[0-9a-f]{64}\.html\Z")
_STAGED = re.compile(r"tmp-[0-9a-f]{32}\Z")  # a ticket being written, not yet under its name

# --- keys ---------------------------------------------------------------------------


def _now() -> float:
    return time.time()


def new_batch() -> str:
    """The batch of one opening, with the moment its keys stop working: every key of it, the
    fallback printed a little later included, ends by then (T-182 ④d). The batch itself carries it,
    so a fallback resumed after any cleanup still knows."""
    return f"{secrets.token_hex(8)}-{int(_now()) + TICKET_SECONDS}"


def _open(batch: str, moment: float) -> bool:
    """Whether the batch still gives out keys: not used, and not about to end."""
    until = launch_records.until(batch)
    return batch not in _used and (until is None or moment < until - LAST_SECONDS)


def mint(port: int, *, now: float | None = None, batch: str = "", printed: bool = False) -> str | None:
    """A one-time key the listener on ``port`` of this process accepts at ``/launch`` for ten minutes
    (at most until its batch ends). None once the batch has ended: nothing is given out then."""
    key = secrets.token_urlsafe(32)
    with _lock:
        moment = _now() if now is None else now
        if not _open(batch, moment):
            return None
        if printed:  # One printed key per listener: the one printed before stops working.
            _forget_printed(port)
            _printed[port] = (key, moment)
            _memory_issued[int(port)] = moment
        _keys[key] = (int(port), launch_records.deadline(batch, moment, TICKET_SECONDS), batch or key)
    return key


def _forget_printed(port: int, key: str = "") -> None:
    """The memory printed key of ``port`` (only when it is ``key``, if given) stops working. The
    caller holds ``_lock``."""
    current = _printed.get(port)
    if current is not None and (not key or current[0] == key):
        del _printed[port]
        _keys.pop(current[0], None)


def revoke(key: str) -> None:
    with _lock:
        _keys.pop(key, None)


def launch_dir(create: bool = True) -> Path | None:
    """The account's launch-key folder when it is safe to use; None when it is not (T-182 D14).
    Nothing is written then: the caller opens or prints without a file."""
    root = Path(LAUNCH_ROOT) if LAUNCH_ROOT is not None else user_places.launch_root()
    return root if not user_places.prepare(root, app_home(), create=create) else None


def writable_dir() -> Path | None:
    """The launch-key folder for a new opener file or ticket: none while a run of an older DevRoster
    is alive (T-182 D33). Using, checking and cleaning keys given out before never waits."""
    return None if launch_hold.held() else launch_dir()


def no_keys() -> str:
    """Why no key file could be written: a run of an older DevRoster, or the folder itself."""
    return launch_hold.HELD if launch_hold.held() else NO_KEYS


class Superseded(OSError):
    """A printed key no longer wanted when it was about to be published (T-182 ④c3)."""


def _private_file(path: Path, text: str, *, staged: bool = False, ready=None, first=None, hold=None) -> None:
    """A new file only this user reads. ``staged``: given its name once complete (T-182 D59), after
    ``ready()`` said yes and ``first()`` ran (withdrawing what was printed before), all three while
    ``hold`` is held (④d)."""
    target = path.with_name(f"tmp-{secrets.token_hex(16)}") if staged else path
    descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(text)
        if staged:
            with hold if hold is not None else contextlib.nullcontext():
                if ready is not None and not ready():
                    raise Superseded
                if first is not None:
                    first()
                os.rename(target, path)
    except BaseException:
        _remove(target)  # made here (O_EXCL): a half-written file is never left to read
        raise


def _opener_html(url: str) -> str:
    link = html.escape(url, quote=True)
    return (
        '<!doctype html><html lang="ko"><meta charset="utf-8">'
        f'<meta http-equiv="refresh" content="0;url={link}"><title>DevRoster</title>'
        f'<p><a href="{link}">DevRoster 열기</a></p></html>\n'
    )


def _digest(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def _opener_path(root: Path, key: str) -> Path:
    return root / f"open-{_digest(key)}.html"


def _tickets(root: Path):
    try:
        names = [path for path in root.iterdir() if _TICKET.match(path.name)]
    except OSError:
        return
    for path in names:
        record = launch_records.read(path)
        if record is not None:
            yield path, record


def _remove(*paths: Path) -> None:
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def ticket(port: int, pid: int, *, batch: str = "", printed: bool = False, now: float | None = None,
           opener=None, key: str = "", still=None, keep_newer: bool = False, auto: bool = False) -> str | None:  # fmt: skip
    """A one-time key for the listener on ``port`` of process ``pid`` (another process, or this one
    when the key is printed). Kept as a private file in the account's launch-key folder; the name is
    the key's hash, so the key itself is never stored. None when the folder is not safe to use, or
    once the batch has ended (checked again right before anything is withdrawn or published).
    ``opener`` (printed keys): key -> launch address; its opener file is complete before the ticket
    is, so a key that can be used always has the file that brings the browser (D57). ``still()``
    is asked right before publishing (a fallback whose browser key was used meanwhile publishes
    nothing); ``keep_newer``: nothing when that listener already has a printed ticket (④c3).
    ``auto``: a second start's fallback, which does not make the address the app's own terminal
    printed (Enter) stop working (④d)."""
    root = writable_dir()
    if root is None:
        return None
    key = key or secrets.token_urlsafe(32)
    moment = _now() if now is None else now
    if not _open(batch, moment):
        return None
    record = {"expires": launch_records.deadline(batch, moment, TICKET_SECONDS), "port": int(port), "pid": int(pid), "batch": batch or _digest(key), "printed": printed}
    try:
        if not printed:
            _private_file(root / _digest(key), json.dumps(record), staged=True, ready=lambda: _open(batch, _now()))
            return key

        found: list[Path] = []

        def ready() -> bool:  # under ``_lock``: no use reads or removes a ticket meanwhile (④d)
            found[:] = _printed_files(root, port, pid)  # before the last check: only removals follow
            return (still is None or still()) and _open(batch, _now())

        # One printed key per listener (D42): the one printed before stops working, also when two
        # starts print at the same moment.
        with locked(root / "printed", timeout=PRINTED_LOCK_SECONDS, plain=True):  # held too long: no key
            if keep_newer and _printed_alive(root, port, pid):
                return None
            if opener is not None:  # ready before the one printed before is withdrawn
                _private_file(_opener_path(root, key), _opener_html(opener(key)))

            def withdraw() -> None:  # under ``_lock``
                _drop_printed(root, found)
                if pid == os.getpid():
                    _forget_printed(port)

            try:
                # Which printed address is newer (④d): read under the printed-key lock, which a key
                # kept in memory is issued under too. The ticket is complete before the batch and
                # ``still()`` are asked; from then to its name ``_lock`` keeps any use of the batch out.
                record.update(issued=_now(), auto=auto)
                _private_file(root / _digest(key), json.dumps(record), staged=True, ready=ready, first=withdraw, hold=_lock)
            except OSError:
                _remove(_opener_path(root, key))
                raise
    except (OSError, TimeoutError):
        return None
    return key


def _drop_printed(root: Path, paths: list[Path]) -> None:
    for path in paths:
        path.unlink(missing_ok=True)
        _remove(root / f"open-{path.name}.html")  # its key no longer works either way


def _printed_files(root: Path, port: int, pid: int) -> list[Path]:
    """The printed tickets of the listener on ``port`` of process ``pid``; the caller holds the
    printed-key lock and removes them (``_drop_printed``) after its last check (④d). ``OSError``
    when the folder cannot be listed, or such a ticket or its removal fails (a ticket already gone
    is fine): a new printed key would then not be the only one (D42 ③)."""
    found = []
    for path in [path for path in root.iterdir() if _TICKET.match(path.name)]:
        try:
            text = path.read_text(encoding="utf-8")  # an unreadable ticket may be one of them: raises
        except (FileNotFoundError, UnicodeDecodeError):  # gone, or not a ticket record
            continue
        try:
            old = json.loads(text)
        except ValueError:  # not a ticket record (an older plain-number ticket)
            continue
        if isinstance(old, dict) and old.get("printed") and old.get("port") == port and old.get("pid") == pid:
            found.append(path)
    return found


def _printed_alive(root: Path, port: int, pid: int) -> bool:
    now = time.time()
    return any(record.get("printed") and record["port"] == port and record["pid"] == pid and record["expires"] > now
               for _path, record in _tickets(root))  # fmt: skip


def printed_alive(base: str, pid: int) -> bool:
    """Whether the listener at ``base`` of process ``pid`` has a printed address that still works."""
    root = launch_dir(create=False)
    held = _printed_held(root)  # reading opens the tickets: not while that listener uses one
    if root is None or held is None:
        return False
    with held:
        return _printed_alive(root, port_of(base), pid)


def _printed_held(root: Path | None) -> contextlib.ExitStack | None:
    """The printed-key lock (taken first, ``_lock`` after it); None when it was not had in time or
    could not be taken here at all (the caller then tries nothing and keeps the key: ④d)."""
    stack = contextlib.ExitStack()
    if root is not None:
        try:
            stack.enter_context(locked(root / "printed", timeout=PRINTED_LOCK_SECONDS, plain=True))
        except (OSError, TimeoutError):
            return None
    return stack


def _withdraw_own_printed(port: int, ready=None, issue=None) -> bool:
    """Withdraw what this process printed for ``port`` (the key in memory, the tickets on disk; also
    while an older DevRoster holds new files back). False when the printed-key lock was not taken in
    time. ``ready()`` is asked and ``issue()`` runs under that lock and ``_lock`` (④d)."""
    if ready is None:
        with _lock:
            _forget_printed(port)

    def withdraw(root: Path | None) -> bool:
        with _lock:  # from the check to the issue: no use of the batch comes between
            found = [] if root is None else _printed_files(root, int(port), os.getpid())
            if ready is not None and not ready():
                return False
            _forget_printed(port)
            if root is not None:
                _drop_printed(root, found)
            if issue is not None:
                issue()
        return True

    try:
        root = launch_dir(create=False)
        if root is None:  # nothing there to withdraw, or a folder that cannot be checked now
            try:
                os.lstat(_root())
            except FileNotFoundError:
                return withdraw(None)
            return False
        with locked(root / "printed", timeout=PRINTED_LOCK_SECONDS, plain=True):
            return withdraw(root)
    except (OSError, TimeoutError, ValueError):
        return False


def _in_memory(port: int, batch: str, still=None) -> str | None:
    """A printed key kept in memory, once what was printed before is withdrawn (D42 ③). None when
    that failed, the batch has ended or ``still()`` says no: what was printed before then stays."""
    made: list[str | None] = []
    seen = [0.0]  # the batch is judged once, at the check: the key is issued as of that moment

    def ready() -> bool:
        wanted = still is None or still()
        seen[0] = _now()
        return wanted and _open(batch, seen[0])

    if not _withdraw_own_printed(port, ready, lambda: made.append(mint(port, printed=True, batch=batch, now=seen[0]))):
        return None
    return made[0] if made else None


def forget_printed(port: int) -> None:
    """A listener of this process stops: the key printed for it stops working (T-182 D38). The
    caller prints nothing for it after this. Best effort on disk: a printed-key lock held too long
    leaves the ticket, which names this process (no other listener accepts it) and which the next
    app start removes once it is old (``purge``)."""
    _withdraw_own_printed(port)


def _newer_on_disk(root: Path | None, port: int, issued: float, moment: float) -> bool:
    if root is None:
        return False
    pid = os.getpid()
    return any(record["port"] == port and record["pid"] == pid and launch_records.newer(path.name, record, issued, moment)
               for path, record in _tickets(root))  # fmt: skip


def _took_printed(name: str, record: dict, moment: float) -> None:
    """A printed ticket of this process was used or removed: the memory printed key of its
    listener issued before it stops working too. The caller holds ``_lock``."""
    port = record["port"]
    current = _printed.get(port)
    if record["pid"] == os.getpid() and current is not None and launch_records.newer(name, record, current[1], moment):
        _forget_printed(port)


def _drop_batch(root: Path | None, batch: str, moment: float) -> None:
    """The other keys of the start one key came from stop working, with the files that carry them.
    The caller holds ``_lock``."""
    siblings = [key for key, (_port, _deadline, group) in _keys.items() if group == batch]
    for key in siblings:
        port = _keys.pop(key)[0]
        _forget_printed(port, key)
    if root is None:
        return
    _remove(*(_opener_path(root, key) for key in siblings))
    for path, record in list(_tickets(root)):
        if record["batch"] == batch:
            _remove(path, root / f"open-{path.name}.html")
            _took_printed(path.name, record, moment)


def redeem(key: str, port: int, *, now: float | None = None, pid: int | None = None) -> bool | None:
    """Use up a key at the listener on ``port`` of this process: True exactly once per key, only
    there, and for one key of a batch (④d). All of it happens under the printed-key lock (which any
    process reading the tickets holds: on Windows an open one cannot be removed) and ``_lock``.
    None (not used, try again soon) when that lock could not be had."""
    if not key or len(key) > 200:
        return False
    root = launch_dir(create=False)
    owner = os.getpid() if pid is None else pid
    held = _printed_held(root)
    if held is None:  # another DevRoster is issuing for this folder: the key is kept
        return None
    with held, _lock:
        entry = _keys.get(key)
        printed: tuple[str, dict] | None = None
        issued: float | None = None
        if entry is not None:
            if entry[0] != port:
                return False
            del _keys[key]
            _port, deadline, batch = entry
            current = _printed.get(port)
            if current is not None and current[0] == key:
                del _printed[port]
                issued = current[1]
        else:
            if root is None:
                return False
            path = root / _digest(key)
            record = launch_records.read(path)
            if record is None or record["port"] != port or record["pid"] != owner:
                return False
            try:
                path.unlink()  # Whoever removes the file is the one that used the ticket.
            except OSError:
                return False
            deadline, batch = record["expires"], record["batch"]
            if record.get("printed"):
                printed = (path.name, record)
        if root is not None:
            _remove(_opener_path(root, key))  # The file that brought the browser here.
        moment = _now() if now is None else now
        if printed is not None:
            _took_printed(*printed, moment)  # also when it is refused below: it was the newer one
        if moment >= deadline or batch in _used:
            return False
        if issued is not None and _newer_on_disk(root, port, issued, moment):
            return False  # a printed address came after this one
        if printed is not None and _older_than_memory(*printed):
            return False
        _used[batch] = deadline + TICKET_SECONDS
        _drop_batch(root, batch, moment)
    return True


def _older_than_memory(name: str, record: dict) -> bool:
    """Whether the memory printed key of the ticket's listener came after this printed ticket
    (the caller holds ``_lock``). A ticket from before ④d counts as newer (``launch_records.newer``)."""
    issued, when = _memory_issued.get(record["port"]), launch_records.issued(record)
    if issued is None or when is None or launch_records.automatic(name, record):
        return False
    return record["pid"] == os.getpid() and issued > when


def pending(key: str) -> bool:
    """Whether nobody has used this key yet. A ticket file is only looked at, never opened (asked
    often; on Windows an open ticket could not be used); ``_open`` refuses ended or used batches."""
    with _lock:
        entry = _keys.get(key)
        if entry is not None:
            return _now() < entry[1]  # a used batch's keys left with it (``_drop_batch``)
    root = launch_dir(create=False)
    try:
        return root is not None and (root / _digest(key)).is_file()
    except OSError:
        return False


def purge(now: float | None = None) -> None:
    """Forget keys nobody used in time, and remove their files (a browser that never opened, an
    expired ticket). The running-app records in the same folder stay."""
    now = time.time() if now is None else now
    with _lock:
        for key in [key for key, (_port, deadline, _batch) in _keys.items() if deadline <= now]:
            del _keys[key]
        for port in [port for port, (key, _issued) in _printed.items() if key not in _keys]:
            del _printed[port]
        for batch in [batch for batch, forget in _used.items() if forget <= now]:
            del _used[batch]
        for port in [port for port, issued in _memory_issued.items() if issued + TICKET_SECONDS <= now]:
            del _memory_issued[port]  # every ticket issued before it has ended
    root = launch_dir(create=False)
    if root is None:
        return
    try:
        entries = [path for path in root.iterdir() if _TICKET.match(path.name) or _OPENER.match(path.name) or _STAGED.match(path.name)]
    except OSError:
        return
    for path in entries:
        try:
            if now - path.stat().st_mtime > TICKET_SECONDS:
                path.unlink()
        except OSError:
            pass


# --- addresses ----------------------------------------------------------------------


def safe_next(value: str) -> str:
    """A page of this server to continue to; anything else becomes the start page."""
    return value if isinstance(value, str) and len(value) <= 2000 and _NEXT.match(value) else "/"


def port_of(base: str) -> int:
    return urlsplit(base).port or 80


def launch_url(base: str, path: str = "/", key: str | None = None) -> str:
    """The address that starts a browser session and continues to ``path``. A fresh ``n`` keeps
    any cache from answering it (D37 ②); the key is in the fragment, read by the start script."""
    query = f"n={secrets.token_hex(8)}&next={quote(safe_next(path), safe='')}"
    return f"{base}/launch?{query}#k={key or mint(port_of(base))}"


def proof(secret: str, challenge: str) -> str:
    """What the running app answers to show it is the one its record names (T-182 D21)."""
    return hmac.new(secret.encode("utf-8"), challenge.encode("utf-8"), hashlib.sha256).hexdigest()


def _wsl() -> bool:
    return "microsoft" in platform.uname().release.lower()


def _platform() -> str:
    return sys.platform


def _stdin_browser() -> bool:
    """The default browser is opened by a script on standard input (macOS osascript), so the
    address is on no command line another program could read."""
    if STDIN_BROWSER is not None:
        return STDIN_BROWSER
    kind = getattr(webbrowser, "MacOSXOSAScript", None)
    try:
        return kind is not None and isinstance(webbrowser.get(), kind)
    except webbrowser.Error:
        return False


def _direct_allowed(opener) -> bool:
    """Whether an address that carries a key may be handed to the browser itself (T-182 D35).
    Isolated commands can read other processes' command lines (macOS) or may see them (Linux, a
    second procfs), so only an opener that takes no address argument is used. Windows has no
    isolation to keep the key from."""
    if _wsl():
        return False
    system = _platform()
    if system == "win32":
        return True
    return system == "darwin" and opener is None and _stdin_browser()


def default_opener():
    """The browser the check above saw (macOS: the osascript one), not the next one ``webbrowser``
    would try when that fails, which may take the address as an argument (a console browser)."""
    if _platform() == "darwin" and _stdin_browser():
        try:
            return webbrowser.get().open
        except webbrowser.Error:
            pass
    return webbrowser.open


def _try(opener, target: str) -> bool:
    try:
        return bool(opener(target))
    except Exception:  # noqa: BLE001 - a missing browser must not stop the app
        return False


def open_in_browser(base: str, path: str = "/", *, pid: int | None = None, batch: str = "", opener=None,
                    wait: bool = False, printer=None, requested=None) -> bool:  # fmt: skip
    """Ask the user's browser to open ``path`` of the server at ``base`` with a session.

    ``pid`` is the running app's process when this is a second start: its key goes there as a
    ticket. Without it the key is one this process (which serves ``base``) accepts.

    The launch address is not passed on a command line, where other programs could read it: the
    browser is given a private file that forwards to it. The server removes the file when the key
    is used; an unused file and key are removed shortly after.

    Some browsers cannot read that file (a sandboxed browser package, ``.html`` files opened by an
    editor). When nobody used the key after a few seconds the address itself is opened where that
    puts it on no command line, and ``printer`` is called otherwise (it prints a new key of the
    same batch, or says how to open one). ``wait`` does that before returning, for a process that
    ends right after this call; ``requested`` is called first, once the browser was asked. Returns
    whether opening was requested.
    """
    batch = batch or new_batch()
    root = writable_dir()
    if pid is None:
        key = mint(port_of(base), batch=batch)
    else:
        key = ticket(port_of(base), pid, batch=batch) if root is not None else None
    if key is None:  # the batch has ended, or no ticket for the running app
        return False
    url = launch_url(base, path, key)
    file: Path | None = None
    if root is not None and not _wsl():  # A Windows browser cannot read a file inside the Linux home.
        try:
            file = _opener_path(root, key)
            _private_file(file, _opener_html(url))
        except OSError:
            file = None
    direct = _direct_allowed(opener)
    opener = opener or default_opener()

    def clean():
        if file is not None:
            _remove(file)
        if pid is None:
            revoke(key)

    def follow():
        deadline = time.monotonic() + FALLBACK_SECONDS
        while time.monotonic() < deadline:
            if not pending(key):
                return
            time.sleep(0.1)
        if pid is not None and file is not None:  # This process ends: no file with a key stays behind.
            _remove(file)
        if not (direct and _try(opener, url)) and printer is not None:
            printer(batch, lambda: pending(key))  # (batch, still wanted): see ``ticket``

    if pid is None:  # This process stays: tidy up later, and at the latest when it ends.
        timer = threading.Timer(OPENER_SECONDS, clean)
        timer.daemon = True
        timer.start()
        atexit.register(clean)
    if file is None or not _try(opener, file.as_uri()):  # No file, or nothing here opens one.
        if direct and _try(opener, url):
            if requested is not None:
                requested()
            return True
        if pid is not None and root is not None:  # A ticket nobody will bring: withdrawn now.
            _remove(root / _digest(key), *(() if file is None else (file,)))
        return False
    if requested is not None:
        requested()
    if wait:
        follow()
    else:
        threading.Thread(target=follow, daemon=True).start()
    return True


def on_terminal(stream=None) -> bool:
    """Whether ``stream`` (standard output) is a terminal: only then is a key printed (T-182 D41).
    A file, a pipe or a project log could be read by an isolated command later."""
    stream = sys.stdout if stream is None else stream
    try:
        return bool(stream is not None and stream.isatty())
    except (AttributeError, ValueError, OSError):
        return False


def printed_address(base: str, path: str = "/", *, pid: int | None = None, batch: str = "") -> str | None:
    """A new one-time address to print for the listener at ``base`` (of process ``pid``, else this
    one). The address printed for that listener before stops working (D42). None when no key can
    reach another process."""
    port = port_of(base)
    if pid is None and writable_dir() is None:
        # No new file may be written (an unsafe folder, or a run of an older DevRoster): this
        # process keeps the key in memory, once what it printed before is withdrawn (D42 ③).
        key = _in_memory(port, batch)
        return None if key is None else launch_url(base, path, key)
    key = ticket(port, os.getpid() if pid is None else pid, batch=batch, printed=True)
    # A ticket that could not be written (the printed-key lock held too long, a hold that began
    # just now) is not replaced by a key in memory: the address printed before may still work.
    return None if key is None else launch_url(base, path, key)


def printed_file(base: str, path: str = "/", *, by_address: bool = False, batch: str = "", pid: int | None = None,
                 still=None, keep_newer: bool = False) -> tuple[str | None, str]:  # fmt: skip
    """What a server started on its own prints (T-182 ④c2): the ``file://`` address of an opener
    file, which carries no key, so a terminal handing a clicked link to another command shows none
    (D53). The key address instead on Windows and WSL (D56), when asked (``by_address``) and when no
    file may be written (a key in memory, D55). Returns (text or None, name of the ticket whose
    files the caller removes in time, or ""): a failed attempt may have left its opener file.
    ``pid``: the running app a second start prints for (④c3): never a key in memory for it."""
    port = port_of(base)
    if writable_dir() is None:  # never a ticket from here: the folder may be usable again by now
        key = None if pid is not None else _in_memory(port, batch, still)
        return (None, "") if key is None else (launch_url(base, path, key), "")
    as_file = not by_address and _platform() != "win32" and not _wsl()
    key = secrets.token_urlsafe(32)
    opener = (lambda key: launch_url(base, path, key)) if as_file else None
    target = os.getpid() if pid is None else pid
    # keep_newer is a second start's fallback: it leaves the app's own printed address alone (④d)
    if ticket(port, target, printed=True, opener=opener, key=key, batch=batch, still=still, keep_newer=keep_newer, auto=keep_newer) is None:
        return None, _digest(key) if as_file and pid is None else ""
    return (_opener_path(_root(), key).as_uri() if as_file else launch_url(base, path, key)), _digest(key)


def files_printed() -> bool:
    """Whether a terminal here gets opener files (not the key address, D56)."""
    return _platform() != "win32" and not _wsl() and writable_dir() is not None


def _root() -> Path:
    return Path(LAUNCH_ROOT) if LAUNCH_ROOT is not None else user_places.launch_root()


def drop_pair(name: str) -> bool:
    """Remove a printed ticket and its opener file; True once neither is left."""
    gone = True
    for path in (_root() / name, _root() / f"open-{name}.html"):
        try:
            path.unlink()
        except FileNotFoundError:
            pass
        except OSError:  # a folder that cannot be reached now is not a removal
            gone = False
    return gone


def no_address() -> str:
    return no_keys() if writable_dir() is None else BUSY


# --- cookies (the checks themselves are in screen_gate) ------------------------------


def cookie_name(port: int) -> str:
    return f"{COOKIE_PREFIX}{port}"


def has_tab(handler) -> bool:
    """Whether the request carries the key of the tab this server's port gave out (D16·D22)."""
    given = handler.headers.get(TAB_HEADER, "")
    expected = tab_for(handler.server.server_address[1])
    return hmac.compare_digest(given.encode("utf-8", "replace"), expected.encode("ascii"))


def has_session(handler) -> bool:
    for header in handler.headers.get_all("Cookie") or []:
        for part in header.split(";"):
            name, _, value = part.strip().partition("=")
            if name.startswith(COOKIE_PREFIX) and hmac.compare_digest(
                value.encode("utf-8", "replace"), SECRET.encode("utf-8")
            ):
                return True
    return False
