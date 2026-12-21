"""The launch-key folder hidden in every isolation, and new keys held for older runs (T-182 PR①b: D31, D33).

conftest.py gives every test a temporary account home (``DEVROSTER_TEST_ACCOUNT_HOME``), so the
launch-key folder here is never the developer's real one.
"""

import json
import os
import shutil
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from agent_dev import __version__, app
from agent_dev.adapters import cli_sandbox, gate_sandbox, launch_hold, sandbox_ipc, security_scan
from agent_dev.core import user_places
from agent_dev.storage import process_registry
from agent_dev.storage.process_registry import ProcessRegistry
from agent_dev.ui import session

posix_only = pytest.mark.skipif(os.name == "nt", reason="no isolation on Windows")


def launch_root() -> Path:
    return user_places.launch_root()


def broken():
    """Nothing can be made there: the folder above it is a file."""
    root = launch_root()
    if root.exists():
        shutil.rmtree(root)
    root.parent.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(root.parent)
    root.parent.parent.mkdir(parents=True, exist_ok=True)
    root.parent.write_text("not a folder", encoding="utf-8")


def make_spec(tmp_path, mode="require"):
    return gate_sandbox.spec_for({"verification": {"sandbox": mode}}, bindings={}, home=tmp_path / "home",
                                 management=tmp_path / "management", default_home=tmp_path / "default", user_tmp="")  # fmt: skip


@pytest.fixture
def no_tool(monkeypatch):
    """Isolation tool lookups fail the test: a refusal must come first."""
    monkeypatch.setattr(gate_sandbox, "available", lambda **_: pytest.fail("the tool was looked at"))


@pytest.fixture
def bwrap(monkeypatch):
    monkeypatch.setattr(gate_sandbox, "available", lambda **_: ("bwrap", ""))


def hidden_at(argv, place) -> bool:
    return any(argv[i] == "--tmpfs" and argv[i + 1] == place for i in range(len(argv) - 1))


# --- D31: made before the isolation, refused when it cannot be -------------------------


@posix_only
def test_building_an_isolation_makes_the_launch_folder_and_carries_it(tmp_path):
    spec = make_spec(tmp_path)
    # Linux also guards the browsers' own folders
    assert spec.guarded[0] == str(launch_root()) and not spec.guard_refused
    assert sys.platform != "darwin" or len(spec.guarded) == 1
    assert launch_root().is_dir() and oct(launch_root().stat().st_mode & 0o777) == "0o700"


def test_isolation_off_makes_and_refuses_nothing(tmp_path):
    spec = make_spec(tmp_path, mode="off")
    assert spec.guarded == () and not spec.guard_refused
    assert not launch_root().exists()


@posix_only
@pytest.mark.parametrize("mode", ["require", "prefer"])
def test_a_launch_folder_that_cannot_be_made_runs_nothing_before_the_tool_is_looked_at(tmp_path, no_tool, mode):
    broken()
    spec = make_spec(tmp_path, mode)
    assert spec.guard_refused
    for call in (lambda: gate_sandbox.wrap(["true"], spec, env={}, cwd=tmp_path), lambda: gate_sandbox.require_available(spec)):
        with pytest.raises(gate_sandbox.SandboxUnavailable) as refused:
            call()
        assert "격리에서 가릴 폴더" in str(refused.value)


@posix_only
def test_a_security_scan_keeps_the_guard_refusal(tmp_path, monkeypatch):
    broken()
    spec = security_scan._spec(None, tmp_path)
    assert spec.guard_refused and not spec.refused


@posix_only
def test_a_folder_of_another_mode_is_refused(tmp_path, no_tool):
    launch_root().mkdir(parents=True, mode=0o755)
    os.chmod(launch_root(), 0o755)
    spec = make_spec(tmp_path)
    assert "0700" in spec.guard_refused


def test_a_spec_from_json_keeps_only_absolute_unlinked_guards(tmp_path):
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    value = gate_sandbox.Spec(mode="require", guarded=(str(tmp_path / "real"),)).to_json()
    value["guarded"] = [str(tmp_path / "real"), "relative/place", str(tmp_path / "link")]
    value["guard_refused"] = "why"
    spec = gate_sandbox.Spec.from_json(value)
    assert spec.guarded == (str(tmp_path / "real"),) and spec.guard_refused == "why"
    value["guard_refused"] = ""
    assert gate_sandbox.Spec.from_json(value).guard_refused  # never silently fewer hidden places


@posix_only
def test_a_folder_removed_after_the_spec_was_stored_is_made_again_and_hidden(tmp_path, bwrap):
    spec = gate_sandbox.Spec.from_json(json.loads(json.dumps(make_spec(tmp_path).to_json())))
    shutil.rmtree(launch_root())
    wrapped = gate_sandbox.wrap([shutil.which("true") or "/usr/bin/true"], spec, env={"PATH": os.environ.get("PATH", "")}, cwd=tmp_path)
    assert launch_root().is_dir()
    assert hidden_at(wrapped.argv, str(launch_root()))


@posix_only
def test_a_folder_that_cannot_be_made_again_right_before_the_start_runs_nothing(tmp_path, monkeypatch):
    spec = make_spec(tmp_path)
    broken()
    monkeypatch.setattr(gate_sandbox, "available", lambda **_: pytest.fail("the tool was looked at"))
    with pytest.raises(gate_sandbox.SandboxUnavailable, match="격리에서 가릴 폴더"):
        gate_sandbox.wrap(["true"], spec, env={}, cwd=tmp_path)


def test_the_guarded_folder_is_hidden_by_bwrap_whether_or_not_it_existed(tmp_path):
    place = str(tmp_path / "not-made")
    args = gate_sandbox.bwrap_args(gate_sandbox.Spec(mode="require", guarded=(place,)), environ={}, uid=None)
    assert hidden_at(args, place)


# --- D31 ②: entry points that run something before any wrap ---------------------------


@posix_only
@pytest.mark.parametrize("provider", ["claude_cli", "gemini_cli"])
@pytest.mark.parametrize("mode", ["require", "prefer"])
def test_an_ai_cli_stops_before_anything_of_it_runs(monkeypatch, mode, provider):
    broken()
    monkeypatch.setattr(cli_sandbox.gate_sandbox, "available", lambda **_: pytest.fail("the tool was looked at"))
    with pytest.raises(cli_sandbox.CliSandboxRefused, match="격리에서 가릴 폴더"):
        cli_sandbox.decide(mode, provider, maker=lambda *a, **k: None)


@posix_only
def test_a_failure_says_no_os_text(tmp_path):
    broken()
    why = user_places.prepare(launch_root(), tmp_path / "managed")
    assert why == user_places.UNREADY


@posix_only
def test_entry_points_outside_a_wrap_never_take_the_outer_pass(tmp_path, monkeypatch):
    """D31 ④ ⓐ: only the preparation right before a start passes an outer hiding."""
    launch_root().mkdir(parents=True)
    os.chmod(launch_root(), 0o755)
    monkeypatch.setattr(sandbox_ipc, "hidden_by_outer", lambda place, **k: True)
    with pytest.raises(cli_sandbox.CliSandboxRefused):
        cli_sandbox.decide("prefer", "claude_cli", maker=lambda *a, **k: None)
    assert sandbox_ipc.required_now(tmp_path / "managed")
    assert security_scan.current_tool() is None


@posix_only
def test_an_ai_cli_with_isolation_off_is_not_stopped():
    broken()
    assert cli_sandbox.decide("off", "claude_cli") == cli_sandbox.Decision()


@posix_only
def test_a_security_scan_runs_no_scanner_when_the_folder_cannot_be_made(tmp_path, monkeypatch):
    broken()
    monkeypatch.setattr(security_scan, "scanner", lambda *a, **k: pytest.fail("the scanner ran"))
    staged = type("Staged", (), {"root": tmp_path / "copy", "mapping": {}, "excluded": {}, "defused": 0})()
    monkeypatch.setattr(security_scan, "_shown", lambda report, *a, **k: {"report": report})
    assert "격리에서 가릴 폴더" in repr(security_scan.run(staged, tmp_path)["report"])


# --- D31 ④: a check run inside an isolated AI CLI ------------------------------------


def test_an_empty_tmpfs_right_there_counts_as_hidden_by_the_outer_isolation(tmp_path, monkeypatch):
    place = tmp_path / "launch"
    place.mkdir()
    info = tmp_path / "mountinfo"
    escaped = str(place).replace(" ", "\\040")
    info.write_text(f"36 35 0:32 / {escaped} rw,nosuid - tmpfs tmpfs rw\n", encoding="utf-8")
    def hidden():
        return sandbox_ipc.hidden_by_outer(str(place), mountinfo=str(info), platform="linux")

    assert hidden()
    (place / "key").write_text("x", encoding="utf-8")
    assert not hidden()  # something is in it: not that hiding
    info.write_text(f"36 35 0:32 / {escaped} rw - ext4 /dev/sda1 rw\n", encoding="utf-8")
    (place / "key").unlink()
    assert not hidden()


def test_a_path_whose_reading_is_denied_counts_as_hidden_on_macos(tmp_path):
    def denied(path):
        raise PermissionError(1, "Operation not permitted")

    assert sandbox_ipc.hidden_by_outer(str(tmp_path / "launch"), lstat=denied, platform="darwin")

    def refused(path):  # a plain permission denial is not a sandbox rule
        raise PermissionError(13, "Permission denied")

    assert not sandbox_ipc.hidden_by_outer(str(tmp_path / "launch"), lstat=refused, platform="darwin")
    assert not sandbox_ipc.hidden_by_outer(str(tmp_path / "launch"), platform="darwin")  # simply missing


@posix_only
def test_the_outer_hiding_passes_only_right_before_the_start_and_is_hidden_again(tmp_path, monkeypatch, bwrap):
    """D31 ④ ⓐ ⓑ: the pass is never taken when the isolation is first built nor for writing keys,
    and the folder is hidden again when it is taken."""
    launch_root().mkdir(parents=True)
    os.chmod(launch_root(), 0o755)  # what an outer tmpfs looks like to its owner check
    monkeypatch.setattr(sandbox_ipc, "hidden_by_outer", lambda place, **k: True)
    assert make_spec(tmp_path).guard_refused  # ⓐ: the first preparation
    assert session.launch_dir() is None  # ⓐ: writing keys
    places, why = sandbox_ipc.ensure_guards(())
    assert not why and str(launch_root()) in places
    spec = gate_sandbox.Spec(mode="require", guarded=places)
    wrapped = gate_sandbox.wrap([shutil.which("true") or "/usr/bin/true"], spec, env={"PATH": os.environ.get("PATH", "")}, cwd=tmp_path)
    assert hidden_at(wrapped.argv, str(launch_root()))  # ⓑ


@posix_only
def test_a_plain_open_folder_is_still_refused_right_before_the_start(tmp_path):
    launch_root().mkdir(parents=True)
    os.chmod(launch_root(), 0o755)
    why = sandbox_ipc.ensure_guards(())[1]
    assert "0700" in why


# --- D33: new keys held while a run of an older DevRoster lives ------------------------


@pytest.fixture
def records(tmp_path, monkeypatch):
    path = tmp_path / "process_registry.json"
    monkeypatch.setattr(launch_hold, "record_paths", lambda: [path])
    launch_hold.forget()
    yield path
    launch_hold.forget()


def write(path, *rows):
    path.write_text(json.dumps({"processes": list(rows)}), encoding="utf-8")


def me(**extra):
    return {"pid": os.getpid(), "start": process_registry._safe_identity(os.getpid()), **extra}


def test_a_new_run_is_recorded_with_its_isolation_version(tmp_path):
    registry = ProcessRegistry(tmp_path / "registry.json")
    registry.register(task_id="T", phase="P", pid=os.getpid(), command=["x"])
    assert registry.read()["processes"][0]["isolation_version"] == process_registry.ISOLATION_VERSION


def test_only_a_live_run_without_the_new_isolation_holds_keys(records):
    write(records, me(isolation_version=process_registry.ISOLATION_VERSION), {"pid": 999999, "start": "x"})
    assert not launch_hold.held()
    write(records, me())
    launch_hold.forget()
    assert launch_hold.held()
    write(records, me(start=None))  # alive, identity not readable: held too
    launch_hold.forget()
    assert launch_hold.held()


def test_held_keys_write_no_file_but_earlier_ones_still_work(records, monkeypatch):
    earlier = session.ticket(9, os.getpid())
    old = session.ticket(9, os.getpid(), now=0)
    write(records, me())
    launch_hold.forget()
    assert session.ticket(9, os.getpid()) is None
    monkeypatch.setattr(session, "default_opener", lambda: (lambda target: True))
    assert not session.open_in_browser("http://127.0.0.1:9", pid=os.getpid())
    root = session.launch_dir()
    assert root is not None and not list(root.glob("open-*.html"))
    assert session.pending(earlier) and session.redeem(earlier, 9)
    assert not session.redeem(old, 9)
    session.purge(now=10**10)
    assert not any(len(p.name) == 64 for p in root.iterdir())
    assert session.no_keys() == launch_hold.HELD


def test_the_run_ending_lets_keys_be_written_again(records, monkeypatch):
    write(records, me())
    launch_hold.forget()
    assert session.ticket(9, os.getpid()) is None
    monkeypatch.setattr(process_registry, "is_process_alive", lambda pid: False)
    launch_hold.forget()
    assert session.ticket(9, os.getpid())


def test_the_answer_is_remembered_for_a_few_seconds(records, monkeypatch):
    calls = []
    monkeypatch.setattr(launch_hold, "old_runs", lambda paths: calls.append(1) or 0)
    launch_hold.held(now=100.0)
    launch_hold.held(now=101.0)
    launch_hold.held(now=100.0 + launch_hold.REMEMBER_SECONDS + 0.1)
    assert len(calls) == 2


def test_a_project_kept_in_its_own_folder_is_looked_at(tmp_path, monkeypatch):
    """The usual project of the app's list: its runs are recorded next to its own database."""
    from agent_dev.adapters import registry_state, workspace_locator

    source = tmp_path / "project"
    source.mkdir()
    registry_state.state_file().parent.mkdir(parents=True, exist_ok=True)
    registry_state.state_file().write_text(json.dumps({"version": 1, "roots": [str(source)]}), encoding="utf-8")
    db = workspace_locator.state_db_path(source)
    record = db.parent / launch_hold.RECORD
    assert record in launch_hold.record_paths()
    record.parent.mkdir(parents=True, exist_ok=True)
    write(record, me())
    launch_hold.forget()
    assert launch_hold.held()
    launch_hold.forget()


def test_a_damaged_entry_skips_only_itself(tmp_path):
    from agent_dev.adapters import registry_state, workspace_locator

    source, moved = tmp_path / "project", tmp_path / "elsewhere"
    source.mkdir()
    moved.mkdir()
    registry_state.state_file().parent.mkdir(parents=True, exist_ok=True)
    roots = ["relative/place", "", "x" * 5000, ["not", "text"], "~nosuchuser_t182/x", str(source)]
    state = {"version": 1, "roots": roots, "configurations": {str(source): str(moved)}}
    registry_state.state_file().write_text(json.dumps(state), encoding="utf-8")
    paths = launch_hold.record_paths()
    assert workspace_locator.state_db_path(source).parent / launch_hold.RECORD in paths  # its own folder too
    assert moved / launch_hold.RECORD in paths  # and the folder it was mapped to
    assert moved / "studio" / launch_hold.RECORD in paths  # and its Studio
    assert source / launch_hold.RECORD not in paths and source / "studio" / launch_hold.RECORD not in paths


@pytest.mark.parametrize("registered", [False, True])
def test_files_a_repository_carries_do_not_hold_keys_back(tmp_path, registered):
    """A plain data/ or studio/data file in a project (cloned, or merged from a run) is no record,
    also when it was registered the usual way (its configuration folder is the project itself)."""
    from agent_dev.adapters import registry_state

    source = tmp_path / "project"
    source.mkdir()
    registry_state.state_file().parent.mkdir(parents=True, exist_ok=True)
    if registered:
        from agent_dev.adapters.workspace_registry import register_root

        register_root(source)
        assert registry_state.read_state()["configurations"] == {str(source.resolve()): str(source.resolve())}
    else:
        registry_state.state_file().write_text(json.dumps({"version": 1, "roots": [str(source)]}), encoding="utf-8")
    for place in (source / launch_hold.RECORD, source / "studio" / launch_hold.RECORD):
        place.parent.mkdir(parents=True, exist_ok=True)
        write(place, me())
    launch_hold.forget()
    assert not launch_hold.held()
    (source / ".agent-dev" / "data").mkdir(parents=True)
    write(source / ".agent-dev" / launch_hold.RECORD, me())  # where its runs really are recorded
    launch_hold.forget()
    assert launch_hold.held()
    launch_hold.forget()


def test_a_damaged_mapping_elsewhere_still_leaves_a_project_s_own_records_looked_at(tmp_path):
    from agent_dev.adapters import registry_state

    source = tmp_path / "project"
    (source / ".agent-dev" / "data").mkdir(parents=True)
    state = {"version": 1, "roots": [str(source)], "workspace_registry": {"revision": "broken", "workspaces": {}}}
    registry_state.state_file().parent.mkdir(parents=True, exist_ok=True)
    registry_state.state_file().write_text(json.dumps(state), encoding="utf-8")
    write(source / ".agent-dev" / launch_hold.RECORD, me())
    launch_hold.forget()
    assert launch_hold.held()
    launch_hold.forget()


def test_records_that_cannot_be_looked_at_count_as_held(monkeypatch):
    """Whatever goes wrong while reading the lists, the app still starts and writes no key."""

    def broken():
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(launch_hold, "record_paths", broken)
    launch_hold.forget()
    assert launch_hold.held()
    launch_hold.forget()


def test_every_listed_project_and_the_management_folder_are_looked_at(tmp_path, monkeypatch):
    config = tmp_path / "config"
    monkeypatch.setattr(launch_hold.storage_registry, "read", lambda: {"workspaces": {"w": {"config_root": str(config)}}})
    monkeypatch.setattr(launch_hold, "management_root", lambda: tmp_path / "managed")
    paths = launch_hold.record_paths()
    assert tmp_path / "managed" / launch_hold.RECORD in paths and config / launch_hold.RECORD in paths


# --- D33: what a start says ------------------------------------------------------------


class _Old(BaseHTTPRequestHandler):
    def do_GET(self):
        body = b'{"can_quit": true}'
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def old_listener():
    server = HTTPServer(("127.0.0.1", 0), _Old)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


def test_the_first_start_of_a_release_says_to_restart_everything_once(records):
    assert app.upgrade_notices() == [app.UPGRADED]
    assert app.upgrade_notices() == [app.UPGRADED]  # said again until it reached the screens
    app.upgrade_shown()
    assert (session.launch_dir() / f"notice-{__version__}").exists()
    assert app.upgrade_notices() == []


def test_an_older_app_still_running_is_named_each_time(records, old_listener):
    (app.app_home() / app.OLD_INSTANCE_FILE).write_text(json.dumps({"port": old_listener, "pid": os.getpid()}), encoding="utf-8")
    app.upgrade_shown()
    assert app.older_app()
    assert app.upgrade_notices() == [app.OLD_APP]
    (app.app_home() / app.OLD_INSTANCE_FILE).write_text(json.dumps({"port": old_listener, "pid": 999999}), encoding="utf-8")
    assert not app.older_app()  # its process is gone


def test_a_listener_that_fails_the_proof_is_named_and_not_handed_a_ticket(records, old_listener):
    app.instance_path(session.launch_dir()).write_text(
        json.dumps({"port": old_listener, "pid": os.getpid(), "secret": "s" * 43}), encoding="utf-8")  # fmt: skip
    found, unproven = app.find_instance()
    assert found is None and unproven
    assert app.OLD_APP in app.upgrade_notices(unproven=unproven)


def test_a_run_of_an_older_release_is_named_at_the_start(records):
    write(records, me())
    launch_hold.forget()
    app.upgrade_shown()
    assert app.upgrade_notices() == [app.OLD_APP]
