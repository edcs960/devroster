"""T-196 on the real macOS isolation: system services do not connect, run or write for an isolated command.

Each rule is shown twice: the isolated command reaches nothing, and the same command with only that rule
taken out (``_without``) reaches the trap or writes outside, so the rule is what closes it. Controls that
need the user's GUI session (WebKit, background downloads, Quick Look) skip where it is missing; the
others fail when the control does not work, so a broken probe never passes quietly.

What the controls write outside lives under a test name (a preference domain and a session variable, random;
the background download's folder in nsurlsessiond's cache, fixed) and is removed in ``finally``, which then
checks it is gone; the user's own preferences, session and apps are not changed. The system may still keep
its own cache entries of what the controls asked for (WebKit's and Quick Look's caches): nothing of the
user's. A fake home and management folder under the test's temporary folder.
"""

import os
import plistlib
import shutil
import socket
import subprocess
import sys
import threading
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_dev.adapters import gate_sandbox as G
from agent_dev.adapters import sandbox_ipc

if sys.platform != "darwin":
    pytest.skip("these are rules of the macOS isolation", allow_module_level=True)

import pwd

G._cache.clear()
TOOL, REASON = G.available()
if TOOL is None:
    if os.environ.get("DEVROSTER_SANDBOX_TESTS") == "required":
        raise RuntimeError(f"isolation is required here but unavailable: {REASON}")
    pytest.skip(f"isolation unavailable: {REASON}", allow_module_level=True)

R_XPC, R_NS, R_QL, R_PREF = sandbox_ipc.SYSTEM_SERVICES
# cfprefsd writes the account's own preferences, whatever HOME the command is given.
ACCOUNT = Path(pwd.getpwuid(os.getuid()).pw_dir)
PREFERENCES = ACCOUNT / "Library" / "Preferences"
BACKGROUND_APP = "com.example.devroster-test.background"  # nsurlsessiond keeps a folder per app
DOWNLOADS = ACCOUNT / "Library" / "Caches" / "com.apple.nsurlsessiond" / "Downloads" / BACKGROUND_APP
LAUNCHCTL = "/bin/launchctl"
DEFAULTS = "/usr/bin/defaults"
PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
WEBKIT = """function run(argv) {
    ObjC.import('Cocoa'); ObjC.import('WebKit');
    var view = $.WKWebView.alloc.initWithFrameConfiguration($.NSMakeRect(0, 0, 200, 200), $.WKWebViewConfiguration.alloc.init);
    view.loadRequest($.NSURLRequest.requestWithURL($.NSURL.URLWithString(argv[0])));
    $.NSRunLoop.currentRunLoop.runUntilDate($.NSDate.dateWithTimeIntervalSinceNow(Number(argv[1])));
    return 'done';
}"""
BACKGROUND = r"""#import <Foundation/Foundation.h>
int main(int argc, char **argv) { @autoreleasepool {
    NSString *name = [NSString stringWithUTF8String:argv[2]];
    NSURLSession *s = [NSURLSession sessionWithConfiguration:[NSURLSessionConfiguration backgroundSessionConfigurationWithIdentifier:name]];
    [[s downloadTaskWithURL:[NSURL URLWithString:[NSString stringWithUTF8String:argv[1]]]] resume];
    [[NSRunLoop currentRunLoop] runUntilDate:[NSDate dateWithTimeIntervalSinceNow:5]];
    [s invalidateAndCancel];
    printf("done\n");
} return 0; }
"""
CLIENT = r"""#include <xpc/xpc.h>
#include <stdio.h>
int main(int argc, char **argv) {
    xpc_connection_t c = xpc_connection_create(argv[1], NULL);
    xpc_connection_set_event_handler(c, ^(xpc_object_t e) { (void)e; });
    xpc_connection_resume(c);
    xpc_object_t m = xpc_dictionary_create(NULL, NULL, 0);
    xpc_dictionary_set_string(m, "port", argv[2]);
    xpc_dictionary_set_string(m, "marker", argv[3]);
    xpc_object_t r = xpc_connection_send_message_with_reply_sync(c, m);
    printf("%s\n", xpc_get_type(r) == XPC_TYPE_DICTIONARY ? "reply" : "error");
    xpc_connection_cancel(c);
    return 0;
}
"""
SERVICE = r"""#include <xpc/xpc.h>
#include <arpa/inet.h>
#include <fcntl.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
static void handle(xpc_connection_t peer, xpc_object_t ev) {
    if (xpc_get_type(ev) != XPC_TYPE_DICTIONARY) return;
    int fd = open(xpc_dictionary_get_string(ev, "marker"), O_CREAT | O_WRONLY | O_TRUNC, 0600);
    if (fd >= 0) { write(fd, "x", 1); close(fd); }
    int s = socket(AF_INET, SOCK_STREAM, 0);
    struct sockaddr_in a; memset(&a, 0, sizeof a);
    a.sin_family = AF_INET; a.sin_port = htons((unsigned short)atoi(xpc_dictionary_get_string(ev, "port")));
    inet_pton(AF_INET, "127.0.0.1", &a.sin_addr);
    if (connect(s, (struct sockaddr *)&a, sizeof a) == 0) write(s, "GET / HTTP/1.0\r\n\r\n", 18);
    close(s);
    xpc_object_t r = xpc_dictionary_create_reply(ev);
    xpc_dictionary_set_string(r, "result", "done");
    xpc_connection_send_message(peer, r);
}
static void peer_handler(xpc_connection_t peer) {
    xpc_connection_set_event_handler(peer, ^(xpc_object_t ev) { handle(peer, ev); });
    xpc_connection_resume(peer);
}
int main(void) { xpc_main(peer_handler); }
"""
THUMBNAIL = r"""#import <Foundation/Foundation.h>
#import <QuickLookThumbnailing/QuickLookThumbnailing.h>
int main(int argc, char **argv) { @autoreleasepool {
    NSURL *u = [NSURL fileURLWithPath:[NSString stringWithUTF8String:argv[1]]];
    QLThumbnailGenerationRequest *r = [[QLThumbnailGenerationRequest alloc] initWithFileAtURL:u size:CGSizeMake(128, 128)
        scale:1 representationTypes:QLThumbnailGenerationRequestRepresentationTypeThumbnail];
    __block const char *said = "timeout";
    dispatch_semaphore_t done = dispatch_semaphore_create(0);
    [[QLThumbnailGenerator sharedGenerator] generateBestRepresentationForRequest:r
        completionHandler:^(QLThumbnailRepresentation *t, NSError *e) { said = t ? "thumbnail" : "error"; dispatch_semaphore_signal(done); }];
    dispatch_semaphore_wait(done, dispatch_time(DISPATCH_TIME_NOW, 15 * NSEC_PER_SEC));
    printf("%s\n", said);
} return 0; }
"""


@pytest.fixture
def place(tmp_path):
    root = tmp_path.resolve()
    home, mgmt, source = root / "home", root / "mgmt", root / "src"
    config = source / ".agent-dev"
    worktree = config / "runtime" / "worktrees" / "T" / "src"
    for folder in (home / "Library" / "LaunchAgents", mgmt / "cli" / "claude", source / ".git", worktree, root / "defhome"):
        folder.mkdir(parents=True)
    locations = SimpleNamespace(environment_file=config / "environment.json", oauth_dir=config / "oauth",
                                config_root=config, worktree_root=config / "runtime" / "worktrees",
                                state_db=config / "state.db")  # fmt: skip
    bindings = {"src": {"worktree": str(worktree), "path": str(source), "common_dir": str(source / ".git")}}

    def spec(kind="gate", network=False):
        more: dict = {}
        if kind == "mcp":
            more = {"cache_anchor": config / "mcp" / "conn-1", "cache_only": True}
        elif kind == "cli":
            more = {"app_home": str(mgmt / "cli" / "claude"), "app_tool": "claude"}
        elif kind == "scan":
            (root / "staged").mkdir(exist_ok=True)
            more = {"readable": (str(root / "staged"),)}
        made = G.spec_for({"verification": {"sandbox": "require"}}, bindings={} if kind == "mcp" else bindings,
                          locations=locations, home=home, management=mgmt, default_home=root / "defhome", kind=kind,
                          network=network, timeout=30, **more)  # fmt: skip
        assert made.mode == "require" and not made.refused, made.refused
        return made

    return SimpleNamespace(root=root, home=home, worktree=worktree, spec=spec)


class Trap:
    """A local server that counts the connections made to it (what a service outside is asked to open)."""

    def __init__(self):
        self.server = socket.create_server(("127.0.0.1", 0))
        self.server.settimeout(0.2)
        self.port = self.server.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}/"
        self.hits = 0
        self.changed = threading.Condition()
        self.done = threading.Event()
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        while not self.done.is_set():
            try:
                peer, _ = self.server.accept()
            except OSError:
                continue
            with self.changed:
                self.hits += 1
                self.changed.notify_all()
            with peer:
                peer.settimeout(2)
                try:
                    peer.recv(4096)
                    peer.sendall(b"HTTP/1.0 200 OK\r\nContent-Type: text/plain\r\nContent-Length: 2\r\n\r\nok")
                except OSError:
                    pass

    def count(self, *, at_least=1, within=3.0) -> int:
        """The connections so far, once there are ``at_least`` or ``within`` seconds have passed: a service
        outside may connect a moment after the command ended."""
        with self.changed:
            self.changed.wait_for(lambda: self.hits >= at_least, timeout=within)
            return self.hits

    def close(self):
        self.done.set()
        self.thread.join(5)
        self.server.close()


@pytest.fixture
def trap():
    made = Trap()
    yield made
    made.close()


def env(place):
    return {"PATH": PATH, "HOME": str(place.home)}


def isolated(place, argv, *, kind="gate", network=False):
    wrapped = G.wrap(argv, place.spec(kind, network), env=env(place), cwd=place.worktree)
    assert wrapped.isolation["state"] == "isolated"
    return wrapped.argv


def without(argv, *rules):
    """The same isolated command with these profile rules taken out (the control)."""
    index = argv.index("-p") + 1
    lines = argv[index].splitlines()
    kept = [line for line in lines if line not in rules]
    assert len(kept) == len(lines) - len(rules), f"the profile has not each of {rules!r} once"
    return [*argv[:index], "\n".join(kept) + "\n", *argv[index + 1 :]]


def run(place, argv, timeout=90):
    return subprocess.run(argv, cwd=place.worktree, env=env(place), capture_output=True, text=True, encoding="utf-8",
                          timeout=timeout, check=False)  # fmt: skip


def outside(*argv):
    return subprocess.run(list(argv), env={"PATH": PATH}, capture_output=True, text=True, encoding="utf-8", timeout=60,
                          check=False)  # fmt: skip


def build(source: str, output: Path, *flags: str):
    """Compiled outside, like a command builds it inside: with the SDK ``xcrun`` finds."""
    if outside("/usr/bin/xcrun", "--find", "clang").returncode != 0:
        pytest.skip("no C compiler here (Xcode or its command line tools)")
    bundles = [folder for folder in output.parents if folder.suffix in (".app", ".xpc")]
    written = (bundles[-1].parent if bundles else output.parent) / f"{output.name}.src"  # a bundle holds only what is signed
    written.write_text(source, encoding="utf-8")
    language = "objective-c" if "-fobjc-arc" in flags else "c"
    made = outside("/usr/bin/xcrun", "clang", "-x", language, str(written), "-o", str(output), *flags)
    assert made.returncode == 0, made.stderr


def sign(*bundles: Path):
    for bundle in bundles:
        signed = outside("/usr/bin/codesign", "-s", "-", "--force", str(bundle))
        assert signed.returncode == 0, signed.stderr


def info(contents: Path, name: str, kind: str, identifier: str, **more):
    plist = {"CFBundleExecutable": name, "CFBundleIdentifier": identifier, "CFBundleName": name, "CFBundlePackageType": kind}
    (contents / "Info.plist").write_bytes(plistlib.dumps({**plist, **more}))


def app_with_service(folder: Path, service: str) -> Path:
    """An app bundle of the command's own, with an XPC service by any name, signed ad hoc like one built inside."""
    app = folder / "Probe.app" / "Contents"
    xpc = app / "XPCServices" / f"{service}.xpc" / "Contents"
    for made in (app / "MacOS", xpc / "MacOS"):
        made.mkdir(parents=True)
    build(CLIENT, app / "MacOS" / "Probe")
    build(SERVICE, xpc / "MacOS" / service)
    info(app, "Probe", "APPL", f"{service}.app")
    info(xpc, service, "XPC!", service, XPCService={"ServiceType": "Application"})
    sign(xpc.parent, app.parent)
    return app / "MacOS" / "Probe"


# ---- every kind ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["gate", "check", "hook", "preview", "mcp", "cli", "scan"])
def test_every_kinds_profile_with_the_rules_starts_a_command(place, kind):
    argv = isolated(place, ["/usr/bin/true"], kind=kind, network=kind == "preview")
    assert all(rule in argv[argv.index("-p") + 1].splitlines() for rule in sandbox_ipc.SYSTEM_SERVICES)
    assert run(place, argv).returncode == 0


# ---- XPC services ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("network", [False, True])
def test_the_system_web_engine_opens_no_address_for_the_command(place, trap, network):
    """WebKit's networking process runs outside: it opened the address past the port rules and a command
    without the network. Refusing every XPC service by name closes it; refusing background sessions stops
    the page loading too (measured), so the control takes out both. One alone: the tests below."""
    script = place.worktree / "webkit.js"
    script.write_text(WEBKIT, encoding="utf-8")
    argv = isolated(place, ["/usr/bin/osascript", "-l", "JavaScript", str(script), trap.url, "4"], network=network)
    closed = run(place, argv)
    assert trap.count() == 0, (closed.stdout, closed.stderr)
    control = run(place, without(argv, R_XPC, R_NS))
    if trap.count() == 0:
        pytest.skip(f"WebKit opened nothing even with the rule taken out (no GUI session?): {control.stderr[-200:]}")


def test_an_xpc_service_the_command_builds_does_nothing_outside(place, trap):
    """Any name, not only the system's: the service would connect and write where the command may not."""
    probe = app_with_service(place.worktree, f"com.example.devroster-test.svc{uuid.uuid4().hex[:8]}")
    service = next((probe.parents[1] / "XPCServices").iterdir()).name.removesuffix(".xpc")
    marker = place.home / "written-outside"
    argv = isolated(place, [str(probe), service, str(trap.port), str(marker)])
    closed = run(place, argv)
    assert trap.count() == 0 and not marker.exists(), (closed.stdout, closed.stderr)
    control = run(place, without(argv, R_XPC))
    assert trap.count() >= 1 and marker.exists(), (control.stdout, control.stderr)  # it would, without the rule


def test_a_background_download_opens_nothing_for_the_command(place, trap):
    """nsurlsessiond is a named daemon, not an XPC service: refusing XPC services alone leaves it open."""
    contents = place.worktree / "Background.app" / "Contents"
    (contents / "MacOS").mkdir(parents=True)
    build(BACKGROUND, contents / "MacOS" / "Background", "-fobjc-arc", "-framework", "Foundation")
    info(contents, "Background", "APPL", BACKGROUND_APP)
    sign(contents.parent)
    argv = isolated(place, [str(contents / "MacOS" / "Background"), trap.url, f"devroster-test.{uuid.uuid4().hex}"],
                    network=True)  # fmt: skip
    try:
        closed = run(place, argv)
        assert trap.count() == 0, (closed.stdout, closed.stderr)
        control = run(place, without(argv, R_NS))  # every XPC service looked up by name still refused
        if trap.count() == 0:
            pytest.skip(f"no background download even with the rule taken out (no user session?): {control.stderr[-200:]}")
    finally:
        if DOWNLOADS.is_dir() and not DOWNLOADS.is_symlink():  # the control's folder of this test app only
            shutil.rmtree(DOWNLOADS)
        assert not DOWNLOADS.exists()


def test_quick_look_makes_no_thumbnail_for_the_command(place):
    probe = place.worktree / "thumbnail"
    build(THUMBNAIL, probe, "-fobjc-arc", "-framework", "Foundation", "-framework", "QuickLookThumbnailing")
    page = place.worktree / "page.txt"
    page.write_text("T-196\n", encoding="utf-8")
    argv = isolated(place, [str(probe), str(page)])
    closed = run(place, argv)
    assert closed.stdout.strip() != "thumbnail", closed.stderr
    control = run(place, without(argv, R_QL))  # every XPC service looked up by name still refused
    if control.stdout.strip() != "thumbnail":
        pytest.skip(f"no thumbnail even with the rule taken out (no GUI session?): {control.stdout} {control.stderr[-200:]}")


# ---- preferences and the session ----------------------------------------------------------------------------


def test_preferences_are_not_written_for_the_command(place):
    """cfprefsd writes outside for ``defaults write``. A path written directly follows the file rules."""
    domain = f"com.example.devroster-test.{uuid.uuid4().hex}"
    stored = PREFERENCES / f"{domain}.plist"
    agent = place.home / "Library" / "LaunchAgents" / "com.example.devroster-test.agent"  # ``defaults`` adds .plist
    try:
        closed = run(place, isolated(place, [DEFAULTS, "write", domain, "k", "inside"]))
        assert closed.returncode != 0 and "Could not write domain" in closed.stderr, closed.stderr
        assert outside(DEFAULTS, "read", domain, "k").returncode != 0
        control = run(place, without(isolated(place, [DEFAULTS, "write", domain, "k", "inside"]), R_PREF))
        assert control.returncode == 0, control.stderr
        assert outside(DEFAULTS, "read", domain, "k").stdout.strip() == "inside"  # it would, without the rule
        argv = isolated(place, [DEFAULTS, "write", str(agent), "Program", "/bin/sh"])
        for attempt in (argv, without(argv, R_PREF)):  # refused by the file rules either way
            assert run(place, attempt).returncode != 0
            assert not list(agent.parent.iterdir())
    finally:
        outside(DEFAULTS, "delete", domain)
        if stored.is_file() and not stored.is_symlink():  # left empty by ``defaults delete``
            stored.unlink()
        assert not stored.exists() and outside(DEFAULTS, "read", domain).returncode != 0


def test_the_sessions_environment_is_neither_read_nor_changed_inside(place):
    """DevRoster's guides offer ``launchctl setenv`` for a credential: the command never reads it."""
    name, value = f"DEVROSTER_T196_{uuid.uuid4().hex}", uuid.uuid4().hex
    try:
        if outside(LAUNCHCTL, "setenv", name, value).returncode != 0 or outside(LAUNCHCTL, "getenv", name).stdout.strip() != value:
            pytest.skip("the session's environment cannot be set here: nothing to compare with")
        for network in (False, True):
            read = run(place, isolated(place, [LAUNCHCTL, "getenv", name], network=network))
            assert value not in read.stdout, read.stdout
            changed = run(place, isolated(place, [LAUNCHCTL, "setenv", name, "inside"], network=network))
            assert changed.returncode != 0
            assert outside(LAUNCHCTL, "getenv", name).stdout.strip() == value
    finally:
        outside(LAUNCHCTL, "unsetenv", name)
        assert outside(LAUNCHCTL, "getenv", name).stdout.strip() == ""

