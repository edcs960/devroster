"""Registered app preview (RV-02): owned processes, readiness, captures, comments."""

import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from conftest import NodeSession, browser_timeout
from process_helpers import (
    marked,
    namespaced,
    outside_repos,
    wait_gone,
    wait_unmarked,
)
from screen_port_checks import refuses_screens

from agent_dev.adapters import preview_capture, preview_host
from agent_dev.adapters.workflow_runtime import WorkflowRuntime
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.ui.local_web import make_server
from agent_dev.ui.review_server import ReviewWeb

APP = r'''
import http.server, os, subprocess, sys
port, pidfile = int(sys.argv[1]), sys.argv[2]
# The child is a 600 s sleep, or with argv[3] "--follow" it waits on a pipe from this app and so
# ends as soon as the app does (a test that starts the app itself has nothing that owns the child).
if sys.argv[3:] == ["--follow"]:
    child = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()", pidfile], stdin=subprocess.PIPE)
else:
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)", pidfile])  # pidfile: a marker
open(pidfile, "w").write(f"{os.getpid()} {child.pid}")
PAGE = b"""<!doctype html><html><body><h1 data-testid="title">Preview fixture</h1>
<button data-testid="save">Save</button><input type="password" value="hunter2-value" aria-label="pw">
<img src="http://external.invalid/x.png">
<script>console.error("fixture failed for user@example.test token=abc123def");console.warn("not collected");
setTimeout(function(){console.error("late fixture error")},300);throw new Error("fixture boom");</script></body></html>"""
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/redirect":
            self.send_response(302); self.send_header("Location", "http://external.invalid/"); self.end_headers(); return
        body = b"ok" if self.path == "/health" else PAGE
        self.send_response(200); self.send_header("Content-Type", "text/html"); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def log_message(self, *args): pass
class Server(http.server.ThreadingHTTPServer):
    def server_bind(self):  # HTTPServer asks the resolver for its own name (getfqdn): never needed here,
        import socketserver  # and inside the macOS isolation that lookup can hang past the start-up wait
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "127.0.0.1", self.server_address[1]
Server(("127.0.0.1", port), Handler).serve_forever()
'''


def free_port():
    # The preview host starts its child server on this exact number later, so the socket cannot
    # be kept. A number outside the OS ephemeral range, in a block of its own per xdist worker,
    # cannot be handed to another test's port-0 server meanwhile (T-91).
    from conftest import worker_port

    return worker_port()


def alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    try:  # zombie children of a still-running parent are not alive
        state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False).stdout.strip()
        return bool(state) and not state.startswith("Z")
    except OSError:
        return True


def wait_dead(pids, seconds=10):
    deadline = time.time() + seconds
    while time.time() < deadline and any(alive(p) for p in pids):
        time.sleep(0.2)
    return not any(alive(p) for p in pids)


def git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


@pytest.fixture
def extra_services():
    return []  # registered as they are (a snapshot approved before a rule existed)


@pytest.fixture
def preview(tmp_path, extra_services):
    source = tmp_path / "source"
    (source / "src").mkdir(parents=True)
    (source / "src/app.py").write_text("x = 1\n", encoding="utf-8")
    git(source, "init", "-q")
    git(source, "add", "-A")
    git(source, "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-qm", "base")
    app = outside_repos(tmp_path) / "fixture_app.py"  # seen from inside an isolation (Linux: not /tmp)
    app.write_text(APP, encoding="utf-8")
    # Not beside the repository: an isolated service may not write next to it (T-108).
    port, pidfile = free_port(), outside_repos(tmp_path) / "pids.txt"
    services = [
        {"id": "web", "module": "source", "argv": [sys.executable, str(app), str(port), str(pidfile)], "port": port, "readiness_path": "/health", "startup_timeout": 20},
        {"id": "moved", "module": "source", "argv": [sys.executable, str(app), str(port), str(pidfile)], "port": port, "readiness_path": "/redirect", "startup_timeout": 5},
        *extra_services,
    ]
    root = tmp_path / "app"
    (root / "config").mkdir(parents=True)
    (root / "config/runtime.json").write_text(json.dumps({"orchestrator_v2": {"execute": True}}), encoding="utf-8")
    runtime = WorkflowRuntime(root)
    runtime.store.register_project(
        "P",
        "Project",
        {
            "repositories": {"source": {"path": str(source), "allowed_paths": ["src"]}},
            "phases": [{"id": "developer", "capabilities": ["code.write"]}],
            "verification": {"commands": [], "required_gates": []},
            "preview_services": services,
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
    started = []
    yield {"runtime": runtime, "server": server, "web": web, "port": port, "app": app, "pidfile": pidfile, "started": started}
    web.close()
    server.shutdown()
    server.server_close()
    for process in started:
        process.kill()
        process.wait()


def call(server, path, payload=None, token=None, raw=False):
    headers = {"Host": f"127.0.0.1:{server.server_port}"}
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        headers.update({"Content-Type": "application/json", "X-Local-Token": token or ""})
    request = urllib.request.Request(f"http://127.0.0.1:{server.server_port}{path}", data=data, headers=headers, method="POST" if data else "GET")
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            body = response.read()
            return response.status, body if raw else json.loads(body)
    except urllib.error.HTTPError as error:
        return error.code, json.loads(error.read())


def prepare_and_start(p, mode, service="web"):
    _, prepared = call(p["server"], "/api/review/preview-prepare", {"task": "T", "service": service}, p["web"].token)
    return call(p["server"], "/api/review/preview-start", {"task": "T", "service": service, "mode": mode, "confirm_digest": prepared.get("confirm_digest")}, p["web"].token)


def pids(p):
    return [int(x) for x in p["pidfile"].read_text(encoding="utf-8").split()]


def test_profile_validation_rejects_unsafe_services():
    repos = {"source": {}}
    base = {"id": "web", "module": "source", "argv": ["npm", "run", "dev"], "port": 5173}
    assert preview_host.normalize_services([base], repos)[0]["host"] == "127.0.0.1"
    for change in (
        {"argv": "npm run dev; rm -rf /"},
        {"host": "0.0.0.0"},
        {"port": 80},
        {"module": "unknown"},
        {"cwd": "../outside"},
        {"readiness_path": "//evil"},
        {"allowed_origins": ["https://cdn.example.com"]},
        {"env_refs": ["LD_PRELOAD"]},
    ):
        with pytest.raises(DomainError):
            preview_host.normalize_services([dict(base, **change)], repos)
    with pytest.raises(DomainError):
        preview_host.normalize_services([dict(base, argv=["run", "--token=supersecret-value"])], repos, ("supersecret-value",))


def test_launch_owns_process_tree_and_stop_ends_it(preview):
    p = preview
    status, session = prepare_and_start(p, "launch")
    assert status == 200 and session["owned"] is True, session
    parent, child = pids(p)
    if namespaced():  # isolated on Linux: the recorded pids are the namespace's own
        assert len(marked(str(p["pidfile"]))) >= 2
    else:
        assert alive(parent) and alive(child)
    status, result = call(p["server"], "/api/review/preview-stop", {"task": "T", "session_id": session["session_id"]}, p["web"].token)
    assert status == 200 and result["process_stopped"] is True
    assert wait_unmarked(str(p["pidfile"]), 10) if namespaced() else wait_dead([parent, child])


def test_lease_expiry_ends_owned_process(preview):
    p = preview
    _, session = prepare_and_start(p, "launch")
    parent, child = pids(p)
    with p["runtime"].store.db.transaction() as conn:
        conn.execute("UPDATE leases SET expires_at=0 WHERE resource LIKE 'preview:%'")
    assert wait_unmarked(str(p["pidfile"]), 10) if namespaced() else wait_dead([parent, child])
    status, _ = call(p["server"], "/api/review/preview-capture", {"task": "T", "session_id": session["session_id"], "generation": session["generation"]}, p["web"].token)
    assert status == 409


def test_connect_never_owns_and_occupied_port_blocks_launch(preview):
    p = preview
    # Started here, not by the preview: nothing owns the app's child, so it follows the app (T-106).
    own = subprocess.Popen([sys.executable, str(p["app"]), str(p["port"]), str(p["pidfile"]), "--follow"])
    p["started"].append(own)
    try:
        deadline = time.time() + 10
        while time.time() < deadline and not p["pidfile"].exists():
            time.sleep(0.1)
        time.sleep(0.5)
        status, result = prepare_and_start(p, "launch")
        assert status == 400 and "사용 중" in result["error"]
        status, session = prepare_and_start(p, "connect")
        assert status == 200 and session["owned"] is False
        call(p["server"], "/api/review/preview-stop", {"task": "T", "session_id": session["session_id"]}, p["web"].token)
        assert own.poll() is None
    finally:
        own.kill()
        own.wait()
        if p["pidfile"].exists():
            assert wait_gone([pids(p)[1]]), "시험 앱의 자식 프로세스가 앱이 끝난 뒤에도 남음"


def test_redirecting_readiness_and_stale_confirmation_are_rejected(preview):
    p = preview
    status, result = prepare_and_start(p, "launch", "moved")
    assert status == 400 and "이동" in result["error"]
    status, result = call(p["server"], "/api/review/preview-start", {"task": "T", "service": "web", "mode": "launch", "confirm_digest": "0" * 64}, p["web"].token)
    assert status == 409
    status, result = call(p["server"], "/api/review/preview-prepare", {"task": "T", "service": "unknown"}, p["web"].token)
    assert status == 400


def test_agent_ui_port_is_never_a_preview_origin(preview):
    p = preview
    context = preview_host.PreviewContext(p["runtime"].store.db, "T")
    with pytest.raises(DomainError):
        preview_host.prepare(context, {"service": "web"}, p["port"])


def test_capture_without_browser_reports_unavailable(preview, monkeypatch):
    p = preview
    for key in preview_host.BROWSER_KEYS:
        monkeypatch.delenv(key, raising=False)
    _, session = prepare_and_start(p, "launch")
    status, result = call(p["server"], "/api/review/preview-capture", {"task": "T", "session_id": session["session_id"], "generation": session["generation"]}, p["web"].token)
    assert status == 200 and result["available"] is False and "자동 설치" in result["reason"]


def test_capture_tools_in_the_worktree_are_refused_with_the_reason(preview, monkeypatch):
    """T-194 U6: through the real verdict, a Playwright module in the task's worktree (written by the
    isolated code) is refused; the screen and the capture give the same reason."""
    p = preview
    worktree = Path(p["runtime"].store.snapshot("T")["resolved"]["repositories"]["source"]["worktree"])
    module = worktree / "node_modules" / "playwright"
    module.mkdir(parents=True)
    browser = p["app"].parent / "chrome"
    browser.write_text("", encoding="utf-8")
    monkeypatch.setenv("DEVROSTER_PLAYWRIGHT_MODULE", str(module))
    monkeypatch.setenv("DEVROSTER_BROWSER_EXECUTABLE", str(browser))
    _, session = prepare_and_start(p, "launch")
    status, result = call(p["server"], "/api/review/preview-capture", {"task": "T", "session_id": session["session_id"], "generation": session["generation"]}, p["web"].token)
    assert status == 200 and result["available"] is False and result["reason"] == preview_capture.TEXT["module_place"]
    _, data = call(p["server"], "/api/review/preview?task=T")
    assert data["browser_available"] is False and data["browser_reason"] == preview_capture.TEXT["module_place"]
    call(p["server"], "/api/review/preview-stop", {"task": "T", "session_id": session["session_id"]}, p["web"].token)


def test_get_routes_do_not_write_and_posts_need_token(preview):
    import hashlib

    p = preview
    database = p["runtime"].store.db.path
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    status, data = call(p["server"], "/api/review/preview?task=T")
    assert status == 200 and [s["id"] for s in data["services"]] == ["web", "moved"]
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before
    assert call(p["server"], "/api/review/preview-start", {"task": "T", "service": "web"}, "wrong")[0] == 403


@pytest.mark.skipif(
    not os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE") or not os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE"),
    reason="Opt in with an installed Playwright module and browser; no auto install.",
)
def test_capture_comment_and_screen_decision_with_installed_browser(preview, monkeypatch):
    p = preview
    monkeypatch.setenv("DEVROSTER_PLAYWRIGHT_MODULE", os.environ["AGENT_DEV_TEST_PLAYWRIGHT_MODULE"])
    monkeypatch.setenv("DEVROSTER_BROWSER_EXECUTABLE", os.environ["AGENT_DEV_TEST_BROWSER_EXECUTABLE"])
    _, session = prepare_and_start(p, "launch")
    status, shot = call(p["server"], "/api/review/preview-capture", {"task": "T", "session_id": session["session_id"], "generation": session["generation"], "viewport": {"width": 800, "height": 600}}, p["web"].token)
    assert status == 200 and shot["available"] is True, shot
    elements = {e["testid"]: e for e in shot["elements"] if e["testid"]}
    assert {"title", "save"} <= set(elements)
    assert "hunter2-value" not in json.dumps(shot)
    assert any("external.invalid" in origin for origin in shot["blocked_origins"])
    # T-18: the page's console errors and uncaught exception, masked; our own aborts are not listed.
    texts = {row["text"]: row for row in shot["console"]}
    assert "fixture failed for [이메일] token=[가림]" in texts and "late fixture error" in texts
    assert any(row["kind"] == "exception" and "fixture boom" in row["text"] for row in shot["console"])
    assert not any("Failed to load resource" in t for t in texts) and "not collected" not in texts
    assert shot["console_total"] == 3 and shot["console_truncated"] is False
    status, detail = call(p["server"], f"/api/review/preview-detail?task=T&capture={shot['id']}")
    assert status == 200 and detail["console"] == shot["console"]
    _, listed = call(p["server"], "/api/review/preview?task=T")
    assert "console" not in listed["captures"][0] and listed["captures"][0]["console_total"] == 3
    status, image = call(p["server"], f"/api/review/preview-screenshot?task=T&capture={shot['id']}", raw=True)
    assert status == 200 and image.startswith(b"\x89PNG")
    save = elements["save"]["index"]
    status, thread = call(p["server"], "/api/review/preview-comment", {"task": "T", "capture_id": shot["id"], "element": save, "body": "버튼 문구 확인"}, p["web"].token)
    assert status == 200, thread
    decision = {"task": "T", "capture_id": shot["id"], "decision": "approved"}
    status, result = call(p["server"], "/api/review/preview-decision", decision, p["web"].token)
    assert status == 400 and "코멘트" in result["error"]
    call(p["server"], "/api/review/comment-state", {"task": "T", "thread_id": thread["thread_id"], "state": "resolved", "resolution": "확인", "expected_version": 0}, p["web"].token)
    status, result = call(p["server"], "/api/review/preview-decision", decision, p["web"].token)
    assert status == 200, result
    call(p["server"], "/api/review/preview-stop", {"task": "T", "session_id": session["session_id"]}, p["web"].token)
    wait_dead(pids(p))
    _, again = prepare_and_start(p, "launch")
    assert again["generation"] == session["generation"] + 1
    status, result = call(p["server"], "/api/review/preview-comment", {"task": "T", "capture_id": shot["id"], "element": save, "body": "old"}, p["web"].token)
    assert status == 409
    call(p["server"], "/api/review/preview-stop", {"task": "T", "session_id": again["session_id"]}, p["web"].token)


def test_setup_saves_validated_preview_services(tmp_path):
    from agent_dev.adapters.project_setup import ProjectSetup

    root = tmp_path / "project"
    value = ProjectSetup(root).read()
    value["create_directories"] = True
    module = value["modules"][0]["id"]
    value["preview_services"] = [{"id": "web", "module": module, "argv": ["npm", "run", "dev"], "port": 5173, "readiness_path": "/", "startup_timeout": 30}]
    ProjectSetup(root).save(value)
    _, _, profile = ProjectSetup(root).current_profile()
    assert profile["preview_services"][0]["host"] == "127.0.0.1"
    assert ProjectSetup(root).read()["preview_services"][0]["id"] == "web"
    bad = ProjectSetup(root).read()
    bad["preview_services"] = [{"id": "web", "module": module, "argv": ["npm"], "port": 5173, "host": "0.0.0.0"}]
    with pytest.raises(DomainError):
        ProjectSetup(root).save(bad)


def test_capture_from_older_source_is_not_current_and_cannot_be_approved(preview):
    from agent_dev.domain.content import content_digest, digest

    p = preview
    status, started = prepare_and_start(p, "launch")
    assert status == 200
    capture_dir = p["runtime"].store.db.path.parent / "preview" / "T"
    capture_dir.mkdir(parents=True, exist_ok=True)
    image = b"\x89PNG\r\n\x1a\nfake"
    manifest = {
        "id": "a" * 32,
        "session_id": started["session_id"],
        "generation": started["generation"],
        "service": "web",
        "path": "/",
        "final_url": "",
        "viewport": {"width": 800, "height": 600},
        "screen_digest": content_digest(image),
        "source_digest": "0" * 64,
        "elements": [{"index": 0, "testid": "save", "tag": "button", "role": "", "text": "Save", "path": "button", "rect": {"x": 0, "y": 0, "width": 10, "height": 10}}],
        "blocked_origins": [],
        "created_at": 1.0,
    }
    manifest["capture_digest"] = digest(manifest)
    (capture_dir / f"{manifest['id']}.png").write_bytes(image)
    (capture_dir / f"{manifest['id']}.json").write_text(json.dumps(manifest), encoding="utf-8")
    _, data = call(p["server"], "/api/review/preview?task=T")
    assert data["captures"][0]["current"] is False
    status, _ = call(p["server"], "/api/review/preview-decision", {"task": "T", "capture_id": manifest["id"], "decision": "approved"}, p["web"].token)
    assert status == 409
    status, _ = call(p["server"], "/api/review/preview-comment", {"task": "T", "capture_id": manifest["id"], "element": 0, "body": "x"}, p["web"].token)
    assert status == 409
    # A capture from before T-18 has no console field and still reads as it is.
    status, detail = call(p["server"], f"/api/review/preview-detail?task=T&capture={manifest['id']}")
    assert status == 200 and "console" not in detail
    (capture_dir / f"{manifest['id']}.png").write_bytes(image + b"tampered")
    status, _ = call(p["server"], f"/api/review/preview-screenshot?task=T&capture={manifest['id']}", raw=True)
    assert status == 400
    call(p["server"], "/api/review/preview-stop", {"task": "T", "session_id": started["session_id"]}, p["web"].token)


def test_restart_lost_session_is_read_as_ended_and_reconciled_on_start(preview):
    p = preview
    status, session = prepare_and_start(p, "launch")
    assert status == 200 and session["owned"] is True
    # Simulate a server restart: the in-memory ownership and the process are gone.
    preview_host._stop_owned(session["session_id"])
    assert wait_dead(pids(p))
    db = p["runtime"].store.db
    status, data = call(p["server"], "/api/review/preview?task=T")
    assert status == 200
    shown = next(s for s in data["sessions"] if s["id"] == session["session_id"])
    assert shown["state"] == "ended" and shown["process_lost"] is True
    stored = db.rows("SELECT state FROM preview_sessions WHERE id=?", (session["session_id"],))[0]["state"]
    assert stored == "active", "GET never writes"
    status, again = prepare_and_start(p, "launch")
    assert status == 200
    assert db.rows("SELECT state FROM preview_sessions WHERE id=?", (session["session_id"],))[0]["state"] == "stopped"
    call(p["server"], "/api/review/preview-stop", {"task": "T", "session_id": again["session_id"]}, p["web"].token)


def test_stored_console_errors_cannot_be_changed_and_are_masked_again(preview):
    from agent_dev.domain.content import content_digest, digest

    p = preview
    status, started = prepare_and_start(p, "launch")
    assert status == 200
    capture_dir = p["runtime"].store.db.path.parent / "preview" / "T"
    capture_dir.mkdir(parents=True, exist_ok=True)
    image = b"\x89PNG\r\n\x1a\nfake"
    manifest = {
        "id": "b" * 32, "session_id": started["session_id"], "generation": started["generation"], "service": "web",
        "path": "/", "final_url": "", "viewport": {"width": 800, "height": 600}, "screen_digest": content_digest(image),
        "source_digest": "0" * 64, "elements": [], "blocked_origins": [], "created_at": 1.0,
        "console": [{"kind": "console", "text": "late-registered-secret-value leaked", "source": "", "count": 2}],
        "console_total": 2, "console_truncated": False,
    }  # fmt: skip
    manifest["capture_digest"] = digest(manifest)
    (capture_dir / f"{manifest['id']}.png").write_bytes(image)
    path = capture_dir / f"{manifest['id']}.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    from agent_dev.adapters import preview_host

    context = preview_host.PreviewContext(p["runtime"].store.db, "T", ("late-registered-secret-value",))
    detail = preview_host.capture_detail(context, manifest["id"])
    assert "late-registered-secret-value" not in json.dumps(detail["console"])  # masked again when read
    path.write_text(json.dumps(dict(manifest, console_total=0)), encoding="utf-8")  # edited after the fact
    with pytest.raises(DomainError):
        preview_host.capture_detail(context, manifest["id"])
    call(p["server"], "/api/review/preview-stop", {"task": "T", "session_id": started["session_id"]}, p["web"].token)


def test_the_review_screen_shows_console_errors_as_text(preview):
    import shutil
    from pathlib import Path

    from agent_dev.domain.content import content_digest, digest

    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    p = preview
    status, started = prepare_and_start(p, "launch")
    assert status == 200
    _, data = call(p["server"], "/api/review/preview?task=T")
    capture_dir = p["runtime"].store.db.path.parent / "preview" / "T"
    capture_dir.mkdir(parents=True, exist_ok=True)
    image = b"\x89PNG\r\n\x1a\nfake"
    long_word = "x" * 280
    manifest = {
        "id": "c" * 32, "session_id": started["session_id"], "generation": started["generation"], "service": "web",
        "path": "/", "final_url": "", "viewport": {"width": 800, "height": 600}, "screen_digest": content_digest(image),
        "source_digest": data["source_digest"], "elements": [], "blocked_origins": [], "created_at": 1.0,
        "console": [
            {"kind": "console", "text": "<img src=x onerror=alert(1)>", "source": "http://127.0.0.1/app.js:3", "count": 1},
            {"kind": "exception", "text": "</details> javascript:alert(1)", "source": "", "count": 2},
            {"kind": "console", "text": long_word, "source": "http://127.0.0.1/" + long_word[:150], "count": 1},
        ],
        "console_total": 4, "console_truncated": False,
    }  # fmt: skip
    manifest["capture_digest"] = digest(manifest)
    (capture_dir / f"{manifest['id']}.png").write_bytes(image)
    (capture_dir / f"{manifest['id']}.json").write_text(json.dumps(manifest), encoding="utf-8")
    try:
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("preview_console_browser.cjs")), module, executable,
             f"http://127.0.0.1:{p['server'].server_port}"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(120), check=False,
        )  # fmt: skip
        assert result.returncode == 0, result.stdout + result.stderr
    finally:
        call(p["server"], "/api/review/preview-stop", {"task": "T", "session_id": started["session_id"]}, p["web"].token)


def test_worker_port_blocks_do_not_overlap(monkeypatch):
    import pytest as _pytest
    from conftest import worker_port

    def block_of(name, count):
        monkeypatch.setenv("PYTEST_XDIST_WORKER_COUNT", str(count))
        if name:
            monkeypatch.setenv("PYTEST_XDIST_WORKER", name)
        else:
            monkeypatch.delenv("PYTEST_XDIST_WORKER", raising=False)
        size = min(500, (32000 - 20000) // count)
        port = worker_port()
        assert 20000 <= port < 32000
        return (port - 20000) // size

    # 10 workers: blocks of 500; 30 workers (beyond the old modulo of 24): still one block each.
    for count in (10, 30):
        blocks = {name: block_of(name, count) for name in [f"gw{i}" for i in range(count)]}
        assert sorted(blocks.values()) == list(range(count)), count
    assert block_of("", 1) == 0
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw0")
    monkeypatch.setenv("PYTEST_XDIST_WORKER_COUNT", "1000")
    with _pytest.raises(RuntimeError):
        worker_port()
    # A restarted worker gets a new, higher id: refused rather than sharing a live worker's block.
    monkeypatch.setenv("PYTEST_XDIST_WORKER", "gw30")
    monkeypatch.setenv("PYTEST_XDIST_WORKER_COUNT", "30")
    with _pytest.raises(RuntimeError):
        worker_port()


def _clock(monkeypatch, start=1000.0):
    clock = [start]
    monkeypatch.setattr(preview_host, "_now", lambda: clock[0])
    return clock


def _stopped_events(p, session_id):
    rows = p["runtime"].store.db.rows("SELECT payload_json FROM events WHERE aggregate_id='T' AND kind='PreviewStopped'")
    return [e for e in (json.loads(r["payload_json"]) for r in rows) if e.get("session_id") == session_id]


def _gone(p):  # wait_gone never signals a process on Windows (os.kill there would end it)
    return wait_unmarked(str(p["pidfile"]), 10) if namespaced() else wait_gone(pids(p))


def test_an_unused_launched_service_ends_as_idle_once_and_says_why(preview, monkeypatch):
    p = preview
    clock = _clock(monkeypatch)
    status, session = prepare_and_start(p, "launch")
    assert status == 200 and session["owned"] is True
    sid = session["session_id"]
    clock[0] += 1799
    assert preview_host._idle_sweep(sid) is False  # not yet
    clock[0] += 1
    assert preview_host._idle_sweep(sid) is True and _gone(p)
    assert p["runtime"].store.db.rows("SELECT state FROM preview_sessions WHERE id=?", (sid,))[0]["state"] == "stopped"
    assert _stopped_events(p, sid) == [{"session_id": sid, "reason": "idle"}]
    status, result = call(p["server"], "/api/review/preview-stop", {"task": "T", "session_id": sid}, p["web"].token)
    assert status == 200 and result["process_stopped"] is False and len(_stopped_events(p, sid)) == 1  # written once
    status, data = call(p["server"], "/api/review/preview?task=T")
    shown = next(s for s in data["sessions"] if s["id"] == sid)
    assert shown["ended_reason"] == "idle" and "30분" in shown["ended_message"] and shown["service"] == "web"
    status, _ = call(p["server"], "/api/review/preview-capture", {"task": "T", "session_id": sid, "generation": session["generation"]}, p["web"].token)
    assert status == 409


def test_a_used_or_capturing_service_is_not_ended_and_a_user_stop_comes_first(preview, monkeypatch):
    p = preview
    for key in preview_host.BROWSER_KEYS:
        monkeypatch.delenv(key, raising=False)
    clock = _clock(monkeypatch)
    _, session = prepare_and_start(p, "launch")
    sid = session["session_id"]
    clock[0] += 1700
    status, result = call(p["server"], "/api/review/preview-capture", {"task": "T", "session_id": sid, "generation": session["generation"]}, p["web"].token)
    assert status == 200 and result["available"] is False  # a capture attempt counts as use
    assert preview_host._OWNED[sid]["busy"] == 0  # released though the capture returned early
    clock[0] += 1700
    assert preview_host._idle_sweep(sid) is False
    clock[0] += 100
    with preview_host._LOCK:
        preview_host._OWNED[sid]["busy"] = 1  # a capture still running
    assert preview_host._idle_sweep(sid) is False
    with preview_host._LOCK:
        preview_host._OWNED[sid]["busy"] = 0
    status, _ = call(p["server"], "/api/review/preview-stop", {"task": "T", "session_id": sid}, p["web"].token)
    assert status == 200 and _gone(p)
    assert preview_host._idle_sweep(sid) is False  # the user's stop came first: no idle reason afterwards
    assert _stopped_events(p, sid) == [{"session_id": sid}]


def test_a_service_being_ended_reads_as_ending_and_a_start_meanwhile_keeps_its_idle_reason(preview):
    p = preview
    _, session = prepare_and_start(p, "launch")
    sid = session["session_id"]
    owned = preview_host._claim(sid)  # an idle end has taken it and not finished yet
    try:
        _, data = call(p["server"], "/api/review/preview?task=T")
        shown = next(s for s in data["sessions"] if s["id"] == sid)
        assert shown["state"] == "ending" and shown["process_lost"] is False
        status, other = prepare_and_start(p, "connect")  # the service still answers; the old row is left alone
        assert status == 200
        stored = p["runtime"].store.db.rows("SELECT state FROM preview_sessions WHERE id=?", (sid,))[0]["state"]
        assert stored == "active"
    finally:
        preview_host._end(sid, owned, record=True, reason="idle")
    assert _gone(p) and _stopped_events(p, sid) == [{"session_id": sid, "reason": "idle"}]
    _, data = call(p["server"], "/api/review/preview?task=T")
    assert next(s for s in data["sessions"] if s["id"] == sid)["ended_reason"] == "idle"
    call(p["server"], "/api/review/preview-stop", {"task": "T", "session_id": other["session_id"]}, p["web"].token)


def test_a_stop_during_an_idle_end_waits_and_keeps_the_idle_reason(preview):
    p = preview
    _, session = prepare_and_start(p, "launch")
    sid = session["session_id"]
    owned = preview_host._claim(sid, idle_only=False)  # the idle end has taken it
    ender = threading.Thread(target=preview_host._end, args=(sid, owned), kwargs={"record": True, "reason": "idle"})
    stopper = threading.Thread(target=call, args=(p["server"], "/api/review/preview-stop", {"task": "T", "session_id": sid}, p["web"].token))
    stopper.start()  # waits for the idle end instead of writing its own stop first
    ender.start()
    stopper.join(30)
    ender.join(30)
    assert _gone(p) and _stopped_events(p, sid) == [{"session_id": sid, "reason": "idle"}]


def test_a_stop_that_outwaits_an_idle_end_writes_nothing_and_says_so(preview, monkeypatch):
    p = preview
    monkeypatch.setattr(preview_host, "ENDING_WAIT", 0.05)
    _, session = prepare_and_start(p, "launch")
    sid = session["session_id"]
    owned = preview_host._claim(sid)  # the idle end holds it and does not finish in time
    try:
        status, result = call(p["server"], "/api/review/preview-stop", {"task": "T", "session_id": sid}, p["web"].token)
        assert status != 200 and "아직 종료하는 중" in json.dumps(result, ensure_ascii=False)
        assert p["runtime"].store.db.rows("SELECT state FROM preview_sessions WHERE id=?", (sid,))[0]["state"] == "active"
        assert _stopped_events(p, sid) == []
    finally:
        preview_host._end(sid, owned, record=True, reason="idle")
    assert _gone(p) and _stopped_events(p, sid) == [{"session_id": sid, "reason": "idle"}]


def test_a_start_and_a_shutdown_wait_for_a_service_still_ending(monkeypatch):
    from agent_dev.domain import exec_policy

    assert exec_policy.idle_timeout("preview") == 1800 and exec_policy.idle_timeout("hook") is None
    monkeypatch.setattr(preview_host, "ENDING_WAIT", 0.05)
    ended = threading.Event()
    monkeypatch.setitem(preview_host._ENDING, "s", {"origin": "http://127.0.0.1:1", "owner": "o", "ended": ended})
    preview_host._wait_ending("http://127.0.0.1:2")  # another service: no wait
    with pytest.raises(DomainError, match="아직 종료하는 중"):
        preview_host._wait_ending("http://127.0.0.1:1")
    ended.set()
    preview_host._wait_ending("http://127.0.0.1:1")
    preview_host.shutdown("o")  # returns once the ending one has ended


def test_the_review_screen_offers_a_restart_after_an_idle_end(preview, monkeypatch):
    import shutil
    from pathlib import Path

    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    p = preview
    clock = _clock(monkeypatch)
    status, session = prepare_and_start(p, "launch")
    assert status == 200
    script = Path(__file__).with_name("preview_idle_browser.cjs")
    node = NodeSession(["node", str(script), module, executable, f"http://127.0.0.1:{p['server'].server_port}"])
    try:
        node.expect("ready")
        clock[0] += 1800
        owned = preview_host._claim(session["session_id"], idle_only=True)  # an idle end, held mid-way
        assert owned is not None
        node.send("go")
        try:
            node.expect("ending")
        finally:
            preview_host._end(session["session_id"], owned, record=True, reason="idle")
        node.send("done")
        code, out, err = node.finish()
        assert code == 0, out + err
    finally:
        node.close()
        call(p["server"], "/api/review/preview-stop", {"task": "T", "session_id": session["session_id"]}, p["web"].token)


def test_a_launched_service_says_what_its_isolation_left_out_masked(preview, monkeypatch):
    """T-111: the notes of the isolation reach the session, its event and the screen's data, masked
    (a secret folder link's name may be a registered value)."""
    from agent_dev.adapters import gate_sandbox, preview_host
    from agent_dev.adapters.sandbox_paths import NOTE_WIDE_LINK

    real = gate_sandbox.wrap
    note = NOTE_WIDE_LINK.format(name="~/.ssh/hidden-key-name")
    many = [note] + [f"참고 {i}" for i in range(11)]  # every note kept when read back (no cut at ten)
    specs = []

    def wrap(command, spec, *, env, cwd):
        specs.append(spec)
        made = real(command, spec, env=env, cwd=cwd)
        return gate_sandbox.Wrapped(made.argv, dict(made.isolation, notes=many))

    monkeypatch.setattr(gate_sandbox, "wrap", wrap)
    monkeypatch.setattr(preview_host.PreviewContext, "public", lambda self, text: text.replace("hidden-key-name", "[가림]"))
    p = preview
    status, session = prepare_and_start(p, "launch")
    masked = [n.replace("hidden-key-name", "[가림]") for n in many]
    assert status == 200 and session["isolation_notes"] == masked, session
    assert len(specs) == 1 and specs[0].network
    refuses_screens(specs[0])  # T-182 D24
    rows = p["runtime"].store.db.rows("SELECT payload_json FROM events WHERE aggregate_id='T' AND kind='PreviewStarted'")
    assert json.loads(rows[-1]["payload_json"])["isolation_notes"]
    status, data = call(p["server"], "/api/review/preview?task=T", None, p["web"].token)
    shown = next(s for s in data["sessions"] if s["id"] == session["session_id"])
    assert status == 200 and shown["isolation_notes"] == masked and "hidden-key-name" not in json.dumps(data)
    call(p["server"], "/api/review/preview-stop", {"task": "T", "session_id": session["session_id"]}, p["web"].token)


def test_a_service_refused_for_a_file_linked_outside_starts_once_it_is_gone(preview):
    """T-206: nothing starts, and the lease is let go: the next start is not told one is running."""
    from agent_dev.adapters import gate_sandbox

    if gate_sandbox.available()[0] is None:
        pytest.skip("this machine runs the preview without isolation")
    p = preview
    worktree = Path(p["runtime"].store.snapshot("T")["resolved"]["repositories"]["source"]["worktree"])
    original = p["app"].parent / "original"
    original.write_text("ORIGINAL", encoding="utf-8")
    os.link(original, worktree / "linked")
    status, refused = prepare_and_start(p, "launch")
    assert status != 200 and "밖에도 이름이 있는 파일 1개" in json.dumps(refused, ensure_ascii=False), refused
    assert not p["pidfile"].exists()
    (worktree / "linked").unlink()
    status, session = prepare_and_start(p, "launch")
    assert status == 200, session
    call(p["server"], "/api/review/preview-stop", {"task": "T", "session_id": session["session_id"]}, p["web"].token)


def test_the_lease_is_kept_while_the_isolation_is_prepared(preview, monkeypatch):
    """T-206: looking through a large worktree can take longer than the lease lives."""
    from agent_dev.adapters import gate_sandbox
    from agent_dev.adapters.state.sqlite.safety import ExecutionSafety

    p, real, conflicts = preview, gate_sandbox.wrap, []
    monkeypatch.setattr(preview_host, "LEASE_TTL", 1.5)

    def slow(*args, **more):
        until = time.monotonic() + 3
        while time.monotonic() < until:
            with pytest.raises(DomainError) as taken:
                ExecutionSafety(p["runtime"].store).acquire("preview:T:web", "another", 30)
            conflicts.append(taken.value.code)
            time.sleep(0.1)
        return real(*args, **more)

    monkeypatch.setattr(gate_sandbox, "wrap", slow)
    status, session = prepare_and_start(p, "launch")
    assert status == 200 and set(conflicts) == {ErrorCode.LEASE_CONFLICT}, session
    call(p["server"], "/api/review/preview-stop", {"task": "T", "session_id": session["session_id"]}, p["web"].token)


def test_whatever_stops_a_start_lets_the_cache_and_the_lease_go(preview, monkeypatch):
    """T-206: the state DB failing just before the process starts leaves nothing held."""
    import sqlite3

    from agent_dev.adapters import gate_sandbox
    from agent_dev.adapters.state.sqlite.safety import ExecutionSafety

    p, real, released = preview, gate_sandbox.wrap, []

    class Held:
        fds, fd = (), -1

        def release(self):
            released.append("cache")

        def __getattr__(self, name):
            return getattr(self.made, name)

    def wrap(*args, **more):
        held = Held()
        held.made = real(*args, **more)
        held.made.release()
        monkeypatch.setattr(ExecutionSafety, "heartbeat", fail)
        monkeypatch.setattr(ExecutionSafety, "release", fail)
        return held

    def fail(self, *args):
        released.append("asked")
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(gate_sandbox, "wrap", wrap)
    status, _ = prepare_and_start(p, "launch")
    assert status != 200 and released == ["asked", "asked", "cache"]
    assert not p["pidfile"].exists()


def test_a_lease_thread_that_cannot_start_lets_the_lease_go(preview, monkeypatch):
    """T-206: it starts before the isolation is prepared; the next start goes through."""
    import http.client
    import threading

    from agent_dev.adapters import gate_sandbox

    p, real, start, made = preview, gate_sandbox.wrap, threading.Thread.start, []
    monkeypatch.setattr(gate_sandbox, "wrap", lambda *a, **k: made.append(real(*a, **k)) or made[-1])

    def refuse(thread):
        if getattr(getattr(thread, "_target", None), "__name__", "") == "_heartbeat":
            raise RuntimeError("can't start new thread")
        start(thread)

    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", refuse)
        with pytest.raises(http.client.RemoteDisconnected):  # not an error the screen server answers
            prepare_and_start(p, "launch")
        assert not made and not p["pidfile"].exists()
    status, session = prepare_and_start(p, "launch")
    assert status == 200, session
    call(p["server"], "/api/review/preview-stop", {"task": "T", "session_id": session["session_id"]}, p["web"].token)


def test_a_launched_service_holds_the_project_cache_until_it_is_gone(preview, monkeypatch):
    """T-111: a preview runs whatever its task's state: the cache it uses is held until its guard ends."""
    from agent_dev.adapters import gate_sandbox

    real, made = gate_sandbox.wrap, []
    monkeypatch.setattr(gate_sandbox, "wrap", lambda *a, **k: made.append(real(*a, **k)) or made[-1])
    p = preview
    status, session = prepare_and_start(p, "launch")
    assert status == 200
    held = made[-1].held
    if held is None:  # not isolated here (no cache to hold)
        call(p["server"], "/api/review/preview-stop", {"task": "T", "session_id": session["session_id"]}, p["web"].token)
        pytest.skip("this machine runs the preview without an isolation cache")
    assert held.fd >= 0  # held while the service runs
    call(p["server"], "/api/review/preview-stop", {"task": "T", "session_id": session["session_id"]}, p["web"].token)
    deadline = time.time() + 10
    while held.fd >= 0:
        assert time.time() < deadline, "the cache stayed held after the service ended"
        time.sleep(0.05)


OLD_SCREEN = [{"id": "old", "module": "source", "argv": [sys.executable, "-c", "pass"], "port": 11761,
               "readiness_path": "/", "startup_timeout": 5}]  # fmt: skip


@pytest.mark.parametrize("extra_services", [OLD_SCREEN])
def test_an_old_snapshot_with_a_screen_port_still_reads_and_stops_but_never_starts_it(preview, extra_services):
    """T-182 D11: approved before the screen ports were reserved, the snapshot is still read and its
    other sessions stop; the service on a screen port is refused before anything connects."""
    p = preview
    status, data = call(p["server"], "/api/review/preview?task=T", None, p["web"].token)
    assert status == 200 and [s["id"] for s in data["services"]] == ["web", "moved", "old"], data
    for path, payload in (("preview-prepare", {"task": "T", "service": "old"}),
                          ("preview-start", {"task": "T", "service": "old", "mode": "connect", "confirm_digest": "x"})):  # fmt: skip
        status, body = call(p["server"], f"/api/review/{path}", payload, p["web"].token)
        assert status == 400 and "DevRoster 화면" in json.dumps(body, ensure_ascii=False), (path, body)
    status, session = prepare_and_start(p, "launch")
    assert status == 200, session
    status, _ = call(p["server"], "/api/review/preview-stop", {"task": "T", "session_id": session["session_id"]}, p["web"].token)
    assert status == 200
