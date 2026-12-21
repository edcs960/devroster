"""T-182 D3 on the real isolation: a command does not read the account's default browser profile.

The profile's cookie file is there before the command, or written after its Spec was made (a browser
started meanwhile); neither is read inside, while a file next to the profiles is. Everything lives
under the test's account home (DEVROSTER_TEST_ACCOUNT_HOME) and a fake home.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

from agent_dev.adapters import gate_sandbox as G
from agent_dev.core import user_places

if sys.platform != "darwin":  # Linux: the test's account home is under /tmp, private inside bwrap anyway, so
    # nothing would be proven here. The Linux folders are checked on the bwrap arguments
    # (test_browser_profiles); a run on the real tool is not measured here.
    pytest.skip("measured on the macOS isolation", allow_module_level=True)

G._cache.clear()
TOOL, REASON = G.available()
if TOOL is None:
    if os.environ.get("DEVROSTER_SANDBOX_TESTS") == "required":
        raise RuntimeError(f"isolation is required here but unavailable: {REASON}")
    pytest.skip(f"isolation unavailable: {REASON}", allow_module_level=True)

READ = "import sys\nfor p in sys.argv[1:]:\n    try: print('read', open(p, encoding='utf-8').read())\n    except OSError as e: print('blocked', e.errno)"
PROFILE = "Library/Application Support/Google/Chrome"


@pytest.mark.parametrize("when", ["before", "after the spec"])
def test_the_default_profile_is_not_read_inside(tmp_path, when):
    account = Path(user_places.account_home())
    profile = account / PROFILE / "Default"
    plain = account / "notes.txt"
    plain.parent.mkdir(parents=True, exist_ok=True)
    plain.write_text("plain", encoding="utf-8")
    if when == "before":
        profile.mkdir(parents=True)
        (profile / "Cookies").write_text("session-cookie", encoding="utf-8")
    worktree = tmp_path / "wt" / "T" / "src"
    worktree.mkdir(parents=True)
    bindings = {"source": {"worktree": str(worktree), "path": str(tmp_path / "src"), "common_dir": str(tmp_path / "src" / ".git")}}
    spec = G.spec_for({"verification": {"sandbox": "require"}}, bindings=bindings, home=tmp_path / "home",
                      management=tmp_path / "mgmt", default_home=tmp_path / "defhome", timeout=10)  # fmt: skip
    assert not spec.guard_refused and not spec.refused, (spec.guard_refused, spec.refused)
    if when != "before":  # a browser started after the Spec was made
        profile.mkdir(parents=True, exist_ok=True)
        (profile / "Cookies").write_text("session-cookie", encoding="utf-8")
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path / "home")}
    wrapped = G.wrap([sys.executable, "-I", "-c", READ, str(profile / "Cookies"), str(plain)], spec, env=env, cwd=str(worktree))
    try:
        assert wrapped.isolation["state"] == "isolated"
        result = subprocess.run(wrapped.argv, check=False, capture_output=True, text=True, encoding="utf-8", timeout=60,
                                env=env, cwd=str(worktree), pass_fds=wrapped.fds)  # fmt: skip
    finally:
        wrapped.release()
    lines = result.stdout.splitlines()
    assert result.returncode == 0 and len(lines) == 2, result.stdout + result.stderr
    assert lines[0].startswith("blocked") and "session-cookie" not in result.stdout, lines
    assert lines[1] == "read plain", lines  # the control: the same home, outside the profile
