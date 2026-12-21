"""Where the launchd override watch is wired in (T-197 (A) ②a2): every isolated run site, the
check server, the AI CLI call and its run log, the CLI reporter and doctor.

No real ``launchctl`` runs here: the sites get a counting monitor, doctor an injected record.
"""

from __future__ import annotations

import ast
import os
import plistlib
import re
import sys
import types
from pathlib import Path

import pytest
from test_launchd_watch import A, Clock, Launchd, monitor, output

from agent_dev.adapters import check_server, gate_sandbox, launchd_report
from agent_dev.adapters import launchd_records as lr
from agent_dev.adapters import launchd_watch as lw
from agent_dev.domain import launchd_text as lt
from agent_dev.runners import process

ROOT = Path(__file__).resolve().parents[1]
# Each module that makes an isolation, and the module that watches its run.
SITES = {
    "agent_dev/adapters/verification.py": "agent_dev/adapters/verification.py",
    "agent_dev/adapters/phase_catalog.py": "agent_dev/adapters/phase_catalog.py",
    "agent_dev/adapters/check_server.py": "agent_dev/adapters/check_server.py",
    "agent_dev/adapters/ai_hooks.py": "agent_dev/adapters/ai_hooks.py",
    "agent_dev/adapters/security_scan.py": "agent_dev/adapters/security_scan.py",
    "agent_dev/adapters/preview_host.py": "agent_dev/adapters/preview_host.py",
    "agent_dev/adapters/mcp_client.py": "agent_dev/adapters/mcp_client.py",
    "agent_dev/adapters/cli_sandbox.py": "agent_dev/runners/process.py",  # wrap there, the run in launch
}
# Who may import the watch or its words: never a prompt, a role or the verification evidence (P10).
IMPORTERS = {
    *SITES.values(),
    "agent_dev/adapters/launchd_watch.py",
    "agent_dev/adapters/launchd_reads.py",  # the doctor line from the record
    "agent_dev/adapters/launchd_check.py",  # devroster launchd-check: the value still there before a revert
    "agent_dev/adapters/launchd_report.py",  # the run log line and the CLI stderr form
    "agent_dev/adapters/cli_runner.py",  # the check server's record folder only
    "agent_dev/adapters/diagnostics.py",
    "agent_dev/app.py",
    "agent_dev/entrypoints.py",
    "agent_dev/adapters/launchd_screen.py",  # the app screen's notices (T-197 ②b)
    "agent_dev/ui/launchd_routes.py",  # its two routes
    "agent_dev/ui/studio_server.py",  # the app server: the words go into the page as text only
    "agent_dev/ui/dashboard.py",  # the read-only dashboard: answers the two routes 404, nothing read
}
FORBIDDEN = ("enable", "disable", "bootstrap", "bootout", "load", "unload", "submit", "remove", "setenv", "kickstart")


def sources() -> dict[str, str]:
    return {path.relative_to(ROOT).as_posix(): path.read_text(encoding="utf-8") for path in (ROOT / "agent_dev").rglob("*.py")}


def test_every_isolation_site_is_watched():
    found = {name for name, text in sources().items() if "gate_sandbox.wrap(" in text and name != "agent_dev/adapters/gate_sandbox.py"}
    assert found == set(SITES)  # a new site is wired in and added here
    for site, watcher in SITES.items():
        text = (ROOT / watcher).read_text(encoding="utf-8")
        assert "launchd_watch.watched(" in text or "launchd_watch.begin(" in text, site


def test_only_the_watch_module_starts_launchctl_and_only_to_read():
    texts = sources()
    assert [name for name, text in texts.items() if "/bin/launchctl" in text] == ["agent_dev/adapters/launchd_watch.py"]
    watch = texts["agent_dev/adapters/launchd_watch.py"]
    assert watch.count("subprocess.run(") == 1
    assert not any(call in watch for call in ("Popen(", "os.system(", "check_output(", "os.exec", "os.spawn"))
    strings = {node.value for node in ast.walk(ast.parse(watch)) if isinstance(node, ast.Constant) and isinstance(node.value, str)}
    assert "print-disabled" in strings and not strings & set(FORBIDDEN)


def imported(text: str) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Import):
            names |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            names |= {node.module, *(f"{node.module}.{alias.name}" for alias in node.names)}
    return names


def test_the_watch_reaches_no_ai_input():
    watched = {"agent_dev.adapters.launchd_watch", "agent_dev.domain.launchd_text", "agent_dev.adapters.launchd_screen",
               "agent_dev.ui.launchd_routes"}
    importers = {name for name, text in sources().items() if imported(text) & watched}
    assert importers == IMPORTERS


class Counting:
    """A monitor that records begin and end, in order with the cache release."""

    def __init__(self, order: list[str], noticed: bool = False):
        self.order, self.noticed, self.reporters = order, noticed, []

    def begin(self, kind: str) -> lw.Run:
        self.order.append(f"begin:{kind}")
        return lw.Run(self, kind)  # type: ignore[arg-type]

    def finish(self, kind: str) -> bool:
        self.order.append(f"end:{kind}")
        return self.noticed


class Held:
    def __init__(self, order: list[str], state: str = "isolated"):
        self.order, self.isolation, self.held, self.fds = order, {"state": state}, None, ()

    def release(self) -> None:
        self.order.append("release")


@pytest.fixture
def watching(monkeypatch):
    monkeypatch.delenv(lw.SWITCH, raising=False)
    order: list[str] = []
    counting = Counting(order)
    previous = lw.install(counting)  # type: ignore[arg-type]
    yield counting
    lw.install(previous)


def test_the_check_server_watches_with_its_own_monitor_only(monkeypatch, tmp_path):
    monkeypatch.delenv(lw.SWITCH, raising=False)
    order: list[str] = []

    def wrap(command, spec, env, cwd):
        held = Held(order)
        held.argv = list(command)  # type: ignore[attr-defined]
        return held

    monkeypatch.setattr(gate_sandbox, "wrap", wrap)
    check = {"name": "unit", "command": [sys.executable, "-c", "print('ok')"], "cwd": str(tmp_path), "timeout": 10}
    assert "ok" in check_server.run_check(check, Counting(order))  # type: ignore[arg-type]
    assert order == ["begin:check", "release", "end:check"]
    order.clear()
    check_server.run_check(check)  # no monitor from the parent: nothing watched, the cache still let go
    assert order == ["release"]
    assert lw.child_monitor({}) is None and lw.child_monitor({lw.CONFIG_KEY: "relative"}) is None


@pytest.mark.skipif(sys.platform != "darwin", reason="the record folder is handed on macOS only")
def test_the_parent_hands_the_record_folder_to_the_check_server(monkeypatch, tmp_path):
    monkeypatch.delenv(lw.SWITCH, raising=False)
    monkeypatch.setattr(lw, "record_folder", lambda: tmp_path / "launchd-watch")
    setting = lw.child_setting()
    assert setting == {lw.CONFIG_KEY: str(tmp_path / "launchd-watch")}
    child = lw.child_monitor(setting)
    assert child is not None and child.store() is not None
    monkeypatch.setenv(lw.SWITCH, "off")
    assert lw.child_setting() == {} and lw.child_monitor(setting) is None


@pytest.mark.skipif(sys.platform != "darwin", reason="the check server watches on macOS only")
def test_a_watch_that_cannot_start_never_stops_the_check_server(monkeypatch, tmp_path):
    # Review a2-5 (P3): a failing record folder leaves the server running, unwatched.
    monkeypatch.delenv(lw.SWITCH, raising=False)

    def broken(folder):
        raise OSError(13, "denied")
    monkeypatch.setattr(lw, "Store", broken)
    assert lw.child_monitor({lw.CONFIG_KEY: str(tmp_path / "launchd-watch")}) is None


def launch_runner(tmp_path, order, wrapped=True):
    runner = types.SimpleNamespace(process_env={}, workspace_path=str(tmp_path), timeout_seconds=5, _keep_usage=None,
                                   lease_config=None, live_log=types.SimpleNamespace(note=None), cli_held=None)

    def wrap(command, env):
        runner.cli_held = Held(order)
        return list(command), env

    runner.cli_wrap = wrap if wrapped else None
    return runner


def test_an_isolated_cli_call_is_watched_and_its_run_log_gets_one_line(tmp_path, monkeypatch, watching):
    lines: list[str] = []

    def run_cli(command, **kwargs):
        for reporter in list(watching.reporters):  # two notices while the CLI ran
            reporter(lt.Notice("t", ("x",), None))
            reporter(lt.Notice("t", ("y",), None))
        reporter_count.append(len(watching.reporters))
        return types.SimpleNamespace(stats={})

    reporter_count: list[int] = []
    monkeypatch.setattr(process, "run_cli", run_cli)
    runner = launch_runner(tmp_path, watching.order)
    runner.live_log.note = lines.append
    watching.noticed = True  # the end sample found one too
    process.launch(runner, [sys.executable, "-c", "0"], kind="claude_cli", task_id="T", phase="p", input_text="",
                   env={"PATH": os.environ.get("PATH", "")})  # fmt: skip
    assert watching.order == ["begin:cli", "release", "end:cli"]
    assert lines == [lt.RUN_LOG_LINE] and reporter_count == [1] and watching.reporters == []
    assert "com." not in lines[0] and "launchctl" not in lines[0]
    watching.order.clear()
    process.launch(launch_runner(tmp_path, watching.order, wrapped=False), [sys.executable, "-c", "0"],
                   kind="claude_cli", task_id="T", phase="p", input_text="", env={"PATH": os.environ.get("PATH", "")})  # fmt: skip
    assert watching.order == []  # not isolated: not watched


def test_the_watch_ends_even_when_the_cli_fails(tmp_path, monkeypatch, watching):
    def run_cli(command, **kwargs):
        raise OSError("x")

    monkeypatch.setattr(process, "run_cli", run_cli)
    with pytest.raises(OSError):
        process.launch(launch_runner(tmp_path, watching.order), [sys.executable, "-c", "0"], kind="claude_cli",
                       task_id="T", phase="p", input_text="", env={"PATH": os.environ.get("PATH", "")})  # fmt: skip
    assert watching.order == ["begin:cli", "release", "end:cli"] and watching.reporters == []


def test_the_cli_reporter_frames_the_notice(capsys):
    launchd_report.to_stderr(lt.Notice("제목", ("줄 하나",), "launchctl enable gui/501/x"))
    launchd_report.to_stderr(lt.reminder(2))
    err = capsys.readouterr().err.splitlines()
    assert err[0] == "[DevRoster 경고] 제목" and err[1] == "  줄 하나" and err[2].endswith("launchctl enable gui/501/x")
    assert err[3] == f"[DevRoster 경고] {lt.reminder(2)}"


def test_a_run_log_writes_once_and_never_raises():
    lines: list[str] = []
    log = launchd_report.RunLog(lines.append)
    log("a reminder is not a notice")
    log(lt.Notice("t", (), None))
    log.write()
    assert lines == [lt.RUN_LOG_LINE]
    broken = launchd_report.RunLog(lambda line: (_ for _ in ()).throw(OSError("x")))
    broken.write()


def doctor(tmp_path, clock, **kwargs):
    store = lr.Store(tmp_path / "launchd-watch", clock=clock)
    return lw.doctor_line(store, uid=501, plist=kwargs.pop("plist", lambda: None), now=clock(), off=False, **kwargs)


def test_doctor_passes_with_nothing_recorded_and_warns_for_the_switch(tmp_path):
    clock = Clock()
    status, message, fix = doctor(tmp_path, clock)
    assert status == "pass" and "감지하지 않았습니다" in message and fix == ""
    store = lr.Store(tmp_path / "launchd-watch", clock=clock)
    assert lw.doctor_line(store, off=True) == ("warn", lt.SWITCH_OFF, "DevRoster를 실행하는 환경에서 이 환경 변수를 지워주세요.")


def test_doctor_warns_for_an_unseen_change_with_the_name_framed(tmp_path):
    launchd, clock = Launchd((A, "enabled")), Clock()
    mon = monitor(tmp_path, launchd, clock, values={A: True})
    run = mon.begin("gate")
    launchd.set((A, "disabled"))
    clock.now += 5
    mon.tick()
    run.end()
    status, message, fix = doctor(tmp_path, clock)
    assert status == "warn" and "확인하지 않은 사용자 서비스 설정 변경 감지 1건" in message and fix == lt.FIX_UNSEEN
    assert f"이름(격리 안 코드가 정할 수 있음): '{A}'" in message
    clock.now += 31 * 86400  # past 30 days: out of the warning
    assert doctor(tmp_path, clock)[0] == "pass"


def test_doctor_warns_while_twice_named_changes_can_hide(tmp_path):
    launchd, clock = Launchd(), Clock()
    launchd.now = output((A, "enabled"), (A, "disabled"))
    mon = monitor(tmp_path, launchd, clock)
    mon.begin("gate").end()
    clock.now += 61
    mon.tick()
    status, message, _ = doctor(tmp_path, clock)
    assert status == "warn" and lt.hidden_names(1) in message
    readable = doctor(tmp_path, clock, plist=lambda: lw.lo.parse_plist(plistlib.dumps({})))
    assert lt.hidden_names(1) not in readable[1]


def test_doctor_says_when_the_record_does_not_read(tmp_path):
    clock = Clock()
    folder = tmp_path / "launchd-watch"
    folder.mkdir()
    store = lr.Store(folder, clock=clock)
    store.events_path.write_text("{", encoding="utf-8")
    assert lw.doctor_line(store, uid=501, now=clock(), off=False) == lw.READ_FAILED


def test_doctor_lists_record_only_observations_without_warning(tmp_path):
    launchd, clock = Launchd((A, "enabled")), Clock()
    mon = lw.Monitor(lr.Store(tmp_path / "launchd-watch", clock=clock), read=launchd, plist=lambda: None, uid=501,
                     console=lambda: 501, clock=clock, mono=clock, spawn=False)
    run = mon.begin("gate")
    launchd.fail = {"gui"}  # one side only: recorded, no notice
    clock.now += 5
    mon.tick()
    run.end()
    status, message, _ = doctor(tmp_path, clock)
    assert status == "pass" and "기록만 남긴" in message


def test_diagnose_shows_the_launchd_line(tmp_path, monkeypatch):
    from agent_dev.adapters.diagnostics import diagnose

    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.setattr(lw, "doctor_line", lambda: ("warn", "m", "f"))
    line = {c["check"]: c for c in diagnose(root)["checks"]}["launchd"]
    assert (line["status"], line["message"], line["fix"]) == ("warn", "m", "f")
    monkeypatch.setattr(lw, "doctor_line", lambda: (_ for _ in ()).throw(RuntimeError("x")))
    assert {c["check"]: c for c in diagnose(root)["checks"]}["launchd"]["message"] == lw.READ_FAILED[1]
    monkeypatch.setattr(lw, "doctor_line", lambda: None)
    assert "launchd" not in {c["check"] for c in diagnose(root)["checks"]}


def test_an_mcp_server_is_watched_while_it_lives(monkeypatch, watching):
    from agent_dev.adapters import mcp_client

    def wrap(argv, spec, env, cwd):
        held = Held(watching.order)
        held.argv = list(argv)  # type: ignore[attr-defined]
        return held

    monkeypatch.setattr(gate_sandbox, "wrap", wrap)
    monkeypatch.setattr(mcp_client, "StdioTransport",
                        lambda argv, **kwargs: types.SimpleNamespace(process=None, close=lambda: watching.order.append("close")))
    client = mcp_client.McpClient({"transport": "stdio"}, sandbox=object())
    client.transport = client._start(["server"], {})
    assert watching.order == ["begin:mcp"]
    client._free()
    client._free()  # once
    assert watching.order == ["begin:mcp", "close", "release", "end:mcp"]


def test_doctor_says_how_many_more_warned_disables_there_are(tmp_path):
    # Review 21: doctor shows five warned disables and how many more there are.
    clock = Clock()
    store = lr.Store(tmp_path / "launchd-watch", clock=clock)
    store.add([{"type": "change", "label_id": lw.lo.label_id(b"com.example.p%d" % index), "label": f"com.example.p{index}",
                "before": "enabled", "after": "disabled", "ambiguous": False, "verified": False, "plist_read": True,
                "from": clock() - 10.0 - index, "to": clock() - 5.0, "gap": False, "domains": ["gui"],
                "phase": "outside", "kinds": [], "grade": "record", "warn": True} for index in range(7)])
    status, message, _ = doctor(tmp_path, clock)
    assert status == "warn" and lt.more_warnings(2) in message and message.count("꺼짐으로 고정됐습니다") == 5


def test_every_step_the_watch_logs_has_a_korean_name():
    # Review a2-9 (P3): the one-line log can reach stderr, so its step is named in Korean.
    text = sources()["agent_dev/adapters/launchd_watch.py"] + sources()["agent_dev/adapters/launchd_screen.py"]
    steps = set(re.findall(r'log_once\("([a-z ]+)"\)', text)) | {"outside", "unmark", "remind", "start"}
    assert steps <= set(lt.STEPS) and all(re.search("[가-힣]", name) for name in lt.STEPS.values())


def test_a_watch_that_cannot_start_never_stops_a_command(monkeypatch):
    # Review a2-10 (P3): registering the CLI's reporter never raises (``--help`` included).
    def broken():
        raise OSError(5, "no folder")
    monkeypatch.setattr(lw, "_default", broken)
    lw.report_to(lambda message: None)()


def test_doctors_fix_names_what_clears_each_reason():
    # Review b-1 (docs P3): only unseen notices clear by the app's 확인함; the other reasons say so.
    assert lt.fix(True, False, False) == lt.FIX_UNSEEN
    assert lt.fix(False, True, False) == lt.FIX_WARNED
    assert lt.fix(False, False, True) == lt.FIX_HIDDEN
    assert lt.fix(True, True, True) == f"{lt.FIX_UNSEEN} {lt.FIX_WARNED} {lt.FIX_HIDDEN}"
    assert "확인함으로 지우지 않음" in lt.FIX_WARNED and "확인함" not in lt.FIX_HIDDEN


def test_marking_notices_seen_leaves_only_the_fix_for_what_stays(tmp_path):
    clock = Clock()
    store = lr.Store(tmp_path / "launchd-watch", clock=clock)
    common = {"before": "enabled", "after": "disabled", "ambiguous": False, "verified": False, "plist_read": True,
              "from": clock() - 10.0, "to": clock() - 5.0, "gap": False, "domains": ["gui"]}
    store.add([{"type": "change", "label_id": lw.lo.label_id(b"com.example.seen"), "label": "com.example.seen",
                "phase": "running", "kinds": ["gate"], "grade": "notice", **common},
               {"type": "change", "label_id": lw.lo.label_id(b"com.example.away"), "label": "com.example.away",
                "phase": "outside", "kinds": [], "grade": "record", "warn": True, **common}])
    status, _, fix = doctor(tmp_path, clock)
    assert status == "warn" and fix == lt.fix(True, True, False)
    epoch, unseen = store.unseen()
    assert store.mark_seen(epoch, max(event["seq"] for event in unseen))
    status, message, fix = doctor(tmp_path, clock)
    assert status == "warn" and fix == lt.FIX_WARNED and "확인하지 않은" not in message


def test_with_all_three_reasons_seeing_the_notices_drops_only_their_fix(tmp_path, monkeypatch):
    # Review b-1 (P3): the hidden-name reason stays too; only unseen notices clear by 확인함.
    clock = Clock()
    store = lr.Store(tmp_path / "launchd-watch", clock=clock)
    common = {"before": "enabled", "after": "disabled", "ambiguous": False, "verified": False, "plist_read": True,
              "from": clock() - 10.0, "to": clock() - 5.0, "gap": False, "domains": ["gui"]}
    store.add([{"type": "change", "label_id": lw.lo.label_id(b"com.example.seen"), "label": "com.example.seen",
                "phase": "running", "kinds": ["gate"], "grade": "notice", **common},
               {"type": "change", "label_id": lw.lo.label_id(b"com.example.away"), "label": "com.example.away",
                "phase": "outside", "kinds": [], "grade": "record", "warn": True, **common}])
    twice = lw.lo.label_id(b"com.example.twice")
    view = lw.lo.View(at=clock(), values={}, ambiguous={twice: ("enabled", "disabled")}, unresolved=frozenset({twice}),
                      malformed=(), names={twice: "com.example.twice"})
    monkeypatch.setattr(lr.Store, "read_last", lambda self: (clock(), lw.lo.compact({"gui": view})))
    status, _, fix = doctor(tmp_path, clock)
    assert status == "warn" and fix == lt.fix(True, True, True)
    epoch, unseen = store.unseen()
    assert store.mark_seen(epoch, max(event["seq"] for event in unseen))
    assert doctor(tmp_path, clock)[2] == lt.fix(False, True, True)
