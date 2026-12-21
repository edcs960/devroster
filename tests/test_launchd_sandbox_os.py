"""T-195 on the real macOS isolation: the user's launchd session and other processes stay unread.

From inside, ``launchctl print`` (which shows the session's environment, where a user may keep tokens)
and ``dumpstate`` are refused by launchd itself (it checks the caller's process-info rights), every one
that works outside; ``managername`` still works (the control). Process information is refused for
processes outside this isolation (path, arguments and environment), also for another isolation started
on its own, and kept for the command itself and its children. Changing the session's environment stays
refused (by macOS). Nothing here changes the user's session: the name unset inside is random and unset
nowhere else. A fake home and management folder under the test's temporary folder.
"""

import json
import os
import subprocess
import sys
import threading
import uuid
from types import SimpleNamespace

import pytest

from agent_dev.adapters import gate_sandbox as G

if sys.platform != "darwin":
    pytest.skip("launchd and these process rules are macOS isolation rules", allow_module_level=True)

G._cache.clear()
TOOL, REASON = G.available()
if TOOL is None:
    if os.environ.get("DEVROSTER_SANDBOX_TESTS") == "required":
        raise RuntimeError(f"isolation is required here but unavailable: {REASON}")
    pytest.skip(f"isolation unavailable: {REASON}", allow_module_level=True)

LAUNCHCTL = "/bin/launchctl"
UID = os.getuid()
READS = (["print", f"user/{UID}"], ["print", f"gui/{UID}"], ["print", "system"], ["print-disabled", f"gui/{UID}"],
         ["dumpstate"])  # fmt: skip
# Asked the same way inside and outside: path (proc_pidpath) and arguments and environment (KERN_PROCARGS2).
LOOK = r"""
import ctypes, errno, json, os, subprocess, sys
libc = ctypes.CDLL(None, use_errno=True)
def path(pid):
    buf = ctypes.create_string_buffer(4096)
    return "ok" if libc.proc_pidpath(pid, buf, 4096) > 0 else errno.errorcode.get(ctypes.get_errno(), "?")
def procargs(pid, mark):
    mib, size = (ctypes.c_int * 3)(1, 49, pid), ctypes.c_size_t(1 << 20)
    buf = ctypes.create_string_buffer(size.value)
    if libc.sysctl(mib, 3, buf, ctypes.byref(size), None, 0) != 0:
        return [errno.errorcode.get(ctypes.get_errno(), "?"), 0]
    return ["ok", buf.raw[: size.value].count(mark.encode())]
"""
PROBE = LOOK + r"""
args = json.loads(sys.argv[1])
def launchctl(*words):
    run = subprocess.run([args["launchctl"], *words], capture_output=True, text=True, encoding="utf-8", timeout=60)
    said = run.stderr + run.stdout  # EPERM, in words or as its number ("State-dump failed with error 1")
    return {"code": run.returncode, "denied": "Operation not permitted" in said or said.rstrip().endswith("error 1"),
            "lines": len(run.stdout.splitlines()), "unprivileged": "Not privileged" in said}
child = subprocess.Popen([sys.executable, "-I", "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
try:
    out = {"reads": {" ".join(words): launchctl(*words) for words in args["reads"]},
           "manager": launchctl("managername"), "unset": launchctl("unsetenv", args["name"]),
           "self": path(os.getpid()), "child": path(child.pid),
           "outside": path(args["outside"]), "launchd": path(1),
           "outside_args": procargs(args["outside"], args["mark"]), "other": procargs(args["other"], args["mark"]),
           "own_args": procargs(os.getpid(), "import ctypes")}
finally:
    child.stdin.close()
    child.wait()
print(json.dumps(out))
"""


@pytest.fixture
def place(tmp_path):
    root = tmp_path.resolve()
    home, mgmt, source = root / "home", root / "mgmt", root / "src"
    config = source / ".agent-dev"
    worktree = config / "runtime" / "worktrees" / "T" / "src"
    for folder in (home, mgmt / "cli", source / ".git", worktree, root / "defhome"):
        folder.mkdir(parents=True)
    locations = SimpleNamespace(environment_file=config / "environment.json", oauth_dir=config / "oauth",
                                config_root=config, worktree_root=config / "runtime" / "worktrees",
                                state_db=config / "state.db")  # fmt: skip
    bindings = {"src": {"worktree": str(worktree), "path": str(source), "common_dir": str(source / ".git")}}

    def spec(kind):
        mcp = {"cache_anchor": config / "mcp" / "conn-1", "cache_only": True} if kind == "mcp" else {}
        made = G.spec_for({"verification": {"sandbox": "require"}}, bindings={} if mcp else bindings, locations=locations,
                          home=home, management=mgmt, default_home=root / "defhome", kind=kind, network=False,
                          timeout=10, **mcp)  # fmt: skip
        assert made.mode == "require" and not made.refused, made.refused
        return made

    return SimpleNamespace(root=root, home=home, worktree=worktree, spec=spec)


WAIT = "import sys; print('ready', flush=True); sys.stdin.read()"


def waiting(argv, env, **more):
    """A process that waits on its standard input: alive until the test closes it, without a sleep. Returned
    once it says it is ready, so it is the interpreter by then (not still the isolation starting it)."""
    process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, env=env, **more)
    said: list = []
    ready = threading.Thread(target=lambda: said.append(process.stdout.readline()), daemon=True)
    ready.start()
    ready.join(60)
    if said != [b"ready\n"]:
        process.kill()
        process.wait()
        raise AssertionError(f"the waiting process never said it was ready: {said}")
    return process


def stop(process):
    process.stdin.close()
    try:
        process.wait(30)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def outside_reads():
    """The reads that work outside isolation here (a session without a GUI domain has no ``gui/<uid>``)."""
    works = []
    for words in READS:
        run = subprocess.run([LAUNCHCTL, *words], capture_output=True, text=True, encoding="utf-8", timeout=120,
                             env={"PATH": "/usr/bin:/bin"}, check=False)  # fmt: skip
        if run.returncode == 0 and run.stdout.strip():
            works.append(words)
    return works


def isolated(place, kind, argv, env):
    wrapped = G.wrap(argv, place.spec(kind), env=env, cwd=place.worktree)
    assert wrapped.isolation["state"] == "isolated"
    return wrapped


@pytest.mark.parametrize("kind", ["gate", "preview", "mcp", "cli"])
def test_launchd_and_other_processes_are_not_read_from_inside(place, kind):
    reads = outside_reads()
    if not reads:
        pytest.skip("no launchctl reading works outside isolation here: nothing to compare with")
    mark = f"T195-{uuid.uuid4().hex}"
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(place.home)}
    started: list = []  # stopped and released whatever happens after
    try:
        outside = waiting([sys.executable, "-I", "-c", WAIT], {"PATH": "/usr/bin:/bin", "MARK": mark})
        started.append(outside)
        # The isolation passes on only the environment it chooses: the other command carries the marker as an argument.
        other_wrapped = isolated(place, kind, [sys.executable, "-I", "-c", WAIT, mark], env)
        started.append(other_wrapped)
        other = waiting(other_wrapped.argv, env, cwd=place.worktree, pass_fds=other_wrapped.fds)
        started.append(other)
        # The control: outside isolation the same question finds the marker in both processes. A system
        # program (signed by Apple) never shows its environment, so an interpreter like that proves nothing.
        plain = subprocess.run([sys.executable, "-I", "-c", LOOK + "print(json.dumps([procargs(int(a), sys.argv[1]) for a in sys.argv[2:]]))",
                                mark, str(outside.pid), str(other.pid)], capture_output=True, text=True, encoding="utf-8",
                               env={"PATH": "/usr/bin:/bin"}, timeout=30, check=False)  # fmt: skip
        compared = json.loads(plain.stdout or "null") == [["ok", 1], ["ok", 1]]
        args = {"launchctl": LAUNCHCTL, "reads": reads, "name": f"DEVROSTER_T195_{uuid.uuid4().hex}",
                "outside": outside.pid, "other": other.pid, "mark": mark}
        wrapped = isolated(place, kind, [sys.executable, "-I", "-c", PROBE, json.dumps(args)], env)
        try:
            result = subprocess.run(wrapped.argv, check=False, capture_output=True, text=True, encoding="utf-8",
                                    timeout=300, env=env, cwd=place.worktree, pass_fds=wrapped.fds)  # fmt: skip
        finally:
            wrapped.release()
    finally:
        for thing in reversed(started):
            if isinstance(thing, subprocess.Popen):
                stop(thing)
            else:
                thing.release()
    assert result.returncode == 0, result.stderr
    found = json.loads(result.stdout.strip().splitlines()[-1])
    for words, answer in found["reads"].items():  # refused by launchd, nothing printed
        assert answer["code"] != 0 and answer["denied"] and answer["lines"] == 0, (words, answer)
    assert found["manager"]["code"] == 0, found["manager"]  # launchctl itself works inside
    assert found["unset"]["code"] != 0 and found["unset"]["unprivileged"], found["unset"]  # changing stays refused
    assert found["self"] == "ok" and found["child"] == "ok", found  # the command and its children
    assert found["outside"] == "EPERM" and found["launchd"] == "EPERM", found
    assert found["own_args"][0] == "ok" and found["own_args"][1] >= 1, found
    if not compared:  # only the arguments-and-environment part goes without its control
        pytest.skip(f"this Python ({sys.executable}) does not show its environment even outside isolation: {plain.stdout}{plain.stderr}")
    assert found["outside_args"] == ["EPERM", 0], found  # arguments and environment of a process outside
    assert found["other"] == ["EPERM", 0], found  # nor of another isolated command (not the same sandbox)
