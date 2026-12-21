"""T-196: the macOS rules that keep system services from connecting, running or writing for an
isolated command, and the policy view that reads them (no isolation started here)."""

from __future__ import annotations

import dataclasses
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_dev.adapters import gate_sandbox as G
from agent_dev.adapters import preview_capture as PC
from agent_dev.adapters import sandbox_ipc
from agent_dev.adapters import sandbox_view as V

posix_only = pytest.mark.skipif(os.name == "nt", reason="the policy view is read from macOS and Linux policies")
RULES = (
    '(deny mach-lookup (xpc-service-name-prefix ""))',
    '(deny mach-lookup (global-name "com.apple.nsurlsessiond") (global-name "com.apple.nsurlsessiond-launchondemand"))',
    '(deny mach-lookup (global-name-prefix "com.apple.quicklook"))',
    "(deny user-preference-write)",
)


def layout(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    config = tmp_path / "proj" / ".agent-dev"
    locations = SimpleNamespace(environment_file=config / "environment.json", oauth_dir=config / "oauth", config_root=config,
                                worktree_root=config / "runtime" / "worktrees", state_db=config / "state.db")  # fmt: skip
    worktree = config / "runtime/worktrees/T/s"
    worktree.mkdir(parents=True)
    (tmp_path / "m" / "cli" / "claude").mkdir(parents=True)
    bindings = {"s": {"worktree": str(worktree), "path": str(tmp_path / "proj"), "common_dir": str(tmp_path / "proj/.git")}}
    return {"locations": locations, "bindings": bindings, "home": home, "management": tmp_path / "m", "default_home": tmp_path / "d"}


def every_kind(tmp_path) -> dict:
    """One spec of each kind DevRoster isolates on macOS, as its callers make them."""
    base = layout(tmp_path)
    resolved = {"verification": {"sandbox": "prefer"}}
    staged = tmp_path / "staged"
    staged.mkdir()
    made = {kind: G.spec_for(resolved, kind=kind, **base) for kind in ("gate", "check", "hook")}
    made["preview"] = G.spec_for(resolved, kind="preview", network=True, **base)
    made["cli"] = G.spec_for(resolved, kind="cli", app_home=str(tmp_path / "m" / "cli" / "claude"), app_tool="claude", **base)
    made["mcp"] = G.spec_for(resolved, kind="mcp", cache_only=True, **{**base, "bindings": {}})
    made["scan"] = G.spec_for(resolved, kind="scan", readable=(str(staged),), **base)
    made["read_only"] = dataclasses.replace(made["gate"], read_only=True)
    return made


def test_the_rules_are_these_exact_lines_one_per_rule():
    """One line each, so a test can run a command with one of them removed (``_without``)."""
    assert sandbox_ipc.SYSTEM_SERVICES == RULES
    assert all(rule in sandbox_ipc.SERVICES for rule in RULES)
    assert all(rule.count("\n") == 0 for rule in RULES)


@pytest.mark.parametrize("network", [False, True])
def test_every_kind_carries_the_rules(tmp_path, network):
    for name, spec in every_kind(tmp_path).items():
        lines = G.darwin_profile(dataclasses.replace(spec, network=network))[0].splitlines()
        assert all(rule in lines for rule in RULES), name
        assert lines[-2:] == list(sandbox_ipc.PROCESS_INFO), name  # the services come before the last rules


@posix_only
def test_the_policy_view_reads_every_kinds_real_profile(tmp_path):
    """A rule of an operation the view does not know refuses every capture (``place_unknown``)."""
    for name, spec in every_kind(tmp_path).items():
        assert not spec.refused, (name, spec.refused)
        assert V.write_view(spec, platform="darwin").rules, name
    assert "user-preference-write" in V.OTHER_OPS and "user-preference-write" not in V.WRITE_OPS


@posix_only
def test_the_capture_reads_the_preview_isolation_with_the_rules(tmp_path, monkeypatch):
    base = layout(tmp_path)
    resolved = {"verification": {"sandbox": "prefer"}, "repositories": base["bindings"]}
    store = SimpleNamespace(snapshot=lambda task: {"resolved": resolved})
    made = G.spec_for(resolved, kind="preview", network=True, **base)
    monkeypatch.setattr(G, "spec_maker", lambda *a, **k: lambda network, timeout: made)
    assert RULES[-1] in G.darwin_profile(made)[0]
    found = PC.places(SimpleNamespace(store=store, config_root=None, task_id="T"), platform="darwin")  # no place_unknown
    assert found.view.rules


def test_a_command_without_the_network_still_reaches_its_own_local_servers(tmp_path):
    lines = G.darwin_profile(every_kind(tmp_path)["gate"], ((), ()))[0].splitlines()
    allow = '(allow network-outbound (remote ip "localhost:*"))'
    assert allow in lines
    refused = [lines.index(f'(deny network-outbound (remote ip "*:{port}"))') for port in sandbox_ipc.DEBUG_PORTS]
    assert lines.index(allow) < min(refused)  # later rules win: every address of a debugging port refused
    assert all(lines.index(rule) < lines.index(allow) for rule in RULES)  # services do not touch the network rules


def test_the_rules_are_macos_only(tmp_path):
    spec = every_kind(tmp_path)["gate"]
    text = " ".join(G.bwrap_args(spec, environ={"PATH": "/usr/bin"}, uid=501))
    assert "user-preference" not in text and "xpc-service" not in text
    assert Path(sandbox_ipc.__file__).read_text(encoding="utf-8").count("(deny user-preference-write)") == 1
