"""T-103: DevRoster records the commits its publish made, so a forged trailer is never enough."""

import json
import subprocess
from pathlib import Path

import pytest
from crash_harness import FileGh, no_way_out  # noqa: F401 - no_way_out is an autouse fixture
from test_crash_recovery import publish_ready
from test_workflow_runtime import runtime, verified  # noqa: F401  (runtime is a pytest fixture)

from agent_dev.adapters import own_commits
from agent_dev.adapters.publishing import PublishAdapter

FOREIGN_HEADING = "DevRoster가 만들지 않은 커밋"


def git(root, *args):
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, encoding="utf-8"
    ).stdout.strip()


def commit(root, message):
    git(root, "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-q", "--allow-empty", "-m", message)
    return git(root, "rev-parse", "HEAD")


def events(workflow, *kinds, task="T"):
    marks = ",".join("?" for _ in kinds)
    rows = workflow.store.db.rows(
        f"SELECT kind, payload_json FROM events WHERE aggregate_id=? AND kind IN ({marks}) ORDER BY version",
        (task, *kinds),
    )
    return [(row["kind"], json.loads(row["payload_json"])) for row in rows]


def insert(workflow, kind, payload):
    with workflow.store.db.transaction() as sql:
        workflow.store._event(sql, "T", kind, payload)


def publishing_on(workflow):
    (workflow.root / "config/runtime.json").write_text(
        json.dumps({"orchestrator_v2": {"execute": True, "publish": True}}), encoding="utf-8"
    )


def test_a_local_publish_records_the_commit_it_made(runtime):  # noqa: F811
    binding = verified(runtime)
    parent = git(binding["worktree"], "rev-parse", "HEAD")
    publishing_on(runtime)
    record = PublishAdapter(runtime, external=lambda arguments: pytest.fail("no GitHub")).publish("T", "source", "p")
    head = git(binding["worktree"], "rev-parse", "HEAD")
    assert events(runtime, own_commits.STARTED, own_commits.CREATED) == [
        (own_commits.STARTED, {"repository": "source", "parent": parent}),
        (own_commits.CREATED, {"repository": "source", "sha": head}),
    ]
    assert record["foreign_commits"]["count"] == 0 and own_commits.shas(runtime.store.db, "T") == {head}


def _recording_gh(inner, bodies, paths=None):
    def call(arguments):
        if arguments[:2] == ["pr", "create"]:
            path = Path(arguments[arguments.index("--body-file") + 1])
            bodies.append(path.read_text(encoding="utf-8"))
            if paths is not None:
                paths.append(path)
        return inner(arguments)

    return call


def test_the_pull_request_body_file_is_kept_in_the_cli_folder(tmp_path):
    """T-157 2c: the body was checked (outbound_strings) and then left in the temporary folder a
    Codex role may write until the PR was made; it lives in DevRoster's CLI folder now."""
    from agent_dev.core.cli_home import app_home

    workflow, task, binding = publish_ready(tmp_path, github=True)
    bodies, paths = [], []
    external = _recording_gh(FileGh(tmp_path / "crash" / "gh.json", Path(binding["worktree"])), bodies, paths)
    PublishAdapter(workflow, external=external).publish(task, "source", "publish-1")
    base = app_home() / "cli" / "pr-body"
    assert len(paths) == 1 and paths[0].parent.parent == base and not paths[0].exists()


@pytest.mark.parametrize("manual", [False, True], ids=["clean", "with-a-manual-commit"])
def test_a_pull_request_body_names_only_commits_devroster_did_not_make(tmp_path, manual):
    workflow, task, binding = publish_ready(tmp_path, github=True)
    worktree = Path(binding["worktree"])
    extra = commit(worktree, f"manual\n\nDevRoster-Task: {task}") if manual else None  # even with a trailer
    bodies = []
    gh = _recording_gh(FileGh(tmp_path / "crash" / "gh.json", worktree), bodies)
    record = PublishAdapter(workflow, external=gh).publish(task, "source", "publish-1")
    assert len(bodies) == 1
    if manual:
        assert FOREIGN_HEADING in bodies[0] and extra[:12] in bodies[0]
        assert record["foreign_commits"]["count"] == 1
    else:
        assert FOREIGN_HEADING not in bodies[0] and record["foreign_commits"]["count"] == 0
    kinds = [kind for kind, _ in events(workflow, own_commits.STARTED, own_commits.CREATED, "PullRequestCreated", task=task)]
    assert kinds == [own_commits.STARTED, own_commits.CREATED, "PullRequestCreated"]  # recorded before the PR


def test_a_push_that_fails_is_retried_without_a_second_commit_or_a_warning(tmp_path):
    workflow, task, binding = publish_ready(tmp_path, github=True)
    worktree = Path(binding["worktree"])
    remote = tmp_path / "remote.git"
    hidden = tmp_path / "remote-away.git"
    remote.rename(hidden)  # the push fails after DevRoster committed and recorded
    bodies = []
    gh = _recording_gh(FileGh(tmp_path / "crash" / "gh.json", worktree), bodies)
    with pytest.raises(Exception):  # noqa: B017 - whatever the push failure becomes
        PublishAdapter(workflow, external=gh).publish(task, "source", "publish-1")
    hidden.rename(remote)
    record = PublishAdapter(workflow, external=gh).publish(task, "source", "publish-1")
    assert int(git(worktree, "rev-list", "--count", f"{binding['base_commit']}..HEAD")) == 1
    created = [payload["sha"] for kind, payload in events(workflow, own_commits.CREATED, task=task)]
    assert created == [git(worktree, "rev-parse", "HEAD"), None]  # the retry committed nothing
    assert record["foreign_commits"]["count"] == 0 and FOREIGN_HEADING not in bodies[-1]


def test_commits_recorded_before_these_records_existed_still_count(runtime):  # noqa: F811
    binding = verified(runtime)
    worktree = binding["worktree"]
    old = commit(worktree, "published before T-103\n\nDevRoster-Task: T")
    insert(runtime, "LocalCommitCreated", {"publish_id": "x", "sha": old})
    assert own_commits.shas(runtime.store.db, "T") == {old}
    insert(runtime, own_commits.STARTED, {"repository": "source", "parent": old})
    insert(runtime, own_commits.CREATED, {"repository": "source", "sha": None})
    later = commit(worktree, "not committed by the publish\n\nDevRoster-Task: T")
    insert(runtime, "LocalCommitCreated", {"publish_id": "y", "sha": later})  # after the boundary
    assert own_commits.shas(runtime.store.db, "T") == {old}


@pytest.fixture
def repository(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q")
    return root, commit(root, "base")


def _recover(workflow, root):
    with workflow.safety.lease("task:T") as lease:
        own_commits.recover(workflow.store, lease, "T", "source", root)
    return events(workflow, own_commits.CREATED)[-1][1]


def test_a_crash_between_the_commit_and_its_record_is_recovered(runtime, repository):  # noqa: F811
    root, parent = repository
    insert(runtime, own_commits.STARTED, {"repository": "source", "parent": parent})
    made = commit(root, "feat: x\n\nDevRoster-Task: T")
    assert _recover(runtime, root) == {"repository": "source", "sha": made, "recovered": True}
    assert own_commits.shas(runtime.store.db, "T") == {made}
    with runtime.safety.lease("task:T") as lease:  # nothing left open: no second record
        own_commits.recover(runtime.store, lease, "T", "source", root)
    assert len(events(runtime, own_commits.CREATED)) == 1


@pytest.mark.parametrize("shape", ["two-commits", "no-trailer", "other-task", "merge", "unchanged"])
def test_recovery_accepts_only_one_trailer_commit_on_the_recorded_parent(runtime, repository, shape):  # noqa: F811
    root, parent = repository
    insert(runtime, own_commits.STARTED, {"repository": "source", "parent": parent})
    if shape == "two-commits":
        commit(root, "first\n\nDevRoster-Task: T")
        commit(root, "second\n\nDevRoster-Task: T")
    elif shape == "no-trailer":
        commit(root, "feat: x")
    elif shape == "other-task":
        commit(root, "feat: x\n\nDevRoster-Task: OTHER")
    elif shape == "merge":
        git(root, "switch", "-q", "-c", "side")
        side = commit(root, "side work")
        git(root, "switch", "-q", "-")
        git(root, "-c", "user.name=T", "-c", "user.email=t@example.test", "merge", "-q", "--no-ff", "-m",
            "merge\n\nDevRoster-Task: T", side)  # fmt: skip
    assert _recover(runtime, root) == {"repository": "source", "sha": None}
    assert own_commits.shas(runtime.store.db, "T") == frozenset()


def test_a_failed_commit_step_closes_its_start_so_a_later_commit_cannot_claim_it(runtime, repository):  # noqa: F811
    root, _ = repository

    def failing_step():
        raise RuntimeError("index.lock")

    with runtime.safety.lease("task:T") as lease, pytest.raises(RuntimeError):
        own_commits.commit(runtime.store, lease, "T", "source", root, failing_step)
    assert events(runtime, own_commits.CREATED)[-1][1] == {"repository": "source", "sha": None}
    forged = commit(root, "later\n\nDevRoster-Task: T")  # what a check could write afterwards
    with runtime.safety.lease("task:T") as lease:
        own_commits.recover(runtime.store, lease, "T", "source", root)
    assert forged not in own_commits.shas(runtime.store.db, "T")


def test_unreadable_records_mean_no_own_commits(runtime):  # noqa: F811
    insert(runtime, own_commits.CREATED, {"repository": "source", "sha": "a" * 40})
    with runtime.store.db.transaction() as sql:
        sql.execute("DROP TRIGGER IF EXISTS immutable_events_v3")
        sql.execute("UPDATE events SET payload_json='not json' WHERE kind=?", (own_commits.CREATED,))
    assert own_commits.shas(runtime.store.db, "T") == frozenset()


def test_the_publish_preview_lists_a_forged_commit(runtime):  # noqa: F811
    from agent_dev.adapters.agent_console import AgentConsole

    binding = verified(runtime)
    git(binding["worktree"], "add", "-A")
    forged = commit(binding["worktree"], "feat: looks like DevRoster\n\nDevRoster-Task: T")
    console = AgentConsole.__new__(AgentConsole)
    console.db_path, console.secrets = runtime.store.db.path, ()
    assert forged[:12] in console._foreign_note({"task_id": "T", "repository": "source"})
