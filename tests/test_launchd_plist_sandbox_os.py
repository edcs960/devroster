"""The launchd override file on a real Mac (T-197 (A) ②a2, P5): what the watch reads outside the
isolation, and that code inside it cannot read the file's contents.

Read-only: ``launchctl print-disabled`` and the file are read, nothing is changed, and no name or
value is printed (only counts are compared). macOS only; skipped where the isolation cannot run,
unless DEVROSTER_SANDBOX_TESTS=required (CI).
"""

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

if sys.platform != "darwin":
    pytest.skip("launchd is macOS only", allow_module_level=True)

from agent_dev.adapters import gate_sandbox as G
from agent_dev.adapters import launchd_reads, sandbox_ipc
from agent_dev.adapters import launchd_watch as lw
from agent_dev.domain import launchd_overrides as lo

G._cache.clear()
TOOL, REASON = G.available()
if TOOL is None:
    if os.environ.get("DEVROSTER_SANDBOX_TESTS") == "required":
        raise RuntimeError(f"isolation is required here but unavailable: {REASON}")
    pytest.skip(f"isolation unavailable: {REASON}", allow_module_level=True)

PLIST = Path(launchd_reads.PLIST_FOLDER) / f"disabled.{os.getuid()}.plist"


def spec(tmp_path, kind):
    root = tmp_path.resolve()
    home, source = root / "home", root / "src"
    config = source / ".agent-dev"
    worktree = config / "runtime" / "worktrees" / "T" / "src"
    for folder in (home, root / "mgmt" / "cli" / "claude", source / ".git", worktree, root / "defhome"):
        folder.mkdir(parents=True, exist_ok=True)
    locations = SimpleNamespace(environment_file=config / "environment.json", oauth_dir=config / "oauth",
                                config_root=config, worktree_root=config / "runtime" / "worktrees",
                                state_db=config / "state.db")  # fmt: skip
    bindings = {"src": {"worktree": str(worktree), "path": str(source), "common_dir": str(source / ".git")}}
    extra = {"app_home": root / "mgmt" / "cli" / "claude"} if kind == "cli" else {}
    made = G.spec_for({"verification": {"sandbox": "require"}}, bindings=bindings, locations=locations, home=home,
                      management=root / "mgmt", default_home=root / "defhome", kind=kind, timeout=10, **extra)  # fmt: skip
    assert not made.refused, made.refused
    return made, worktree, {"PATH": "/usr/bin:/bin", "HOME": str(home), "LANG": "C"}


def test_the_override_file_is_in_the_isolation_s_refused_reads():
    assert str(PLIST) in sandbox_ipc.launchd_places()
    assert str(PLIST) in sandbox_ipc.key_places(Path.home())


@pytest.mark.parametrize("kind", ["gate", "cli"])
def test_code_inside_the_isolation_cannot_read_the_override_file(tmp_path, kind):
    if not PLIST.exists():
        pytest.skip("this account has no override file yet")
    made, cwd, env = spec(tmp_path, kind)
    wrapped = G.wrap(["/bin/cat", str(PLIST)], made, env=env, cwd=cwd)
    try:
        assert wrapped.isolation["state"] == "isolated"
        inside = subprocess.run(wrapped.argv, cwd=cwd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                timeout=60, check=False).returncode  # fmt: skip
    finally:
        wrapped.release()
    assert inside != 0  # the contents stay unread; only the file's existence and size may show


def test_outside_the_file_matches_what_launchctl_prints():
    """The watch's cross-check reads ``True`` as disabled: every name printed once and kept in the
    file has the same value in both (counts only, nothing printed)."""
    if not os.access(PLIST, os.R_OK):
        pytest.skip("the override file does not read here (the watch then uses the output alone)")
    kept = lw.PlistReader(os.getuid())()
    assert kept is not None
    printed = lw.read_domain("gui", os.getuid())
    if printed.state not in (lo.OK, lo.PARTIAL):
        pytest.skip("print-disabled did not read here")
    check = lo.verify(printed, kept)
    assert check is not None  # not inverted
    differ = [label_id for label_id, value in printed.values.items() if label_id in kept.values and kept.values[label_id] != value]
    assert len(differ) == 0
