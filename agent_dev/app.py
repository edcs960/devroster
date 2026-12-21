"""Desktop launcher: start the local web workspace and open it in the browser.

The packaged app (exe/.app) runs this. All work then happens in the web UI on
127.0.0.1; AI CLIs always use the app-private homes from ``core.cli_home``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import sys
import threading
import urllib.request
from pathlib import Path
from typing import NoReturn

from agent_dev import __version__
from agent_dev.adapters import launch_hold, launchd_watch
from agent_dev.core import cli_korean, ui_ports
from agent_dev.core.cli_home import app_home, apply_to_process
from agent_dev.core.io import locked, replace_file
from agent_dev.domain.errors import DomainError
from agent_dev.storage.process_registry import is_process_alive
from agent_dev.ui import launch_text, session, terminal_reopen

STATE_FILE = "app.json"
DEFAULT_PORT = 8767
OLD_INSTANCE_FILE = "app-instance.json"  # releases before T-182: {port, pid} in the management folder
OLD_APP = (
    "이전 버전 DevRoster가 아직 실행 중입니다. 앱은 그 창의 '앱 종료'로, 터미널에서 따로 띄운 화면 서버"
    "(setup --web·studio·dashboard)는 그 터미널에서 Ctrl+C로 끄세요. 실행 중인 작업도 끝내고 다시 시작해야 새 보호가 적용됩니다."
)
UPGRADED = (
    "업그레이드했다면 이전에 띄운 앱(앱 종료), 터미널에서 띄운 화면 서버(Ctrl+C), 실행 중인 작업을 모두 다시 "
    "시작하세요. 이전 버전을 쓰던 브라우저에서 DevRoster 주소"
    f"(127.0.0.1의 포트 {ui_ports.RANGE})의 사이트 데이터를 지우면 더 안전합니다."
)
# Where AI CLIs usually live; a Finder-launched app only gets /usr/bin:/bin:/usr/sbin:/sbin.
COMMON_BIN_DIRS = ("/opt/homebrew/bin", "/usr/local/bin", "~/.local/bin", "~/.npm-global/bin", "~/.bun/bin")


def instance_path(root: Path) -> Path:
    """The running-app record of this management folder, in the account's launch-key folder."""
    digest = hashlib.sha256(os.path.realpath(app_home()).encode("utf-8")).hexdigest()[:16]
    return root / f"instance-{digest}.json"


def _record(path: Path) -> dict | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(value, dict):
        return None
    port, pid, secret = value.get("port"), value.get("pid"), value.get("secret")
    if type(port) is not int or not 0 < port < 65536 or type(pid) is not int or pid <= 0:
        return None
    return value if isinstance(secret, str) and len(secret) >= 32 else None


def _answer(base: str, secret: str) -> str:
    """"proven" when the listener at ``base`` knows the record's secret, "answered" when a listener
    there does not (another program, or an older release), "" when nothing answered. A live port and
    pid alone do not show it is that app."""
    challenge = secrets.token_urlsafe(24)
    try:
        with urllib.request.urlopen(f"{base}/api/app/status?challenge={challenge}", timeout=1.5) as response:
            status = json.loads(response.read(65536).decode("utf-8"))
    except (OSError, ValueError):
        return ""
    answer = status.get("proof") if isinstance(status, dict) else None
    proven = isinstance(answer, str) and bool(secret) and hmac.compare_digest(answer, session.proof(secret, challenge))
    return "proven" if proven else "answered"


def _proves(base: str, secret: str) -> bool:
    return _answer(base, secret) == "proven"


def _forget(path: Path, seen: dict) -> None:
    """Remove the record only if it is still the one checked (another app may have written its own)."""
    with locked(path, plain=True):
        if _record(path) == seen:
            path.unlink(missing_ok=True)


def find_instance() -> tuple[tuple[str, int] | None, bool]:
    """(address and process of this management folder's app that proved it is the one its record
    names, whether a live listener there failed that proof) (T-182 D21, D33)."""
    root = session.launch_dir(create=False)
    record = _record(instance_path(root)) if root is not None else None
    if root is None or record is None:
        return None, False
    base = f"http://127.0.0.1:{record['port']}"
    answer = _answer(base, record["secret"])
    if answer == "proven":
        return (base, record["pid"]), False
    alive = is_process_alive(record["pid"])
    if not alive:
        try:
            _forget(instance_path(root), record)
        except OSError:
            pass
    return None, alive and answer == "answered"


def running_instance() -> tuple[str, int] | None:
    """Address and process of the DevRoster app of this management folder already running, if it
    proves it is the one its record names (T-182 D21)."""
    return find_instance()[0]


def older_app() -> bool:
    """An app of a release before T-182 still running: its record names a live process whose port
    answers (it serves without the new protection, and its isolated runs do not hide the keys)."""
    try:
        old = json.loads((app_home() / OLD_INSTANCE_FILE).read_text(encoding="utf-8"))
        port, pid = old["port"], old["pid"]
    except (OSError, ValueError, KeyError, TypeError):
        return False
    if type(port) is not int or not 0 < port < 65536 or not is_process_alive(pid):
        return False
    return bool(_answer(f"http://127.0.0.1:{port}", ""))


def _upgrade_marker() -> Path | None:
    root = session.launch_dir()
    return root / f"notice-{__version__}" if root is not None else None


def upgrade_notices(*, unproven: bool = False) -> list[str]:
    """What a start says about an upgrade (D33): once per release whatever is found (until
    upgrade_shown), and each time an older app or run is still alive."""
    lines = []
    marker = _upgrade_marker()
    try:
        if marker is None or not marker.exists():
            lines.append(UPGRADED)
    except OSError:
        lines.append(UPGRADED)
    if unproven or older_app() or launch_hold.held():
        lines.append(OLD_APP)
    return lines


def upgrade_shown() -> None:
    """This release's upgrade notice reached the screens (T-182 D45): later starts leave it out. Not
    called when a start only reopens a running app, whose screens show what that app started with."""
    marker = _upgrade_marker()
    if marker is None:
        return
    try:
        os.close(os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    except OSError:  # already there, or the folder cannot take it: say it again next time
        pass


def record_instance(port: int) -> str:
    """Write this app's record (port, process, a new secret) and return the secret; "" when the
    launch-key folder is not safe to use (a second start then opens a new app)."""
    root = session.launch_dir()
    if root is None:
        return ""
    secret = secrets.token_urlsafe(32)
    path = instance_path(root)
    draft = root / f".{path.name}.{os.getpid()}.draft"
    try:
        with locked(path, plain=True):
            draft.unlink(missing_ok=True)
            descriptor = os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump({"port": port, "pid": os.getpid(), "secret": secret}, stream)
            replace_file(draft, path)  # never seen half written
    except OSError:
        draft.unlink(missing_ok=True)
        return ""
    return secret


def clear_instance(secret: str) -> None:
    root = session.launch_dir(create=False)
    if root is None or not secret:
        return
    path = instance_path(root)
    try:
        record = _record(path)
        if record and record["pid"] == os.getpid() and hmac.compare_digest(record["secret"], secret):
            _forget(path, record)
    except OSError:
        pass


def packaged_path(current: str, shell_path: str | None) -> str:
    """PATH for a packaged app: the login shell's PATH, else the usual CLI folders added."""
    parts = [p for p in (shell_path or "").split(os.pathsep) if p] + current.split(os.pathsep)
    if not shell_path:
        parts += [os.path.expanduser(d) for d in COMMON_BIN_DIRS]
    return os.pathsep.join(dict.fromkeys(p for p in parts if p))


def prepare_packaged_app() -> None:
    """A double-clicked app has no terminal: log to a file and find the user's AI CLIs."""
    if not getattr(sys, "frozen", False):
        return
    if sys.stdout is None or sys.stderr is None:
        logs = app_home() / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        stream = open(logs / "app.log", "a", encoding="utf-8", buffering=1)  # noqa: SIM115 - lives for the process
        sys.stdout = sys.stdout or stream
        sys.stderr = sys.stderr or stream
    if sys.platform == "darwin":
        import subprocess

        shell = os.environ.get("SHELL") or "/bin/zsh"
        try:
            found = subprocess.run(
                [shell, "-l", "-c", 'printf %s "$PATH"'],
                capture_output=True,
                text=True, encoding="utf-8", errors="replace",
                timeout=5,
                check=False,
            ).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            found = ""
        os.environ["PATH"] = packaged_path(os.environ.get("PATH", ""), found or None)


def remembered_root() -> Path | None:
    try:
        value = json.loads((app_home() / STATE_FILE).read_text(encoding="utf-8"))
        root = Path(value["root"]).expanduser()
        return root if root.is_dir() else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def remember_root(root: Path) -> None:
    from agent_dev.adapters.workspace_registry import register_root

    register_root(root, remember=True)


def remember_start(root: Path, given) -> None:
    """Remember a folder given with ``--root``; ``--root ~`` still opens but is not remembered (T-30)."""
    from agent_dev.adapters.project_roots import protected_root_problem
    from agent_dev.adapters.project_setup import ProjectSetup

    # The source folder decides: an external configuration folder lives in the managed folder.
    if given and root.is_dir() and not protected_root_problem(ProjectSetup(root).root):
        remember_root(root)


def resolve_root(root: Path | None) -> Path:
    if root:
        return Path(root).expanduser().resolve()
    remembered = remembered_root()
    if remembered:
        from agent_dev.adapters.workspace_registry import configuration_for
        return configuration_for(remembered)
    # A double-clicked app may start in "/" (macOS) or its install folder.
    return Path.home()


def start_path(root: Path) -> str:
    from agent_dev.ui.studio_server import start_path as page

    return page(root)


def upgrade_state_database(root: Path) -> bool:
    """Migrate an existing workspace database before any page opens it read-only.

    Pages read with read-only connections, which never run migrations, so a workspace created by
    an older release would otherwise keep its old schema until the first write. A newer schema or
    a locked file is left alone here; the pages report those cases themselves.
    """
    from agent_dev.adapters.state.sqlite.database import Database
    from agent_dev.adapters.workspace import configuration_root
    from agent_dev.adapters.workspace_locator import state_db_path

    try:
        path = state_db_path(configuration_root(Path(root)))
        if not path.is_file():
            return False
        Database(path)
        return True
    except Exception:  # noqa: BLE001 - start-up must not fail because of one workspace
        return False


def make_server(root: Path, port: int):
    from agent_dev.ui.studio_server import make_server as studio_server

    upgrade_state_database(root)
    try:
        return studio_server(root, port)
    except OSError as error:
        if not ui_ports.busy(error):
            raise
    return studio_server(root, 0)  # Port busy: a free one of the spare block (no OS text chained)


class Stopping:
    """This process's server stops (T-182 D38): what it printed is withdrawn once, and nothing is
    opened or printed for it after that, also by a fallback that was already on its way. With the
    app's terminal (④c3) the printing side is ``reopener``, which issues under its own lock."""

    def __init__(self, reopener: terminal_reopen.Reopener | None = None):
        self._lock = threading.RLock()  # a failed opening prints from inside the opening
        self._stopped = False
        self.reopener = reopener
        self._wake = threading.Event()

    def unless_stopped(self, action):
        """``action()`` unless stopped (then None). Keep terminal writes out of ``action``: a stuck
        terminal must not hold the stop back."""
        with self._lock:
            return None if self._stopped else action()

    def stop(self, port: int) -> None:
        if self.reopener is not None:
            self.reopener.close()  # no address after this; what it printed is withdrawn
        with self._lock:
            self._stopped = True
            self._wake.set()
            session.forget_printed(port)

    def purge_until_stopped(self) -> None:
        """Expired keys and files of any DevRoster here go within a minute, also those a second
        start printed for this app and left (T-182 ④c3, D62). A daemon thread."""

        def run() -> None:
            while not self._wake.wait(session.RETRY_SECONDS):
                session.purge()

        threading.Thread(target=run, name="devroster-purge", daemon=True).start()


def open_page(base: str, page: str, pid: int | None = None, stopping: Stopping | None = None, since: int = 0) -> None:
    """Ask the browser to open the app; print an address only when that could not be asked, or
    nobody came in time, and only to a terminal (T-182 D41, D42). Nothing once ``stopping`` stopped.
    ``since``: the app's issue count before this opening (④c3): a fallback after Enter is dropped."""
    guard = stopping.unless_stopped if stopping is not None else (lambda action: action())
    if guard(lambda: True):
        _open_page(base, page, pid, guard, None if stopping is None else stopping.reopener, since)


def open_later(base: str, page: str, stopping: Stopping) -> threading.Timer:
    """The first opening of the browser, half a second after the start. A daemon: a line it is
    still writing to a paused terminal must not keep the process alive after the app stopped."""
    since = stopping.reopener.generation if stopping.reopener is not None else 0  # before any Enter
    timer = threading.Timer(0.5, open_page, [base, page], {"stopping": stopping, "since": since})
    timer.daemon = True
    timer.start()
    return timer


def _second_line(base: str, page: str, pid: int | None, *, batch: str = "", still=None, keep_newer: bool = False,
                 by_address: bool = False) -> str | None:  # fmt: skip
    """What a second start prints for the running app (④c3): its opener file's address, else why not."""
    if not session.on_terminal():
        return f"{launch_text.NOT_TERMINAL} {launch_text.APP_BY_HAND}"
    if keep_newer and session.printed_alive(base, os.getpid() if pid is None else pid):
        return launch_text.APP_KEEP  # the running app's terminal may have just printed one (Enter)
    text, _name = session.printed_file(base, page, pid=pid, batch=batch, still=still, keep_newer=keep_newer, by_address=by_address)
    if text is None:
        if keep_newer and session.printed_alive(base, os.getpid() if pid is None else pid):
            return launch_text.APP_KEEP  # one was printed between the check above and the printed-key lock
        return None if still is not None and not still() else session.no_address()
    hint = f" {launch_text.APP_BY_ADDRESS}" if text.startswith("file:") else ""
    return f"직접 열기(Cmd/Ctrl+클릭으로, 한 번만, 10분 안에): {text}{hint}"


def _open_page(base: str, page: str, pid: int | None, guard, reopener=None, since: int = 0) -> None:
    batch = session.new_batch()

    def speak(text: str) -> None:
        if reopener is None:
            terminal_reopen.say(text)
        elif not reopener.closed and reopener.speaker is not None:
            reopener.speaker.speak(text)

    def printer(group: str, still=None) -> None:
        if reopener is not None:  # this app: its own terminal, after an Enter nothing (④c3)
            if session.on_terminal(reopener.stream):
                reopener.issue(batch=group, still=still, unless_after=since)
            else:
                speak(f"{launch_text.NOT_TERMINAL} {launch_text.APP_BY_HAND}")
            return
        line = guard(lambda: _second_line(base, page, pid, batch=group, still=still, keep_newer=True))
        if line:
            terminal_reopen.say(line)  # from the opening's thread: no buffered-writer lock left at exit

    def requested() -> None:
        speak(f"{launch_text.REQUESTED} {launch_text.APP_AGAIN}")

    # A second start ends right after this call, so it waits until the browser has arrived.
    if not session.open_in_browser(base, page, pid=pid, batch=batch, wait=pid is not None, printer=printer, requested=requested):
        speak(launch_text.NOT_REQUESTED)
        printer(batch)


def reopen(base: str, pid: int, page: str, *, no_browser: bool, by_address: bool = False) -> None:
    print(f"이미 실행 중인 DevRoster를 엽니다: {base}", flush=True)
    if session.writable_dir() is None:
        print(session.no_keys(), flush=True)
    elif no_browser:
        print(launch_text.NO_BROWSER, flush=True)
        print(_second_line(base, page, pid, by_address=by_address), flush=True)
    else:
        open_page(base, page, pid)


SERVER_FAILED = ui_ports.START_FAILED
ADDRESS_NEEDS_NO_BROWSER = "--address는 --no-browser와 함께 써야 합니다."


def _stop(message: str) -> NoReturn:
    """One Korean line and exit code 2, no traceback (T-182 D23)."""
    print(message, file=sys.stderr, flush=True)
    raise SystemExit(2)


def argument_parser() -> cli_korean.Parser:
    # The module docstring is for developers; the help shows its own Korean description (T-107).
    parser = cli_korean.Parser(prog="devroster app", description="로컬 웹 작업 공간을 띄우고 브라우저로 엽니다.")
    parser.add_argument("--root", type=Path, help="프로젝트 폴더(기본: 마지막으로 쓴 폴더)")
    parser.add_argument(
        "--port", type=int, default=DEFAULT_PORT, help=f"앱 서버 포트({ui_ports.RANGE} 중, 기본: {DEFAULT_PORT}, 쓰는 중이면 빈 포트)"
    )
    parser.add_argument("--no-browser", action="store_true", help="브라우저를 열지 않고 앱 서버만 띄웁니다")
    parser.add_argument(
        "--address", action="store_true", help="--no-browser와 함께: 열기 파일 대신 키가 든 주소를 출력합니다(열기 파일이 열리지 않을 때)"
    )
    return parser


def main(argv=None) -> None:
    from agent_dev.core.stdio import use_utf8_stdio

    use_utf8_stdio()  # Korean help and status lines on Windows pipes.
    from agent_dev.adapters.workspace_trust import ensure_seeded

    ensure_seeded()  # devroster-app starts here directly; seed before registering --root.
    args = argument_parser().parse_args(argv)
    prepare_packaged_app()  # first: a windowed build's refusal below goes to its log
    if not ui_ports.allowed(args.port):
        _stop(ui_ports.OUT_OF_RANGE)
    if args.address and not args.no_browser:
        _stop(ADDRESS_NEEDS_NO_BROWSER)
    apply_to_process()
    root = resolve_root(args.root)
    remember_start(root, args.root)
    session.purge()
    found, unproven = (None, False) if args.root else find_instance()
    notices = upgrade_notices(unproven=unproven)
    if found:
        for line in notices:
            print(line, flush=True)
        # Opening the app again shows the running one instead of starting a second copy.
        # That one only serves a browser it knows, so hand it a one-time ticket.
        reopen(*found, start_path(root), no_browser=args.no_browser, by_address=args.address)
        return
    try:
        server = make_server(root, args.port)
    except (DomainError, OSError) as error:  # no free screen port (T-182 D2), no socket: no OS text
        for line in notices:
            print(line, flush=True)
        _stop(str(error) if isinstance(error, DomainError) else SERVER_FAILED)
    # From here every line goes through one writer thread (④c3): a terminal that stopped taking
    # output holds back neither the server nor the opening of the browser.
    base = f"http://127.0.0.1:{server.server_port}"
    page = start_path(root)
    speaker = terminal_reopen.Speaker()
    reopener = terminal_reopen.Reopener("DevRoster", base, page, speaker=speaker)
    stopping = Stopping(reopener)
    for line in notices:
        speaker.speak(line)
    server.studio.quit = server.shutdown  # The screen's 앱 종료 stops serve_forever below.
    secret = record_instance(server.server_port)
    server.studio.instance_secret = secret
    server.studio.notices = tuple(notices)  # the screens show them on top too (T-182 D45)
    upgrade_shown()
    try:
        server.studio.setup.features.messenger.autostart()
    except DomainError as error:
        speaker.speak(f"슬랙 리스너를 시작하지 못했습니다: {error}")
    from agent_dev.adapters import price_catalog

    price_catalog.start_auto_refresh()  # Fetches only when the user turned the daily refresh on.
    launchd_watch.serve_handoffs()  # follows short commands' launchd watch, records unwatched time (T-197)
    speaker.speak(f"DevRoster: {base}{page}")
    speaker.speak(f"프로젝트 폴더: {root}")
    speaker.speak("종료: 화면 메뉴의 '앱 종료', 이 창을 닫기, 또는 Ctrl+C")
    if reopener.interactive():
        terminal_reopen.background_reads_fail()  # a signal: only from the main thread
    stopping.purge_until_stopped()
    hints = {"again": launch_text.APP_BY_HAND, "restart": launch_text.APP_BY_HAND}
    if args.no_browser:
        speaker.speak(launch_text.NO_BROWSER)
        threading.Thread(target=reopener.start, kwargs={"by_address": args.address, **hints}, daemon=True).start()
    else:
        open_later(base, page, stopping)  # takes the issue count before Enter is read
        threading.Thread(target=reopener.start, kwargs={"issue": False, **hints}, daemon=True).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        clear_instance(secret)
        stopping.stop(server.server_port)  # T-182 D38: a printed address dies with the app
        server.studio.close()
        server.server_close()


if __name__ == "__main__":
    main()
