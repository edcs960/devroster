"""T-198 PR③ RG·S3: the rendered isolation of representative cases, fixed to files made from the code
before the judgement moved (origin/main 816625eb). Rules and mounts, and their order, are the
renderers' own: a change to either shows here as a difference in the expected file.

Made again with ``DEVROSTER_REGEN_GOLDEN=1`` (only when a change of the rendering is intended; the
difference goes into the PR and its review)."""

import dataclasses
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

from agent_dev.adapters import gate_sandbox as G
from agent_dev.adapters import sandbox_ipc as I

GOLDEN = Path(__file__).parent / "golden" / "sandbox_render"
REGEN = os.environ.get("DEVROSTER_REGEN_GOLDEN") == "1"
HEX = "0123456789abcdef"

# Both renderers are plain functions; the expected files are made on macOS (its case folding and its
# /private/tmp), so they are compared there. The folders above the case are the same on every Mac.
macos_only = pytest.mark.skipif(sys.platform != "darwin", reason="the expected files are macOS renderings")


@pytest.fixture
def root():
    made = Path(os.path.realpath(tempfile.mkdtemp(prefix="drtgolden", dir="/private/tmp")))
    yield made
    shutil.rmtree(made, ignore_errors=True)


def _places(root: Path) -> dict:
    home, mgmt, ut = root / "home", root / "mgmt", root / "ut"
    cli = mgmt / "cli"
    places = {
        "home": home, "mgmt": mgmt, "cli": cli, "ut": ut,
        "cache_root": root / "caches", "tmp_root": root / "drs",
        "claude": cli / "claude", "gemini": cli / "gemini",
    }  # fmt: skip
    for folder in (home / ".ssh", home / "tmp" / "server", home / ".config", mgmt / "credentials", cli / "claude-settings",
                   cli / "pytest-observe" / HEX / "plugin", cli / "scan" / HEX, places["claude"] / "sessions" / "s1",
                   places["claude"] / "projects", places["gemini"] / ".gemini", ut / "T" / "gemini" / "ide", root / "wt1",
                   root / "wt2", root / "caches" / "abc", root / "caches" / ".locks", root / "caches" / ".state",
                   root / "drs" / "abc", root / "guard", root / "src" / ".git"):  # fmt: skip
        folder.mkdir(parents=True, exist_ok=True)
    for file in (home / ".zshrc", cli / "claude-settings" / "s.json", cli / "pytest-observe" / HEX / "observations.json",
                 places["claude"] / ".claude.json", places["gemini"] / ".gemini" / "settings.json", root / "docker.sock"):  # fmt: skip
        file.write_text("x", encoding="utf-8")
    return {k: str(v) for k, v in places.items()}


def _base(root: Path, p: dict, **extra) -> G.Spec:
    home = p["home"]
    spec = G.Spec(
        mode="require", kind="gate", ui_ports=(8765,),
        writable=(str(root / "wt1"), str(root / "wt2")),
        protected_read=(f"{home}/.ssh", f"{p['mgmt']}/credentials", f"{p['cache_root']}/.locks", f"{p['cache_root']}/.state"),
        content_read=(p["mgmt"],),
        protected_write=(p["mgmt"], f"{home}/.zshrc", str(root / "src"), str(root / "src" / ".git")),
        pinned=(home, p["mgmt"], str(root / "src")),
        guarded=(str(root / "guard"),),
        home=(home,),
        cache=f"{p['cache_root']}/abc", cache_root=p["cache_root"],
        user_tmp=p["ut"], tmp_root=p["tmp_root"], tmp=f"{p['tmp_root']}/abc",
        docker=(str(root / "docker.sock"),),
    )  # fmt: skip
    return dataclasses.replace(spec, **extra)


def _cases(root: Path) -> dict:
    p = _places(root)
    home, cli = p["home"], p["cli"]
    run = f"{cli}/pytest-observe/{HEX}"
    rg1 = _base(
        root, p, kind="cli",
        reopen=(f"{home}/tmp",),
        protected_write=(p["mgmt"], f"{home}/.zshrc", str(root / "src"), str(root / "src" / ".git"), f"{home}/tmp/server"),
        app_home=p["claude"], app_own=f"{p['claude']}/sessions/s1", app_kept=(f"{p['claude']}/.claude.json",),
        app_hidden=(f"{p['claude']}/projects",), app_tool="claude",
        readable=(f"{cli}/claude-settings/s.json", f"{run}/plugin"), writable_again=(f"{run}/observations.json",),
    )  # fmt: skip
    rg2 = _base(
        root, p, kind="cli", reopen=(f"{home}/tmp",), app_home=p["gemini"], app_tool="gemini",
        app_read=(f"{p['gemini']}/.gemini/settings.json",),
    )  # fmt: skip
    rg3_mcp = _base(root, p, kind="mcp", cache_only=True, writable=(), reopen=())
    rg3_scan = dataclasses.replace(_base(root, p, kind="scan", read_only=True, readable=(f"{cli}/scan/{HEX}",)),
                                   writable=(), protected_write=(), pinned=())  # fmt: skip
    return {"rg1_claude_session": rg1, "rg2_gemini": rg2, "rg3_mcp": rg3_mcp, "rg3_scan": rg3_scan}


def _held(value, root: Path):
    if isinstance(value, dict):
        return {k: _held(v, root) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_held(v, root) for v in value]
    return value.replace(str(root), "<ROOT>").replace(re.escape(str(root)), "<ROOT>") if isinstance(value, str) else value


def _placeheld(value, root: Path):
    return json.dumps(_held(value, root), ensure_ascii=False, indent=1, sort_keys=True)


def _render(spec: G.Spec, root: Path, monkeypatch) -> dict:
    profile, params = G.darwin_profile(spec)
    monkeypatch.setattr(I, "LINUX_FRESH", (str(root / "no-fresh"),))
    args = G.bwrap_args(spec, environ={}, uid=None)
    monkeypatch.setattr(I, "LINUX_FRESH", (str(root),))  # everything here is in a mount made new
    fresh = G.bwrap_args(spec, environ={}, uid=None)
    return {"darwin": {"profile": profile.splitlines(), "params": params}, "bwrap": args, "bwrap_fresh_root": fresh}


def _check(name: str, value, root: Path, key: str = ""):
    text = _placeheld(value, root) + "\n"
    text = text.replace(key, "<KEY>") if key else text  # the cache key: from where the case was made
    assert str(Path.home()) not in text.replace("<ROOT>", ""), "a real user folder in the rendered isolation"
    path = GOLDEN / f"{name}.json"
    if REGEN:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    assert path.read_text(encoding="utf-8") == text


@macos_only
@pytest.mark.parametrize("name", ["rg1_claude_session", "rg2_gemini", "rg3_mcp", "rg3_scan"])
def test_the_rendered_isolation_of_each_case_is_as_fixed(root, monkeypatch, name):
    spec = _cases(root)[name]
    _check(name, _render(spec, root, monkeypatch), root)


# ---- S3: spec_for to its rendering (macOS: its temporary folders are only made there) --------------


def _spec_for(root: Path, monkeypatch, *, environ=None, **extra) -> G.Spec:
    p = _places(root)
    monkeypatch.setattr(I, "guard_places", lambda platform=None: (str(root / "guard"),))
    monkeypatch.setattr(I, "prepare_guards", lambda places, managed: "")
    bindings = {"src": {"worktree": str(root / "wt1"), "path": str(root / "src"), "common_dir": str(root / "src" / ".git")}}
    resolved = {"verification": {"sandbox": "require"}}
    environ = {I.TMP_OVERRIDE: p["tmp_root"], "XDG_CACHE_HOME": str(root / "xdg"), **(environ or {})}
    return G.spec_for(resolved, bindings=bindings, home=p["home"], management=p["mgmt"], default_home=str(root / "defhome"),
                      environ=environ, passwd_home=p["home"], tempdir=extra.pop("tempdir", str(root / "systmp")),
                      user_tmp=p["ut"], cache_anchor=str(root / "src"), timeout=10, **extra)  # fmt: skip


def _s3_cases(root: Path, monkeypatch) -> dict:
    p = _places(root)
    home, cli = p["home"], p["cli"]
    (root / "systmp").mkdir(exist_ok=True)
    (Path(home) / ".config").mkdir(exist_ok=True)
    cases = {
        "s3_basic": lambda: _spec_for(root, monkeypatch),
        "s3_home_tmp": lambda: _spec_for(root, monkeypatch, tempdir=f"{home}/tmp"),
        "s3_claude": lambda: _spec_for(root, monkeypatch, kind="cli", app_home=p["claude"], app_own=None,
                                       app_kept=(f"{p['claude']}/.claude.json",), readable=(f"{cli}/claude-settings/s.json",)),
        "s3_gemini": lambda: _spec_for(root, monkeypatch, kind="cli", app_home=p["gemini"], app_tool="gemini"),
        "s3_scan_gate": lambda: _spec_for(root, monkeypatch, kind="gate", readable=(f"{cli}/pytest-observe/{HEX}/plugin",),
                                          writable_again=(f"{cli}/pytest-observe/{HEX}/observations.json",)),
        "s3_mcp": lambda: _spec_for(root, monkeypatch, kind="mcp", cache_only=True),
        "s3_network": lambda: _spec_for(root, monkeypatch, kind="check", network=True),
    }  # fmt: skip
    return cases


def _ours(spec: G.Spec, root: Path) -> G.Spec:
    """Only what the case made: what this account and this checkout add (the real home's key folders,
    the running Python's) differ by machine and are left out on both sides."""
    mine = lambda p: not os.path.isabs(p) or p.startswith(str(root))
    lists = {k: tuple(p for p in v if mine(p)) for k, v in spec.to_json().items()
             if isinstance(v, (list, tuple)) and v and all(isinstance(p, str) for p in v)}  # fmt: skip
    return dataclasses.replace(spec, **lists, ui_ports=(8765,))


@macos_only
@pytest.mark.parametrize("name", ["s3_basic", "s3_home_tmp", "s3_claude", "s3_gemini", "s3_scan_gate", "s3_mcp", "s3_network"])
def test_spec_for_and_its_rendering_are_as_fixed(root, monkeypatch, name):
    spec = _ours(_s3_cases(root, monkeypatch)[name](), root)
    _check(name, {"spec": spec.to_json(), **_render(spec, root, monkeypatch)}, root, os.path.basename(spec.cache))
