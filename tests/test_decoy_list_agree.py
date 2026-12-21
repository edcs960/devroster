"""T-193: one AI call withholds the criteria with the decoys its own last check looks for.

The CLI call takes its decoy check before the prompt is built and every launch of the call uses
it; the API call reads the decoys once for the criteria and its scanner."""

import dataclasses
import json
import sys
from types import SimpleNamespace

import pytest
from test_workflow_session_resume import adapter_request

from agent_dev.adapters import honeytokens
from agent_dev.adapters.cli_runner import CliRunnerAdapter
from agent_dev.domain import design_criteria
from agent_dev.domain import honeytoken as ht
from agent_dev.runners import process

pytest_plugins = ["test_workflow_runtime"]
pytestmark = pytest.mark.honeytoken_trip  # these tests put real decoy values in a design

PASS = '```json\n{"handoff_status":"pass"}\n```'


@pytest.fixture(autouse=True)
def _decoys_on(monkeypatch):
    monkeypatch.setattr(honeytokens, "DEFAULT_ENABLED", True)
    honeytokens._cache.clear()
    honeytokens._unwritten.clear()
    yield
    honeytokens._cache.clear()
    honeytokens._unwritten.clear()


def planted():
    """A real registry and decoy files; the current token, which no run's own list holds."""
    with honeytokens.tripwire() as wire:
        return next(value for value in wire.values if len(value) >= 20)


def registry():
    return json.loads(honeytokens._paths().registry.read_text(encoding="utf-8"))


def markers():
    runs = honeytokens._paths().runs
    return sorted(path.name for path in runs.iterdir()) if runs.is_dir() else []


def counted(monkeypatch, wire=None):
    """Count every check taken; ``wire`` given: hand that one out instead."""
    taken = []
    real = honeytokens.tripwire

    def tripwire():
        taken.append(1)
        return real() if wire is None else wire

    monkeypatch.setattr(honeytokens, "tripwire", tripwire)
    return taken


def adapter_for(runtime, tmp_path, monkeypatch, decoy, token="", probe=False):
    """A Claude adapter whose run launches the real lifecycle (a Gemini-like isolation check
    first when ``probe``) and whose CLI is never started: what reached it is kept. The run's
    own list holds no decoy, as for a decoy made after the run began."""
    adapter = CliRunnerAdapter("claude_cli", {"process_env": {"PATH": "/bin"}, "mask_secrets": ()}, tmp_path)
    request = adapter_request(runtime, token)
    context = dict(json.loads(request.context), approved_design="설계 " + decoy)
    context["acceptance_criteria"] = [{"id": "DC-01", "text": "첫 기준 " + decoy[:10]}]  # a piece cut at the limit
    request = dataclasses.replace(request, context=json.dumps(context, ensure_ascii=False))
    sent, held = [], []

    def run_cli(command, *, input_text=None, **kwargs):
        sent.append(input_text)
        held.append(len(markers()))
        return SimpleNamespace(stats={}, stdout=PASS, stderr="", returncode=0)

    def launch(probe_call):
        return process.launch(adapter.runner, [sys.executable, "-c", "pass"], kind="claude_cli", task_id="DAG",
                              phase="planner", input_text=prompt_box[0], probe=probe_call)  # fmt: skip

    prompt_box = [""]

    def run(task, agent, step, prompt):
        prompt_box[0] = prompt
        if probe:  # a simulation of the isolation's check launch, not the Gemini runner's own path
            launch(True)
        launch(False)
        adapter.runner.last_session_id = "next"
        return PASS

    monkeypatch.setattr(process, "run_cli", run_cli)
    monkeypatch.setattr(adapter.runner, "run", run)
    return adapter, request, sent, held


def withheld_and_masked(text, decoy):
    return design_criteria.WITHHELD in text and decoy[:10] not in text and decoy not in text


@pytest.mark.parametrize("token", ["", "claude_cli:abc", "claude_cli:gone"])
def test_a_decoy_the_store_list_missed_still_withholds_the_criteria(runtime, tmp_path, monkeypatch, token):
    """The store's list could not be read (an empty one): the check's own list withholds the
    criteria, fresh, resumed and started over, and the check masks the design's decoy."""
    decoy = planted()
    monkeypatch.setattr(honeytokens, "mask_values", lambda: ())
    gone = token.endswith(":gone")
    adapter, request, sent, _ = adapter_for(runtime, tmp_path, monkeypatch, decoy, token.replace(":gone", ":abc"))
    if gone:  # the conversation is gone: started over with the full context
        monkeypatch.setattr(adapter.runner, "run", _gone_then(adapter.runner.run, adapter))
    adapter.execute(request)
    assert len(sent) == 1 and withheld_and_masked(sent[0], decoy)
    assert ("approved_design" in json.loads(sent[0])) is (token == "" or gone)
    assert ht.MASK in sent[0] or "approved_design" not in json.loads(sent[0])


def _gone_then(run, adapter):
    from agent_dev.runners.claude_cli import ClaudeResumeUnavailableError

    def gone(task, agent, step, prompt):
        if adapter.runner.resume_session_id:
            raise ClaudeResumeUnavailableError("No conversation found with session ID: abc")
        return run(task, agent, step, prompt)

    return gone


def test_a_rotation_due_before_the_call_is_in_the_list_that_withholds(runtime, tmp_path, monkeypatch):
    """A rotation booked earlier happens when the call takes its check: the new generation
    withholds the criteria, and the check is taken once for the call."""
    decoy = planted()
    honeytokens.record_trip("stdout", "H1", ht.CURRENT)
    assert registry()["rotation_pending"] is True
    adapter, request, sent, _ = adapter_for(runtime, tmp_path, monkeypatch, decoy)
    taken = counted(monkeypatch)
    seen = []
    real = design_criteria.withheld_in

    def withheld_in(context, secrets, masks=()):
        seen.append(tuple(secrets))
        return real(context, secrets, masks)

    monkeypatch.setattr("agent_dev.adapters.cli_runner.design_criteria.withheld_in", withheld_in)
    adapter.execute(request)
    assert taken == [1] and len(registry()["generations"]) == 2
    assert set(seen[0]) == set(honeytokens.R.mask_forms(registry()))
    assert sent and withheld_and_masked(sent[0], decoy)


def test_the_check_is_held_from_the_prompt_to_the_end_of_the_call(runtime, tmp_path, monkeypatch):
    """One check for the isolation's check launch and the call; held while each runs, let go
    when the call ends; a later call with a plain prompt takes and lets go its own."""
    decoy = planted()
    adapter, request, sent, held = adapter_for(runtime, tmp_path, monkeypatch, decoy, probe=True)
    taken = counted(monkeypatch)
    adapter.execute(request)
    assert taken == [1] and held == [1, 1] and len(sent) == 2
    assert markers() == [] and "held_tripwire" not in vars(adapter.runner)
    adapter._call(request.task, "planner", "planner", "문자열 프롬프트", request)
    assert taken == [1, 1, 1] and held[-2:] == [1, 1] and markers() == []  # each launch its own


def test_a_call_that_fails_lets_go_of_its_check(runtime, tmp_path, monkeypatch):
    decoy = planted()
    adapter, request, _, _ = adapter_for(runtime, tmp_path, monkeypatch, decoy)

    def refused(*args):
        assert len(markers()) == 1
        raise RuntimeError("refused")

    monkeypatch.setattr(adapter.runner, "run", refused)
    with pytest.raises(RuntimeError):
        adapter._call(request.task, "planner", "planner", lambda masks, decoys: "프롬프트", request)
    assert markers() == [] and "held_tripwire" not in vars(adapter.runner)


def test_a_list_that_cannot_be_read_takes_no_check(runtime, tmp_path, monkeypatch):
    decoy = planted()
    adapter, request, _, _ = adapter_for(runtime, tmp_path, monkeypatch, decoy)
    taken = counted(monkeypatch)

    def unreadable():
        raise OSError("unreadable")

    adapter._masks = unreadable
    with pytest.raises(OSError):
        adapter._call(request.task, "planner", "planner", lambda masks, decoys: "프롬프트", request)
    assert taken == [] and markers() == []


@pytest.mark.parametrize("state", ["off", "unavailable"])
def test_without_a_check_the_store_list_withholds_and_no_second_check_is_taken(runtime, tmp_path, monkeypatch, state):
    decoy = planted()
    if state == "off":
        honeytokens.switch(False)
        taken = counted(monkeypatch)
    else:
        taken = counted(monkeypatch, honeytokens.Tripwire(None, (ht.UNAVAILABLE,)))
    adapter, request, sent, _ = adapter_for(runtime, tmp_path, monkeypatch, decoy)
    adapter.execute(request)
    assert taken == [1]  # the launch takes no second one
    assert [c["text"] for c in json.loads(sent[0])["acceptance_criteria"]] == [design_criteria.WITHHELD]


def test_a_value_only_the_store_list_holds_does_not_withhold_while_checked(runtime, tmp_path, monkeypatch):
    """Exactly the check's list (D1, G1): a value the registry no longer holds is no decoy."""
    planted()
    gone = "Zz9" + "q" * 30
    monkeypatch.setattr(honeytokens, "mask_values", lambda: (gone,))
    adapter, request, sent, _ = adapter_for(runtime, tmp_path, monkeypatch, gone)
    adapter.execute(request)
    assert design_criteria.WITHHELD not in sent[0] and gone[:10] in sent[0]


def test_an_api_call_withholds_with_the_decoys_its_scanner_holds(runtime, tmp_path, monkeypatch):
    """One read: the store's list unread (empty) still withholds, and the scanner that checks what
    is sent is that read's even when the check is turned off meanwhile."""
    from test_multi_ai import api_config

    from agent_dev.adapters.api_runner import ApiRunnerAdapter

    decoy = planted()
    monkeypatch.setattr(honeytokens, "mask_values", lambda: ())
    adapter = ApiRunnerAdapter("compatible_api", dict(api_config("compatible_api", "http://127.0.0.1:9"), mask_secrets=()))
    seen = []

    def generate(prompt, *args, scanner=None, **kwargs):
        seen.append((prompt, scanner))
        return "답"

    def images(context):
        honeytokens.switch(False)  # another process turns the check off meanwhile

    monkeypatch.setattr(adapter, "_generate", generate)
    monkeypatch.setattr(adapter, "design_images", images)
    context = {"approved_design": "설계 " + decoy, "acceptance_criteria": [{"id": "DC-01", "text": "첫 기준 " + decoy[:10]}]}
    request = SimpleNamespace(capabilities=frozenset({"text.generate"}), context=json.dumps(context, ensure_ascii=False),
                              task=SimpleNamespace(definition={}), phase_id="test", timeout_seconds=1)  # fmt: skip
    adapter.execute(request)
    prompt, scanner = seen[0]
    assert scanner is not None and scanner.check(decoy)
    assert withheld_and_masked(str(prompt), decoy) and ht.MASK in str(prompt)
