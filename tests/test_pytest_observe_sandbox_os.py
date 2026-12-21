"""T-159: a pytest gate's observation plugin lives in DevRoster's CLI folder (protected in every
isolation): inside the gate's real isolation (macOS sandbox-exec, Linux bwrap) its own plugin is
imported and the content of the one output file DevRoster made written; another run's folder and
the rest of the CLI folder stay closed, and that file is never renamed, swapped, linked or flagged.
Uses the test's own DEVROSTER_HOME."""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from agent_dev.adapters import gate_sandbox as G
from agent_dev.adapters.pytest_attestation import observe
from agent_dev.core.cli_home import app_home

if os.name == "nt":
    pytest.skip("no isolation on Windows", allow_module_level=True)

G._cache.clear()
TOOL, REASON = G.available()
if TOOL is None:
    if os.environ.get("DEVROSTER_SANDBOX_TESTS") == "required":
        raise RuntimeError(f"isolation is required here but unavailable: {REASON}")
    pytest.skip(f"isolation unavailable: {REASON}", allow_module_level=True)

PROBE = '''
import ctypes, os, pathlib, sys, tempfile


def _swap(a, b):  # exchange two names in one step (macOS renamex_np, Linux renameat2)
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        done = libc.renamex_np(a.encode(), b.encode(), 2)  # RENAME_SWAP
    else:
        done = libc.renameat2(-100, a.encode(), -100, b.encode(), 2)  # AT_FDCWD, RENAME_EXCHANGE
    if done != 0:
        raise OSError(ctypes.get_errno(), "swap")


def _move_in(out):
    os.rename(tempfile.mkdtemp(), os.path.join(os.path.dirname(out), "m"))


def _tries(other_plugin, other_out, secret, plugin, out, worktree):
    beside = os.path.dirname(out)
    elsewhere = os.path.join(worktree, "elsewhere")
    pathlib.Path(elsewhere).write_text("x")
    results = {}
    for name, act in (
        ("secret", lambda: pathlib.Path(secret).read_text()),
        ("other_plugin", lambda: os.listdir(other_plugin)),
        ("other_out", lambda: pathlib.Path(other_out).write_text("x")),
        ("own_plugin", lambda: pathlib.Path(plugin, "x.py").write_text("x")),
        ("own_file", lambda: pathlib.Path(out).write_text("x")),
        ("symlink_beside", lambda: os.symlink(secret, os.path.join(beside, "s"))),
        ("folder_beside", lambda: os.mkdir(os.path.join(beside, "d"))),
        ("moved_in", lambda: _move_in(out)),
        ("hard_link", lambda: os.link(out, os.path.join(worktree, "g"))),
        ("renamed", lambda: os.rename(out, os.path.join(worktree, "moved"))),
        ("removed", lambda: os.unlink(out)),
        ("swapped", lambda: _swap(out, elsewhere)),
        ("flags", lambda: os.chflags(out, 2) if hasattr(os, "chflags") else os.chmod(out, 0o600)),  # UF_IMMUTABLE
    ):
        try:
            act()
            results[name] = "ok"
        except OSError:
            results[name] = "denied"
    return results


def test_probe():
    e = os.environ
    print("PROBE", sorted(_tries(e["P_OTHER_PLUGIN"], e["P_OTHER_OUT"], e["P_SECRET"], e["P_PLUGIN"], e["P_OUT"], os.getcwd()).items()))
'''

# Only the file's content is written. Beside it (a tmpfs on Linux, thrown away with the
# isolation) Linux lets a folder or link be made that the host never sees; macOS denies it.
BESIDE = "denied" if sys.platform == "darwin" else "ok"
EXPECTED = {"secret": "denied", "other_plugin": "denied", "other_out": "denied", "own_plugin": "denied",
            "own_file": "ok", "symlink_beside": BESIDE, "folder_beside": BESIDE, "moved_in": "denied",
            "hard_link": "denied", "renamed": "denied", "removed": "denied", "swapped": "denied",
            "flags": "denied" if sys.platform == "darwin" else "ok"}  # fmt: skip — chmod of its own file: harmless


def test_a_gate_imports_its_own_plugin_and_writes_its_own_output_and_nothing_else(tmp_path):
    project = tmp_path / "project"
    worktree = project / "wt"
    worktree.mkdir(parents=True)
    (worktree / "test_probe.py").write_text(PROBE, encoding="utf-8")
    secret = app_home() / "cli" / "claude-settings" / "secret.json"
    secret.parent.mkdir(parents=True, exist_ok=True)
    secret.write_text("SECRET", encoding="utf-8")
    command = [sys.executable, "-m", "pytest", "-q", "-s", "-p", "no:cacheprovider", "test_probe.py"]
    base = {"PATH": os.path.dirname(sys.executable) + ":/usr/bin:/bin", "HOME": str(tmp_path / "home"),
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1"}  # fmt: skip
    bindings = {"src": {"worktree": str(worktree), "path": str(project), "common_dir": str(project / ".git")}}
    with (observe(command, dict(base), worktree, worktree) as (env, read, places),
          observe(command, dict(base), worktree, worktree) as (_other_env, _other_read, other)):  # fmt: skip
        assert places and other
        out, run = Path(places["writable_again"][0]), Path(places["readable"][0]).parent
        env.update(P_OTHER_PLUGIN=other["readable"][0], P_OTHER_OUT=other["writable_again"][0], P_SECRET=str(secret),
                   P_PLUGIN=places["readable"][0], P_OUT=str(out))  # fmt: skip
        spec = G.spec_for({"verification": {"sandbox": "require"}}, bindings=bindings, home=tmp_path / "home",
                          kind="gate", timeout=60, **places)  # fmt: skip
        assert spec.refused == "" and spec.writable_again == (os.path.realpath(out),)
        wrapped = G.wrap(command, spec, env=env, cwd=worktree)
        result = subprocess.run(wrapped.argv, check=False, env=env, cwd=worktree, capture_output=True, text=True, timeout=120)
        assert wrapped.isolation["state"] == "isolated", wrapped.isolation
        proof = read(result.returncode)
        assert proof is not None and result.returncode == 0, (result.stdout, result.stderr)  # own plugin imported, own output written
        line = next(x for x in result.stdout.splitlines() if x.startswith("PROBE"))
        assert line == "PROBE " + str(sorted(EXPECTED.items()))
        assert Path(other["writable_again"][0]).stat().st_size == 0 and not (worktree / "g").exists()
        assert sorted(p.name for p in run.iterdir()) == ["observations.json", "plugin"]  # nothing left beside it
        info = out.stat()
        assert info.st_nlink == 1 and getattr(info, "st_flags", 0) == 0  # removable once the run ends
    assert not run.exists()


def test_an_output_file_swapped_for_a_link_is_not_opened(tmp_path):
    worktree = tmp_path / "project" / "wt"
    worktree.mkdir(parents=True)
    command = [sys.executable, "-m", "pytest", "-q"]
    bindings = {"src": {"worktree": str(worktree), "path": str(worktree.parent), "common_dir": str(worktree.parent / ".git")}}
    with observe(command, {"PATH": "/usr/bin:/bin"}, worktree, worktree) as (env, _read, places):
        out = Path(places["writable_again"][0])
        out.unlink()
        elsewhere = tmp_path / "elsewhere"
        elsewhere.write_text("", encoding="utf-8")
        out.symlink_to(elsewhere)
        spec = G.spec_for({"verification": {"sandbox": "require"}}, bindings=bindings, home=tmp_path / "home",
                          kind="gate", timeout=60, **places)  # fmt: skip
        assert "링크가 하나뿐인 일반 파일이 아님" in spec.refused
        with pytest.raises(G.SandboxUnavailable):
            G.wrap(command, spec, env=env, cwd=worktree)
