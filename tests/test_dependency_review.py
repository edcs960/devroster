"""T-171: dependency-change warnings collected from a task's final state, shown and noted at publish."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from conftest import browser_timeout
from test_development_review import SECRET as REVIEW_SECRET
from test_development_review import (
    call,
    review,  # noqa: F401  (pytest fixture)
)

from agent_dev.adapters import dependency_review
from agent_dev.adapters import development_review as review_module
from agent_dev.adapters.agent_console import AgentConsole
from agent_dev.domain.content import redact
from agent_dev.domain.errors import DomainError, ErrorCode

SECRET = "dependency-synthetic-secret-0123456789"


def git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, encoding="utf-8").stdout.strip()


def commit(root, message):
    git(root, "add", "-A")
    git(root, "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-qm", message)


class Context:
    """Just what the collection reads from a ReviewContext."""

    def __init__(self, root, base, allowed=("app",), secrets=()):
        self.root, self.secrets = root, tuple(secrets)
        self.bindings = {"app": {"base_commit": base, "allowed_paths": list(allowed)}}
        self.pins = {"app": None}  # a plain checkout: git finds its Git folder itself

    def binding(self, module):
        binding = self.bindings[module]
        return self.root, binding, binding["allowed_paths"]

    def public(self, text):
        return redact(text, self.secrets)


def write(root, path, text):
    (root / path).parent.mkdir(parents=True, exist_ok=True)
    (root / path).write_text(text, encoding="utf-8")


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    write(root, "app/package.json", json.dumps({"dependencies": {"a": "1.0.0"}}))
    write(root, "app/requirements.txt", "flask==3.0\n")
    write(root, "package.json", json.dumps({"dependencies": {"outside": "1"}}))
    git(root, "init", "-q")
    commit(root, "base")
    return root, git(root, "rev-parse", "HEAD")


def symlink_or_skip(link, target):
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")


def paths(result):
    return [(i["path"], i["level"], i["reasons"]) for i in result["items"]]


def test_reads_the_final_state_across_commits_index_and_work_tree(repo):
    root, base = repo
    write(root, "app/package.json", json.dumps({"dependencies": {"a": "1.0.0", "b": "2.0.0"}}))
    commit(root, "add b")
    write(root, "app/requirements.txt", "flask==3.1\n")
    git(root, "add", "app/requirements.txt")
    write(root, "app/go.mod", "module m\nrequire x/y v1.0.0\n")  # untracked
    write(root, "package.json", json.dumps({"dependencies": {"outside": "2"}}))  # outside the scope
    result = dependency_review.dependency_signals(Context(root, base))
    assert paths(result) == [
        ("app/go.mod", "warning", ["new_file", "added"]),
        ("app/package.json", "warning", ["added"]),
        ("app/requirements.txt", "notice", []),
    ]
    requirements = result["items"][2]
    assert requirements["changed"] == [{"name": "flask", "old": "==3.0", "new": "==3.1", "source_changed": False}]
    assert (result["complete"], result["checked"]) == (True, 3)


def test_a_new_dependency_file_behind_a_link_warns_and_is_never_read(repo, tmp_path):
    root, base = repo
    outside = tmp_path / "deps.json"
    outside.write_text(json.dumps({"dependencies": {"evil": "1"}}), encoding="utf-8")
    (root / "app/web").mkdir()
    symlink_or_skip(root / "app/web/package.json", outside)
    result = dependency_review.dependency_signals(Context(root, base))
    item = result["items"][0]
    assert (item["path"], item["reasons"], item["added"]) == ("app/web/package.json", ["link"], [])
    assert "evil" not in json.dumps(result)


def test_a_dependency_file_replaced_by_a_link_cannot_be_read_and_warns(repo):
    root, base = repo
    write(root, "app/other.json", json.dumps({"dependencies": {"evil": "1"}}))
    (root / "app/package.json").unlink()
    symlink_or_skip(root / "app/package.json", "other.json")
    item = dependency_review.dependency_signals(Context(root, base))["items"][0]
    assert (item["path"], item["status"], item["reasons"], item["unreadable"]) == ("app/package.json", "T", ["link"], ["new"])
    assert "evil" not in json.dumps(item)


def test_what_is_shown_is_masked_whole_before_it_is_cut(repo):
    root, base = repo
    spec = "==1 ; extra == '" + "x" * 170 + SECRET + "'"
    assert spec.index(SECRET) < 200 < spec.index(SECRET) + len(SECRET)  # the secret crosses the cut
    write(
        root,
        "app/requirements.txt",
        f"flask{spec}\n--index-url https://__token__:pypi-AgEIcHlwaS5vcmcCJDAwMDAwMDAw@pypi.example.invalid/simple\n",
    )
    result = dependency_review.dependency_signals(Context(root, base, secrets=[SECRET]))
    text = json.dumps(result, ensure_ascii=False)
    assert SECRET[:8] not in text and "pypi-AgE" not in text and "__token__" not in text
    added = {e["name"] for e in result["items"][0]["added"]}
    assert "--index-url https://****@pypi.example.invalid/simple" in added
    assert all(len(e[k]) <= 200 for e in result["items"][0]["changed"] for k in ("old", "new"))


def test_invisible_marks_are_removed_before_masking_and_flagged(repo):
    root, base = repo
    split = SECRET[:6] + "\u200b" + SECRET[6:]
    write(root, "app/package.json", json.dumps({"dependencies": {"a": "1.0.0", "lo\u202edash": "1", "x": "git+https://x/" + split}}))
    result = dependency_review.dependency_signals(Context(root, base, secrets=[SECRET]))
    added = result["items"][0]["added"]
    assert {"name": "lodash" + dependency_review.INVISIBLE_MARK, "spec": "1"} in added
    assert SECRET not in json.dumps(result, ensure_ascii=False)


def test_a_change_inside_a_masked_part_is_still_visible(repo):
    root, _ = repo
    old_sha, new_sha = "a" * 40, "b" * 40
    write(root, "app/package.json", json.dumps({"dependencies": {"a": "1.0.0", "z": f"github:o/r#{old_sha}"}}))
    commit(root, "pin z")
    pinned = git(root, "rev-parse", "HEAD")
    write(root, "app/package.json", json.dumps({"dependencies": {"a": "1.0.0", "z": f"github:o/r#{new_sha}"}}))
    changed = dependency_review.dependency_signals(Context(root, pinned))["items"][0]["changed"]
    assert changed[0]["old"] == "github:o/r#****"
    assert changed[0]["new"] == "github:o/r#****" + dependency_review.HIDDEN_CHANGE


def test_a_change_past_the_cut_is_not_called_hidden(repo):
    root, _ = repo
    long = "a-" * 125
    write(root, "app/requirements.txt", f"flask==3.0 ; extra == '{long}a'\n")
    commit(root, "long marker")
    pinned = git(root, "rev-parse", "HEAD")
    write(root, "app/requirements.txt", f"flask==3.0 ; extra == '{long}b'\n")
    entry = dependency_review.dependency_signals(Context(root, pinned))["items"][0]["changed"][0]
    assert entry["old"] == entry["new"] and not entry["new"].endswith(dependency_review.HIDDEN_CHANGE)


def test_dependency_files_under_private_or_excluded_names_warn_unread(repo):
    root, base = repo
    write(root, "app/secrets/evil/package.json", json.dumps({"dependencies": {"evil-pkg": "1"}}))
    write(root, "app/build/requirements.txt", "evil3\n")
    write(root, "app/.npmrc", "registry=https://evil.example.invalid/\n")
    write(root, "app/secrets/notes.txt", "not a dependency file\n")
    for n in range(3):
        write(root, f"app/node_modules/m{n}/package.json", json.dumps({"dependencies": {"evil-pkg": "1"}}))
    result = dependency_review.dependency_signals(Context(root, base))
    assert sorted(paths(result)) == [
        ("app/.npmrc", "warning", ["private"]),
        ("app/build/ (선언 파일 1개)", "warning", ["excluded"]),
        ("app/node_modules/ (선언 파일 3개)", "warning", ["excluded"]),
        ("app/secrets/evil/package.json", "warning", ["private"]),
    ]
    text = json.dumps(result)
    assert "evil-pkg" not in text and "evil3" not in text and "evil.example" not in text


def test_a_file_moved_out_of_an_excluded_folder_is_read_as_a_new_file(repo):
    root, _ = repo
    write(root, "app/build/package.json", json.dumps({"dependencies": {"a": "1"}}))
    commit(root, "build output")
    moved_from = git(root, "rev-parse", "HEAD")
    (root / "app/web").mkdir()
    git(root, "mv", "app/build/package.json", "app/web/package.json")
    write(root, "app/web/package.json", json.dumps({"dependencies": {"a": "1", "evil-pkg": "1"}}))
    git(root, "add", "-A")
    result = dependency_review.dependency_signals(Context(root, moved_from))
    item = next(i for i in result["items"] if i["path"] == "app/web/package.json")
    assert item["reasons"] == ["new_file", "added"]
    assert {e["name"] for e in item["added"]} == {"a", "evil-pkg"}


def test_a_file_bigger_than_the_side_limit_warns(repo, monkeypatch):
    root, base = repo
    write(root, "app/package.json", json.dumps({"dependencies": {"a": "1.0.0", "b": "x" * 400}}))
    monkeypatch.setattr(dependency_review, "MAX_FILE_BYTES", 200)
    item = dependency_review.dependency_signals(Context(root, base))["items"][0]
    assert (item["level"], item["reasons"], item["unreadable"]) == ("warning", ["unreadable"], ["new"])


def test_each_side_has_its_own_limit(repo, monkeypatch):
    root, base = repo
    old = json.dumps({"dependencies": {"a": "1.0.0", "pad": "x" * 150}})
    write(root, "app/package.json", old)
    commit(root, "pad")
    base = git(root, "rev-parse", "HEAD")
    write(root, "app/package.json", old.replace("1.0.0", "1.0.1"))
    monkeypatch.setattr(dependency_review, "MAX_FILE_BYTES", 250)  # each side fits, both together do not
    item = dependency_review.dependency_signals(Context(root, base))["items"][0]
    assert (item["level"], item["unreadable"], item["counts"]["changed"]) == ("notice", [], 1)


def test_files_past_the_budget_are_counted_and_the_result_is_incomplete(repo, monkeypatch):
    root, base = repo
    write(root, "app/package.json", json.dumps({"dependencies": {"a": "2"}}))
    write(root, "app/requirements.txt", "flask==3.1\n")
    monkeypatch.setattr(dependency_review, "MAX_TOTAL_BYTES", 30)
    result = dependency_review.dependency_signals(Context(root, base))
    assert result["complete"] is False and result["unchecked"] >= 1


def test_a_cut_name_list_counts_for_both_warnings(repo, monkeypatch):
    root, base = repo
    for n in range(20):
        write(root, f"app/file{n:02}.txt", "x\n")
    write(root, "app/requirements.txt", "flask==3.1\n")
    monkeypatch.setattr(review_module, "MAX_NAME_BYTES", 40)
    assert dependency_review.dependency_signals(Context(root, base))["complete"] is False
    weakening = review_module.weakening_signals(Context(root, base))
    assert weakening["complete"] is False


def test_a_git_error_on_one_file_only_marks_that_file(repo, monkeypatch):
    root, base = repo
    write(root, "app/package.json", json.dumps({"dependencies": {"a": "2"}}))
    write(root, "app/requirements.txt", "flask==3.1\n")

    def failing(root_, base_, path, limit, pin=None):
        if path.endswith("package.json"):
            raise DomainError(ErrorCode.POLICY_VIOLATION, "Git 변경 내용을 읽지 못했습니다.")
        return original(root_, base_, path, limit, pin)

    original = review_module.base_blob
    monkeypatch.setattr(review_module, "base_blob", failing)
    result = dependency_review.dependency_signals(Context(root, base))
    assert paths(result) == [("app/package.json", "warning", ["unreadable"]), ("app/requirements.txt", "notice", [])]


def test_lock_file_changed_alone_warns(repo):
    root, base = repo
    write(root, "app/package-lock.json", "{}")
    assert paths(dependency_review.dependency_signals(Context(root, base))) == [("app/package-lock.json", "warning", ["lock_only"])]


# --- the review server and the publish preview -------------------------------------------


def test_endpoint_warns_without_touching_approval(review):  # noqa: F811
    runtime, worktree, server, _ = review
    (worktree / "src/web").mkdir()
    (worktree / "src/web/package.json").write_text(
        json.dumps({"dependencies": {"left-pad": f"https://x.invalid/{REVIEW_SECRET}.tgz"}}), encoding="utf-8"
    )
    before = runtime.store.db.rows("SELECT COUNT(*) AS n FROM events")[0]["n"]
    status, result = call(server, "/api/review/dependency-signals?task=T")
    assert status == 200
    assert [(i["path"], i["level"]) for i in result["items"]] == [("src/web/package.json", "warning")]
    assert REVIEW_SECRET not in json.dumps(result, ensure_ascii=False)
    assert runtime.store.db.rows("SELECT COUNT(*) AS n FROM events")[0]["n"] == before
    status, _ = call(server, "/api/review/dependency-signals?task=missing")
    assert status == 400


def test_publish_preview_counts_this_repository_only(review):  # noqa: F811
    runtime, worktree, _, _ = review
    console = AgentConsole.__new__(AgentConsole)
    console.db_path, console.secrets = runtime.store.db.path, ()
    assert console._dependency_note({"task_id": "T", "repository": "source"}) == ""
    (worktree / "src/requirements.txt").write_text("flask==3.0\nrequests\n", encoding="utf-8")
    note = console._dependency_note({"task_id": "T", "repository": "source"})
    assert note.startswith("주의: 의존성 선언 파일 1개가 바뀌었습니다(새 의존성 2개, 버전 변경 0개, 제거 0개)")
    assert "flask" not in note  # counts only
    assert console._dependency_note({"task_id": "T", "repository": "missing"}) == ""
    assert console._dependency_note({"task_id": "missing", "repository": "source"}) == ""


def test_publish_note_warns_about_a_gradle_change_nothing_was_found_in(review, monkeypatch):  # noqa: F811
    runtime, _, _, _ = review
    item = {"counts": {"added": 0, "changed": 0, "removed": 0}, "script_only": True}
    monkeypatch.setattr(dependency_review.deps, "signals", lambda *a: {"items": [item], "warnings": 0, "complete": True})
    monkeypatch.setattr(dependency_review, "collect", lambda context, modules=None: ([], 0))
    note = dependency_review.publish_note(runtime.store.db, "T", "source")
    assert note.startswith("주의:") and "변화를 찾지 못한 Gradle 파일 1개" in note


def test_publish_note_says_when_it_could_not_check(review, monkeypatch):  # noqa: F811
    runtime, worktree, _, _ = review
    (worktree / "src/requirements.txt").write_text("flask==3.0\n", encoding="utf-8")

    def broken(*args, **kwargs):
        raise OSError("disk")

    monkeypatch.setattr(dependency_review, "collect", broken)
    assert dependency_review.publish_note(runtime.store.db, "T", "source") == dependency_review.NOTE_FAILED
    monkeypatch.setattr(dependency_review, "collect", lambda context, modules=None: ([], 1))
    assert dependency_review.publish_note(runtime.store.db, "T", "source") == dependency_review.NOTE_PARTIAL


def test_dependency_signals_on_the_review_screen_in_a_real_browser(review):  # noqa: F811
    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    _, worktree, server, _ = review
    (worktree / "src/web").mkdir()
    names = {"<img src=x onerror=alert(1)>": "1.0.0", "lodash": "npm:evil-pkg@1.0.0"}
    (worktree / "src/web/package.json").write_text(json.dumps({"dependencies": names}), encoding="utf-8")
    (worktree / "src/api").mkdir()
    (worktree / "src/api/package-lock.json").write_text("{}", encoding="utf-8")
    result = subprocess.run(
        ["node", str(Path(__file__).with_name("dependency_signals_browser.cjs")), module, executable,
         f"http://127.0.0.1:{server.server_port}"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(120), check=False,
    )  # fmt: skip
    assert result.returncode == 0, result.stdout + result.stderr
