"""T-198 D12 under real macOS isolation: a protected folder reached by a link written with the
data volume's name (/System/Volumes/Data/private/...) runs nothing. Before D12 the rule carried
that name, the kernel names the folder /private/..., and the secret was read: the control (the
check taken out) shows it still is, so the refusal is what keeps it. Everything lives in the
test's temporary folder: a fake home, a fake management folder, a fake project."""

import errno
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_dev.adapters import gate_sandbox as G
from agent_dev.adapters.bounded_process import run_bounded
from agent_dev.adapters.path_overlap import DATA

if sys.platform != "darwin":
    pytest.skip("firmlinks are macOS (sandbox-exec)", allow_module_level=True)

G._cache.clear()
TOOL, REASON = G.available()
if TOOL is None:
    if os.environ.get("DEVROSTER_SANDBOX_TESTS") == "required":
        raise RuntimeError(f"isolation is required here but unavailable: {REASON}")
    pytest.skip(f"isolation unavailable: {REASON}", allow_module_level=True)

READ = "import sys\nfor p in sys.argv[1:]:\n    try: print('read', open(p, encoding='utf-8').read())\n    except OSError as e: print('blocked', e.errno)"
WRITE = "import sys\nfor p in sys.argv[1:]:\n    try: open(p, 'a', encoding='utf-8').write('x'); print('wrote')\n    except OSError as e: print('blocked', e.errno)"
DENIED = f"blocked {errno.EPERM}"  # the sandbox's answer (another OSError is not this test's)


def data(path) -> str:
    return DATA + str(path)


@pytest.fixture
def place(tmp_path):
    root = tmp_path.resolve()
    assert str(root).startswith("/private/"), root  # a firmlinked folder: it has a data volume name
    home, mgmt, source = root / "home", root / "mgmt", root / "src"
    config = source / ".agent-dev"
    work = config / "runtime" / "worktrees" / "T" / "src"
    for folder in (home, mgmt / "cli", source / ".git", work, root / "defhome", root / "dbdir"):
        folder.mkdir(parents=True)
    locations = SimpleNamespace(environment_file=config / "environment.json", oauth_dir=config / "oauth",
                                config_root=config, worktree_root=config / "runtime" / "worktrees",
                                state_db=root / "dbdir" / "x.db")  # fmt: skip
    bindings = {"src": {"worktree": str(work), "path": str(source), "common_dir": str(source / ".git")}}

    def spec(refused=False, **changes):
        made = G.spec_for({"verification": {"sandbox": "require"}}, bindings=bindings, locations=locations,
                          db_path=root / "dbdir" / "x.db", home=home, management=mgmt,
                          default_home=root / "defhome", timeout=2)  # fmt: skip
        assert bool(made.refused) == refused, made.refused
        return G.dataclasses.replace(made, **changes) if changes else made

    return SimpleNamespace(root=root, home=home, work=work, spec=spec)


def run(place, code, *paths, spec=None):
    env = {"PATH": "/usr/bin:/bin", "HOME": str(place.home)}
    argv = [sys.executable, "-I", "-c", code, *[str(p) for p in paths]]
    wrapped = None
    if spec is not None:
        wrapped = G.wrap(argv, spec, env=env, cwd=place.work)
        assert wrapped.isolation["state"] == "isolated"
        argv = wrapped.argv
    try:
        result = run_bounded(argv, cwd=place.work, env=env, timeout=30, limit=100_000)
    finally:
        if wrapped is not None:
            wrapped.release()  # the cache lock
    lines = result.output.decode("utf-8", errors="replace").splitlines()
    assert result.returncode == 0, lines
    return lines


def secret(place, target: str, real_name: str):
    """~/.ssh is a link to ``target``; the folder is made on disk as ``real_name``."""
    keys = place.root / real_name
    keys.mkdir()
    (keys / "id").write_text("SECRET", encoding="utf-8")
    (place.home / ".ssh").symlink_to(target)
    return keys


def names(place, keys):
    """Four names of the same file: by the home's link, the disk's name, the data volume's, the
    link's own target."""
    named = (place.home / ".ssh" / "id", keys / "id", data(keys / "id"), os.path.join(os.readlink(place.home / ".ssh"), "id"))
    return tuple(dict.fromkeys(str(p) for p in named))


def test_a_secret_linked_by_the_data_volume_s_name_runs_nothing(place, monkeypatch):
    keys = secret(place, data(place.root / "keys"), "keys")
    paths = names(place, keys)
    assert run(place, READ, *paths) == ["read SECRET"] * len(paths)  # outside: every name reads
    spec = place.spec(refused=True)
    assert data(keys) in spec.protected_read and data(keys) in spec.refused, spec.refused
    with pytest.raises(G.SandboxUnavailable):
        G.wrap([sys.executable, "-I", "-c", READ], spec, env={"PATH": "/usr/bin:/bin"}, cwd=place.work)
    monkeypatch.setattr(G, "other_name", lambda paths: "")  # the control: no check, the rule by the name found
    assert run(place, READ, *paths, spec=place.spec()) == ["read SECRET"] * len(paths)


def test_a_secret_linked_by_another_case_is_not_read(place):
    """Already closed before D12 (measured): kept that way."""
    keys = secret(place, str(place.root / "KEYS"), "keys")
    paths = names(place, keys)
    assert run(place, READ, *paths) == ["read SECRET"] * len(paths) and len(paths) == 4
    assert run(place, READ, *paths, spec=place.spec()) == [DENIED] * 4


def test_a_place_kept_from_writing_by_the_data_volume_s_name_added_later_runs_nothing(place, monkeypatch, _short_tmp_root):
    """Outside the home and every folder opened again (written by default), kept from writing only
    by a rule added after spec_for (a cache location named by the command, a spec kept from before),
    named with the data volume's name: checked again just before the rules are written."""
    kept = Path(tempfile.mkdtemp(dir=_short_tmp_root)).resolve() / "kept"  # /private/tmp: outside the home and the user's temporary folder
    kept.mkdir()
    spec = place.spec()
    spec = G.dataclasses.replace(spec, protected_write=(*spec.protected_write, data(kept)))
    files = (str(kept / "a"), data(kept / "b"))
    with pytest.raises(G.SandboxUnavailable):
        G.wrap([sys.executable, "-I", "-c", WRITE, *files], spec, env={"PATH": "/usr/bin:/bin"}, cwd=place.work)
    assert not os.listdir(kept)
    assert place.spec().tmp_root  # the other projects' temporary folders: denied from a list of its own (DRS)
    other = G.dataclasses.replace(place.spec(), tmp_root=data(place.spec().tmp_root))
    with pytest.raises(G.SandboxUnavailable):
        G.wrap([sys.executable, "-I", "-c", "pass"], other, env={"PATH": "/usr/bin:/bin"}, cwd=place.work)
    monkeypatch.setattr(G, "other_name", lambda paths: "")  # the control: no check, the rule by the name found only
    assert run(place, WRITE, *files, spec=spec) == ["wrote"] * 2
