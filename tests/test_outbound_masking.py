"""T-27 2/2 (D-21 A): content is masked right before it leaves, with plain settings left alone."""

import json
from types import SimpleNamespace

import pytest
from test_env_classification import memory, save  # noqa: F401  (memory is a fixture)

from agent_dev.adapters import secrets
from agent_dev.domain.content import OutboundCollision, holds_value, outbound_strings, outbound_text
from agent_dev.domain.contracts import PhaseRequest, TaskRecord
from agent_dev.domain.errors import DomainError
from agent_dev.domain.status import TaskStatus

SECRET = "db-password-t27b-fixture"


def project(tmp_path, rows, classified=None):
    root = tmp_path / "project"
    save(root, rows, classified)
    return root


def request(context, title="t", capabilities=frozenset()):
    task = TaskRecord("T", "P", TaskStatus.RUNNING, 1, {"id": "T", "title": title}, "S", "PLAN")
    return PhaseRequest(task, "developer", "A", "d", 1, capabilities, context)


# --- the boundary list ----------------------------------------------------------------------


def test_unclassified_projects_mask_only_secret_like_names_when_sending(tmp_path, memory):  # noqa: F811
    root = project(tmp_path, [{"key": "DB_PASSWORD", "value": SECRET}, {"key": "APP_ENV", "value": "development"}])
    assert {SECRET, "development"} <= set(secrets.require_readable(root))  # records: as before
    outbound = secrets.boundary(root)
    assert SECRET in outbound and "development" not in outbound


def test_values_whose_name_says_nothing_are_sent_until_classified(tmp_path, memory):  # noqa: F811
    """What the setup screen, doctor and SECURITY.md say (T-212)."""
    rows = {"PGPASSWORD": "pg-value-t212", "DATABASE_URL": "db-address-t212", "ENABLE_AUTH": "true"}
    root = project(tmp_path, [{"key": key, "value": value} for key, value in rows.items()])
    assert not set(rows.values()) & set(secrets.boundary(root))
    assert set(rows.values()) <= set(secrets.registered_secrets(root))  # screens and records


def test_classified_settings_are_never_masked_and_secrets_always(tmp_path, memory):  # noqa: F811
    root = project(
        tmp_path,
        [
            {"key": "DATABASE_URL", "value": "plain-but-secret-url", "setting": False},
            {"key": "APP_ENV", "value": "development", "setting": True},
        ],
        classified=True,
    )
    outbound = secrets.boundary(root)
    assert "plain-but-secret-url" in outbound and "development" not in outbound


def test_a_plain_value_equal_to_a_secret_stays_masked(tmp_path, memory):  # noqa: F811
    root = project(tmp_path, [{"key": "DB_PASSWORD", "value": "same-value-1234"}, {"key": "APP_HOST", "value": "same-value-1234"}])
    assert "same-value-1234" in secrets.boundary(root)


def test_credential_names_and_pinned_values_are_never_plain(tmp_path, memory, monkeypatch):  # noqa: F811
    from agent_dev.adapters import credential_refs

    root = project(tmp_path, [{"key": "DOC_HANDLE", "value": "credential-value-123"}, {"key": "APP_ENV", "value": "dev-1"}])
    assert "credential-value-123" not in secrets.boundary(root)
    monkeypatch.setattr(credential_refs, "in_use", lambda root: {"DOC_HANDLE"})
    assert "credential-value-123" in secrets.boundary(root)
    monkeypatch.setattr(credential_refs, "in_use", lambda root: None)  # uses unreadable: mask all
    assert {"credential-value-123", "dev-1"} <= set(secrets.boundary(root))
    monkeypatch.setattr(credential_refs, "in_use", lambda root: set())
    assert "dev-1" in secrets.boundary(root, pinned=("dev-1",))  # a run's credential, pinned


def test_the_boundary_refuses_like_the_readability_check(tmp_path, memory, monkeypatch):  # noqa: F811
    root = project(tmp_path, [{"key": "DB_PASSWORD", "value": SECRET}])
    monkeypatch.setattr(secrets, "_collect", lambda root, *a: ((SECRET,), ["DB_PASSWORD"], set()))
    with pytest.raises(secrets.SecretsUnreadable):
        secrets.boundary(root)


# --- masking what is sent -------------------------------------------------------------------


def test_outbound_text_masks_strings_keys_and_json_inside_strings():
    key = 'pass"word\nsecret-123'
    nested = json.dumps({"note": key}, ensure_ascii=False)
    context = json.dumps({"findings": [{"payload_json": nested}], key: "x", "path": "/work/dev/app"})
    sent = json.loads(outbound_text(context, (key,)))
    assert json.loads(sent["findings"][0]["payload_json"]) == {"note": "****"}
    assert "****" in sent and sent["path"] == "/work/dev/app"
    assert outbound_text("plain " + key, (key,)) == "plain ****"
    assert outbound_text(context, ()) == context


def test_two_keys_merged_by_masking_are_refused():
    with pytest.raises(OutboundCollision):
        outbound_strings({"a-secret-1": 1, "a-****": 2}, ("secret-1",))


def test_holds_value_finds_keys_escaped_forms_and_nested_json():
    key = 'pass"word-123'
    assert holds_value({key: 1}, (key,))
    assert holds_value(json.dumps({"brief": key}), (key,))  # escaped inside JSON text
    assert holds_value(["x", {"y": json.dumps({"z": key})}], (key,))
    assert not holds_value({"brief": "nothing here"}, (key,))


def test_cli_runner_masks_only_the_prompt(tmp_path):
    from agent_dev.adapters.cli_runner import CliRunnerAdapter

    adapter = CliRunnerAdapter("claude_cli", {"mask_secrets": ("worktree-secret-123",)}, tmp_path)
    assert "mask_secrets" not in getattr(adapter.runner, "config", {})
    context = json.dumps({"repositories": {"m": {"worktree": "/w/worktree-secret-123"}}, "note": "dev"})
    sent = json.loads(adapter._outbound(context))
    assert sent["repositories"]["m"]["worktree"] == "/w/****" and sent["note"] == "dev"
    # Masked in place as text: two keys that become equal stay two entries in what is sent.
    assert adapter._outbound(json.dumps({"k-worktree-secret-123": 1, "k-****": 2})) == '{"k-****": 1, "k-****": 2}'


def test_cli_runner_sends_the_masked_prompt_and_keeps_local_control(tmp_path, monkeypatch):
    from agent_dev.adapters.cli_runner import CliRunnerAdapter

    adapter = CliRunnerAdapter("claude_cli", {"mask_secrets": ("worktree-secret-123",)}, tmp_path)
    seen = {}

    def call(task, agent, step, prompt, request):
        # Built inside the call from the list read there (T-173): build it as the call would.
        seen.update(prompt=prompt(adapter.mask_secrets) if callable(prompt) else prompt, original=request.context)
        raise RuntimeError("stop after the call")

    monkeypatch.setattr(adapter, "_call", call)
    monkeypatch.setattr("agent_dev.adapters.role_execution.capture", lambda bindings: {})
    context = json.dumps({"repositories": {}, "role_policy": {"mode": "review"}, "note": "worktree-secret-123"})
    with pytest.raises((DomainError, RuntimeError)):
        adapter.execute(request(context))
    assert "worktree-secret-123" not in seen["prompt"] and "worktree-secret-123" in seen["original"]


def test_api_runner_masks_the_prompt_and_routes_on_the_original_task(monkeypatch):
    from agent_dev.adapters.api_runner import ApiRunnerAdapter

    adapter = ApiRunnerAdapter(
        "openai_api", {"process_env": {}, "model": "gpt-test", "mask_secrets": ("api-sent-value-123",)}
    )
    assert "mask_secrets" not in adapter.config
    sent = []
    monkeypatch.setattr(adapter, "generate", lambda prompt, definition, *a, **k: sent.append((prompt, definition)))
    adapter.execute(request('{"x": "api-sent-value-123"}', "api-sent-value-123", frozenset({"text.generate"})))
    assert "api-sent-value-123" not in sent[0][0]
    assert sent[0][1]["title"] == "api-sent-value-123"  # model routing reads the approved task


def test_runners_get_the_boundary_list(tmp_path, memory, monkeypatch):  # noqa: F811
    from agent_dev.adapters import environment as env_module
    from agent_dev.adapters.workflow_runtime import WorkflowRuntime

    root = project(tmp_path, [{"key": "DB_PASSWORD", "value": SECRET}, {"key": "APP_ENV", "value": "development"}])
    worktree = tmp_path / "worktrees" / "source"
    worktree.mkdir(parents=True)
    resolved = {
        "runners": [
            {"id": "claude", "provider": "claude_cli", "enabled": True, "config": {}},
            {"id": "openai", "provider": "openai_api", "enabled": True,
             "config": {"credential_ref": "API_KEY_X", "model": "gpt-test"}},
        ],
        "environment_keys": [],
        "repositories": {"source": {"worktree": str(worktree)}},
    }
    store = SimpleNamespace(
        secrets=secrets.require_readable(root),
        task=lambda task_id: SimpleNamespace(project_id="P"),
        snapshot=lambda task_id: {"resolved": resolved},
        db=SimpleNamespace(path=tmp_path / "state.db"),  # the run's database (Claude deny rules, T-30)
    )
    monkeypatch.setattr(env_module, "process_environment", lambda root, keys: {"API_KEY_X": "run-credential-123"})
    captured = []
    monkeypatch.setattr(
        "agent_dev.adapters.workflow_runtime.CapabilityRunnerRegistry",
        lambda candidates, safety: captured.extend(candidates) or SimpleNamespace(unsaved=None),
    )
    monkeypatch.setattr(WorkflowRuntime, "_call_sink", lambda self, *a: None)
    monkeypatch.setattr(WorkflowRuntime, "_call_gate", lambda self, *a: None)
    runtime = WorkflowRuntime.__new__(WorkflowRuntime)
    runtime.root, runtime.store, runtime.safety = root, store, None
    from agent_dev.adapters.workspace_locator import workspace_locations

    runtime.locations = workspace_locations(root)  # set by __init__ for a real runtime
    runtime.project_root = root
    runtime.runners("T")
    adapters = [candidate.runner for candidate in captured]
    for adapter in adapters:
        assert SECRET in adapter.mask_secrets and "run-credential-123" in adapter.mask_secrets
        assert "development" not in adapter.mask_secrets
    assert "development" in adapters[0].log_secrets  # the live log keeps the full list
    # A value registered while the run goes on is masked in the next call (read per call).
    save(root, [{"key": "DB_PASSWORD", "value": "••••••••"}, {"key": "APP_ENV", "value": "••••••••"},
                {"key": "NEW_TOKEN", "value": "registered-later-123"}])  # fmt: skip
    for adapter in adapters:
        assert "registered-later-123" in adapter.mask_secrets and SECRET in adapter.mask_secrets


# --- drift, publishing, Studio --------------------------------------------------------------


def test_drift_requirement_texts_are_masked_but_ids_kept():
    from agent_dev.adapters.drift_check import _outbound_requirements

    reqs = [{"id": "REQ-secret-1", "title": "uses secret-1", "acceptance": [{"id": "AC-1", "text": "secret-1 ok"}]}]
    sent = _outbound_requirements(reqs, ("secret-1",))
    assert sent == [{"id": "REQ-secret-1", "title": "uses ****", "acceptance": [{"id": "AC-1", "text": "**** ok"}]}]


def test_commit_subject_is_masked_and_the_trailer_kept(monkeypatch):
    from agent_dev.adapters.publishing import PublishAdapter

    adapter = PublishAdapter.__new__(PublishAdapter)
    adapter.runtime = SimpleNamespace(artifacts=SimpleNamespace(root=None))
    adapter.store = SimpleNamespace(
        snapshot=lambda task_id: {"resolved": {}},
        db=SimpleNamespace(rows=lambda *a: []),
        task=lambda task_id: SimpleNamespace(definition={"title": "add login for secret-1 user"}),
    )
    message = adapter.commit_message("T-1", "source", ("secret-1",))
    assert message == "add login for **** user\n\nDevRoster-Task: T-1"


def test_studio_input_holding_a_secret_is_refused_and_plain_settings_pass(tmp_path, memory):  # noqa: F811
    from agent_dev.adapters.studio_generation import (
        OutboundRefused,
        failure_message,
        outbound_guard,
    )

    root = project(tmp_path, [{"key": "DB_PASSWORD", "value": SECRET}, {"key": "APP_HOST", "value": "localhost"}])
    assert outbound_guard(root, {"brief": "runs on localhost"}) == {"brief": "runs on localhost"}
    with pytest.raises(OutboundRefused) as error:
        outbound_guard(root, {"brief": json.dumps({"key": SECRET})})
    assert SECRET not in failure_message(error.value, False) and "비밀값" in failure_message(error.value, False)
    assert outbound_guard(None, {"brief": SECRET})  # no project: nothing to check


def test_studio_refuses_before_queueing_and_sends_nothing(tmp_path, memory, monkeypatch):  # noqa: F811
    from importlib.resources import files

    from test_studio import BRIEF

    from agent_dev.adapters.studio_generation import StudioJobs
    from agent_dev.adapters.studio_store import StudioStore
    from agent_dev.application.studio import Studio
    from agent_dev.domain.studio import StudioError

    root = project(tmp_path, [{"key": "DB_PASSWORD", "value": SECRET}])
    monkeypatch.setattr("agent_dev.adapters.preparation.require_ai", lambda root: None)
    monkeypatch.setattr("agent_dev.adapters.workspace_trust.require", lambda root, action: None)
    studio = Studio(StudioStore(tmp_path / "studio"), files("agent_dev.ui").joinpath("assets"))
    data = studio.create("메모", BRIEF + "\n접속 키: " + SECRET)
    seen = []
    jobs = StudioJobs(studio, lambda *a, **k: seen.append(a), config_root=root)
    with pytest.raises(StudioError) as error:
        jobs.start(data["project"]["id"], data["project"]["version"], "specs")
    assert error.value.status == 409 and seen == []
    assert studio.store.detail(data["project"]["id"])["jobs"] == []


# --- notices --------------------------------------------------------------------------------


def test_status_flag_and_doctor_name_what_is_sent_unmasked(tmp_path, memory):  # noqa: F811
    from agent_dev.adapters.diagnostics import diagnose

    root = project(tmp_path, [{"key": "DB_PASSWORD", "value": "abc"}, {"key": "APP_ENV", "value": "development"}])
    assert secrets.environment_unclassified(root) is True
    checks = {c["check"]: c for c in diagnose(root)["checks"]}
    assert "APP_ENV" in checks["environment_classification"]["message"]
    assert "DB_PASSWORD" in checks["short_secrets"]["message"] and "abc" not in json.dumps(checks)
    save(root, [{"key": "DB_PASSWORD", "value": "••••••••", "setting": False},
                {"key": "APP_ENV", "value": "••••••••", "setting": True}], classified=True)
    assert secrets.environment_unclassified(root) is False


# --- Codex verification ---------------------------------------------------------------------


def test_a_value_written_as_a_json_fragment_in_plain_text_is_masked_and_found():
    key = 'pa"ss\n비밀-123'
    fragment = "설명\n```json\n" + json.dumps({"password": key}) + "\n```"  # ASCII escapes
    assert key not in outbound_text(fragment, (key,)) and json.dumps(key)[1:-1] not in outbound_text(fragment, (key,))
    raw = "note: " + json.dumps(key, ensure_ascii=False)
    assert "****" in outbound_text(raw, (key,))
    assert holds_value({"brief": fragment}, (key,)) and holds_value(raw, (key,))


def test_a_shell_only_credential_with_a_plain_name_is_masked(tmp_path, memory, monkeypatch):  # noqa: F811
    from agent_dev.adapters import credential_refs

    root = project(tmp_path, [{"key": "APP_ENV", "value": "development"}])
    monkeypatch.setenv("SERVICE_LOGIN", "shell-credential-123")
    assert "shell-credential-123" not in secrets.boundary(root)
    monkeypatch.setattr(credential_refs, "in_use", lambda root: {"SERVICE_LOGIN"})
    assert "shell-credential-123" in secrets.boundary(root)
    assert "shell-credential-123" in secrets.require_readable(root)


def test_a_refused_drift_check_leaves_nothing_running(tmp_path, monkeypatch):
    from test_drift import handed_off_task
    from test_project_journey import workspace as journey_workspace

    from agent_dev.adapters import drift_check

    root, repo, task_id = handed_off_task(journey_workspace.__wrapped__(tmp_path))
    monkeypatch.setattr(drift_check, "reviewer", lambda config_root, developer, trust=None: ("claude_cli", "m", {}))
    monkeypatch.setattr(drift_check, "holds_value", lambda value, masks: True)
    with pytest.raises(DomainError):
        drift_check.start(root, repo.db, task_id, generator=lambda *a: {"findings": []}, wait=True)
    assert drift_check.status(repo.db, task_id)["running"] is False


def test_shell_and_env_file_values_of_one_name_are_both_masked(tmp_path, memory, monkeypatch):  # noqa: F811
    from agent_dev.adapters import credential_refs

    root = project(tmp_path, [{"key": "APP_ENV", "value": "development"}])
    (root / ".env").write_text("SERVICE_LOGIN=env-file-credential-1\n", encoding="utf-8")
    monkeypatch.setenv("SERVICE_LOGIN", "shell-credential-123")
    monkeypatch.setattr(credential_refs, "in_use", lambda root: {"SERVICE_LOGIN"})
    assert {"shell-credential-123", "env-file-credential-1"} <= set(secrets.boundary(root))


def test_the_drift_diff_and_decisions_are_masked_in_escaped_form_too(tmp_path, monkeypatch):
    from test_drift import handed_off_task
    from test_project_journey import workspace as journey_workspace

    from agent_dev.adapters import drift_check

    key = 'pa"ss\nword-123'
    root, repo, task_id = handed_off_task(journey_workspace.__wrapped__(tmp_path))
    monkeypatch.setattr(drift_check, "reviewer", lambda config_root, developer, trust=None: ("claude_cli", "m", {}))
    patch = f"+x = {json.dumps(key)}\n".encode()
    monkeypatch.setattr(drift_check, "collect", lambda context, include_patches=False: {
        "complete": True, "modules": [{"id": "m", "files": [{"path": "a.py", "status": "M", "_patch": patch}]}],
    })
    monkeypatch.setattr("agent_dev.adapters.secrets.boundary", lambda *a, **k: (key,))
    seen = {}

    def reviewer(kind, data, *rest):
        seen["data"] = data
        return {"findings": []}

    drift_check.start(root, repo.db, task_id, generator=reviewer, wait=True)
    sent = json.dumps(seen["data"], ensure_ascii=False)
    assert json.dumps(key)[1:-1] not in seen["data"]["diff"] and "word-123" not in sent


def test_a_registered_value_that_is_itself_json_is_masked_whole():
    key = json.dumps({"client_id": "fixture-user", "client_secret": "fixture-auth-123456"})
    sent = outbound_text(json.dumps({"note": key}), (key,))
    assert "fixture-auth-123456" not in sent and json.loads(sent)["note"] == "****"
    assert outbound_strings({"note": key}, (key,)) == {"note": "****"}
    unchanged = json.dumps({"a": 1}, indent=2)
    assert outbound_text(unchanged, (key,)) is unchanged  # nothing to mask: same bytes


def test_a_json_secret_inline_and_nested_in_a_payload_is_masked_everywhere():
    key = json.dumps({"user": "fixture-user", "key": "fixture-auth-123456"})
    payload = json.dumps({"note": key})
    text = json.dumps({"inline": json.loads(key), "payload_json": payload})
    sent = outbound_text(text, (key,))
    assert "fixture-auth-123456" not in sent


@pytest.mark.parametrize(
    "spell",
    [
        lambda s: json.dumps({"url": s}).replace("/", "\\/"),
        lambda s: json.dumps({"url": s}).replace("a", "\\u0061"),
        lambda s: json.dumps(json.dumps({"url": s})),  # twice encoded
    ],
)
def test_any_json_spelling_inside_plain_text_is_found_and_masked(spell):
    secret = "https://example.test/private/a-token-123"
    text = "설명\n```json\n" + spell(secret) + "\n```\n끝"
    assert holds_value(text, (secret,))
    sent = outbound_text(text, (secret,))
    assert "a-token-123" not in sent and "\\u0061-token" not in sent
    assert sent.startswith("설명") and sent.endswith("끝")


def test_plain_text_without_a_secret_is_left_alone():
    text = 'path "/work/dev/app" and "a\\/b"'
    assert not holds_value(text, ("secret-zz-1",)) and outbound_text(text, ("secret-zz-1",)) is text


def test_masking_one_value_never_hides_another_from_the_search():
    first, url = "nfirst-password-123", "https://example.test/private/a-token-123"
    inner = json.dumps({"text": "line\nfirst-password-123 and " + url}).replace("/", "\\/")
    text = json.dumps({"description": "설명\n```json\n" + inner + "\n```"})
    sent = outbound_text(text, (first, url))
    assert "a-token-123" not in sent and json.loads(sent)  # still valid JSON


def test_a_json_credential_registered_with_its_own_part_is_masked_whole():
    credential = json.dumps({"client_id": "fixture-client-123", "client_secret": "fixture-auth-456789"})
    for text in (json.dumps({"note": credential}), credential, "보기: " + json.dumps(credential)):
        sent = outbound_text(text, (credential, "fixture-client-123"))
        assert "fixture-auth-456789" not in sent and "fixture-client-123" not in sent
    assert outbound_strings({"note": credential}, (credential, "fixture-client-123")) == {"note": "****"}


def test_a_quote_in_prose_before_a_json_example_does_not_hide_its_value():
    url = "https://example.test/private/a-token-123"
    text = '큰따옴표(") 예제: ' + json.dumps({"url": url}).replace("/", "\\/")
    assert holds_value(text, (url,))
    assert "a-token-123" not in outbound_text(text, (url,))


def test_the_drift_diff_is_masked_for_sending_before_stored_content_masking():
    from agent_dev.adapters import drift_check
    from agent_dev.domain.content import redact

    first, url = "nfirst-password-123", "https://example.test/private/a-token-123"
    inner = json.dumps({"text": "line\nfirst-password-123 and " + url}).replace("/", "\\/")
    patch = ("+config = " + json.dumps(inner) + "\n").encode()
    context = SimpleNamespace(public=lambda text: redact(text, (first, url)))
    original = drift_check.collect
    try:
        drift_check.collect = lambda context, include_patches=False: {
            "complete": True, "modules": [{"id": "m", "files": [{"path": "a.py", "status": "M", "_patch": patch}]}],
        }
        diff, _files, _truncated = drift_check.diff_text(context, (first, url))
    finally:
        drift_check.collect = original
    assert "a-token-123" not in diff and "first-password-123" not in diff


def test_a_masked_half_escape_does_not_hide_the_rest_of_a_literal():
    url = "https://example.test/private/a-token-123"
    text = '"before \\**** and ' + url.replace("/", "\\/") + '"'  # an escape cut in half earlier
    assert holds_value(text, (url,)) and "a-token-123" not in outbound_text(text, (url,))


def test_a_secret_in_a_requirement_id_stops_the_drift_check_before_it_starts(tmp_path, monkeypatch):
    from test_drift import handed_off_task
    from test_project_journey import workspace as journey_workspace

    from agent_dev.adapters import drift_check

    root, repo, task_id = handed_off_task(journey_workspace.__wrapped__(tmp_path))
    reqs = drift_check.requirements(repo.db, task_id)
    reqs[0]["id"] = "REQ-fixture-auth-123456"
    monkeypatch.setattr(drift_check, "requirements", lambda db, task: reqs)
    monkeypatch.setattr(drift_check, "reviewer", lambda config_root, developer, trust=None: ("claude_cli", "m", {}))
    monkeypatch.setattr("agent_dev.adapters.secrets.boundary", lambda *a, **k: ("fixture-auth-123456",))
    sent = []
    with pytest.raises(DomainError):
        drift_check.start(root, repo.db, task_id, generator=lambda *a: sent.append(a), wait=True)
    assert sent == [] and drift_check.status(repo.db, task_id)["running"] is False


@pytest.mark.parametrize("spell", [lambda s: "한국어 " + s, lambda s: "한국어 " + json.dumps({"x": s + "/"}).replace("/", "\\/")])
def test_everything_the_drift_reviewer_receives_is_masked(tmp_path, monkeypatch, spell):
    from test_drift import handed_off_task
    from test_project_journey import workspace as journey_workspace

    from agent_dev.adapters import drift_check

    root, repo, task_id = handed_off_task(journey_workspace.__wrapped__(tmp_path))
    monkeypatch.setattr(drift_check, "reviewer", lambda config_root, developer, trust=None: ("claude_cli", "m", {}))
    monkeypatch.setattr("agent_dev.adapters.secrets.boundary", lambda *a, **k: ("fixture-auth-123456",))
    seen = {}

    def reviewer(kind, data, *rest):
        seen["data"] = data
        return {"findings": []}

    drift_check.start(root, repo.db, task_id, language=spell("fixture-auth-123456"), generator=reviewer, wait=True)
    assert not holds_value(seen["data"], ("fixture-auth-123456",))


def test_a_long_title_is_masked_before_it_is_shortened_for_the_commit():
    from agent_dev.adapters.publishing import PublishAdapter

    credential = json.dumps({"client_secret": "fixture-auth-456789", "client_id": "fixture-client-" + "x" * 40})
    adapter = PublishAdapter.__new__(PublishAdapter)
    adapter.runtime = SimpleNamespace(artifacts=SimpleNamespace(root=None))
    adapter.store = SimpleNamespace(
        snapshot=lambda task_id: {"resolved": {}},
        db=SimpleNamespace(rows=lambda *a: []),
        task=lambda task_id: SimpleNamespace(definition={"title": "fix: " + credential}),
    )
    message = adapter.commit_message("T-1", "source", (credential,))
    assert "fixture-auth-456789" not in message and message.startswith("fix: ****")


def test_a_cut_never_ends_inside_a_registered_value():
    from agent_dev.domain.content import cut

    credential = json.dumps({"client_secret": "fixture-auth-456789", "client_id": "x" * 40})
    text = "a" * 10 + credential + "b" * 10
    assert cut(text, 30, (credential,)) == "a" * 10 + "****"
    assert cut(text, 5, (credential,)) == "aaaaa" and cut("short", 30, (credential,)) == "short"
    escaped = "a" * 10 + json.dumps({"note": credential}) + "b"
    assert "fixture-auth" not in cut(escaped, 40, (credential,))


def test_decided_notes_are_shortened_never_inside_a_registered_value():
    from agent_dev.domain import review_scorecard

    credential = json.dumps({"client_secret": "fixture-auth-456789", "client_id": "x" * 40})
    note = "x" * 240 + credential
    entries = review_scorecard.notebook(
        [{"title": "t" * 150 + credential, "state": "rebutted", "note": note, "about": "a" * 100 + credential, "group": "g"}],
        secrets=(credential,),
    )
    assert "fixture-auth" not in json.dumps(entries, ensure_ascii=False)
    assert entries[0]["reason"] == "x" * 240 + "****"


def test_drift_and_studio_pass_the_boundary_list_to_the_notebook(tmp_path, monkeypatch):
    from test_drift import handed_off_task
    from test_project_journey import workspace as journey_workspace

    from agent_dev.adapters import drift_check
    from agent_dev.application import studio
    from agent_dev.domain import review_scorecard

    passed = []
    real = review_scorecard.notebook
    monkeypatch.setattr(review_scorecard, "notebook", lambda *a, **k: passed.append(k.get("secrets")) or real(*a, **k))
    root, repo, task_id = handed_off_task(journey_workspace.__wrapped__(tmp_path))
    monkeypatch.setattr(drift_check, "reviewer", lambda config_root, developer, trust=None: ("claude_cli", "m", {}))
    monkeypatch.setattr("agent_dev.adapters.secrets.boundary", lambda *a, **k: ("boundary-value-123",))
    drift_check.start(root, repo.db, task_id, generator=lambda *a: {"findings": []}, wait=True)
    assert passed == [("boundary-value-123",)]
    assert "secrets=secrets" in __import__("inspect").getsource(studio.Studio.review_input)


def test_an_ai_commit_message_is_masked_before_it_is_normalized(tmp_path):
    from agent_dev.adapters.publishing import PublishAdapter

    credential = '{\r\n  "client_secret": "fixture-auth-456789"\r\n}'
    output = tmp_path / "out.md"
    control = {"handoff_status": "pass", "commit_message": "feat: add login\r\n\r\nuses " + credential}
    output.write_text("```json\n" + json.dumps(control) + "\n```", encoding="utf-8")
    adapter = PublishAdapter.__new__(PublishAdapter)
    adapter.runtime = SimpleNamespace(artifacts=SimpleNamespace(root=tmp_path))
    adapter.store = SimpleNamespace(
        snapshot=lambda task_id: {"resolved": {}},
        db=SimpleNamespace(rows=lambda *a: [{"path": "out.md", "phase_id": "developer"}]),
        task=lambda task_id: SimpleNamespace(definition={"title": "Example task"}),
    )
    message = adapter.commit_message("T-1", "source", (credential,))
    assert "fixture-auth-456789" not in message and message == "Example task\n\nDevRoster-Task: T-1"


def test_stored_content_masking_never_cuts_a_longer_escaped_value():
    from agent_dev.domain.content import redact

    short, url = "app_admin", "postgres://app_admin:S3cretPw9@db:5432/main"
    item = {"id": "K1", "title": "DB", "check": 'config.json: {"db":"' + url.replace("/", "\\/") + '"}'}
    prompt = json.dumps({"wiki_verified_data": redact([item], (short, url))}, ensure_ascii=False)
    assert "S3cretPw9" not in outbound_text(prompt, (short, url))
    quoted = json.dumps({"user": "fixture-user-01", "password": "pw-fixture-99"})
    stored = redact("note: " + json.dumps(quoted), ("fixture-user-01", quoted))
    assert "pw-fixture-99" not in stored


def test_a_lone_surrogate_escape_stays_an_escape_after_masking():
    from agent_dev.domain.content import canonical, redact

    text = r'{"k": "\ud800 SECRETVALUE1"}'
    for masked in (redact(text, ("SECRETVALUE1",)), outbound_text(text, ("SECRETVALUE1",))):
        assert "SECRETVALUE1" not in masked and masked == r'{"k": "\ud800 ****"}'
        canonical(masked).encode("utf-8")  # no UnicodeEncodeError


@pytest.mark.parametrize(
    "spell",
    [
        lambda s: s.replace("/", "\\/"),
        lambda s: s.replace("p", "\\u0070"),
        lambda s: s.replace("@", "\\u0040").replace("/", "\\/"),
    ],
)
def test_a_value_written_with_json_escapes_outside_quotes_is_masked(spell):
    from agent_dev.domain.content import redact

    secret = "postgres://user:pw-fixture-9@db/main"
    text = "fix: connect with " + spell(secret) + " now"
    assert holds_value(text, (secret,))
    for masked in (outbound_text(text, (secret,)), redact(text, (secret,))):
        assert masked == "fix: connect with **** now"


def test_a_non_bmp_value_written_as_a_surrogate_pair_escape_is_masked():
    secret = "key-😀-fixture-1"
    text = "note " + json.dumps(secret)[1:-1] + " end"  # \ud83d\ude00 as escapes
    assert outbound_text(text, (secret,)) == "note **** end"


def test_a_retry_does_not_push_an_earlier_commit_holding_a_value_registered_since(tmp_path, monkeypatch):
    import subprocess
    from pathlib import Path

    from test_workflow_runtime import Runner, git, trust_git_settings
    from test_workflow_runtime import runtime as runtime_fixture

    from agent_dev.adapters.publishing import PublishAdapter

    runtime = runtime_fixture.__wrapped__(tmp_path)
    profile = json.loads(runtime.store.db.rows("SELECT content_json FROM project_profile_versions")[0]["content_json"])
    profile["repositories"]["source"]["required_ci_checks"] = ["unit"]  # GitHub completion: pushes
    profile["repositories"]["source"]["github_repository"] = "github.com/o/r"  # T-161: a local remote
    runtime.store.revise_profile("P", profile, 0)
    runtime.store.create_plan("P", "PUBLISH", "D", 1, [{"id": "PUB", "title": "Publish login-fixture-77"}])
    runtime.store.approve("plan", "PUBLISH", 1, "user")
    runtime.store.create_snapshot("PUB", runtime.resolve_snapshot("PUB"))
    assert runtime.execute("PUB", "pub-run", runner=Runner())["state"] == "verifying"
    assert runtime.execute("PUB", "pub-verify", verify=True)["passed"]
    binding = runtime.store.snapshot("PUB")["resolved"]["repositories"]["source"]
    (runtime.root / "config/runtime.json").write_text(
        json.dumps({"orchestrator_v2": {"execute": True, "publish": True}}), encoding="utf-8"
    )
    publishing = PublishAdapter(runtime, external=lambda arguments: "[]")
    git(Path(binding["path"]), "remote", "add", "origin", str(tmp_path / "missing.git"))
    trust_git_settings(binding["path"])
    with pytest.raises(Exception):  # noqa: B017 -- the remote is missing: committed, the push fails
        publishing.publish("PUB", "source", "publish-1")
    assert "login-fixture-77" in git(Path(binding["worktree"]), "log", "-1", "--format=%B")
    bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", "-q", str(bare)], check=True)
    git(Path(binding["path"]), "remote", "set-url", "origin", str(bare))
    trust_git_settings(binding["path"])
    monkeypatch.setattr("agent_dev.adapters.secrets.boundary", lambda *a, **k: ("login-fixture-77",))
    with pytest.raises(DomainError) as error:
        publishing.publish("PUB", "source", "publish-2")
    assert "커밋 메시지에 비밀값" in str(error.value)
    assert git(bare, "branch", "--list") == ""  # nothing pushed


def test_a_branch_or_module_name_holding_a_secret_stops_publishing_before_github(tmp_path, monkeypatch):
    from pathlib import Path

    from test_workflow_runtime import Runner, git, trust_git_settings
    from test_workflow_runtime import runtime as runtime_fixture

    from agent_dev.adapters.publishing import PublishAdapter

    runtime = runtime_fixture.__wrapped__(tmp_path)
    profile = json.loads(runtime.store.db.rows("SELECT content_json FROM project_profile_versions")[0]["content_json"])
    profile["repositories"]["source"]["required_ci_checks"] = ["unit"]
    runtime.store.revise_profile("P", profile, 0)
    runtime.store.create_plan("P", "PUBLISH", "D", 1, [{"id": "PUB", "title": "Publish"}])
    runtime.store.approve("plan", "PUBLISH", 1, "user")
    runtime.store.create_snapshot("PUB", runtime.resolve_snapshot("PUB"))
    assert runtime.execute("PUB", "pub-run", runner=Runner())["state"] == "verifying"
    assert runtime.execute("PUB", "pub-verify", verify=True)["passed"]
    binding = runtime.store.snapshot("PUB")["resolved"]["repositories"]["source"]
    git(Path(binding["path"]), "remote", "add", "origin", str(tmp_path / "remote.git"))
    trust_git_settings(binding["path"])
    (runtime.root / "config/runtime.json").write_text(
        json.dumps({"orchestrator_v2": {"execute": True, "publish": True}}), encoding="utf-8"
    )
    called = []
    publishing = PublishAdapter(runtime, external=lambda arguments: called.append(arguments) or "[]")
    secret = binding["branch"].rsplit("/", 1)[-1]  # a part of the stored branch name, registered later
    monkeypatch.setattr("agent_dev.adapters.secrets.boundary", lambda *a, **k: (secret,))
    with pytest.raises(DomainError) as error:
        publishing.publish("PUB", "source", "publish-1")
    assert "브랜치·모듈 이름" in str(error.value) and called == []


def test_unpushed_ancestors_and_default_names_are_checked_before_github(tmp_path, monkeypatch):
    from pathlib import Path

    from test_workflow_runtime import Runner, git, trust_git_settings
    from test_workflow_runtime import runtime as runtime_fixture

    from agent_dev.adapters.publishing import PublishAdapter

    runtime = runtime_fixture.__wrapped__(tmp_path)
    profile = json.loads(runtime.store.db.rows("SELECT content_json FROM project_profile_versions")[0]["content_json"])
    profile["repositories"]["source"]["required_ci_checks"] = ["unit"]
    runtime.store.revise_profile("P", profile, 0)
    runtime.store.create_plan("P", "PUBLISH", "D", 1, [{"id": "PUB", "title": "Publish"}])
    runtime.store.approve("plan", "PUBLISH", 1, "user")
    runtime.store.create_snapshot("PUB", runtime.resolve_snapshot("PUB"))
    assert runtime.execute("PUB", "pub-run", runner=Runner())["state"] == "verifying"
    assert runtime.execute("PUB", "pub-verify", verify=True)["passed"]
    binding = runtime.store.snapshot("PUB")["resolved"]["repositories"]["source"]
    git(Path(binding["path"]), "remote", "add", "origin", str(tmp_path / "remote.git"))
    trust_git_settings(binding["path"])
    (runtime.root / "config/runtime.json").write_text(
        json.dumps({"orchestrator_v2": {"execute": True, "publish": True}}), encoding="utf-8"
    )
    called = []
    publishing = PublishAdapter(runtime, external=lambda arguments: called.append(arguments) or "[]")
    # The base commit's own message ("base", made before the task) was never pushed.
    monkeypatch.setattr("agent_dev.adapters.secrets.boundary", lambda *a, **k: ("base",))
    with pytest.raises(DomainError) as error:
        publishing.publish("PUB", "source", "publish-1")
    assert "커밋 메시지에 비밀값" in str(error.value) and called == []
    # A base branch left to its default ("main") is checked as it is sent.
    assert "default_branch" not in binding
    monkeypatch.setattr("agent_dev.adapters.secrets.boundary", lambda *a, **k: ("main",))
    with pytest.raises(DomainError) as error:
        publishing.publish("PUB", "source", "publish-2")
    assert "브랜치·모듈 이름" in str(error.value) and called == []


def test_unpushed_commits_are_read_from_the_push_url_itself(tmp_path):
    import subprocess

    from test_workflow_runtime import git

    from agent_dev.adapters.publishing import _unpushed_messages

    repo, fetched, pushed = tmp_path / "repo", tmp_path / "fetched.git", tmp_path / "pushed.git"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "T")
    git(repo, "config", "user.email", "t@example.test")
    git(repo, "commit", "-q", "--allow-empty", "-m", "old note login-fixture-77")
    for bare in (fetched, pushed):
        subprocess.run(["git", "init", "--bare", "-q", str(bare)], check=True)
    git(repo, "remote", "add", "origin", str(fetched))
    git(repo, "push", "-q", "origin", "HEAD:refs/heads/main")
    git(repo, "fetch", "-q", "origin")  # origin/main is tracked locally ...
    git(repo, "remote", "set-url", "--push", "origin", str(pushed))  # ... but pushes go elsewhere
    git(repo, "commit", "-q", "--allow-empty", "-m", "new work")
    messages = _unpushed_messages(repo, "origin")
    assert "login-fixture-77" in messages and "new work" in messages
    git(repo, "push", "-q", "origin", "HEAD:refs/heads/main")
    assert _unpushed_messages(repo, "origin").strip() == ""


def test_a_secret_stored_as_a_json_number_is_found_and_masked():
    from agent_dev.adapters.studio_generation import OutboundRefused  # noqa: F401  (refusal uses holds_value)

    assert holds_value({"requirements": [{"pin": 918273645}]}, ("918273645",))
    assert outbound_strings({"pin": 918273645, "n": 3}, ("918273645",)) == {"pin": "****", "n": 3}
    assert not holds_value({"flag": True}, ("True",))  # booleans are not numbers here


def test_a_carriage_return_inside_an_earlier_commit_message_is_kept_for_the_check(tmp_path):
    import subprocess

    from test_workflow_runtime import git

    from agent_dev.adapters.publishing import _unpushed_messages

    repo, bare = tmp_path / "repo", tmp_path / "remote.git"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "T")
    git(repo, "config", "user.email", "t@example.test")
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "--allow-empty", "-m", "uses login-fixture\r77"], check=True)
    subprocess.run(["git", "init", "--bare", "-q", str(bare)], check=True)
    git(repo, "remote", "add", "origin", str(bare))
    assert holds_value(_unpushed_messages(repo, "origin"), ("login-fixture\r77",))


def test_every_push_url_and_any_log_encoding_are_checked(tmp_path):
    import subprocess

    from test_workflow_runtime import git

    from agent_dev.adapters.publishing import _unpushed_messages

    repo, first, second = tmp_path / "repo", tmp_path / "first.git", tmp_path / "second.git"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "config", "user.name", "T")
    git(repo, "config", "user.email", "t@example.test")
    git(repo, "commit", "-q", "--allow-empty", "-m", "접속 비밀값-77")
    for bare in (first, second):
        subprocess.run(["git", "init", "--bare", "-q", str(bare)], check=True)
    git(repo, "remote", "add", "origin", str(first))
    git(repo, "remote", "set-url", "--add", "--push", "origin", str(first))
    git(repo, "remote", "set-url", "--add", "--push", "origin", str(second))
    git(repo, "push", "-q", str(first), "HEAD:refs/heads/main")  # only the first target has it
    git(repo, "config", "i18n.logOutputEncoding", "cp949")
    assert holds_value(_unpushed_messages(repo, "origin"), ("비밀값-77",))
