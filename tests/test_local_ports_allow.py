"""Local TCP ports a command without the network is approved to reach on macOS (T-199)."""

import dataclasses
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from conftest import browser_timeout
from test_project_setup import config

from agent_dev.adapters import ai_hooks, preview_config, repository_trust, trust_review
from agent_dev.adapters import gate_sandbox as G
from agent_dev.adapters import local_listeners as L
from agent_dev.adapters import sandbox_approval as A
from agent_dev.adapters import sandbox_evidence as E
from agent_dev.adapters import sandbox_ipc as I
from agent_dev.adapters import sandbox_settings as S
from agent_dev.adapters.project_setup import ProjectSetup
from agent_dev.adapters.skill_store import tree_digest
from agent_dev.domain import local_ports
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.ui.setup_server import make_server

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="verification isolation is macOS and Linux only")

WHAT = S.COMMAND_PORTS
ALLOW = '(allow network-outbound (remote tcp "localhost:5432") (remote tcp "localhost:6379"))'


# ---- the values -------------------------------------------------------------------------------


def test_allowed_ports_are_sorted_and_unique():
    assert local_ports.check_allowed([6379, 5432, 5432], (), WHAT) == (5432, 6379)
    assert local_ports.check_allowed([], (), WHAT) == ()
    assert local_ports.check_allowed([1, 49151], (), WHAT) == (1, 49151)


@pytest.mark.parametrize("port", [49152, 50051, 62402, 65535])
def test_ports_macos_hands_out_by_itself_are_refused(port):
    """T-199 review 5: a run binding port 0 again and again got an approved port in this range while its
    server was down (the profile refuses only the port a bind names), so these are never approved or opened."""
    with pytest.raises(DomainError, match=f"포트 {port}은\\(는\\) macOS가 빈 포트를 자동으로 나눠 주는 범위\\(49152~65535\\)"):
        S.checked_ports([5432, port], False, WHAT)
    assert local_ports.kept([5432, port], S.refused_local_ports()) == (5432,)
    assert local_ports.bound([5432, port]) == (5432, port)  # still refused as a server


@pytest.mark.parametrize("value", [True, [True], [0], [65536], ["5432"], [5432.0], 5432, "5432", None, {"5432": 1}])
def test_a_value_that_is_not_a_port_list_is_refused(value):
    with pytest.raises(DomainError) as caught:
        local_ports.check_allowed(value, (), WHAT)
    assert caught.value.code == ErrorCode.INVALID_INPUT
    assert str(caught.value) == f"{WHAT}는 1~49151 사이 정수 목록이어야 합니다."


def test_more_than_sixteen_ports_are_refused():
    assert local_ports.check_allowed(list(range(1000, 1016)), (), WHAT)
    with pytest.raises(DomainError, match="16개까지"):
        local_ports.check_allowed(list(range(1000, 1017)), (), WHAT)


@pytest.mark.parametrize("port", [8768, 11760, 9229, 9222])
def test_devroster_screen_and_debugging_ports_are_refused(port):
    assert port in S.refused_local_ports()
    with pytest.raises(DomainError, match=f"포트 {port}은\\(는\\) DevRoster 화면·디버그 포트"):
        S.checked_ports([5432, port], False, WHAT)


def test_risky_ports_pass_and_are_described():
    assert S.checked_ports([5037, 2375], False, WHAT) == (2375, 5037)
    assert local_ports.warnings((2375, 5432, 5037)) == (f"2375: {local_ports.RISKY[2375]}", f"5037: {local_ports.RISKY[5037]}")
    assert all(text and "—" in text for text in local_ports.RISKY.values())


def test_values_read_back_never_open_more_and_never_refuse_fewer():
    refused = S.refused_local_ports()
    assert local_ports.kept([6379, True, 0, 70000, "1", 5432, 8768, 5432], refused) == (5432, 6379)
    assert local_ports.kept(list(range(1000, 1017)), refused) == ()  # too many: none
    assert local_ports.kept("5432", refused) == ()
    assert local_ports.bound(list(range(1000, 1040)) + [0, 70000, "5432", True, 8768]) == (*range(1000, 1040), 8768)


@pytest.mark.parametrize(("command", "field"), [
    ({}, {}), ({"network": True}, {"network": True}), ({"local_ports": [6379, 5432]}, {"local_ports": [5432, 6379]}),
    ({"local_ports": []}, {}), ({"network": False, "local_ports": [5432]}, {"local_ports": [5432]}),
])  # fmt: skip
def test_the_saved_field_keeps_only_what_was_set(command, field):
    assert G.network_field(command) == field


def test_the_network_and_local_ports_are_never_set_together():
    with pytest.raises(DomainError, match="'네트워크 허용'을 켠 명령"):
        G.network_field({"network": True, "local_ports": [5432]})
    assert G.network_field({"network": True, "local_ports": []}) == {"network": True}


@pytest.mark.parametrize("ports", [[70000], [8768], [True], list(range(2000, 2017))])
def test_a_profile_with_bad_ports_is_refused_by_both_profile_checks(ports):
    profile = {"verification": {"commands": [{"name": "db", "command": ["x"], "local_ports": ports}]}}
    for check in (G.check_profile, repository_trust.check_profile):  # the CLI saves through the second
        with pytest.raises(DomainError) as caught:
            check(profile)
        assert caught.value.code == ErrorCode.INVALID_INPUT
    G.check_profile({"verification": {"commands": [{"name": "db", "command": ["x"], "local_ports": [5432]}]}})


def test_a_profile_with_the_network_and_ports_is_refused():
    profile = {"verification": {"commands": [{"name": "db", "command": ["x"], "network": True, "local_ports": [5432]}]}}
    with pytest.raises(DomainError, match="'네트워크 허용'"):
        repository_trust.check_profile(profile)


def test_a_task_override_never_sets_local_ports():
    with pytest.raises(DomainError, match="허용 로컬 포트를 바꿀 수 없습니다"):
        G.check_override({"verification": {"commands": [{"name": "db", "local_ports": [5432]}]}})


def test_the_snapshot_records_that_it_knew_local_ports():
    assert repository_trust.with_isolation({})["local_ports_version"] == 1  # with or without verification commands
    assert S.ports_known({"local_ports_version": 1})
    for older in ({"verification": {"local_ports_known": True}}, {"local_ports_version": True}, {"local_ports_version": 2}, {}, None):
        assert not S.ports_known(older)  # a key an older approval could have copied from a task's own settings opens nothing


# ---- the spec ---------------------------------------------------------------------------------


def resolved(*ports_rows, known=True, hooks=None):
    commands = [{"name": f"c{i}", "command": ["x"], "local_ports": list(p)} for i, p in enumerate(ports_rows)]
    value = {"verification": {"sandbox": "prefer", "cpu_limit": True, "commands": commands},
             **({"local_ports_version": 1} if known else {})}  # fmt: skip
    return {**value, **({"project_hooks": {"events": hooks}} if hooks else {})}


def spec(tmp_path, snapshot=None, **kwargs):
    home, mgmt = tmp_path / "home", tmp_path / "mgmt"
    bindings = {"source": {"worktree": str(tmp_path / "wt" / "T" / "src"), "path": str(tmp_path / "src"),
                           "common_dir": str(tmp_path / "src" / ".git")}}  # fmt: skip
    kwargs = {"network": False, "timeout": 10, **kwargs}
    return G.spec_for(resolved((5432,)) if snapshot is None else snapshot, bindings=bindings, home=home,
                      management=mgmt, default_home=tmp_path / "defhome", **kwargs)  # fmt: skip


def test_the_spec_opens_the_approved_ports_and_refuses_them_as_servers(tmp_path):
    made = spec(tmp_path, resolved((5432, 6379), hooks={"before_verify": [{"name": "seed", "run": ["x"], "local_ports": [7000]}]}),
                local_ports=(6379, 5432))  # fmt: skip
    assert made.local_ports == (5432, 6379)
    assert made.bind_refused == (5432, 6379, 7000)
    assert S.NOTE_BEFORE_PORTS not in made.notes and not any("이 버전에서" in note for note in made.notes)


@pytest.mark.parametrize("kind", ["cli", "preview", "gate", "hook", "check"])
def test_every_run_of_the_task_refuses_its_approved_ports_as_servers(tmp_path, kind):
    made = spec(tmp_path, resolved((5432,)), kind=kind, network=kind in ("cli", "preview"))
    assert made.bind_refused == (5432,) and made.local_ports == ()


def test_an_approval_from_before_opens_and_refuses_nothing_and_says_so(tmp_path):
    made = spec(tmp_path, resolved((5432,), known=False), local_ports=(5432,))
    assert made.local_ports == () and made.bind_refused == ()
    assert S.NOTE_BEFORE_PORTS in made.notes


def test_the_network_on_opens_no_ports_of_its_own(tmp_path):
    made = spec(tmp_path, network=True, local_ports=(5432,))
    assert made.local_ports == () and S.NOTE_BEFORE_PORTS not in made.notes


def test_ports_that_became_devroster_ports_are_left_out_and_said(tmp_path):
    made = spec(tmp_path, resolved((5432, 8768)), local_ports=(5432, 8768))
    assert made.local_ports == (5432,)
    assert S.NOTE_DROPPED_PORTS.format(ports="8768") in made.notes


def test_linux_says_the_ports_are_not_used():
    assert S.opened_ports(resolved((5432,)), (5432,), False, "linux") == ((5432,), [S.NOTE_LINUX_LOCAL_PORTS.format(ports="5432")])
    assert S.opened_ports(resolved((5432,)), (5432,), False, "darwin") == ((5432,), [])


def test_the_ports_go_through_json_and_the_check_folder(tmp_path):
    made = dataclasses.replace(spec(tmp_path, local_ports=(5432,)), bind_refused=tuple(range(1000, 1040)))
    again = G.Spec.from_json(json.loads(json.dumps(made.to_json())))
    assert again.local_ports == (5432,) and again.bind_refused == tuple(range(1000, 1040))
    blocked = G.Spec.from_json(G.with_write_blocked(made.to_json(), str(tmp_path / "check")))
    assert blocked.local_ports == (5432,) and blocked.bind_refused == tuple(range(1000, 1040))


def test_json_values_are_filtered_the_safe_way(tmp_path):
    value = {**spec(tmp_path).to_json(), "local_ports": [5432, 8768, 0, True, "6379", 70000],
             "bind_refused": [5432, 0, 70000, "6379", True, 8768]}  # fmt: skip
    again = G.Spec.from_json(value)
    assert again.local_ports == (5432,)
    assert again.bind_refused == (5432, 8768)


def test_each_entry_passes_the_ports_only_when_set():
    assert G.local_ports_of({"local_ports": [6379, 5432]}) == {"local_ports": (5432, 6379)}
    assert G.local_ports_of({"local_ports": []}) == {} and G.local_ports_of({}) == {}
    assert G.local_ports_of({"network": True, "local_ports": [5432]}) == {}
    assert G.local_ports_of(None) == {}


def test_project_checks_carry_the_ports(tmp_path, monkeypatch):
    seen = []

    def maker(*args, **kwargs):
        def make(network, timeout, **more):
            seen.append(more)
            return G.Spec()
        return make

    monkeypatch.setattr(G, "spec_maker", maker)
    worktree = tmp_path / "wt"
    worktree.mkdir()
    snapshot = {"repositories": {"r": {"worktree": str(worktree)}},
                "verification": {"commands": [{"name": "db", "repository": "r", "command": ["x"], "local_ports": [5432]},
                                              {"name": "unit", "repository": "r", "command": ["y"]}]}}  # fmt: skip
    G.project_checks(snapshot)
    assert seen == [{"local_ports": (5432,)}, {}]


# ---- the rules --------------------------------------------------------------------------------


def lines_of(made, outside=((), ())):
    return G.darwin_profile(made, outside)[0].splitlines()


def test_the_allow_line_comes_after_the_outside_refusals_and_before_the_screen_refusals(tmp_path):
    made = spec(tmp_path, resolved((5432, 6379)), local_ports=(5432, 6379))
    lines = lines_of(made, ((5432, 6379, 8080), ()))
    outside = '(deny network-outbound (remote tcp "*:5432") (remote tcp "*:6379") (remote tcp "*:8080"))'
    screens = [i for i, line in enumerate(lines) if line.startswith('(deny network-outbound (remote ip "*:')]
    assert lines.index(outside) < lines.index(ALLOW) < min(screens)
    assert '(deny network-bind (local tcp "*:5432") (local tcp "*:6379"))' in lines
    assert not any(line.startswith("(allow network-bind") for line in lines)
    assert not any("allow" in line and '"*:' in line for line in lines)  # never another host's port


def test_the_allow_line_stays_when_the_port_list_was_unread(tmp_path):
    lines = lines_of(spec(tmp_path, resolved((5432, 6379)), local_ports=(5432, 6379)), None)
    assert ALLOW in lines and '(deny network-bind (local ip "*:*"))' in lines


@pytest.mark.parametrize("changes", [{"network": True}, {"read_only": True}, {"cache_only": True}])
def test_no_allow_line_where_the_network_is_on_or_nothing_local_is_open(tmp_path, changes):
    made = dataclasses.replace(spec(tmp_path, local_ports=(5432,)), **changes)
    assert not any("localhost:5432" in line for line in lines_of(made))


def test_a_forced_screen_port_is_still_refused_after_the_allow(tmp_path):
    made = dataclasses.replace(spec(tmp_path), local_ports=(5432, 8768))
    lines = lines_of(made)
    allow = next(i for i, line in enumerate(lines) if "localhost:8768" in line)
    assert allow < lines.index('(deny network-outbound (remote ip "*:8768"))')


def test_the_rule_helpers():
    assert I.allow_rules(()) == []
    assert I.allow_rules((5432,)) == ['(allow network-outbound (remote tcp "localhost:5432"))']


@posix_only
@pytest.mark.parametrize(("ports", "local"), [(((8080,), ()), "outside_blocked"), (None, "all_blocked")])
def test_wrapping_on_macos_records_the_ports(tmp_path, monkeypatch, ports, local):
    monkeypatch.setattr(G, "available", lambda **k: ("sandbox-exec", ""))
    monkeypatch.setattr(L, "outside_ports", lambda: ports)
    wrapped = G.wrap([sys.executable, "-c", "pass"], spec(tmp_path, local_ports=(5432,)), env={"PATH": "/x"}, cwd=tmp_path)
    wrapped.release()
    assert wrapped.isolation["local_ports"] == [5432] and wrapped.isolation["local"] == local
    assert "허용한 로컬 포트 5432 제외)]" in G.evidence_line(wrapped.isolation)


@posix_only
def test_wrapping_without_ports_has_no_key(tmp_path, monkeypatch):
    monkeypatch.setattr(G, "available", lambda **k: ("sandbox-exec", ""))
    monkeypatch.setattr(L, "outside_ports", lambda: ((), ()))
    wrapped = G.wrap([sys.executable, "-c", "pass"], spec(tmp_path), env={"PATH": "/x"}, cwd=tmp_path)
    wrapped.release()
    assert "local_ports" not in wrapped.isolation


# ---- the evidence -----------------------------------------------------------------------------


@pytest.mark.parametrize(("local", "words"), [
    ("outside_blocked", "네트워크 차단(실행 전부터 떠 있던 로컬 서버도 차단, 허용한 로컬 포트 5432·6379 제외)]"),
    ("all_blocked", "네트워크 차단(포트 목록을 읽지 못해 로컬 포함 모두, 허용한 로컬 포트 5432·6379 제외)]"),
])  # fmt: skip
def test_the_first_line_names_the_approved_ports(local, words):
    isolation = {"state": "isolated", "tool": "sandbox-exec", "network": False, "local": local, "local_ports": [5432, 6379]}
    assert G.evidence_line(isolation).endswith(words)
    without = {k: v for k, v in isolation.items() if k != "local_ports"}
    assert "허용한 로컬 포트" not in G.evidence_line(without)


def test_the_hint_names_both_remedies_and_the_hook_its_own():
    assert "'허용 로컬 포트'" in E.BLOCKED_HINT and "127.0.0.1로 접속" in E.BLOCKED_HINT
    assert "다른 포트를 쓰거나 그 포트를 허용 목록에서 빼세요" in E.BLOCKED_HINT
    isolation = {"state": "isolated", "tool": "sandbox-exec", "network": False, "local": "outside_blocked"}
    hook = E.with_evidence("Operation not permitted\nENOTFOUND", isolation, True, hook=True)
    assert E.HOOK_BLOCKED_HINT in hook and E.HOOK_OFFLINE_HINT in hook
    assert "설정에서 그 명령" not in hook and "설정 > 개발·검증" not in hook and ".ai/hooks/hooks.json" in hook
    gate = E.with_evidence("Operation not permitted", isolation, True)
    assert gate.endswith(E.BLOCKED_HINT) and ".ai/hooks/hooks.json" not in gate


# ---- hooks ------------------------------------------------------------------------------------


def write_hooks(root, value):
    folder = root / ".ai" / "hooks"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "hooks.json").write_text(json.dumps(value), encoding="utf-8")


def test_hooks_read_their_ports_and_are_approved_again(tmp_path):
    write_hooks(tmp_path, {"before_verify": [{"name": "seed", "run": ["x"]}]})
    plain = ai_hooks.read_hooks(tmp_path)
    assert not plain["digest"].startswith(ai_hooks.LOCAL_PORTS_DIGEST)
    write_hooks(tmp_path, {"before_verify": [{"name": "seed", "run": ["x"], "local_ports": [6379, 5432]}]})
    hooks = ai_hooks.read_hooks(tmp_path)
    assert hooks["events"]["before_verify"][0]["local_ports"] == [5432, 6379]
    # An approval made before the key was known (the folder digest alone) never covers them.
    assert hooks["digest"].startswith(ai_hooks.LOCAL_PORTS_DIGEST) and plain["digest"] != hooks["digest"]
    assert tree_digest(tmp_path / ".ai" / "hooks") not in hooks["digest"]  # never the folder digest an older version approved


@pytest.mark.parametrize(("hook", "words"), [
    ({"local_ports": [70000]}, "before_verify[0]의 local_ports는 1~49151"),
    ({"local_ports": [8768]}, "before_verify[0]의 local_ports: 포트 8768은(는) DevRoster 화면·디버그 포트"),
    ({"local_ports": [50051]}, "before_verify[0]의 local_ports: 포트 50051은(는) macOS가 빈 포트를"),
    ({"local_ports": [5432], "network": True}, "before_verify[0]의 local_ports는 network: true와 함께"),
])  # fmt: skip
def test_hook_ports_are_checked_like_a_commands(tmp_path, hook, words):
    write_hooks(tmp_path, {"before_verify": [{"name": "seed", "run": ["x"], **hook}]})
    with pytest.raises(DomainError) as caught:
        ai_hooks.read_hooks(tmp_path)
    assert words in str(caught.value) and caught.value.code == ErrorCode.INVALID_INPUT


# ---- what the user approves -------------------------------------------------------------------


def test_the_approval_line_lists_commands_and_hooks_with_their_ports():
    snapshot = resolved((5432,), hooks={"before_verify": [{"name": "seed", "run": ["x"], "local_ports": [5037]},
                                                          {"name": "fetch", "run": ["y"], "network": True}]})  # fmt: skip
    modes, names, ports = A.approval_inputs([snapshot], missing="off")
    assert names == ["훅 fetch"] and ports == [("c0", (5432,)), ("훅 seed", (5037,))]
    summary = A.approval_summary(modes, names, ports, probe=lambda: ("sandbox-exec", ""))
    assert "로컬 포트 허용 명령: c0(5432), 훅 seed(5037)(macOS, 격리 밖 서버에 접속" in summary["note"]
    assert f"5037: {local_ports.RISKY[5037]}" in summary["warning"]


def test_an_older_snapshots_ports_are_not_listed_but_a_profiles_are():
    assert A.approval_inputs([resolved((5432,), known=False)], missing="off")[2] == []
    profile = {"verification": {"commands": [{"name": "db", "command": ["x"], "local_ports": [5432]}]}}
    assert A.approval_inputs([profile]) == (["prefer"], [], [("db", (5432,))])


@pytest.mark.parametrize(("tool", "words"), [("sandbox-exec", "macOS, 격리 밖 서버에 접속"),
                                             ("bwrap", "Linux에서는 쓰이지 않음"), (None, "격리 없음 — 모든 로컬 서버")])  # fmt: skip
def test_the_approval_line_says_what_the_ports_mean_here(tool, words):
    summary = A.approval_summary(["prefer"], (), [("db", (5432,))], probe=lambda: (tool, "이유"))
    assert words in summary["note"]
    assert "격리 없음" in A.approval_summary(["off"], (), [("db", (5432,))], probe=lambda: ("sandbox-exec", ""))["note"]


def test_hooks_with_ports_need_the_exact_file_name(tmp_path):
    """T-199 (fourth review): the file is counted by its exact name, other spellings are refused, not guessed."""
    hooks = {"before_verify": [{"name": "seed", "run": ["x"], "local_ports": [5432]}]}
    write_hooks(tmp_path, hooks)
    folder = tmp_path / ".ai" / "hooks"
    digest = ai_hooks.read_hooks(tmp_path)["digest"]
    (folder / "copy.json").write_bytes((folder / "hooks.json").read_bytes())  # another name still counts
    assert ai_hooks.read_hooks(tmp_path)["digest"] != digest
    (folder / "copy.json").unlink()
    probe = tmp_path / "Probe"
    probe.touch()
    if (tmp_path / "probe").exists():  # a case-insensitive disk: `Hooks.json` is the file read
        (folder / "hooks.json").rename(folder / "Hooks.json")
    else:  # a case-sensitive disk: a second spelling beside the file
        (folder / "Hooks.json").write_text("{}", encoding="utf-8")
    with pytest.raises(DomainError, match="정확히 hooks.json") as caught:
        ai_hooks.read_hooks(tmp_path)
    beside = not (tmp_path / "probe").exists()
    assert ("대소문자만 다르게 쓴 파일을 지워주세요" if beside else "이름을 소문자로 바꿔주세요") in str(caught.value)
    plain = {"before_verify": [{"name": "seed", "run": ["x"]}]}  # hooks without ports keep the old digest
    target = folder / ("Hooks.json" if (tmp_path / "probe").exists() else "hooks.json")
    target.write_text(json.dumps(plain), encoding="utf-8")
    assert ai_hooks.read_hooks(tmp_path)["events"]["before_verify"][0]["name"] == "seed"


@pytest.mark.parametrize("ports", [{}, {"local_ports": [5432]}], ids=["plain", "ports"])
def test_a_hook_file_changed_right_after_it_was_read_keeps_the_shown_files_digest(tmp_path, monkeypatch, ports):
    """T-199, T-202: rows and digest come from one reading, so a later change never mixes into either."""
    import io
    from pathlib import Path

    write_hooks(tmp_path, {"before_verify": [{"name": "seed", "run": ["x"], **ports}]})
    expected = ai_hooks.read_hooks(tmp_path)
    real, opened = Path.open, []

    def swapped(path, *arguments, **options):
        if path.name == "hooks.json" and "rb" in arguments:
            opened.append(path)
            if len(opened) == 1:  # the reading gets the shown file, every later one the other
                file = io.BytesIO(real(path, "rb").read())
                write_hooks(tmp_path, {"before_verify": [{"name": "other", "run": ["y"], **ports}]})
                return file
        return real(path, *arguments, **options)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", swapped)
        assert ai_hooks.read_hooks(tmp_path) == expected
    assert ai_hooks.read_hooks(tmp_path)["digest"] != expected["digest"]  # the next reading sees the change


def test_a_nameless_command_keeps_its_ports_on_the_approval_line():
    profile = {"verification": {"commands": [{"name": "", "command": ["x"], "local_ports": [5037]}]}}
    _, _, ports = A.approval_inputs([profile])
    assert ports == [("검증 명령 1", (5037,))]


@pytest.mark.parametrize(("modes", "tool", "words"), [
    (["require"], None, "격리 '필수' 작업은 이 컴퓨터에서 실행 전에 멈춤"),
    (["prefer"], None, "격리 없음 — 모든 로컬 서버"),
    (["prefer", "off"], "sandbox-exec", "(끔: 격리 없음 — 모든 로컬 서버와 네트워크에 접속 / 우선 사용: macOS, 격리 밖 서버에 접속"),
])  # fmt: skip
def test_the_approval_line_names_each_state_the_tasks_run_in(modes, tool, words):
    assert words in A.approval_summary(modes, (), [("db", (5432,))], probe=lambda: (tool, "이유"))["note"]


def test_trust_review_shows_the_ports_before_approval():
    item = trust_review.reach_detail({"local_ports": [5037, 5432]})
    assert item["badge"] == "로컬 포트 허용" and item["warning"] is True
    assert "로컬 포트 5037·5432 허용(macOS)" in item["detail"] and local_ports.RISKY[5037] in item["detail"]
    assert trust_review.reach_detail({"network": True})["warning"] is True
    assert trust_review.reach_detail({}) == {}


# ---- previews ---------------------------------------------------------------------------------


@pytest.mark.parametrize(("service", "what"), [({"id": "web", "port": 5432}, "서비스 포트 5432"),
                                               ({"id": "web", "port": 3000, "allowed_origins": ["http://127.0.0.1:5432"]},
                                                "허용 origin 포트 5432")])  # fmt: skip
def test_a_preview_on_an_approved_port_is_stopped_before_it_starts(service, what):
    with pytest.raises(DomainError, match=what):
        preview_config.refuse_bound_ports(service, (5432,))
    preview_config.refuse_bound_ports({"id": "web", "port": 3000}, (5432,))


# ---- the setup screen's save ------------------------------------------------------------------


def saved_commands(root):
    return ProjectSetup(root).current_profile()[2]["verification"]["commands"]


def test_the_setup_save_stores_ports_only_when_set(tmp_path):
    root = tmp_path / "project"
    value = ProjectSetup(root).read()
    value["create_directories"] = True
    ProjectSetup(root).save(value)
    before = ProjectSetup(root).current_profile()[2]
    value = ProjectSetup(root).read()
    value["verification"][0]["local_ports"] = [6379, 5432]
    ProjectSetup(root).save(value)
    assert saved_commands(root)[0]["local_ports"] == [5432, 6379]
    value = ProjectSetup(root).read()
    assert sorted(value["verification"][0]["local_ports"]) == [5432, 6379]  # the screen gets its value back
    value["verification"][0]["local_ports"] = []
    ProjectSetup(root).save(value)
    assert ProjectSetup(root).current_profile()[2] == before  # no key: the profile as it was


@pytest.mark.parametrize("change", [{"local_ports": [8768]}, {"local_ports": list(range(3000, 3017))},
                                    {"local_ports": [70000]}, {"local_ports": [5432], "network": True}])  # fmt: skip
def test_the_setup_save_refuses_bad_ports(tmp_path, change):
    root = tmp_path / "project"
    value = ProjectSetup(root).read()
    value["create_directories"] = True
    value["verification"][0].update(change)
    with pytest.raises(DomainError) as caught:
        ProjectSetup(root).save(value)
    assert caught.value.code == ErrorCode.INVALID_INPUT


def test_the_hook_approval_dialog_names_ports_and_network_in_a_real_browser(tmp_path):
    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    root = tmp_path / "project"
    ProjectSetup(root).save(config(root))
    write_hooks(root, {"before_verify": [{"name": "seed", "run": ["python", "seed.py"], "local_ports": [6379, 5432]},
                                         {"name": "fetch", "run": ["python", "fetch.py"], "network": True},
                                         {"name": "plain", "run": ["python", "plain.py"]}]})  # fmt: skip
    server = make_server(root, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("hooks_confirm_browser.cjs")), module, executable,
             f"http://127.0.0.1:{server.server_port}"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(120), check=False,
        )  # fmt: skip
    finally:
        server.shutdown()
        server.studio.close()
        server.server_close()
        thread.join(timeout=5)
    assert result.returncode == 0, result.stdout + result.stderr


# ---- the settings screen (PR②) ----------------------------------------------------------------


def test_the_screen_gets_the_limits_the_server_applies():
    rules = S.screen_rules()
    assert rules["most"] == local_ports.ALLOWED_MOST and rules["ephemeral_first"] == local_ports.EPHEMERAL_FIRST
    assert set(rules["refused"]) == set(S.refused_local_ports()) and 8768 in rules["refused"]
    assert rules["risky"]["5037"] == local_ports.RISKY[5037]
    json.dumps(rules)  # sent as it is in the bootstrap


@pytest.mark.parametrize(("mode", "tool", "words"), [
    ("prefer", "sandbox-exec", "macOS, 격리 밖 서버에 접속"), ("require", None, "실행 전에 멈춤"),
    ("off", "sandbox-exec", "격리 없음"), ("unknown", "bwrap", "Linux에서는 쓰이지 않음"),
])  # fmt: skip
def test_a_hooks_ports_are_described_for_this_computer(mode, tool, words):
    isolation = A.hook_isolation(mode, probe=lambda: (tool, "이유"))
    assert words in isolation["where"] and isolation["outside"] == A.PORTS_WHERE[""]
    assert isolation["mode"] == (mode if mode in G.MODES else "prefer")


def test_the_setup_api_sends_the_limits_and_the_hooks_isolation(tmp_path):
    from test_project_setup import request, server

    write_hooks(tmp_path, {"before_verify": [{"name": "seed", "run": ["x"], "local_ports": [5432]}]})
    with server(tmp_path) as base:
        data = json.loads(request(base, "/api/setup/bootstrap")[1])
        assert data["local_ports"] == json.loads(json.dumps(S.screen_rules()))
        status, hooks = request(base, "/api/setup/hooks", {"root": str(tmp_path)}, data["token"])
        assert status == 200
        hooks = json.loads(hooks)
        assert hooks["events"]["before_verify"][0]["local_ports"] == [5432]
        assert hooks["isolation"]["mode"] == "prefer" and hooks["isolation"]["where"]


def test_the_port_field_and_hook_badges_in_a_real_browser(tmp_path):
    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    root = tmp_path / "project"
    ProjectSetup(root).save(config(root))
    write_hooks(root, {"before_verify": [{"name": "seed", "run": ["python", "seed.py"], "local_ports": [6379, 5432]},
                                         {"name": "fetch", "run": ["python", "fetch.py"], "network": True},
                                         {"name": "plain", "run": ["python", "plain.py"]}]})  # fmt: skip
    server = make_server(root, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("local_ports_screen_browser.cjs")), module, executable,
             f"http://127.0.0.1:{server.server_port}"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(180), check=False,
        )  # fmt: skip
    finally:
        server.shutdown()
        server.studio.close()
        server.server_close()
        thread.join(timeout=5)
    assert result.returncode == 0, result.stdout + result.stderr
