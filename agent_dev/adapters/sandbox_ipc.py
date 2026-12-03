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
- no Apple Events, opening of applications, launchd jobs, key input, clipboard or mounts.

The project's temporary folder is short (``/private/tmp/drs-<uid>/<key>``) because a socket path is
limited to 104 bytes; DevRoster makes and checks it outside isolation, like the cache folder.
"""

from __future__ import annotations

import json
import os
import re
import stat
import subprocess
import sys
from functools import cache
from pathlib import Path

TMP_OVERRIDE = "DEVROSTER_SANDBOX_TMP"  # tests and unusual setups: the root of the temporary folders
SYSLOG = "/private/var/run/syslog"
MDNS = "/private/var/run/mDNSResponder"
# Debugging ports that run code for whoever connects: Node inspector, Chrome remote debugging, JDWP,
# debugpy, Delve, Firefox Marionette. Other local servers are a documented limit (U1).
DEBUG_PORTS = (9229, 9222, 5005, 5678, 2345, 2828)
SERVICES = (
    '(deny mach-lookup (global-name "com.apple.pasteboard.1"))',
    '(deny mach-lookup (global-name "com.apple.coreservices.appleevents"))',
    '(deny mach-lookup (global-name "com.apple.lsd.open"))',
    '(deny mach-lookup (global-name "com.apple.lsd.openurl"))',
    '(deny mach-lookup (global-name "com.apple.xpc.smd"))',
    '(deny mach-lookup (global-name-prefix "com.apple.backgroundtaskmanagement"))',
    '(deny mach-lookup (global-name "com.apple.coreservices.sharedfilelistd.xpc"))',
)
OPERATIONS = ("(deny appleevent-send)", "(deny lsopen)", "(deny job-creation)", "(deny hid-control)",
              "(deny file-mount)", "(deny file-unmount)", "(deny mach-priv-task-port)")  # fmt: skip
# Files and sockets of programs on this computer that let whoever reads or reaches them run code
# there: daemon registries, notebook kernels, browser debugging ports, credential helpers (both OS).
KEY_PLACES = (
    ".gradle/daemon", "Library/Jupyter/runtime", ".local/share/jupyter/runtime",
    "Library/Application Support/Google/Chrome/DevToolsActivePort",
    "Library/Application Support/Chromium/DevToolsActivePort",
    ".config/google-chrome/DevToolsActivePort", ".config/chromium/DevToolsActivePort",
    ".1password", ".cache/git/credential", ".git-credential-cache", ".emacs.d/server", ".config/emacs/server",
)  # fmt: skip
# Linux system sockets hidden from every isolated command (like Docker's): containers, virtual
# machines, snaps, terminal sessions and the system bus (power, mounts, network settings).
LINUX_SOCKETS = (
    "/var/snap/lxd/common/lxd/unix.socket", "/var/lib/lxd/unix.socket", "/var/lib/incus/unix.socket",
    "/run/incus/unix.socket", "/var/run/libvirt/libvirt-sock", "/run/snapd.socket", "/run/podman/podman.sock",
    "/run/containerd/containerd.sock", "/run/dbus/system_bus_socket", "/var/run/dbus/system_bus_socket",
)  # fmt: skip
LINUX_FOLDERS = ("/run/screen",)
SIGNALS = ("(deny signal)", "(allow signal (target same-sandbox))", "(allow signal (signal-number 0))")


@cache
def user_tmp() -> str:
    """The folder holding this user's temporary folders (``/private/var/folders/<a>/<b>``), or ""."""
    if sys.platform != "darwin":
        return ""
    try:
        done = subprocess.run(["/usr/bin/getconf", "DARWIN_USER_TEMP_DIR"], capture_output=True, text=True,
                              encoding="utf-8", timeout=5, check=False, env={"PATH": "/usr/bin:/bin"})  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return ""
    value = done.stdout.strip().rstrip("/")
    return os.path.realpath(os.path.dirname(value)) if done.returncode == 0 and value else ""


def tmp_root(environ=None) -> str:
    """The folder holding each project's temporary folder (macOS only; "" elsewhere)."""
    environ = os.environ if environ is None else environ
    getuid = getattr(os, "getuid", None)
    if sys.platform != "darwin" or getuid is None:
        return ""  # Linux has its own /tmp in the sandbox (linux_args)
    if environ.get(TMP_OVERRIDE):
        return os.path.realpath(environ[TMP_OVERRIDE])
    return f"/private/tmp/drs-{getuid()}"


def java_pid_pattern(folder: str) -> str:
    """Only the attach socket a JVM makes for itself in the user's temporary folder (U6)."""
    return "^" + re.escape(folder) + "/T/\\.java_pid[0-9]+$"


# ---- the project's temporary folder -----------------------------------------------------------


def prepare_tmp(root: str, folder: str, state: Path) -> str:
    """Make ``root`` and ``folder`` (0700, this user's, no link) if missing and check them; the
    folder's inode is kept in ``state`` (outside isolation) so a replaced one is refused. Returns
    why not ("" when it may be used). A folder the system cleaned away is made again."""
    try:
        for path in (root, folder):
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
        inode = os.lstat(folder).st_ino
        try:
            known = json.loads(state.read_text(encoding="utf-8")).get("inode")
        except (OSError, ValueError, AttributeError):
            known = None
        if known != inode:
            if known is not None and _recently_made(folder):
                return f"임시 폴더가 처음 만든 상태와 다름: {folder}"
            state.parent.mkdir(parents=True, exist_ok=True)
            state.write_text(json.dumps({"inode": inode}), encoding="utf-8")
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


def darwin_before_reopen(spec, group) -> list:
    """Other projects' temporary folders, and the user's temporary folders themselves, kept as they are."""
    lines = []
    if spec.read_only:
        return lines
    if spec.tmp_root:
        lines.append(f"(deny file-read-data file-write* {group('DRS', (spec.tmp_root,))})")
        lines.append(f"(allow file-read-data {group('DRL', (spec.tmp_root,), 'literal')})")
    if spec.user_tmp:
        roots = tuple(os.path.join(spec.user_tmp, name) for name in ("T", "C", "0", "X"))
        lines.append(f"(deny {PIN_OPS} {group('UTR', roots, 'literal')})")
    return lines


def darwin_tail(spec, group) -> list:
    """After the file rules: signals, services, mounts, sockets and the network."""
    lines = []
    if spec.user_tmp and not spec.read_only:
        lines.append(f'(allow file-write* (require-all (vnode-type SOCKET) (regex {group_regex(group, spec)})))')
    lines += [*SIGNALS, *OPERATIONS[:4], *SERVICES, *OPERATIONS[4:]]
    lines.append("(deny network-outbound (remote unix-socket))")
    if not spec.read_only:
        reach = (*spec.writable, *((spec.cache,) if spec.cache else ()), *((spec.tmp,) if spec.tmp else ()))
        for path in reach:
            lines.append(f"(allow network-outbound (remote unix-socket {group('US', (path,))}))")
        lines.append(f'(allow network-outbound (remote unix-socket (path-literal "{SYSLOG}")))')
        if spec.user_tmp:
            lines.append(f"(allow network-outbound (remote unix-socket (regex {group_regex(group, spec)})))")
    if spec.network and not spec.read_only:
        lines.append(f'(allow network-outbound (remote unix-socket (path-literal "{MDNS}")))')
    if not spec.network:
        lines.append("(deny network-outbound (remote ip))")
        if not spec.read_only:  # a read-only scanner reaches no local server either (DevRoster's UI)
            lines.append('(allow network-outbound (remote ip "localhost:*"))')
    lines += [f'(deny network-outbound (remote ip "localhost:{port}"))' for port in DEBUG_PORTS]
    return lines


def group_regex(group, spec) -> str:
    """The JPID parameter, made once per profile."""
    return group("JPID", (java_pid_pattern(spec.user_tmp),), "param-only")


def key_places(home, user_folder: str = "") -> list:
    """Where the files and sockets of KEY_PLACES are for this user (read and written by nobody inside)."""
    places = [os.path.join(home, place) for place in KEY_PLACES]
    if user_folder:  # the Gemini IDE companion's token
        places.append(os.path.join(user_folder, "T", "gemini", "ide"))
    return places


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
    return ["--unshare-ipc", "--tmpfs", "/tmp", "--tmpfs", "/dev/shm", "--setenv", "TMPDIR", "/tmp"]

