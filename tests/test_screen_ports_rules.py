"""T-182 D1·D11: the isolation profile and the preview refuse DevRoster's screen ports (rules, no isolation run).

The real isolation is measured in test_screen_ports_sandbox_os; each entry point's Spec in its own tests (D24).
"""

import dataclasses
import json
from types import SimpleNamespace

import pytest

from agent_dev.adapters import gate_sandbox as G
from agent_dev.adapters import (
    preview_capture,
    preview_config,
    preview_host,
    sandbox_ipc,
    sandbox_paths,
)
from agent_dev.core import ui_ports
from agent_dev.domain.errors import DomainError

ALLOW_LOCAL = '(allow network-outbound (remote ip "localhost:*"))'


def outbound(port):
    return f'(deny network-outbound (remote ip "*:{port}"))'


def bind(port):
    return f'(deny network-bind (local ip "*:{port}"))'


def make(tmp_path, **changes):
    home, mgmt = tmp_path / "home", tmp_path / "mgmt"
    bindings = {"source": {"worktree": str(tmp_path / "wt" / "T" / "src"), "path": str(tmp_path / "src"),
                           "common_dir": str(tmp_path / "src" / ".git")}}  # fmt: skip
    spec = G.spec_for({"verification": {"sandbox": "prefer"}}, bindings=bindings, home=home, management=mgmt,
                      default_home=tmp_path / "defhome", timeout=10)  # fmt: skip
    return dataclasses.replace(spec, **changes)


@pytest.mark.parametrize("given", [None, "11760", -1, [-5, 0, 70000, True, "8766", 3.5], {"a": 1}])
def test_a_spec_read_back_always_refuses_the_range_whatever_it_carried(given):
    value = {"mode": "require"} if given is None else {"mode": "require", "ui_ports": given}
    spec = G.Spec.from_json(json.loads(json.dumps(value)))
    assert spec.ui_ports == ui_ports.reserved()  # nothing invalid added, nothing of the range missing


def test_a_spec_read_back_keeps_the_test_ports_it_carried():
    spec = G.Spec.from_json({"ui_ports": [19999, 8766]})
    assert 19999 in spec.ui_ports and set(ui_ports.reserved()) <= set(spec.ui_ports)
    assert G.Spec().ui_ports == ui_ports.reserved() and ui_ports.TEST_BLOCK  # carried from where it was made


def test_a_spec_that_carries_no_port_still_refuses_the_fixed_range(tmp_path):
    lines = G.darwin_profile(make(tmp_path, ui_ports=()))[0].splitlines()
    for port in (*ui_ports.LEGACY, *ui_ports.BLOCK):
        assert outbound(port) in lines and bind(port) in lines, port
    assert outbound(ui_ports.TEST_BLOCK[0]) not in lines  # the test block only when carried


@pytest.mark.parametrize("network", [False, True])
@pytest.mark.parametrize("variant", ["task", "read_only", "cache_only"])
def test_every_profile_refuses_the_screen_ports_after_what_it_allows(tmp_path, network, variant):
    changes = {"network": network}
    if variant != "task":
        changes[variant] = True
    lines = G.darwin_profile(make(tmp_path, **changes))[0].splitlines()
    ports = ui_ports.reserved()
    refused = [lines.index(outbound(p)) for p in (*sandbox_ipc.DEBUG_PORTS, *ports)]
    assert all(bind(p) in lines for p in ports) and sandbox_ipc.BPF in lines
    assert not any("localhost:9229" in line or ("localhost:" in line and line.startswith("(deny")) for line in lines)
    if ALLOW_LOCAL in lines:  # only a task's command without network reaches local servers by this line
        assert variant == "task" and not network
        assert lines.index(ALLOW_LOCAL) < min(refused)  # later rules win: the refusals come after it
    else:
        assert variant != "task" or network


def test_linux_says_a_command_with_network_reaches_the_screens():
    assert "DevRoster 화면 서버" in sandbox_paths.NOTE_LINUX_NETWORK


SERVICE = {"id": "web", "module": "source", "argv": ["npm", "run", "dev"], "port": 5173}


@pytest.mark.parametrize(("change", "what"), [({"port": 8766}, "서비스"), ({"port": 11799}, "서비스"),
                                              ({"allowed_origins": ["http://localhost:11760"]}, "허용 origin"),
                                              ({"allowed_origins": ["http://127.0.0.1:8768"]}, "허용 origin")])  # fmt: skip
def test_a_preview_service_on_a_screen_port_is_not_saved(change, what):
    with pytest.raises(DomainError) as refused:
        preview_config.registered_services([dict(SERVICE, **change)], {"source": {}})
    assert what in str(refused.value) and "DevRoster 화면" in str(refused.value)
    assert preview_config.normalize_services([dict(SERVICE, **change)], {"source": {}})  # an old snapshot still reads


def test_a_preview_service_off_the_screen_ports_is_saved_and_this_screen_s_port_is_refused():
    assert preview_config.registered_services([dict(SERVICE, allowed_origins=["http://127.0.0.1:5174"])], {"source": {}})
    with pytest.raises(DomainError):
        preview_config.refuse_screen_ports(SERVICE, agent_port=5173)


def test_setup_refuses_to_save_a_preview_on_a_screen_port(tmp_path):
    from agent_dev.adapters.project_setup import ProjectSetup

    root = tmp_path / "project"
    value = ProjectSetup(root).read()
    value["create_directories"] = True
    value["preview_services"] = [dict(SERVICE, module=value["modules"][0]["id"], port=11770)]
    with pytest.raises(DomainError) as refused:
        ProjectSetup(root).save(value)
    assert "11770" in str(refused.value)


def test_a_service_saved_before_on_a_screen_port_does_not_stop_an_unrelated_save(tmp_path):
    kept = preview_config.normalize_services([dict(SERVICE, port=8767)], {"source": {}})
    assert preview_config.registered_services(kept, {"source": {}}, kept=kept) == kept
    with pytest.raises(DomainError):  # changed, or new: refused
        preview_config.registered_services([dict(SERVICE, port=8768)], {"source": {}}, kept=kept)


def old_snapshot(service, monkeypatch):
    """A preview context as approved before the range existed; nothing may connect, run or start a worker."""
    for name in ("_ready", "_port_open", "_wait_ending", "browser_config"):
        monkeypatch.setattr(preview_host, name, lambda *a, **k: pytest.fail("reached before the refusal"))
    for name in ("browser_config", "run_worker", "_run"):  # T-194: the capture's tools and worker moved here
        monkeypatch.setattr(preview_capture, name, lambda *a, **k: pytest.fail("reached before the refusal"))
    monkeypatch.setattr(preview_host.subprocess, "Popen", lambda *a, **k: pytest.fail("started"))
    monkeypatch.setattr(preview_host.subprocess, "run", lambda *a, **k: pytest.fail("started"))
    (service,) = preview_config.normalize_services([service], {"source": {}})
    store = SimpleNamespace(assert_change_allowed=lambda task: None)
    return SimpleNamespace(service=lambda sid: service, services={"web": service}, store=store, task_id="T"), service


@pytest.mark.parametrize("change", [{"port": 11760}, {"allowed_origins": ["http://127.0.0.1:8767"]}])
def test_an_old_snapshot_on_a_screen_port_is_refused_before_anything_connects(change, monkeypatch):
    context, service = old_snapshot(dict(SERVICE, **change), monkeypatch)
    payload = {"service": "web", "mode": "launch", "confirm_digest": "x"}
    for call in (lambda: preview_host.prepare(context, payload, 1),
                 lambda: preview_host.start(context, payload, 1, "owner"),
                 lambda: preview_host._capture(context, {"origin": preview_host._origin(service)}, "/",
                                               {"width": 800, "height": 600}, 1)):  # fmt: skip
        with pytest.raises(DomainError) as refused:
            call()
        assert "DevRoster 화면" in str(refused.value)
