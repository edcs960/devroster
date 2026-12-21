"""T-28 4/4: QA side-by-side comparison and approved design images for API runners."""

import base64
import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import browser_timeout

from agent_dev.adapters import api_runner, design_assets, review_designs
from agent_dev.adapters.api_runner import ApiRunnerAdapter
from agent_dev.adapters.workflow_runtime import WorkflowRuntime
from agent_dev.domain.design_reference import DESIGN_COMPARISON_RULE, SCREEN_DESIGN_RULE
from agent_dev.domain.errors import DomainError, ErrorCode
from tests.test_approved_design_delivery import PNG, approval, git, register
from tests.test_multi_ai import api_config, api_server, response  # noqa: F401 - fixture

# Prompt: the comparison checklist goes to QA and reviewer nodes only ----------------------------


@pytest.fixture
def runtime(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    git(source, "init", "-q")
    git(source, "config", "user.name", "Test")
    git(source, "config", "user.email", "test@example.test")
    (source / "source.txt").write_text("base", encoding="utf-8")
    git(source, "add", "--", "source.txt")
    git(source, "commit", "-qm", "base")
    root = tmp_path / "app"
    (root / "config").mkdir(parents=True)
    (root / "config/runtime.json").write_text(json.dumps({"orchestrator_v2": {"execute": True, "publish": False}}), encoding="utf-8")
    return WorkflowRuntime(root), source


def test_qa_and_reviewer_get_the_comparison_checklist(runtime):
    runtime, source = runtime
    record, _frozen = approval(runtime.locations.cache_root)
    register(runtime, source, [record["id"]], phases=("developer", "qa", "reviewer", "developer-backend"))
    for phase in ("qa", "reviewer"):
        context = json.loads(runtime.artifacts.context("T", phase))
        assert context["design_comparison_rule"] == DESIGN_COMPARISON_RULE
        assert context["screen_design_rule"] == SCREEN_DESIGN_RULE
    developer = json.loads(runtime.artifacts.context("T", "developer"))
    assert "design_comparison_rule" not in developer and developer["screen_design_rule"] == SCREEN_DESIGN_RULE
    # Image assets an API runner may attach; the HTML copy is not one of them.
    assert developer["approved_screen_designs_untrusted"][0]["images"] == [record["assets"][0]["name"]]
    backend = json.loads(runtime.artifacts.context("T", "developer-backend"))
    assert "design_comparison_rule" not in backend


def test_without_approved_designs_qa_gets_no_checklist(runtime):
    runtime, source = runtime
    register(runtime, source, phases=("qa",))
    context = json.loads(runtime.artifacts.context("T", "qa"))
    assert "design_comparison_rule" not in context and "approved_screen_designs_untrusted" not in context


def test_api_runners_of_a_run_with_designs_read_the_verified_cache(runtime, monkeypatch):
    runtime, source = runtime
    cache = runtime.locations.cache_root
    record, _frozen = approval(cache)
    register(runtime, source, [record["id"]], phases=("qa",))
    made = []

    class Capture(ApiRunnerAdapter):
        def __init__(self, provider, config):
            super().__init__(provider, config)  # the real settings check: no unknown key
            made.append(self)

    monkeypatch.setattr(api_runner, "ApiRunnerAdapter", Capture)  # imported when runners are made
    snapshot = runtime.store.snapshot("T")
    snapshot["resolved"]["runners"] = [
        {"id": "api", "provider": "anthropic_api", "enabled": True, "authenticated": True, "config": {"model": "fixture"}}
    ]
    monkeypatch.setattr(runtime.store, "snapshot", lambda _task: snapshot)
    runtime.runners("T")
    assert made and made[0]._design_cache == str(cache)
    assert "design_cache_root" not in made[0].config


# API runner: images attached from the verified cache ---------------------------------------------


def context(names, key="a" * 64, nodes=False):
    item = {"id": key, "images": names, "files": {"screenshot": ["/elsewhere/" + n for n in names]}}
    payload = {"rule": "x", "approved_screen_designs_untrusted": [item]}
    if nodes:
        payload = {"rule": "x", "nodes": [{"phase_id": "qa", "approved_screen_designs_untrusted": [item]}]}
    return json.dumps(payload, ensure_ascii=False)


def request(text):
    return SimpleNamespace(
        capabilities={"text.generate"},
        context=text,
        task=SimpleNamespace(definition={"title": "검토"}),
        phase_id="qa",
        timeout_seconds=30,
    )


def runner(provider, url, cache):
    return ApiRunnerAdapter(provider, dict(api_config(provider, url), design_cache_root=str(cache)))


def test_three_providers_attach_the_images_after_the_prompt(api_server, tmp_path):  # noqa: F811
    shot = design_assets.save(tmp_path, PNG, "screenshot")["name"]
    text = context([shot])
    encoded = base64.b64encode(PNG).decode()
    for provider in ("anthropic_api", "openai_api", "gemini_api"):
        api_server.payload = response(provider)
        runner(provider, api_server.url, tmp_path).execute(request(text))
    anthropic, openai, gemini = (call[2] for call in api_server.calls[-3:])
    blocks = anthropic["messages"][0]["content"]
    assert blocks[0] == {"type": "text", "text": text} and "첨부 이미지 1: " + "a" * 64 + " / " + shot in blocks[1]["text"]
    assert blocks[2] == {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": encoded}}
    content = openai["input"][0]["content"]
    assert openai["input"][0]["role"] == "user" and content[0] == {"type": "input_text", "text": text}
    assert content[1]["type"] == "input_text" and content[2] == {"type": "input_image", "image_url": "data:image/png;base64," + encoded}
    parts = gemini["contents"][0]["parts"]
    assert parts[0] == {"text": text} and parts[2] == {"inlineData": {"mimeType": "image/png", "data": encoded}}


def test_anthropic_keeps_its_cache_marker_before_the_images(api_server, tmp_path):  # noqa: F811
    from agent_dev.domain.prompt_cache import CALL_SECTION

    shot = design_assets.save(tmp_path, PNG, "screenshot")["name"]
    api_server.payload = response("anthropic_api")
    adapter = runner("anthropic_api", api_server.url, tmp_path)
    images = adapter.design_images(context([shot]))
    adapter.generate("규칙" + CALL_SECTION + "이번", {"title": "검토"}, "qa", images=images)
    blocks = api_server.calls[-1][2]["messages"][0]["content"]
    assert blocks[0] == {"type": "text", "text": "규칙" + CALL_SECTION, "cache_control": {"type": "ephemeral"}}
    assert blocks[1] == {"type": "text", "text": "이번"} and blocks[3]["type"] == "image"


def test_session_contexts_attach_each_image_once(api_server, tmp_path):  # noqa: F811
    shot = design_assets.save(tmp_path, PNG, "screenshot")["name"]
    adapter = runner("gemini_api", api_server.url, tmp_path)
    text = json.dumps({"nodes": [json.loads(context([shot])), json.loads(context([shot]))]})
    assert len(adapter.design_images(text)["items"]) == 1
    assert len(adapter.design_images(context([shot], nodes=True))["items"]) == 1


def test_without_designs_the_request_bytes_are_unchanged(api_server, tmp_path, monkeypatch):  # noqa: F811
    sent = []
    real = api_runner.urllib.request.Request

    def spy(url, data=None, **kwargs):
        sent.append(data)
        return real(url, data=data, **kwargs)

    monkeypatch.setattr(api_runner.urllib.request, "Request", spy)
    text = json.dumps({"rule": "x", "screen": "없음"}, ensure_ascii=False)
    for provider in ("anthropic_api", "openai_api", "gemini_api", "xai_api"):
        api_server.payload = response(provider)
        plain = ApiRunnerAdapter(provider, api_config(provider, api_server.url))
        plain.generate(text, {"title": "검토"}, "qa")
        runner(provider, api_server.url, tmp_path).execute(request(text))
        assert sent[-1] == sent[-2], provider


def test_text_only_providers_never_attach(api_server, tmp_path):  # noqa: F811
    shot = design_assets.save(tmp_path, PNG, "screenshot")["name"]
    for provider in ("xai_api", "exaone_api", "compatible_api"):
        assert runner(provider, api_server.url, tmp_path).design_images(context([shot])) is None


def test_limits_leave_images_out_and_say_so(api_server, tmp_path, monkeypatch):  # noqa: F811
    names = [design_assets.save(tmp_path, PNG + bytes([i]) * 8, "screenshot")["name"] for i in range(6)]
    adapter = runner("anthropic_api", api_server.url, tmp_path)
    images = adapter.design_images(context(names))
    assert len(images["items"]) == 4
    assert "크기 한도로 첨부하지 않은 이미지" in images["note"] and names[5] in images["note"]
    # Too large with the prompt: images leave from the end until the request fits.
    api_server.payload = response("anthropic_api")
    adapter.execute(request(context(names)))
    full = len(json.dumps(api_server.calls[-1][2], ensure_ascii=False).encode())
    monkeypatch.setattr(api_runner, "LIMIT", full - 1)
    adapter.execute(request(context(names)))
    blocks = api_server.calls[-1][2]["messages"][0]["content"]
    attached = [block for block in blocks if block["type"] == "image"]
    assert 0 < len(attached) < 4 and "크기 한도로 첨부하지 않은 이미지" in blocks[1]["text"]
    # A request too large even without images still fails as before.
    monkeypatch.setattr(api_runner, "LIMIT", 10)
    with pytest.raises(DomainError, match="크기"):
        adapter.execute(request(context(names)))


def test_byte_limits_and_a_call_with_no_image_left(api_server, tmp_path, monkeypatch):  # noqa: F811
    from agent_dev.domain import design_reference

    small = [design_assets.save(tmp_path, PNG + bytes([i]), "screenshot")["name"] for i in range(2)]
    big = design_assets.save(tmp_path, PNG + b"\x07" * 200, "screenshot")["name"]
    monkeypatch.setattr(design_reference, "ATTACH_BYTES", len(PNG) + 1)
    adapter = runner("gemini_api", api_server.url, tmp_path)
    # One image fits the total; the second small one and the big one do not.
    images = adapter.design_images(context([big, *small]))
    assert len(images["items"]) == 1 and big in images["note"] and small[1] in images["note"]
    # None fits: the call still says why the designs come without images.
    monkeypatch.setattr(design_reference, "ATTACH_BYTES", 1)
    api_server.payload = response("gemini_api")
    adapter.execute(request(context([big])))
    parts = api_server.calls[-1][2]["contents"][0]["parts"]
    assert len(parts) == 2 and "크기 한도로 첨부하지 않은 이미지" in parts[1]["text"]
    assert not any("inlineData" in part for part in parts)


def test_a_changed_image_stops_the_call_and_odd_names_are_ignored(api_server, tmp_path):  # noqa: F811
    shot = design_assets.save(tmp_path, PNG, "screenshot")["name"]
    adapter = runner("openai_api", api_server.url, tmp_path)
    assert adapter.design_images(context(["../../etc/passwd", "a" * 64 + ".html"])) is None
    (tmp_path / "design-assets" / shot).write_bytes(PNG + b"x")
    with pytest.raises(DomainError, match="다시 확정") as error:
        adapter.execute(request(context([shot])))
    assert error.value.code == ErrorCode.POLICY_VIOLATION
    assert not api_server.calls
    no_cache = ApiRunnerAdapter("openai_api", api_config("openai_api", api_server.url))
    with pytest.raises(DomainError):
        no_cache.design_images(context([shot]))


# Review screen: designs frozen in the task, beside its captures ----------------------------------


def preview_context(cache, records, secret="hunter2"):
    return SimpleNamespace(
        resolved={"approved_design_records": records} if records is not None else {},
        public=lambda text: text.replace(secret, "[가림]"),
    )


def test_review_lists_only_the_task_designs_and_masks_screen_names(tmp_path):
    record, frozen = approval(tmp_path, screens=[{"kind": "name", "value": "hunter2 홈"}])
    listed = review_designs.designs(preview_context(tmp_path, [frozen]), tmp_path)
    assert listed == [
        {
            "id": record["id"],
            "provider": "figma",
            "content_digest": record["content_digest"],
            "screens": ["[가림] 홈"],
            "images": [record["assets"][0]["name"]],
            "status": "ok",
        }
    ]
    assert "note" not in json.dumps(listed) and review_designs.designs(preview_context(tmp_path, None), tmp_path) == []
    data, media = review_designs.image(preview_context(tmp_path, [frozen]), tmp_path, record["id"], record["assets"][0]["name"])
    assert data == PNG and media == "image/png"
    # Not this task's design, its HTML asset, or a made-up name.
    other, _ = approval(tmp_path, structure="other")
    for key, name in ((other["id"], other["assets"][0]["name"]), (record["id"], record["assets"][1]["name"]), (record["id"], "../x.png")):
        with pytest.raises(DomainError) as error:
            review_designs.image(preview_context(tmp_path, [frozen]), tmp_path, key, name)
        assert error.value.code == ErrorCode.INVALID_INPUT
    # A changed asset: listed as broken, served as a stale view (409) with the way out.
    (tmp_path / "design-assets" / record["assets"][0]["name"]).write_bytes(PNG + b"x")
    assert review_designs.designs(preview_context(tmp_path, [frozen]), tmp_path)[0]["status"] == "broken"
    with pytest.raises(DomainError, match="다시 확정") as error:
        review_designs.image(preview_context(tmp_path, [frozen]), tmp_path, record["id"], record["assets"][0]["name"])
    assert error.value.code == ErrorCode.STALE_VERSION


@pytest.fixture
def review(tmp_path):
    from agent_dev.ui.local_web import make_server
    from agent_dev.ui.review_server import ReviewWeb

    source = tmp_path / "source"
    (source / "src").mkdir(parents=True)
    (source / "src/app.py").write_text("x = 1\n", encoding="utf-8")
    git(source, "init", "-q")
    git(source, "add", "-A")
    git(source, "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-qm", "base")
    root = tmp_path / "app"
    (root / "config").mkdir(parents=True)
    (root / "config/runtime.json").write_text(json.dumps({"orchestrator_v2": {"execute": True}}), encoding="utf-8")
    runtime = WorkflowRuntime(root)
    record, _frozen = approval(runtime.locations.cache_root)
    runtime.store.register_project(
        "P",
        "Project",
        {
            "repositories": {"source": {"path": str(source), "allowed_paths": ["src"]}},
            "phases": [{"id": "qa", "capabilities": ["code.write"]}],
            "verification": {"commands": [], "required_gates": []},
            "preview_services": [{"id": "web", "module": "source", "argv": [sys.executable, "-c", "pass"], "port": 45999, "readiness_path": "/"}],
            "approved_designs": [record["id"]],
        },
    )
    runtime.store.design("P", "D", "## Scope\nS\n## Acceptance\nA\n## Constraints\nC")
    runtime.store.approve("design", "D", 1, "user")
    runtime.store.create_plan("P", "PLAN", "D", 1, [{"id": "T", "title": "Preview task"}])
    runtime.store.approve("plan", "PLAN", 1, "user")
    runtime.store.create_snapshot("T", runtime.resolve_snapshot("T"))
    web = ReviewWeb(root)
    server = make_server(web)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield {"runtime": runtime, "server": server, "web": web, "record": record}
    web.close()
    server.shutdown()
    server.server_close()


REAL_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d4944415478da63f8ffff3f0005fe02fea7d6a4b80000000049454e44ae426082"
)


def add_capture(review, png=b"\x89PNG\r\n\x1a\nshot"):
    """A current capture of task T in an active (not owned) preview session."""
    from agent_dev.domain.content import content_digest, digest
    from tests.test_preview_host import call

    _, data = call(review["server"], "/api/review/preview?task=T")
    db = review["runtime"].store.db
    with db.transaction() as conn:
        conn.execute(
            "INSERT INTO preview_sessions(id,task_id,profile_digest,source_digest,origin,state,generation,created_at) VALUES(?,?,?,?,?,?,?,?)",
            ("s" * 32, "T", "p", data["source_digest"], "http://127.0.0.1:45999", "active", 1, 1.0),
        )
    folder = db.path.parent / "preview" / "T"
    folder.mkdir(parents=True, exist_ok=True)
    manifest = {
        "id": "c" * 32, "session_id": "s" * 32, "generation": 1, "service": "web", "path": "/",
        "final_url": "", "viewport": {"width": 800, "height": 600}, "screen_digest": content_digest(png),
        "source_digest": data["source_digest"], "elements": [], "blocked_origins": [], "created_at": 2.0,
    }
    manifest["capture_digest"] = digest(manifest)
    (folder / f"{manifest['id']}.png").write_bytes(png)
    (folder / f"{manifest['id']}.json").write_text(json.dumps(manifest), encoding="utf-8")
    return manifest


def test_review_routes_and_a_decision_names_the_compared_design(review):
    from tests.test_preview_host import call

    server, record = review["server"], review["record"]
    status, listed = call(server, "/api/review/designs?task=T")
    assert status == 200, listed
    assert [d["id"] for d in listed["designs"]] == [record["id"]]
    shot = record["assets"][0]["name"]
    status, image = call(server, f"/api/review/design-image?task=T&approval={record['id']}&name={shot}", raw=True)
    assert status == 200 and image == PNG
    status, _ = call(server, f"/api/review/design-image?task=T&approval={record['id']}&name={record['assets'][1]['name']}")
    assert status == 400
    # A current capture of this task, then a screen decision that names the compared design.
    manifest = add_capture(review)
    token = review["web"].token
    decision = {"task": "T", "capture_id": manifest["id"], "decision": "approved"}
    status, result = call(server, "/api/review/preview-decision", decision | {"design": {"approval_id": record["id"], "name": record["assets"][1]["name"]}}, token)
    assert status == 400, result
    status, result = call(server, "/api/review/preview-decision", decision | {"design": {"approval_id": record["id"], "name": shot}}, token)
    assert status == 200, result
    assert result["design"] == {"approval_id": record["id"], "name": shot, "content_digest": record["content_digest"]}
    _, data = call(server, "/api/review/preview?task=T")
    assert data["decisions"][0]["design"]["approval_id"] == record["id"]
    # A changed record after approval: the image route answers 409 with the way out.
    cache = review["runtime"].locations.cache_root
    (cache / "design-assets" / shot).write_bytes(PNG + b"x")
    status, body = call(server, f"/api/review/design-image?task=T&approval={record['id']}&name={shot}")
    assert status == 409 and "다시 확정" in body["error"]
    _, listed = call(server, "/api/review/designs?task=T")
    assert listed["designs"][0]["status"] == "broken"


def test_an_unreadable_asset_counts_as_broken(tmp_path, monkeypatch, api_server):  # noqa: F811
    record, frozen = approval(tmp_path)

    def refuse(*_args):
        raise PermissionError("denied")

    monkeypatch.setattr(design_assets, "read", refuse)
    assert review_designs.designs(preview_context(tmp_path, [frozen]), tmp_path)[0]["status"] == "broken"
    with pytest.raises(DomainError) as error:
        review_designs.image(preview_context(tmp_path, [frozen]), tmp_path, record["id"], record["assets"][0]["name"])
    assert error.value.code == ErrorCode.STALE_VERSION
    with pytest.raises(DomainError, match="다시 확정") as error:
        runner("anthropic_api", api_server.url, tmp_path).execute(request(context([record["assets"][0]["name"]])))
    assert error.value.code == ErrorCode.POLICY_VIOLATION and not api_server.calls


def test_review_screen_has_the_compare_section_without_inline_code():
    html = (Path(__file__).parents[1] / "agent_dev/ui/assets/review.html").read_text(encoding="utf-8")
    for element in ("preview-design", "preview-design-select", "preview-design-image", "preview-compare-shot", "preview-decision-design"):
        assert f'id="{element}"' in html
    assert "style=" not in html and "<script>" not in html


def test_review_compare_section_in_a_real_browser(review):
    import os
    import shutil
    import subprocess

    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    add_capture(review, REAL_PNG)
    result = subprocess.run(
        ["node", str(Path(__file__).with_name("approved_design_review_browser.cjs")), module, executable,
         f"http://127.0.0.1:{review['server'].server_port}", "T"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(180), check=False,
    )  # fmt: skip
    assert result.returncode == 0, result.stdout + result.stderr
