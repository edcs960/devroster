"""T-20 (D-19): commits on the task branch that DevRoster did not make are shown, never refused."""

import json
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import browser_timeout
from test_budget_pause import runtime_with
from test_development_review import SECRET as review_secret
from test_development_review import (
    call,
    review,  # noqa: F401  (pytest fixture)
)
from test_workflow_runtime import runtime, verified  # noqa: F401  (runtime is a pytest fixture)

from agent_dev.adapters import worktrees
from agent_dev.adapters.agent_console import AgentConsole
from agent_dev.adapters.publishing import PublishAdapter
from agent_dev.adapters.worktrees import foreign_commits

SECRET = "foreign-commit-synthetic-secret-77"
REVIEW_SECRET = review_secret  # registered by the review fixture


def git(root, *args):
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, encoding="utf-8"
    ).stdout.strip()


def commit(root, message, allow_empty=True):
    git(root, "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-q",
        *(["--allow-empty"] if allow_empty else []), "-m", message)  # fmt: skip


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    commit(root, "base")
    return {"worktree": str(root), "base_commit": git(root, "rev-parse", "HEAD")}


def test_own_commits_are_skipped_and_others_listed(repo):
    root = Path(repo["worktree"])
    commit(root, "feat: work\n\nbody\n\nDevRoster-Task: T")
    own = frozenset({git(root, "rev-parse", "HEAD")})
    commit(root, "wip from a hook")
    commit(root, "other task\n\nDevRoster-Task: OTHER")
    result = foreign_commits(repo, "T", own=own)
    assert result["count"] == 2 and result["truncated"] is False
    assert [c["subject"] for c in result["commits"]] == ["other task", "wip from a hook"]
    assert all(len(c["sha"]) == 12 for c in result["commits"])


def test_nothing_foreign_on_a_clean_branch(repo):
    assert foreign_commits(repo, "T", own=frozenset()) == {"count": 0, "commits": [], "truncated": False}


def test_subjects_are_masked_and_the_list_is_capped(repo):
    root = Path(repo["worktree"])
    commit(root, f"token {SECRET}")
    for n in range(worktrees.FOREIGN_SHOWN + 2):
        commit(root, f"c{n}")
    result = foreign_commits(repo, "T", [SECRET], own=frozenset())
    assert result["count"] == worktrees.FOREIGN_SHOWN + 3 and result["truncated"] is True
    assert len(result["commits"]) == worktrees.FOREIGN_SHOWN
    assert SECRET not in json.dumps(foreign_commits(repo, "T", [SECRET], own=frozenset()))
    every = foreign_commits(dict(repo), "T", [SECRET], own=frozenset())
    assert all(SECRET not in c["subject"] for c in every["commits"])


def test_scan_limit_marks_the_result_truncated(repo, monkeypatch):
    root = Path(repo["worktree"])
    for n in range(4):
        commit(root, f"c{n}")
    monkeypatch.setattr(worktrees, "FOREIGN_SCAN", 3)
    result = foreign_commits(repo, "T", own=frozenset())
    assert result["count"] == 3 and result["truncated"] is True


def test_errors_are_reported_not_raised(repo, tmp_path):
    assert foreign_commits({"worktree": repo["worktree"]}, "T", own=frozenset())["count"] is None
    broken = foreign_commits({"worktree": str(tmp_path / "missing"), "base_commit": repo["base_commit"]}, "T", own=frozenset())
    assert broken["count"] is None and broken["error"]


def test_review_evidence_lists_foreign_commits_without_blocking(review):  # noqa: F811
    _, worktree, server, _ = review
    commit(worktree, f"manual {REVIEW_SECRET}")
    status, evidence = call(server, "/api/review/evidence?task=T")
    assert status == 200
    found = evidence["foreign_commits"]["source"]
    # The fixture's role run commits once itself (its "committed" stage), plus this manual one.
    assert found["count"] == 2 and REVIEW_SECRET not in json.dumps(found)
    assert [c["subject"] for c in found["commits"]] == ["manual ****", "committed change"]


def test_local_publish_reports_foreign_commits_and_excludes_its_own(runtime):  # noqa: F811
    binding = verified(runtime)
    worktree = Path(binding["worktree"])
    (runtime.root / "config/runtime.json").write_text(
        json.dumps({"orchestrator_v2": {"execute": True, "publish": True}}), encoding="utf-8"
    )
    publishing = PublishAdapter(runtime, external=lambda arguments: pytest.fail("no GitHub call"))
    assert publishing.publish("T", "source", "dry", dry_run=True)["foreign_commits"]["count"] == 0
    record = publishing.publish("T", "source", "local-1")
    assert record["foreign_commits"]["count"] == 0  # DevRoster's own commit carries the trailer
    assert "DevRoster-Task: T" in git(worktree, "log", "-1", "--format=%B")


def test_pull_request_body_lists_short_shas_only(runtime):  # noqa: F811
    verified(runtime)
    publishing = PublishAdapter(runtime)
    foreign = {"count": 2, "commits": [{"sha": "aaaaaaaaaaaa", "subject": "secret-ish"}, {"sha": "bbbbbbbbbbbb", "subject": "x"}], "truncated": False}
    body = publishing.pull_request_body("T", "title\n\nexplained", foreign)
    assert "aaaaaaaaaaaa, bbbbbbbbbbbb" in body and "secret-ish" not in body
    assert "커밋" in body or "Commits not made by DevRoster" in body
    assert "not made" not in publishing.pull_request_body("T", "title", {"count": 0, "commits": []})


GATE_COMMITS = [
    sys.executable,
    "-c",
    (
        "import subprocess,sys; subprocess.run(['git','-c','user.name=t','-c','user.email=t@e.t','commit',"
        "'--allow-empty','-qm','sneaky'], check=True); sys.exit(1)"
    ),
]


def test_red_check_gate_that_commits_blocks_instead_of_passing(tmp_path, monkeypatch):
    """Where the gate runs without isolation (off, Windows, no tool): its commit is caught. An
    isolated gate cannot write the Git folder at all (test_gate_sandbox_os)."""
    from agent_dev.adapters import gate_sandbox
    from agent_dev.adapters.workflow_definitions import preset as real_preset

    monkeypatch.setattr(gate_sandbox, "available", lambda **k: (None, "격리 없는 실행 시험"))

    runtime_ = runtime_with(tmp_path, {"estimated_budget": 100.0, "price_book": []}, real_preset("test-first"), gate=GATE_COMMITS)

    class Runner:
        def __init__(self):
            self.calls = []

        def execute(self, request):
            from agent_dev.domain.contracts import PhaseResult

            self.calls.append(request.phase_id)
            return PhaseResult('```json\n{"handoff_status":"pass","summary":"ok"}\n```', provider="codex_cli")

    runner = Runner()
    result = runtime_.execute("T", "run", runner=runner)
    assert result["state"] == "blocked"
    assert "developer" not in runner.calls
    finished = runtime_.store.db.rows(
        "SELECT payload_json FROM events WHERE aggregate_id='T' AND kind='WorkflowVerificationFinished'"
    )
    gates = json.loads(finished[-1]["payload_json"])["gates"]
    assert {"gate": "commit_unchanged", "passed": False} == {k: g[k] for g in gates if g["gate"] == "commit_unchanged" for k in ("gate", "passed")}


def test_agent_console_publish_preview_warns(runtime, monkeypatch):  # noqa: F811
    binding = verified(runtime)
    commit(Path(binding["worktree"]), "manual commit")
    console = AgentConsole.__new__(AgentConsole)
    console.db_path, console.secrets = runtime.store.db.path, ()
    note = console._foreign_note({"task_id": "T", "repository": "source"})
    assert "DevRoster가 만들지 않은 커밋 1개" in note
    assert console._foreign_note({"task_id": "T", "repository": "missing"}) == ""


def test_review_screen_shows_foreign_commits_in_a_real_browser(review):  # noqa: F811
    import os
    import shutil

    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    _, worktree, server, _ = review
    commit(worktree, "<img src=x onerror=alert(1)> " + "long subject " * 20)
    result = subprocess.run(
        ["node", str(Path(__file__).with_name("foreign_commits_browser.cjs")), module, executable,
         f"http://127.0.0.1:{server.server_port}"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(120), check=False,
    )  # fmt: skip
    assert result.returncode == 0, result.stdout + result.stderr


def test_control_characters_in_a_subject_cannot_forge_a_record(repo, tmp_path):
    root = Path(repo["worktree"])
    message = tmp_path / "message.txt"
    message.write_bytes(f"normal\x1e{SECRET}\x1fforged\x1d\x00".replace("\x00", "").encode())
    git(root, "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-q", "--allow-empty", "-F", str(message))
    result = foreign_commits(repo, "T", [SECRET], own=frozenset())
    assert result["count"] == 1 and SECRET not in json.dumps(result)
    assert all(len(c["sha"]) == 12 and int(c["sha"], 16) >= 0 for c in result["commits"])


def test_output_limit_before_one_whole_commit_is_a_warning_not_none(repo, monkeypatch):
    commit(Path(repo["worktree"]), "x" * 400)
    monkeypatch.setattr(worktrees, "FOREIGN_BYTES", 100)
    result = foreign_commits(repo, "T", own=frozenset())
    assert result["count"] is None and result["error"] and result["truncated"] is True


# --- T-103: a forged trailer is not enough; DevRoster records the commits it made -------------


def _publish_ready(workflow):
    (workflow.root / "config/runtime.json").write_text(
        json.dumps({"orchestrator_v2": {"execute": True, "publish": True}}), encoding="utf-8"
    )


def test_a_forged_trailer_commit_of_every_change_is_still_listed(runtime):  # noqa: F811
    """F-9: the AI commits all its changes under DevRoster's trailer before verification, so the
    publish has nothing left to commit. That commit is not DevRoster's and must be listed."""
    binding = verified(runtime)
    worktree = Path(binding["worktree"])
    git(worktree, "add", "-A")
    commit(worktree, "feat: looks like DevRoster\n\nDevRoster-Task: T", allow_empty=False)
    forged = git(worktree, "rev-parse", "HEAD")
    assert runtime.execute("T", "verify-twice", verify=True)["passed"]
    _publish_ready(runtime)
    record = PublishAdapter(runtime, external=lambda arguments: pytest.fail("no GitHub call")).publish(
        "T", "source", "local-forged"
    )
    assert record["foreign_commits"]["count"] == 1
    assert record["foreign_commits"]["commits"][0]["sha"] == forged[:12]


def test_a_trailer_alone_or_a_recorded_sha_alone_is_not_own(repo):
    root = Path(repo["worktree"])
    commit(root, "forged\n\nDevRoster-Task: T")
    forged = git(root, "rev-parse", "HEAD")
    commit(root, "recorded but without the trailer")
    bare = git(root, "rev-parse", "HEAD")
    commit(root, "real\n\nDevRoster-Task: T")
    real = git(root, "rev-parse", "HEAD")
    result = foreign_commits(repo, "T", own=frozenset({bare, real}))
    assert [c["sha"] for c in result["commits"]] == [bare[:12], forged[:12]]
    with pytest.raises(TypeError):
        foreign_commits(repo, "T")  # a caller that forgets own must not fall back to trailers
