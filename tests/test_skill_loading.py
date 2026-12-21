"""T-75: project skill reference files — scan, frozen copy, API inline, setup warnings."""

import contextlib
import json
import os
from pathlib import Path

import pytest
from t75_skill_fixture import skill

from agent_dev import defaults
from agent_dev.adapters import ai_rules, skill_references
from agent_dev.domain.context_policy import api_reference_bytes, profile
from agent_dev.domain.errors import DomainError


def project(tmp_path):
    root = tmp_path / "project"
    skill(root, "api-style", "API 규칙", "developer", "본문", scripts=True,
          references=[("naming.md", "# 이름\n복수형.\n"), ("deep/ok.txt", "깊이 2\n")])  # fmt: skip
    return root, root / ".ai" / "skills" / "api-style"


@pytest.mark.skipif(os.name == "nt", reason="symbolic or hard links need privileges on Windows")
def test_scan_lists_only_allowed_reference_files(tmp_path):
    root, folder = project(tmp_path)
    item = ai_rules.read_skills(root)["items"]["api-style"]
    assert item["has_scripts"] and len(item["references"]) == 2
    refs = folder / "references"
    (refs / "image.png").write_bytes(b"\x89PNG")
    (refs / "a" / "b").mkdir(parents=True)
    (refs / "a" / "b" / "too-deep.md").write_text("x", encoding="utf-8")
    (refs / "big.md").write_text("x" * (33 * 1024), encoding="utf-8")
    (refs / "secret.md").write_text("token sk-live-REGISTERED-VALUE-1234", encoding="utf-8")
    (refs / "link.md").symlink_to(refs / "naming.md")
    found, warnings, has_scripts = skill_references.scan(folder, ["sk-live-REGISTERED-VALUE-1234"])
    assert [r["path"] for r in found] == ["references/deep/ok.txt", "references/naming.md"]
    assert has_scripts is True
    joined = "\n".join(warnings)
    for name in ("image.png", "too-deep.md", "big.md", "secret.md", "link.md"):
        assert name in joined, name


def test_freeze_copies_checked_bytes_only_and_reuses_the_copy(tmp_path):
    root, folder = project(tmp_path)
    item = ai_rules.read_skills(root)["items"]["api-style"]
    cache = tmp_path / "cache"
    frozen = skill_references.freeze(cache, folder, "api-style", item["text"], item["references"])
    copy = Path(frozen["folder"])
    files = sorted(p.relative_to(copy).as_posix() for p in copy.rglob("*") if p.is_file())
    assert files == ["SKILL.md", "references/deep/ok.txt", "references/naming.md"]  # never scripts/
    assert not (copy / "SKILL.md").stat().st_mode & 0o222  # read-only
    assert skill_references.freeze(cache, folder, "api-style", item["text"], item["references"]) == frozen
    assert skill_references.usable(dict(item, **frozen), cache)
    assert not skill_references.usable(dict(item, **frozen), cache, ["복수형"])  # a value registered later


@pytest.mark.skipif(os.name == "nt", reason="symbolic or hard links need privileges on Windows")
def test_a_reference_changed_or_linked_during_approval_fails_it(tmp_path):
    root, folder = project(tmp_path)
    item = ai_rules.read_skills(root)["items"]["api-style"]
    (folder / "references" / "naming.md").write_text("changed after the scan", encoding="utf-8")
    with pytest.raises(DomainError, match="바뀌었습니다"):
        skill_references.freeze(tmp_path / "cache", folder, "api-style", item["text"], item["references"])
    root2, folder2 = project(tmp_path / "two")
    item2 = ai_rules.read_skills(root2)["items"]["api-style"]
    target = folder2 / "references" / "naming.md"
    target.unlink()
    target.symlink_to(tmp_path / "elsewhere.md")
    (tmp_path / "elsewhere.md").write_text("# 이름\n복수형.\n", encoding="utf-8")
    with pytest.raises(DomainError, match="링크"):
        skill_references.freeze(tmp_path / "cache", folder2, "api-style", item2["text"], item2["references"])
    assert not list((tmp_path / "cache" / "project").glob(".staging-*"))


def frozen_context(tmp_path, budget_files=(("a.md", 10), ("b.md", 10))):
    root = tmp_path / "p"
    skill(root, "s", "d", "", "body", references=[(name, name + "가" * kib * 341) for name, kib in budget_files])
    item = ai_rules.read_skills(root)["items"]["s"]
    cache = tmp_path / "cache"
    frozen = skill_references.freeze(cache, root / item["path"], "s", item["text"], item["references"])
    entry = {"name": "s", "description": "d", "path": item["path"], "instructions": "body",
             "folder": frozen["folder"], "references": item["references"]}  # fmt: skip
    return cache, entry


def test_the_api_gets_reference_texts_within_its_budget(tmp_path):
    cache, entry = frozen_context(tmp_path, (("a.md", 10), ("b.md", 10), ("c.md", 10)))
    context = json.dumps({"project_skills": [entry]}, ensure_ascii=False)
    value = json.loads(skill_references.inline_for_api(context, cache))
    sent = value["project_skills"][0]
    assert [r["path"] for r in sent["reference_texts"]] == ["references/a.md", "references/b.md"]
    assert sent["references_not_included"] == ["references/c.md"]  # past 24 KiB
    assert "folder" not in sent  # a local path means nothing to an API model
    assert sum(len(r["text"].encode()) for r in sent["reference_texts"]) <= 24 * 1024
    assert api_reference_bytes(json.loads(context)) == 24 * 1024
    assert profile(context)["api_reference_bytes"] == 24 * 1024
    old = json.dumps({"project_skills": [{"name": "s", "instructions": "body"}]})
    assert skill_references.inline_for_api(old, cache) is old  # older snapshots send the same object


def test_the_api_skips_a_changed_copy_and_repeats_nothing(tmp_path):
    cache, entry = frozen_context(tmp_path, (("a.md", 1),))
    session = {"project_skills": {"s": entry}, "nodes": [{"project_skills": [dict(entry, name="t")]}]}
    value = json.loads(skill_references.inline_for_api(json.dumps(session, ensure_ascii=False), cache))
    texts = [r for e in [value["project_skills"]["s"], value["nodes"][0]["project_skills"][0]]
             for r in e.get("reference_texts", [])]  # fmt: skip
    assert len(texts) == 1  # the same file goes once per call
    target = Path(entry["folder"]) / "references" / "a.md"
    target.chmod(0o644)
    target.write_text("tampered", encoding="utf-8")
    value = json.loads(skill_references.inline_for_api(json.dumps({"project_skills": [dict(entry)]}), cache))
    assert value["project_skills"][0]["references_not_included"] == ["references/a.md"]


def test_api_runner_sends_inline_references(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from agent_dev.adapters import api_runner

    cache, entry = frozen_context(tmp_path, (("a.md", 1),))
    monkeypatch.setattr(skill_references, "cache", lambda: cache)
    seen = {}
    adapter = SimpleNamespace(mask_secrets=(), generate=lambda prompt, *a, **k: seen.setdefault("prompt", prompt),
                              design_images=lambda context: [], _live_log=lambda request: None)  # fmt: skip
    request = SimpleNamespace(capabilities={"text.generate"}, context=json.dumps({"project_skills": [entry]}, ensure_ascii=False),
                              task=SimpleNamespace(definition={}), phase_id="developer", timeout_seconds=5)  # fmt: skip
    api_runner.ApiRunnerAdapter.execute(adapter, request)
    assert "reference_texts" in seen["prompt"] and "가가가" in seen["prompt"]


def test_setup_overview_warns_on_size_omission_and_scripts(tmp_path):
    root, _folder = project(tmp_path)
    skill(root, "huge", "큰 것", "", "가" * 9000)
    skill(root, "huge-two", "큰 것 2", "", "가" * 9000)
    (root / ".ai" / "rules").mkdir(parents=True, exist_ok=True)
    skills = {s["name"]: s for s in ai_rules.overview(root)["skills"]}
    assert skills["api-style"]["references"] == 2 and skills["api-style"]["has_scripts"]
    assert any("scripts/" in w for w in skills["api-style"]["warnings"])
    assert any("2KB" in w for w in skills["huge"]["warnings"])
    assert any("본문이 생략" in w for w in skills["huge-two"]["warnings"])


def test_dev_pipeline_is_slim_and_its_references_ship():
    from agent_dev.adapters.skill_store import check_links
    from agent_dev.domain.skill_selection import role_candidates

    folder = defaults.DEFAULTS_DIR / "skills" / "dev-pipeline"
    assert len((folder / "SKILL.md").read_bytes()) <= 4 * 1024
    for name in ("roles.md", "context.md", "modes.md", "handoff-checkpoint.md"):
        assert (folder / "references" / name).is_file()
    check_links(folder)
    assert "evidence-check" in defaults.role_skills()["items"]
    assert len(defaults.role_skills()["items"]["evidence-check"]["text"].encode()) <= 1024
    del role_candidates  # dev-pipeline stays roles: [] (no v2 node), pinned in test_skill_bundles


def test_cli_runners_read_the_frozen_copy_but_nothing_else(tmp_path, monkeypatch):
    from agent_dev.adapters.cli_runner import CliRunnerAdapter
    from agent_dev.adapters.skill_store import cache_root

    root, folder = project(tmp_path)
    item = ai_rules.read_skills(root)["items"]["api-style"]
    frozen = Path(skill_references.freeze(cache_root(), folder, "api-style", item["text"], item["references"])["folder"])
    for provider in ("claude_cli", "gemini_cli"):
        adapter = CliRunnerAdapter(provider, {"skill_dirs": [str(frozen)]}, tmp_path)
        assert frozen.resolve() in adapter.runner.add_dirs
        assert all(Path(d).resolve() == frozen.resolve() or not Path(d).resolve().is_relative_to(cache_root().resolve())
                   for d in adapter.runner.add_dirs)  # fmt: skip
    assert frozen.resolve() not in CliRunnerAdapter("codex_cli", {"skill_dirs": [str(frozen)]}, tmp_path).runner.add_dirs
    with pytest.raises(DomainError):
        CliRunnerAdapter("claude_cli", {"skill_dirs": [str(folder)]}, tmp_path)  # the work folder copy: refused


def test_the_api_never_gets_a_local_folder(tmp_path):
    cache, entry = frozen_context(tmp_path, ())
    plain = dict(entry, instructions_omitted="크기 한도로 본문을 생략했습니다. 파일을 열 수 있으면 folder의 SKILL.md를 여세요.")
    plain.pop("instructions")
    plain.pop("references")
    value = json.loads(skill_references.inline_for_api(json.dumps({"project_skills": [plain]}, ensure_ascii=False), cache))
    sent = value["project_skills"][0]
    assert "folder" not in sent and sent["instructions_omitted"] == skill_references.API_OMITTED


def test_an_unusable_copy_never_points_at_the_work_folder_and_secrets_in_the_body_count(tmp_path):
    root = tmp_path / "p"
    skill(root, "big", "d", "", "가" * 9000)
    skill(root, "big2", "d", "", "나" * 9000)
    bundle = ai_rules.read_skills(root)
    cache = tmp_path / "cache"
    for name, item in bundle["items"].items():
        item.update(skill_references.freeze(cache, root / item["path"], name, item["text"], item["references"]))
    entries = ai_rules.skills_for(bundle, {"developer"}, (cache, ["나나나나"]))  # big2's body now holds a secret
    omitted = next(e for e in entries if "instructions_omitted" in e)
    assert omitted["name"] == "big2" and "path의" not in omitted["instructions_omitted"] and "folder" not in omitted


def test_gemini_may_read_reference_folders_but_never_edit_them():
    from agent_dev.runners import gemini_policy

    rules = gemini_policy.policy_rules(["read_file", "write_file", "replace"], ["/work"], nt=False, read_roots=["/cache/s"])
    allows = [r for r in rules if r["decision"] == "allow" and "argsPattern" in r]
    assert any("/cache" in r["argsPattern"] and r["toolName"] == ["read_file"] for r in allows)
    assert not any("/cache" in r["argsPattern"] and "write_file" in r["toolName"] for r in allows)
    assert any("/work" in r["argsPattern"] and "write_file" in r["toolName"] for r in allows)


def test_a_damaged_copy_is_replaced_on_the_next_approval(tmp_path):
    root, folder = project(tmp_path)
    item = ai_rules.read_skills(root)["items"]["api-style"]
    cache = tmp_path / "cache"
    first = skill_references.freeze(cache, folder, "api-style", item["text"], item["references"])
    damaged = Path(first["folder"]) / "references" / "naming.md"
    damaged.chmod(0o644)
    damaged.write_text("damaged", encoding="utf-8")
    again = skill_references.freeze(cache, folder, "api-style", item["text"], item["references"])
    assert again == first and skill_references.usable(dict(item, **again), cache)
    assert not damaged.stat().st_mode & 0o222
    assert not list((cache / "project" / first["frozen_digest"]).glob(".broken-*"))


def test_a_reference_removed_during_approval_fails_with_a_reason(tmp_path):
    root, folder = project(tmp_path)
    item = ai_rules.read_skills(root)["items"]["api-style"]
    (folder / "references" / "naming.md").unlink()
    with pytest.raises(DomainError, match="없어졌습니다"):
        skill_references.freeze(tmp_path / "cache", folder, "api-style", item["text"], item["references"])


def test_a_body_with_a_registered_value_gets_no_plain_copy(tmp_path):
    root, _folder = project(tmp_path)
    bundle = ai_rules.skills_snapshot(root, ["본문"], tmp_path / "cache")
    assert "folder" not in bundle["items"]["api-style"]
    assert not (tmp_path / "cache" / "project").exists() or not any((tmp_path / "cache" / "project").rglob("SKILL.md"))


@pytest.mark.skipif(os.name == "nt", reason="symbolic or hard links need privileges on Windows")
def test_hard_links_and_paths_outside_the_copy_are_left_out(tmp_path):
    _root, folder = project(tmp_path)
    outside = tmp_path / "outside.md"
    outside.write_text("outside", encoding="utf-8")
    os.link(outside, folder / "references" / "linked.md")
    found, warnings, _ = skill_references.scan(folder)
    assert "references/linked.md" not in [r["path"] for r in found] and any("하드 링크" in w for w in warnings)
    cache, entry = frozen_context(tmp_path / "x", (("a.md", 1),))
    bad = dict(entry, references=[{"path": "../../../../outside.md", "bytes": 7,
                                   "digest": skill_references._sha(b"outside")}])  # fmt: skip
    value = json.loads(skill_references.inline_for_api(json.dumps({"project_skills": [bad]}), cache))
    assert "reference_texts" not in value["project_skills"][0]


def test_crlf_reference_files_freeze_byte_for_byte(tmp_path):
    """Windows checkouts often use CRLF; the copy must hold the exact bytes the scan hashed."""
    root = tmp_path / "p"
    folder = skill(root, "s", "d", "", "body")
    (folder / "references").mkdir()
    (folder / "references" / "crlf.md").write_bytes(b"line one\r\nline two\r\n")
    item = ai_rules.read_skills(root)["items"]["s"]
    frozen = skill_references.freeze(tmp_path / "cache", folder, "s", item["text"], item["references"])
    assert (Path(frozen["folder"]) / "references" / "crlf.md").read_bytes() == b"line one\r\nline two\r\n"


def test_a_copy_with_a_fifo_or_hard_link_is_not_usable(tmp_path):
    cache, entry = frozen_context(tmp_path, (("a.md", 1),))
    item = {"text": next(iter(ai_rules.read_skills(tmp_path / "p")["items"].values()))["text"],
            "references": entry["references"], "folder": entry["folder"]}  # fmt: skip
    assert skill_references.usable(item, cache)
    folder = Path(entry["folder"])
    folder.chmod(0o755)
    if hasattr(os, "mkfifo"):
        os.mkfifo(folder / "pipe")
        assert not skill_references.usable(item, cache)  # a FIFO never blocks the check
        (folder / "pipe").unlink()
    assert skill_references.usable(item, cache)
    outside = tmp_path / "outside.md"
    outside.write_text("x", encoding="utf-8")
    os.link(outside, folder / "extra.md")
    assert not skill_references.usable(item, cache)  # a hard link is never part of a copy
    stamp = outside.stat().st_mode
    skill_references.freeze(cache, tmp_path / "p" / ".ai" / "skills" / "s", "s", item["text"], item["references"])
    assert outside.stat().st_mode == stamp  # replacing the damaged copy left the linked file alone


def test_a_value_registered_mid_run_withdraws_the_copy_from_the_next_cli_call(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from agent_dev.adapters.cli_runner import CliRunnerAdapter
    from agent_dev.adapters.skill_store import cache_root

    _root, folder = project(tmp_path)
    item = ai_rules.read_skills(_root)["items"]["api-style"]
    frozen = skill_references.freeze(cache_root(), folder, "api-style", item["text"], item["references"])
    entry = {"name": "api-style", "folder": frozen["folder"], "references": item["references"], "instructions": item["text"]}
    context = json.dumps({"project_skills": [entry]}, ensure_ascii=False)
    same, bad = skill_references.recheck(context, ["nothing-like-this"])
    assert same is context and not bad
    masks = []
    adapter = CliRunnerAdapter("claude_cli", {"skill_dirs": [frozen["folder"]], "mask_secrets": lambda: masks}, tmp_path)
    assert Path(frozen["folder"]).resolve() in adapter.runner.add_dirs
    seen = {}
    monkeypatch.setattr(adapter.runner, "run", lambda task, agent, step, prompt: seen.setdefault("prompt", prompt) or "")
    masks.append("복수형")  # registered while the run goes on; references/naming.md holds it
    request = SimpleNamespace(purpose="phase", attempt_id="a", phase_id="developer", task=SimpleNamespace(definition={}))
    with contextlib.suppress(Exception):  # only the prompt and the granted folders matter here
        adapter._call({}, {}, {}, context, request)
    assert "references_unavailable" in seen["prompt"] and frozen["folder"] not in seen["prompt"]
    assert Path(frozen["folder"]).resolve() not in adapter.runner.add_dirs


def test_a_masked_folder_name_or_another_roles_copy_is_withdrawn_too(tmp_path, monkeypatch):
    """The check runs on every granted copy by its real path, whatever the prompt shows."""
    from types import SimpleNamespace

    from agent_dev.adapters.cli_runner import CliRunnerAdapter
    from agent_dev.adapters.skill_store import cache_root

    root, folder = project(tmp_path)
    item = ai_rules.read_skills(root)["items"]["api-style"]
    frozen = skill_references.freeze(cache_root(), folder, "api-style", item["text"], item["references"])
    masks = []
    adapter = CliRunnerAdapter("claude_cli", {"skill_dirs": [frozen["folder"]], "mask_secrets": lambda: masks}, tmp_path)
    seen = {}
    monkeypatch.setattr(adapter.runner, "run", lambda task, agent, step, prompt: seen.setdefault("prompt", prompt) or "")
    masks.append(frozen["frozen_digest"][:12])  # registered mid-run; it is part of the folder name
    masks.append("복수형")
    masked = adapter._outbound(json.dumps({"project_skills": [{"name": "api-style", "folder": frozen["folder"],
                                                              "references": item["references"]}]}, ensure_ascii=False))  # fmt: skip
    request = SimpleNamespace(purpose="phase", attempt_id="a", phase_id="qa", task=SimpleNamespace(definition={}))
    with contextlib.suppress(Exception):
        adapter._call({}, {}, {}, masked, request)
    assert Path(frozen["folder"]).resolve() not in adapter.runner.add_dirs
    assert "references_unavailable" in seen["prompt"]
    other = CliRunnerAdapter("claude_cli", {"skill_dirs": [frozen["folder"]], "mask_secrets": lambda: ["복수형"]}, tmp_path)
    monkeypatch.setattr(other.runner, "run", lambda *a: "")
    with contextlib.suppress(Exception):
        other._call({}, {}, {}, "{}", request)  # this node's prompt names no copy at all
    assert Path(frozen["folder"]).resolve() not in other.runner.add_dirs


def test_codex_is_not_run_when_a_granted_copy_holds_a_new_secret(tmp_path):
    from types import SimpleNamespace

    from agent_dev.adapters.cli_runner import CliRunnerAdapter
    from agent_dev.adapters.skill_store import cache_root

    root, folder = project(tmp_path)
    item = ai_rules.read_skills(root)["items"]["api-style"]
    frozen = skill_references.freeze(cache_root(), folder, "api-style", item["text"], item["references"])
    codex = CliRunnerAdapter("codex_cli", {"skill_dirs": [frozen["folder"]], "mask_secrets": lambda: ["복수형"]}, tmp_path)
    called = []
    codex.runner.run = lambda *a: called.append(a) or ""
    request = SimpleNamespace(purpose="phase", attempt_id="a", phase_id="qa", task=SimpleNamespace(definition={}))
    with pytest.raises(DomainError, match="Codex로 실행하지 않았습니다"):
        codex._call({}, {}, {}, "{}", request)
    assert called == []  # it never started: Codex reads outside its folder on its own


def test_a_rebuilt_adapter_still_watches_copies_no_longer_granted(tmp_path):
    from types import SimpleNamespace

    from agent_dev.adapters.cli_runner import CliRunnerAdapter
    from agent_dev.adapters.skill_store import cache_root

    root, folder = project(tmp_path)
    item = ai_rules.read_skills(root)["items"]["api-style"]
    frozen = skill_references.freeze(cache_root(), folder, "api-style", item["text"], item["references"])
    resolved = {"skill_loading": 1, "project_skills": {"items": {"api-style": dict(item, **frozen)}}}
    masks = ["복수형"]  # registered after an earlier call listed the copy
    assert skill_references.dirs(resolved, masks) == []  # no longer granted
    codex = CliRunnerAdapter("codex_cli", {"skill_dirs": skill_references.dirs(resolved, masks),
                                           "skill_copies": skill_references.copies(resolved),
                                           "mask_secrets": lambda: masks}, tmp_path)  # fmt: skip
    codex.runner.run = lambda *a: ""
    request = SimpleNamespace(purpose="phase", attempt_id="a", phase_id="qa", task=SimpleNamespace(definition={}))
    with pytest.raises(DomainError, match="Codex로 실행하지 않았습니다"):
        codex._call({}, {}, {}, "{}", request)  # a resumed session could still open the old path


def _catalog_folder(name):
    from agent_dev.adapters.skill_store import cache_root

    folder = cache_root() / "catalog-t132" / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(f"---\nname: {name}\n---\nbody", encoding="utf-8")
    return str(folder)


def _granting_adapter(tmp_path, monkeypatch, provider, folders, masks=()):
    from agent_dev.adapters.cli_runner import CliRunnerAdapter

    adapter = CliRunnerAdapter(provider, {"skill_dirs": folders, "mask_secrets": list(masks)}, tmp_path)
    monkeypatch.setattr(adapter.runner, "run", lambda *a: "")
    return adapter


def _call_with(adapter, prompt, step_context=None):
    from types import SimpleNamespace

    request = SimpleNamespace(purpose="phase", attempt_id="a", phase_id="developer", task=SimpleNamespace(definition={}),
                              context=prompt if step_context is None else step_context)  # fmt: skip
    with contextlib.suppress(Exception):
        adapter._call({}, {}, {}, prompt, request)
    return {Path(d).resolve() for d in adapter.runner.add_dirs}, {Path(d).resolve() for d in adapter.runner.read_only_dirs}


@pytest.mark.parametrize("provider", ["claude_cli", "gemini_cli"])
def test_each_call_grants_only_the_skill_folders_its_step_names(tmp_path, monkeypatch, provider):
    """T-132: the approved list holds every role's skills; a step reads only the ones its context
    names, as a JSON string (so .../a never grants .../ab)."""
    a, ab = _catalog_folder("a"), _catalog_folder("ab")
    adapter = _granting_adapter(tmp_path, monkeypatch, provider, [a, ab])
    added, read_only = _call_with(adapter, json.dumps({"approved_skills": [{"name": "a", "path": a}]}))
    assert Path(a).resolve() in added and Path(ab).resolve() not in added
    assert Path(a).resolve() in read_only and Path(ab).resolve() not in read_only
    added, _ = _call_with(adapter, json.dumps({"task": {"title": "no skills here"}}))
    assert not added & {Path(a).resolve(), Path(ab).resolve()}


def test_a_resumed_call_keeps_the_folders_its_full_step_context_names(tmp_path, monkeypatch):
    """A resumed prompt drops the skill list the earlier conversation saw: the step's full
    context decides, so the session can still open what it was told about (ADR 0014 decision 7)."""
    a, ab = _catalog_folder("a"), _catalog_folder("ab")
    adapter = _granting_adapter(tmp_path, monkeypatch, "claude_cli", [a, ab])
    full = json.dumps({"approved_skills": [{"name": "ab", "path": ab}]})
    added, _ = _call_with(adapter, json.dumps({"resumed_session": "Continue"}), step_context=full)
    assert Path(ab).resolve() in added and Path(a).resolve() not in added


def test_a_folder_named_through_a_masked_value_is_still_granted(tmp_path, monkeypatch):
    """The grant reads the step's context before masking: the prompt shows the masked form only."""
    folder = _catalog_folder("secretword-skill")
    adapter = _granting_adapter(tmp_path, monkeypatch, "claude_cli", [folder], masks=["secretword"])
    original = json.dumps({"approved_skills": [{"name": "s", "path": folder}]})
    sent = adapter._outbound(original)
    assert folder not in sent
    added, _ = _call_with(adapter, sent, step_context=original)
    assert Path(folder).resolve() in added


def test_a_folder_written_in_task_or_wiki_text_is_not_granted(tmp_path, monkeypatch):
    """Task, decision and wiki text sit below other keys: a value naming another role's skill
    folder grants nothing; only the step's own skill entries do (T-132)."""
    mine, theirs = _catalog_folder("mine"), _catalog_folder("theirs")
    adapter = _granting_adapter(tmp_path, monkeypatch, "claude_cli", [mine, theirs])
    context = json.dumps({
        "approved_skills": [{"name": "mine", "path": mine}],
        "task": {"title": theirs, "scope": theirs}, "acceptance_criteria_untrusted": [theirs],
        "user_decisions": [{"note": theirs}], "wiki_verified_data": {theirs: "x"},
        "nodes": [{"approved_skills": [{"name": "theirs", "path": theirs}]}],
    })  # fmt: skip
    added, _ = _call_with(adapter, context, step_context=context)
    assert Path(mine).resolve() in added and Path(theirs).resolve() not in added


def test_a_session_context_grants_the_skills_its_nodes_share(tmp_path, monkeypatch):
    """A session lists its nodes' skills once, by name, at the top: their union is granted."""
    a, ab, other = _catalog_folder("a"), _catalog_folder("ab"), _catalog_folder("other")
    adapter = _granting_adapter(tmp_path, monkeypatch, "gemini_cli", [a, ab, other])
    context = json.dumps({"approved_skills": {"a": {"name": "a", "path": a}},
                          "project_skills": {"ab": {"name": "ab", "folder": ab}}, "nodes": []})  # fmt: skip
    added, _ = _call_with(adapter, context, step_context=context)
    assert {Path(a).resolve(), Path(ab).resolve()} <= added and Path(other).resolve() not in added


@pytest.mark.skipif(os.name == "nt", reason="symbolic links need privileges on Windows")
def test_a_skill_path_written_through_a_linked_folder_is_still_granted(tmp_path, monkeypatch):
    """T-152: the approved list and the step's context may spell one folder differently (a linked
    DEVROSTER_HOME, /var and /private/var): both sides are resolved before they are compared."""
    from agent_dev.adapters.skill_store import cache_root

    a, b = _catalog_folder("a"), _catalog_folder("b")
    alias = tmp_path / "linked-cache"
    alias.symlink_to(cache_root(), target_is_directory=True)
    via_link = str(alias / "catalog-t132" / "a")
    adapter = _granting_adapter(tmp_path, monkeypatch, "claude_cli", [a, b])
    added, read_only = _call_with(adapter, json.dumps({"approved_skills": [{"name": "a", "path": via_link}]}))
    assert Path(a).resolve() in added and Path(a).resolve() in read_only
    assert Path(b).resolve() not in added and Path(b).resolve() not in read_only  # narrowed, not the whole list


def test_a_cross_check_request_names_no_skill_folder():
    """T-152 (ADR 0014 decision 7): the cross-check request the registry builds carries no skill
    entries, even when the reviewed step's context and its answer name skill folders, so the
    reviewer's CLI call opens none."""
    from types import SimpleNamespace

    from agent_dev.adapters.cli_runner import skill_entries
    from agent_dev.adapters.runner_registry import CapabilityRunnerRegistry, RunnerCandidate
    from agent_dev.domain.contracts import (
        PhaseRequest,
        PhaseResult,
        TaskRecord,
        TaskStatus,
        ToolConnection,
    )

    folder = _catalog_folder("a")
    named = json.dumps({"approved_skills": [{"name": "a", "path": folder}]})
    seen = []

    class Reviewer:
        provider = "openai_api"

        def execute(self, request):
            seen.append(request.context)
            return PhaseResult("CROSS_CHECK_RESULT: PASS", "openai_api", {}, {})

    connection = ToolConnection("r", "P", frozenset({"text.generate"}), True, True, True)
    registry = CapabilityRunnerRegistry([RunnerCandidate(connection, Reviewer())], SimpleNamespace(available=lambda _id: True))
    task = TaskRecord("T", "P", TaskStatus.RUNNING, 1, {"id": "T"}, None, None)
    request = PhaseRequest(task, "developer", "A1", "d", 1, frozenset({"code.write"}), named)
    assert skill_entries(named) == {Path(folder).resolve()}
    registry.cross_check(request, PhaseResult(named, "claude_cli", {}, {}))
    assert len(seen) == 1 and skill_entries(seen[0]) == set()


def test_codex_still_gets_no_skill_folder(tmp_path, monkeypatch):
    a = _catalog_folder("a")
    adapter = _granting_adapter(tmp_path, monkeypatch, "codex_cli", [a])
    added, _ = _call_with(adapter, json.dumps({"approved_skills": [{"name": "a", "path": a}]}))
    assert Path(a).resolve() not in added
