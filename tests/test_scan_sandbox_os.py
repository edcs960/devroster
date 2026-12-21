"""T-159: the scanner's staged copy lives in DevRoster's CLI folder (protected in every isolation)
and is read again inside the scan's real isolation (macOS sandbox-exec, Linux bwrap), never written;
the rest of the CLI folder stays unreadable. Uses the test's own DEVROSTER_HOME (conftest)."""

import os
import subprocess
import sys

import pytest

from agent_dev.adapters import gate_sandbox as G
from agent_dev.adapters import scan_staging, security_scan
from agent_dev.core.cli_home import app_home

if os.name == "nt":
    pytest.skip("no isolation on Windows", allow_module_level=True)

G._cache.clear()
TOOL, REASON = G.available()
if TOOL is None:
    if os.environ.get("DEVROSTER_SANDBOX_TESTS") == "required":
        raise RuntimeError(f"isolation is required here but unavailable: {REASON}")
    pytest.skip(f"isolation unavailable: {REASON}", allow_module_level=True)

PROBE = """
import pathlib, sys
copy, other = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
print("read", copy.joinpath("a.txt").read_text())
for name, act in (("other", lambda: other.read_text()), ("write", lambda: copy.joinpath("b.txt").write_text("x"))):
    try:
        act()
        print(name, "ok")
    except OSError:
        print(name, "denied")
"""


def test_the_staged_copy_is_read_inside_the_scan_isolation_and_nothing_else_in_the_cli_folder(tmp_path):
    other = app_home() / "cli" / "claude-settings" / "secret.json"
    other.parent.mkdir(parents=True, exist_ok=True)
    other.write_text("SECRET", encoding="utf-8")
    with scan_staging.staging() as (staged, home):
        (staged.root / "a.txt").write_text("COPY", encoding="utf-8")
        spec = security_scan._spec(None, staged.root.parent)
        assert spec.readable == (os.path.realpath(staged.root.parent),) and not spec.refused
        env = {"PATH": "/usr/bin:/bin", "HOME": str(home)}
        wrapped = G.wrap([sys.executable, "-I", "-c", PROBE, str(staged.root), str(other)], spec, env=env, cwd=staged.root)
        result = subprocess.run(wrapped.argv, check=False, env=env, cwd=staged.root, capture_output=True, text=True, timeout=60)
        assert wrapped.isolation["state"] == "isolated", wrapped.isolation
        assert result.stdout.split("\n")[:3] == ["read COPY", "other denied", "write denied"], (result.stdout, result.stderr)
        assert not (staged.root / "b.txt").exists()


def test_a_link_in_place_of_the_staged_folder_is_refused_not_followed(tmp_path):
    with scan_staging.staging() as (staged, _home):
        folder = staged.root.parent
        fake = folder.parent / ("f" * 16)
        fake.symlink_to(tmp_path)
        try:
            spec = security_scan._spec(None, fake)
            assert spec.readable == () and "실제 폴더가 아님" in spec.refused
            with pytest.raises(G.SandboxUnavailable):
                G.wrap([sys.executable, "-c", "pass"], spec, env={"PATH": "/usr/bin:/bin"}, cwd=tmp_path)
        finally:
            fake.unlink()


def test_a_scan_whose_copy_cannot_be_read_again_says_it_did_not_scan(monkeypatch):
    monkeypatch.setattr(security_scan, "scanner", lambda home, forbidden=(): ("/bin/echo", {}, "safe-anything 1.1.0"))
    with scan_staging.staging() as (staged, home):
        fake = staged.root.parent.parent / ("e" * 16)
        fake.symlink_to(staged.root.parent, target_is_directory=True)
        try:
            moved = type(staged)(fake / "copy")
            result = security_scan.run(moved, home)
        finally:
            fake.unlink()
    assert result["state"] == "실패" and "검사 사본을 격리 안에서 읽게 하지 못해" in result["reason"], result
