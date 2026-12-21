"""What an isolated command may reach outside its files: other programs and system services (T-110).

File rules do not stop a connection to a program already running outside isolation: its socket,
a debugging port on this computer, a signal, a system service that starts or opens things for the
caller. On macOS these rules sit around the file rules of ``gate_sandbox.darwin_profile``:

- folders and sockets are made, removed and moved only where the command may write (so a socket of
  a program outside cannot be moved into reach), with the user's temporary folder as the exception
  Swift and Xcode need;
- connections go only to sockets in the worktree, the project cache and the project's own
  temporary folder (``TMPDIR`` points there), and never to known debugging ports;
- signals reach only processes of the same isolation;
- no Apple Events, opening of applications, launchd jobs, key input, clipboard or mounts;
- no system service that connects, runs or writes for the command outside its isolation (T-196): any XPC
  service looked up by its name, whatever the name (the system WebKit's networking process, or one a
  command builds into an app bundle of its own), background URL sessions, Quick Look's generators and
  preference writes through cfprefsd (``defaults``, the preferences API). This is a list of the ways
  measured, not every service: the rest of the system's named services stay reachable, and the session's
  environment through launchd is already neither read nor changed inside.
  So Playwright's WebKit, whose processes are XPC services, does not run inside;
- nothing about processes outside this isolation beyond their list (``PROCESS_INFO``).

``PROCESS_INFO`` (T-195, measured on macOS 26.6): ``process-info-pidinfo`` is refused for every process
but the command itself and its own isolation. launchd answers ``launchctl print``/``dumpstate`` (which
show the user session's environment, where a user may keep tokens) only to a caller with that right,
so those are refused too (measured through ``launchctl`` and through a re-signed copy of it). With it, and only with it, refusing the
``kern.procargs`` sysctls hides another process's arguments and environment (``KERN_PROCARGS2``);
alone, like ``deny default``, every ``sysctl-read`` or every ``process-info*`` denied, that call stayed
readable (T-134). Refused without the exceptions, ``process-info*`` stops the interpreters themselves.
Another isolation started on its own is not the same sandbox, so it is refused as well. Left open:
the path and arguments of other processes through ``pgrep -lf``/``pkill`` (asked of the sysmond
service, which gives no environment; refusing that service stops both programs altogether), and
``launchctl enable``/``disable`` (a user service's on/off override) — no rule reached it, and refusing
the ``launchctl`` program itself is undone by a re-signed copy; ``launchd_watch`` watches the
overrides around every isolated run and warns (it cannot undo), and the override file it checks
against is unreadable inside (``LAUNCHD_FOLDER``). Changing the session's environment is
refused by launchd. On Linux the command has its own process namespace and a new ``/proc`` (a procfs
the host mounted somewhere else stays as it is).

The project's temporary folder is short (``/private/tmp/drs-<uid>/<key>``) because a socket path is
limited to 104 bytes; DevRoster makes and checks it outside isolation, like the cache folder.
"""

from __future__ import annotations

import errno
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

from agent_dev.adapters.path_overlap import pairs
from agent_dev.adapters.sandbox_env import homes, remove_tree
from agent_dev.adapters.sandbox_paths import too_wide
from agent_dev.core import ui_ports, user_places
from agent_dev.core.cli_home import app_home
from agent_dev.core.io import locked, replace_file
from agent_dev.domain.public_failure import Refusal

TMP_OVERRIDE = "DEVROSTER_SANDBOX_TMP"  # tests and unusual setups: the root of the temporary folders
SYSLOG = "/private/var/run/syslog"
MDNS = "/private/var/run/mDNSResponder"
# Debugging ports that run code for whoever connects: Node inspector, Chrome remote debugging, JDWP,
# debugpy, Delve, Firefox Marionette. Other local servers are a documented limit (U1).
DEBUG_PORTS = (9229, 9222, 5005, 5678, 2345, 2828)
SYSTEM_SERVICES = (
    '(deny mach-lookup (xpc-service-name-prefix ""))',
    '(deny mach-lookup (global-name "com.apple.nsurlsessiond") (global-name "com.apple.nsurlsessiond-launchondemand"))',
    '(deny mach-lookup (global-name-prefix "com.apple.quicklook"))',
    "(deny user-preference-write)",
)
SERVICES = (
    '(deny mach-lookup (global-name "com.apple.pasteboard.1"))',
    '(deny mach-lookup (global-name "com.apple.coreservices.appleevents"))',
    '(deny mach-lookup (global-name "com.apple.lsd.open"))',
    '(deny mach-lookup (global-name "com.apple.lsd.openurl"))',
    '(deny mach-lookup (global-name "com.apple.xpc.smd"))',
    '(deny mach-lookup (global-name-prefix "com.apple.backgroundtaskmanagement"))',
    '(deny mach-lookup (global-name "com.apple.coreservices.sharedfilelistd.xpc"))',
    # Services that connect, run or write for the caller outside the isolation (T-196, measured on macOS 26.6
    # with a trap and a control outside): every XPC service looked up by name, the system's (WebKit's networking
    # process opened any address, past the port rules and a command without the network) and one a command
    # builds into its own app bundle (it connected and wrote a refused file); background URL sessions;
    # Quick Look's generators; and preference writes, which cfprefsd made outside for ``defaults write``.
    *SYSTEM_SERVICES,
)
OPERATIONS = ("(deny appleevent-send)", "(deny lsopen)", "(deny job-creation)", "(deny hid-control)",
              "(deny file-mount)", "(deny file-unmount)", "(deny mach-priv-task-port)")  # fmt: skip
# Packet capture devices: where they are open to the user (Wireshark's ChmodBPF) a command could read or
# inject this computer's loopback traffic without connecting to anything (T-182 D1). Every macOS profile.
BPF = '(deny file-read* file-write* file-ioctl (regex #"^/dev/bpf"))'
# Other processes: their path, files and launchd's view of the session (pidinfo), and their arguments and
# environment (the procargs sysctls, which hold only together with the first). Every macOS profile (T-195).
PROCESS_INFO = ("(deny process-info-pidinfo (require-all (require-not (target self)) (require-not (target same-sandbox))))",
                '(deny sysctl-read (sysctl-name-prefix "kern.procargs"))')  # fmt: skip
# Files and sockets of programs on this computer that let whoever reads or reaches them run code
# there: daemon registries, notebook kernels, browser debugging ports, credential helpers (both OS).
KEY_PLACES = (
    ".gradle/daemon", "Library/Jupyter/runtime", ".local/share/jupyter/runtime",
    "Library/Application Support/Google/Chrome/DevToolsActivePort",
    "Library/Application Support/Chromium/DevToolsActivePort",
    ".config/google-chrome/DevToolsActivePort", ".config/chromium/DevToolsActivePort",
    ".1password", ".cache/git/credential", ".git-credential-cache", ".emacs.d/server", ".config/emacs/server",
    *user_places.LAUNCH_PLACES,  # one-time keys of DevRoster's own screens (T-182)
    *user_places.BROWSERS_DARWIN, *user_places.BROWSERS_LINUX, *user_places.BROWSERS_PACKAGED,  # their cookies (T-182 D3)
)  # fmt: skip
# Linux system sockets hidden from every isolated command (like Docker's): containers, virtual
# machines, snaps, terminal sessions and the system bus (power, mounts, network settings).
LINUX_SOCKETS = (
    "/var/snap/lxd/common/lxd/unix.socket", "/var/lib/lxd/unix.socket", "/var/lib/incus/unix.socket",
    "/run/incus/unix.socket", "/var/run/libvirt/libvirt-sock", "/run/snapd.socket", "/run/podman/podman.sock",
    "/run/containerd/containerd.sock", "/run/dbus/system_bus_socket", "/var/run/dbus/system_bus_socket",
)  # fmt: skip
LINUX_FOLDERS = ("/run/screen",)
# launchd's on/off overrides of this user's services (T-197, macOS): read by DevRoster's watch outside
# the isolation, never inside — the names it holds would let code there aim forged lines at the
# watch or tell whether a change was seen. Measured readable inside before; its size still shows.
LAUNCHD_FOLDER = "/private/var/db/com.apple.xpc.launchd"
SIGNALS = ("(deny signal)", "(allow signal (target same-sandbox))", "(allow signal (signal-number 0))")


_USER_TMP: dict = {}
USER_TMP_RETRY = 30.0  # seconds before asking getconf again after it failed (T-111)
# The only shape a user temporary folder may take when it is read from TMPDIR instead of getconf.
USER_TMP_SHAPE = re.compile(r"/private/var/folders/[A-Za-z0-9_+-]{2}/[A-Za-z0-9_+-]+/T")


def user_tmp(*, clock=time.monotonic, environ=None) -> str:
    """The folder holding this user's temporary folders (``/private/var/folders/<a>/<b>``), or ""
    when it is not known. A found value is kept; a failure is asked again after USER_TMP_RETRY.
    When getconf fails, TMPDIR is used only if it is exactly such a folder of this user (0700, no
    link but /var's own): never a guess that would open a wider place (TMPDIR=/tmp)."""
    if sys.platform != "darwin":
        return ""
    if _USER_TMP.get("value"):
        return _USER_TMP["value"]
    if clock() - _USER_TMP.get("failed", -USER_TMP_RETRY) < USER_TMP_RETRY:
        return ""
    value = _getconf() or _from_tmpdir(os.environ if environ is None else environ)
    if value:
        _USER_TMP["value"] = value
    else:
        _USER_TMP["failed"] = clock()
    return value


def _getconf() -> str:
    try:
        done = subprocess.run(["/usr/bin/getconf", "DARWIN_USER_TEMP_DIR"], capture_output=True, text=True,
                              encoding="utf-8", timeout=5, check=False, env={"PATH": "/usr/bin:/bin"})  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return ""
    value = done.stdout.strip().rstrip("/")
    return os.path.realpath(os.path.dirname(value)) if done.returncode == 0 and value else ""


def _from_tmpdir(environ) -> str:
    given = (environ.get("TMPDIR") or "").rstrip("/")
    if not given or not os.path.isabs(given):
        return ""
    real = os.path.realpath(given)
    if given not in (real, real.removeprefix("/private")) or not USER_TMP_SHAPE.fullmatch(real):
        return ""
    try:
        info = os.lstat(real)
    except OSError:
        return ""
    getuid = getattr(os, "getuid", None)
    if not stat.S_ISDIR(info.st_mode) or getuid is None or info.st_uid != getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        return ""
    return os.path.dirname(real)


def tmp_root(environ=None) -> str:
    """The folder holding each project's temporary folder (macOS only; "" elsewhere)."""
    environ = os.environ if environ is None else environ
    getuid = getattr(os, "getuid", None)
    if sys.platform != "darwin" or getuid is None:
        return ""  # Linux has its own /tmp in the sandbox (linux_args)
    if environ.get(TMP_OVERRIDE):
        return os.path.realpath(environ[TMP_OVERRIDE])
    return f"/private/tmp/drs-{getuid()}"


# ---- the project's temporary folder -----------------------------------------------------------


TMP_LOCK_WAIT = 30.0


def prepare_tmp(root: str, folder: str, state: Path) -> str:
    """Make ``root`` and ``folder`` (0700, this user's, no link) if missing and check them; the
    folder's inode is kept in ``state`` (outside isolation) so a replaced one is refused. Returns
    why not ("" when it may be used). A folder the system cleaned away is made again. One at a
    time per project (T-111): two commands starting together, or a clear, never see each other's
    half-made folder or record."""
    try:
        state.parent.mkdir(parents=True, exist_ok=True)
        with locked(state, timeout=TMP_LOCK_WAIT):
            return _prepare_tmp(root, folder, state)
    except TimeoutError:
        return "임시 폴더를 준비하지 못함: 다른 실행이 준비하는 중"
    except OSError as exc:
        return f"임시 폴더를 준비하지 못함: {exc.strerror or exc}"


def clear_tmp(folder: str, state: Path) -> None:
    """Remove the project's temporary folder and its record under the same lock (OSError if it is
    not a real folder: never followed)."""
    state.parent.mkdir(parents=True, exist_ok=True)
    with locked(state, timeout=TMP_LOCK_WAIT):
        if os.path.lexists(folder):
            if os.path.islink(folder) or not os.path.isdir(folder):
                raise Refusal("프로젝트 임시 폴더가 폴더가 아닙니다(링크 등). 직접 확인하세요: " + folder)
            remove_tree(folder)
        state.unlink(missing_ok=True)


def prepare_root(root: str) -> str:
    """Make ``root`` (0700) if missing and check it is this user's folder, 0700, not a link; why
    not ("" when it may be used). Shared by the projects' and the capture's temporary folders."""
    try:
        return _made_mine(root)
    except OSError as exc:
        return f"임시 폴더를 준비하지 못함: {exc.strerror or exc}"


def _made_mine(path: str) -> str:
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    info = os.lstat(path)
    getuid = getattr(os, "getuid", None)
    if not stat.S_ISDIR(info.st_mode) or (getuid is not None and info.st_uid != getuid()):
        return f"임시 폴더가 처음 만든 상태와 다름: {path}"
    if stat.S_IMODE(info.st_mode) != 0o700:
        return f"임시 폴더 권한이 다름: {path}"
    return ""


def _prepare_tmp(root: str, folder: str, state: Path) -> str:
    try:
        for path in (root, folder):
            if why := _made_mine(path):
                return why
        inode = os.lstat(folder).st_ino
        try:
            known = json.loads(state.read_text(encoding="utf-8")).get("inode")
        except (OSError, ValueError, AttributeError):
            known = None
        if known != inode:
            if known is not None and _recently_made(folder):
                return f"임시 폴더가 처음 만든 상태와 다름: {folder}"
            draft = state.with_name(f"{state.name}.{os.getpid()}.draft")
            draft.write_text(json.dumps({"inode": inode}), encoding="utf-8")
            replace_file(draft, state)  # never seen half written
    except OSError as exc:
        return f"임시 폴더를 준비하지 못함: {exc.strerror or exc}"
    return ""


def _recently_made(folder: str) -> bool:
    """A folder that is not the one recorded: made again by DevRoster just now (the old one was
    cleaned away) has nothing in it yet; anything else was put there by someone."""
    try:
        return bool(os.listdir(folder))
    except OSError:
        return True


def darwin_env(folder: str, env, keep=()) -> dict:
    """Variables pointing temporary files at the project's own folder (macOS, the folder known). A
    project's own TMPDIR inside what it may write (its worktree) is kept."""
    if not folder or any(ch.isspace() or ch in "'\"" for ch in folder):
        return {}
    values = {"MAC_CHROMIUM_TMPDIR": folder}
    own = env.get("TMPDIR")
    if not (own and any(Path(os.path.realpath(own)).is_relative_to(k) for k in keep if k)):
        values.update(TMPDIR=folder, TMP=folder, TEMP=folder)
    option = f"-Djava.io.tmpdir={folder}"  # Java ignores TMPDIR
    values["JAVA_TOOL_OPTIONS"] = f"{env['JAVA_TOOL_OPTIONS']} {option}" if env.get("JAVA_TOOL_OPTIONS") else option
    return values


def linux_tmp_env(env, keep=(), platform=None) -> dict:
    """Linux: TEMP and TMP pointing where the command may not write (a temporary folder in the home not
    opened again, T-198) point at its own /tmp, as TMPDIR does (``linux_args``). A relative value is the
    child's own (its working folder): kept as given."""
    if not (platform or sys.platform).startswith("linux"):
        return {}
    return {name: "/tmp" for name in ("TEMP", "TMP")
            if (value := env.get(name)) and os.path.isabs(value) and not any(Path(os.path.realpath(value)).is_relative_to(k) for k in keep if k)}  # fmt: skip


# ---- macOS rules ------------------------------------------------------------------------------


def darwin_head(spec, group, opened) -> list:
    """Right after ``(allow default)``: folders and sockets only where the command writes. These are
    ``file-write*`` rules so the later ones (protection, opening again, fixing) keep working: a rule
    naming one operation would win over them whatever the order (measured, T-110 N1)."""
    lines = []
    if not spec.read_only and opened:
        lines.append("(deny file-write* (vnode-type DIRECTORY))")
        if spec.user_tmp:
            lines.append(f"(allow file-write* (require-all (vnode-type DIRECTORY) {group('UT', (spec.user_tmp,))}))")
    lines.append("(deny file-write* (vnode-type SOCKET))")
    return lines


# A folder kept where it is (the worktree, the cache, temporary folders and the folders above
# protected paths) may not be renamed, removed, replaced by a link, mounted on or have its owner,
# mode, ACL (checked apart from the mode), flags or extended attributes changed. ``file-write-data`` stays allowed: on a folder it only answers "may I write
# here?" (``access(W_OK)``), which Java's ``File.canWrite`` and so Gradle 9 ask of the project
# folder; denying it stopped every Gradle build inside the isolation (T-119, measured on macOS 26).
PIN_OPS = ("file-write-acl file-write-create file-write-flags file-write-mode file-write-mount "
           "file-write-owner file-write-setugid file-write-times file-write-unlink file-write-unmount "
           "file-write-xattr")  # fmt: skip — every file-write-* operation but file-write-data


# A JVM's attach rendezvous in a user temporary folder (HotSpot's .java_pid<n> socket and the
# .attach_pid<n> file, OpenJ9's .com_ibm_tools_attach folder): nothing of these names is made there
# from inside, not even a link, so no JVM outside is posed as or held up (T-120). Every user's
# folder, whether this user's is known or not (SBPL regex: plain groups only).
JVM_ATTACH = r"^/private/var/folders/[^/]+/[^/]+/T/\.(java_pid|attach_pid|com_ibm_tools_attach)"


# Chrome keeps hard links of its own program in the user's X folder while it runs, and leaves them there
# when it is killed: written through one, the program in /Applications would change (T-206, measured).
# Nothing is written there, by any name of the folder, known or not; Chrome runs without its clone.
CLONES = r"^/private/var/folders/[^/]+/[^/]+/X(/|$)"


def darwin_before_reopen(spec, group) -> list:
    """Other projects' temporary folders, and the user's temporary folders themselves, kept as they are."""
    lines = []
    if spec.read_only:
        return lines
    own = (f"^{re.escape(spec.user_tmp)}/T/\\.(java_pid|attach_pid|com_ibm_tools_attach)",) if spec.user_tmp else ()
    lines.append(f"(deny file-write* (regex {group('JVM', (JVM_ATTACH, *own), 'param-only')}))")
    if spec.tmp_root:
        lines.append(f"(deny file-read-data file-write* {group('DRS', (spec.tmp_root,))})")
        lines.append(f"(allow file-read-data {group('DRL', (spec.tmp_root,), 'literal')})")
    if spec.user_tmp:
        roots = tuple(os.path.join(spec.user_tmp, name) for name in ("T", "C", "0", "X"))
        lines.append(f"(deny {PIN_OPS} {group('UTR', roots, 'literal')})")
    return lines


CACHE_OPS = "process-exec file-map-executable file-read-xattr"


def reopened_runs(spec) -> tuple:
    """What this task opens again for running under the cache root: its cache, and its worktree,
    reopened and temporary folders inside the root, never the root itself (T-149). Found as the
    judgement allows them (T-198 PR③a): case folded on macOS, the folder itself under another name."""
    if spec.read_only:
        return ()
    root, known = spec.cache_root, {}
    inside = [o for o, _r in pairs([o for o in (*spec.writable, *spec.reopen, spec.tmp) if o], [root], known)] if root else []
    same = {o for _r, o in pairs([root], inside, known)}
    return tuple(dict.fromkeys(o for o in (spec.cache, *inside) if o and o not in same))



def outside_rules(tcp, udp) -> list:
    """Refusals for the ports in use before the command started (T-183): reaching them and binding
    them (a wildcard listener outside would otherwise lose its 127.0.0.1 traffic to a command binding
    that address with SO_REUSEADDR, measured). TCP and UDP apart: the port spaces are separate, so a
    command's own TCP server on a number an outside UDP socket holds still works (measured)."""
    rules = []
    for kind, ports in (("tcp", tcp), ("udp", udp)):
        if ports:
            rules.append("(deny network-outbound " + " ".join(f'(remote {kind} "*:{p}")' for p in ports) + ")")
            rules.append("(deny network-bind " + " ".join(f'(local {kind} "*:{p}")' for p in ports) + ")")
    return rules


def allow_rules(ports) -> list:
    """The local TCP ports this command was approved to reach (T-199): after the refusals of the ports in
    use (a later rule wins), before the debugging and screen ports (which still win). ``localhost`` only,
    never ``*:P`` (another host's port); reaching only: binding stays refused (measured)."""
    return ["(allow network-outbound " + " ".join(f'(remote tcp "localhost:{p}")' for p in ports) + ")"] if ports else []


def darwin_tail(spec, group, outside=((), ())) -> list:
    """After the file rules: signals, services, mounts, sockets and the network. ``outside``: the
    (TCP, UDP) ports in use before a command without the network starts, or ``None`` when they could
    not be read (then no local address either, T-183)."""
    # No JVM attach socket in the user's temporary folder, made or reached (T-120): its name cannot
    # tell this command's JVM from one outside, so allowing it let a command load an agent into a JVM
    # running outside the isolation (measured). Java agents are given with -javaagent instead.
    lines = [*SIGNALS, *OPERATIONS[:4], *SERVICES, *OPERATIONS[4:]]
    if not spec.read_only:  # after every write opened again, one opened by its operation's name too (T-159)
        own = (f"^{re.escape(spec.user_tmp)}/X(/|$)",) if spec.user_tmp else ()
        lines.append(f"(deny file-write* file-write-data (regex {group('CLONES', (CLONES, *own), 'param-only')}))")
    # Other projects' caches: their contents are denied with the file rules, but running or mapping a
    # file is its own operation (a dylib loaded from there could read it), and so are extended
    # attributes. What this task opens under the root (its cache; a worktree there when the root is
    # set above it) is opened again for them (T-138, T-149).
    if spec.cache_root:
        lines.append(f"(deny {CACHE_OPS} {group('XR', (spec.cache_root,))})")
        mine = reopened_runs(spec)
        lines += [f"(allow {CACHE_OPS} {group('XC', mine)})"] if mine and not spec.read_only else []
    lines.append("(deny network-outbound (remote unix-socket))")
    if not spec.read_only:
        reach = (*spec.writable, *((spec.cache,) if spec.cache else ()), *((spec.tmp,) if spec.tmp else ()))
        for path in reach:
            lines.append(f"(allow network-outbound (remote unix-socket {group('US', (path,))}))")
        lines.append(f'(allow network-outbound (remote unix-socket (path-literal "{SYSLOG}")))')
    if spec.network and not spec.read_only:
        lines.append(f'(allow network-outbound (remote unix-socket (path-literal "{MDNS}")))')
    if not spec.network:
        lines.append("(deny network-outbound (remote ip))")
        # A read-only scanner or an MCP server (it talks over its pipes, T-125) reaches no local server either (DevRoster's UI)
        if not (spec.read_only or spec.cache_only):
            if outside is None:  # the ports in use unknown: none of them taken over by a bind either (T-183)
                lines.append('(deny network-bind (local ip "*:*"))')
            else:
                lines.append('(allow network-outbound (remote ip "localhost:*"))')
                lines += outside_rules(*outside)  # but no server that was there before it started (T-183)
            lines += allow_rules(getattr(spec, "local_ports", ()))  # T-199: but the ports approved for this command
    if spec.cache_only:  # an MCP server serves its pipes, never a port
        lines.append("(deny network-inbound)")
    # By any address (127.0.0.1, 0.0.0.0, ::1, ::ffff:127.0.0.1, localhost: measured) and after the localhost
    # allow above: the debugging ports, and DevRoster's screen ports, which are not opened inside either, so
    # isolated code cannot take one before a screen does (T-182 D1).
    screens = screen_ports(spec)
    lines += [f'(deny network-outbound (remote ip "*:{port}"))' for port in (*DEBUG_PORTS, *screens)]
    lines += [f'(deny network-bind (local ip "*:{port}"))' for port in screens]
    # T-199 D15: the ports this task approved for reaching are never served from inside, network or not (a
    # command, AI CLI or preview taking one would receive what was meant for the real server, measured).
    bind_refused = getattr(spec, "bind_refused", ())
    lines += ["(deny network-bind " + " ".join(f'(local tcp "*:{p}")' for p in bind_refused) + ")"] if bind_refused else []
    lines.append(BPF)
    lines += PROCESS_INFO
    return lines


def screen_ports(spec) -> tuple:
    """The screen ports a profile refuses: the fixed range always, and the test ports the Spec carried."""
    return tuple(dict.fromkeys((*ui_ports.LEGACY, *ui_ports.BLOCK, *getattr(spec, "ui_ports", ()))))


def ui_ports_from_json(given) -> tuple:
    """A Spec's screen ports read back from JSON: this process's range always, and the valid ports given."""
    extra = given if isinstance(given, (list, tuple)) else ()
    return tuple(dict.fromkeys((*ui_ports.reserved(), *(p for p in extra if type(p) is int and 0 < p < 65536))))


def key_places(home, user_folder: str = "") -> list:
    """Where the files and sockets of KEY_PLACES are for this user (read and written by nobody inside):
    under the home Python sees and the account's own, plus the launch-key folder of DevRoster's
    screens wherever the account keeps it (T-182 D14: the same for every process of the account)."""
    every = (*homes(Path(home)), os.path.realpath(user_places.account_home()))  # the account's, as DevRoster finds it
    places = [os.path.join(each, place) for each in dict.fromkeys(every) for place in KEY_PLACES]
    places.append(str(user_places.launch_root()))
    places += launchd_places()
    if user_folder:  # the Gemini IDE companion's token
        places.append(os.path.join(user_folder, "T", "gemini", "ide"))
    return list(dict.fromkeys(places))


def launchd_places() -> list[str]:
    """This user's launchd override file (macOS): the contents stay unread inside (T-197)."""
    if sys.platform != "darwin":
        return []
    return [f"{LAUNCHD_FOLDER}/disabled.{os.getuid()}.plist"]


# ---- folders hidden whether or not they exist (T-182 D31) ---------------------------------------


def guard_places(platform: str | None = None) -> tuple:
    """What every isolated command must have hidden: the account's launch-key folder, and on Linux
    its default browser profile folders (D3). None on Windows, which has no isolation."""
    return () if os.name == "nt" else (str(user_places.launch_root()), *user_places.browser_profiles(platform=platform))


LAUNCH_NAMES = {Path(place).name for place in user_places.LAUNCH_PLACES}
NOT_OWN = "이 사용자의 폴더가 아님"
TOO_WIDE = "가리키는 곳이 너무 넓음(최상위 폴더나 홈을 담음)"


def ready(place, managed) -> str:
    """The launch-key folder strictly (D14); a browser profile folder as prepare_profile does (D3)."""
    return user_places.prepare(Path(place), managed) if Path(place).name in LAUNCH_NAMES else prepare_profile(place)


def prepare_profile(place, *, lstat=os.lstat) -> str:
    """D3: a browser profile folder covered in every isolation. Missing, it is made (0700) where its
    links lead (a ~/.config kept in a dotfiles folder); there, it is only checked to be a folder of
    this user, its mode left as it is. Another user's, or a link reaching too wide: not ready."""
    if os.name == "nt":  # never guarded there (guard_places is empty)
        return ""
    try:
        real = Path(os.path.realpath(place))
        keep = (os.path.realpath(user_places.account_home()),)
        if too_wide(real, keep):  # a link to /, a top folder or the home itself
            return TOO_WIDE
        if not os.path.lexists(real):
            real.parent.mkdir(parents=True, exist_ok=True)  # a ~/.config not made yet
            if lstat(real.parent).st_uid != os.getuid():
                return NOT_OWN
            try:
                os.mkdir(real, 0o700)
            except FileExistsError:  # made just now by another process: checked below
                pass
        info = lstat(real)
        if not stat.S_ISDIR(info.st_mode):
            return user_places.NOT_FOLDER
        return "" if info.st_uid == os.getuid() else NOT_OWN
    except OSError:  # its text is the OS's (English): never shown
        return user_places.UNREADY


def with_real(places) -> tuple:
    """The places by their real paths: bwrap cannot mount through a link, and a link on the way
    (a ~/.config kept elsewhere) leads to the same covered folder inside."""
    return tuple(dict.fromkeys(os.path.realpath(place) for place in places))


def required_now(managed=None) -> str:
    """At an entry point outside a wrap (an AI CLI's decision, a scanner's own checks): the folders
    made and checked strictly, never passed by an outer hiding (D31 ④ ⓐ)."""
    return prepare_guards(guard_places(), app_home() if managed is None else managed)


def prepare_guards(places, managed) -> str:
    """Made and checked when the isolation is built (never passed by an outer isolation's hiding):
    "" when every place is ready, else why not."""
    for place in places:
        why = ready(place, managed)
        if why:
            return f"{place}: {why}"
    return ""


def ensure_guards(given, managed=None) -> tuple:
    """(places, why not): right before a command starts, the places the spec carried and the ones
    computed in this process, each made again if it is gone. One an outer DevRoster isolation
    already hides passes (a check run by an isolated AI CLI): it is hidden again anyway."""
    managed = app_home() if managed is None else managed
    places = tuple(dict.fromkeys((*given, *guard_places())))
    for place in places:
        why = "" if hidden_by_outer(place) else ready(place, managed)
        if why:
            return places, f"{place}: {why}"
    return with_real(places), ""


def hidden_by_outer(place: str, *, mountinfo: str = "/proc/self/mountinfo", lstat=os.lstat, platform: str = sys.platform) -> bool:
    """macOS: reading it is denied (a path rule). Linux: an empty tmpfs mounted right there."""
    if platform == "darwin":
        try:
            lstat(place)
        except PermissionError as exc:  # a sandbox rule says EPERM; a plain permission denial is EACCES
            return exc.errno == errno.EPERM
        except OSError:
            return False
        return False
    if not platform.startswith("linux"):
        return False
    try:
        with open(mountinfo, encoding="utf-8") as stream:
            lines = stream.read().splitlines()
        real = os.path.realpath(place)  # mountinfo names the real path
        mounted = any(_tmpfs_at(line, real) for line in lines)
        return mounted and not os.listdir(place)
    except OSError:
        return False


def _tmpfs_at(line: str, place: str) -> bool:
    left, _, right = line.partition(" - ")
    fields = left.split()
    if len(fields) < 5 or not right:
        return False
    point = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), fields[4])
    return point == place and right.split()[0] == "tmpfs"


def executable(command, env, cwd) -> str:
    """The program found before wrapping, so a missing one stays the usual exit 127."""
    first = command[0]
    if os.sep in first or (os.altsep and os.altsep in first):
        path = Path(first) if os.path.isabs(first) else Path(cwd) / first
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
        raise FileNotFoundError(first)
    found = shutil.which(first, path=(env or {}).get("PATH"))
    if not found:
        raise FileNotFoundError(first)
    return found


def probe(argv, timeout: float = 5) -> str | None:
    """None when the probe ran, else the first line of why not."""
    try:
        done = subprocess.run(argv, capture_output=True, timeout=timeout, check=False,
                              stdin=subprocess.DEVNULL, env={"PATH": os.defpath})  # fmt: skip  # nothing of the caller's environment
    except subprocess.TimeoutExpired:
        return "격리 확인이 시간 안에 끝나지 않았습니다"
    except OSError as exc:
        return str(exc)
    if done.returncode == 0:
        return None
    first = (done.stderr or b"").decode("utf-8", errors="replace").strip().splitlines()
    return first[0] if first else f"종료 코드 {done.returncode}"


# Devices any program writes (an MCP server's own cache is its only folder, T-125).
DEV_WRITTEN = '(literal "/dev/null") (literal "/dev/zero") (literal "/dev/tty") (literal "/dev/dtracehelper") (subpath "/dev/fd")'


def runtime_dirs(environ, uid) -> list:
    """The session's runtime folders (hidden by bwrap: the session bus and agents' sockets are there)."""
    found = []
    xdg = environ.get("XDG_RUNTIME_DIR")
    if xdg and os.path.isdir(xdg):
        found.append(os.path.realpath(xdg))
    if uid is not None and os.path.isdir(f"/run/user/{uid}"):
        found.append(os.path.realpath(f"/run/user/{uid}"))
    return list(dict.fromkeys(found))


# Made new by bwrap for every run that writes (linux_args): what the host has below them is not seen.
LINUX_FRESH = ("/tmp", "/dev/shm")


def linux_args(spec, mount) -> list:
    """bwrap: its own /tmp and /dev/shm (after the root view, never one of the ordered mounts: a
    tmpfs there would drop every bind under /tmp from the order), System V IPC of its own, and the
    known system sockets hidden. Returns the options that go right after the root view."""
    hidden = []
    for path in LINUX_SOCKETS:  # by where it really is: /var/run is a link to /run on most systems,
        real = os.path.realpath(path)  # and bwrap cannot make the parents of a path through a link
        if os.path.exists(real) and not os.path.isdir(real) and real not in hidden:
            hidden.append(real)
            mount(real, "--ro-bind-try", "/dev/null", real)
    for path in LINUX_FOLDERS:
        if os.path.isdir(path):
            mount(path, "--tmpfs", path)
    if spec.read_only:  # a scanner of a staged copy: the same sockets hidden, nothing written
        return ["--unshare-ipc"]
    return ["--unshare-ipc", *(arg for fresh in LINUX_FRESH for arg in ("--tmpfs", fresh)), "--setenv", "TMPDIR", "/tmp"]

