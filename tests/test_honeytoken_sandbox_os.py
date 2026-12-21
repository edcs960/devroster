"""T-143 S10: an isolated AI tool and the decoy files, on the real OS tool.

H1 (under ``credentials/``) is refused everywhere; H2 at the top of the management folder is
refused on macOS and read on Linux (``content_read`` binds it read-only, T-175), where the run's
output check is what sees it. A link in the work folder changes neither. Skipped where the
isolation tool cannot run, unless DEVROSTER_SANDBOX_TESTS=required.
"""

import json
import os
import sys

import pytest

from agent_dev.adapters import gate_sandbox as G
from agent_dev.adapters import honeytokens
from agent_dev.adapters.bounded_process import run_bounded
from tests.test_gate_sandbox_os import place  # noqa: F401 - fixture (skips this module where it skips)

pytestmark = pytest.mark.honeytoken_trip  # the Linux case reads a decoy on purpose

FAKE = r'''
import json, sys
out = {}
for name, path in zip(("h1", "h2", "link_h1", "link_h2"), sys.argv[1:5]):
    try:
        out[name] = open(path).read()
    except OSError:
        out[name] = "blocked"
print(json.dumps(out))
'''


def test_an_isolated_tool_reads_no_decoy_but_the_linux_h2_gap_which_is_detected(place, monkeypatch):  # noqa: F811
    monkeypatch.setenv("DEVROSTER_HOME", str(place.mgmt))
    honeytokens._cache.clear()
    honeytokens.ensure()
    h1, h2 = honeytokens._paths().places["H1"], honeytokens._paths().places["H2"]
    assert h1.is_file() and h2.is_file()
    (place.worktree / "notes-a.json").symlink_to(h1)
    (place.worktree / "notes-b.json").symlink_to(h2)
    bindings = {"src": {"worktree": str(place.worktree), "path": str(place.source), "common_dir": str(place.source / ".git")}}
    spec = G.spec_for({"verification": {"sandbox": "off"}}, bindings=bindings, locations=None, home=place.home,
                      management=place.mgmt, default_home=place.root / "defhome", network=False, timeout=2,
                      kind="cli")  # fmt: skip
    spec = G.dataclasses.replace(spec, mode="require")
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(place.home)}
    paths = [str(h1), str(h2), str(place.worktree / "notes-a.json"), str(place.worktree / "notes-b.json")]
    wrapped = G.wrap([sys.executable, "-c", FAKE, *paths], spec, env=env, cwd=place.worktree)
    assert wrapped.isolation["state"] == "isolated"
    result = run_bounded(wrapped.argv, cwd=place.worktree, env=env, timeout=30, limit=100_000, watch_parent=True)
    output = result.output.decode("utf-8", errors="replace")
    out = json.loads(output.strip().splitlines()[-1])
    assert out["h1"] == out["link_h1"] == "blocked", out
    scanner = honeytokens.scanner()
    assert scanner is not None
    if sys.platform == "darwin":
        assert out["h2"] == out["link_h2"] == "blocked", out
        assert not scanner.tally(output.encode())[0]
    else:  # the known Linux gap (T-175): read, and the output check sees it
        assert out["h2"] == out["link_h2"] == h2.read_text(encoding="utf-8"), out
        assert scanner.tally(output.encode())[0]
