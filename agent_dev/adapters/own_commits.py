"""The commits DevRoster's publish made itself (T-103, T-60 D13 revised by its D2).

A ``DevRoster-Task`` trailer alone proves nothing: a role, hook or check can write it. A commit
counts as DevRoster's only when DevRoster's own ``git commit`` made it during a publish, which is
recorded as events around that step, before anything is pushed or written into a pull request:

- ``PublishCommitStarted {repository, parent}`` just before the commit step;
- ``PublishCommitCreated {repository, sha}`` right after it; ``sha`` is None when nothing was
  committed (the publish never accepts whatever HEAD happens to be).

A crash between the commit and its record is recovered on the next publish only when HEAD is a
single-parent commit on the recorded parent carrying this task's trailer. Tasks published before
these records existed keep their recorded commit SHAs (events older than the first start).
"""

import json
import sqlite3

from agent_dev.adapters.worktrees import OWN_TRAILER, git
from agent_dev.domain.errors import DomainError, ErrorCode

STARTED = "PublishCommitStarted"
CREATED = "PublishCommitCreated"
EARLIER = ("LocalCommitCreated", "PullRequestCreated")  # what a publish recorded before T-103


def _events(db, task_id, kinds):
    marks = ",".join("?" for _ in kinds)
    rows = db.rows(
        f"SELECT version, kind, payload_json FROM events WHERE aggregate_id=? AND kind IN ({marks}) ORDER BY version",
        (task_id, *kinds),
    )
    return [(row["version"], row["kind"], json.loads(row["payload_json"])) for row in rows]


def shas(db, task_id) -> frozenset:
    """Full SHAs of the commits DevRoster made for this task. Unreadable means none (more warnings)."""
    try:
        events = _events(db, task_id, (STARTED, CREATED, *EARLIER))
    except (sqlite3.Error, ValueError, TypeError):
        return frozenset()
    starts = [version for version, kind, _ in events if kind == STARTED]
    boundary = starts[0] if starts else None
    own = set()
    for version, kind, payload in events:
        sha = payload.get("sha") if isinstance(payload, dict) else None
        if not isinstance(sha, str) or not sha:
            continue
        if kind == CREATED or (kind in EARLIER and (boundary is None or version < boundary)):
            own.add(sha)
    return frozenset(own)


def _record(store, lease, task_id, kind, payload):
    with store.db.transaction() as sql:
        store.assert_change_allowed(task_id, sql)
        store.assert_lease(sql, lease)
        store._event(sql, task_id, kind, payload)


def _open_parent(db, task_id, repository):
    """The parent of this repository's last start that has no created record yet, else None."""
    parent = None
    for _, kind, payload in _events(db, task_id, (STARTED, CREATED)):
        if payload.get("repository") != repository:
            continue
        parent = payload.get("parent") if kind == STARTED else None
    return parent


def _is_own_commit_on(worktree, task_id, parent, pin=None):
    try:
        head = git(worktree, "rev-parse", "HEAD", pin=pin)
        line = git(worktree, "rev-list", "--parents", "-n", "1", "HEAD", pin=pin).split()
        trailers = git(worktree, "log", "-1", f"--format=%(trailers:key={OWN_TRAILER},valueonly,separator=%x1d)", "HEAD",
                       pin=pin)  # fmt: skip
    except DomainError:
        return None
    single_parent_on = line == [head, parent] and head != parent  # no merge, no root, no reuse
    return head if single_parent_on and task_id in [value.strip() for value in trailers.split("\x1d")] else None


def recover(store, lease, task_id, repository, worktree, pin=None):
    """Close a start left open by a crash between DevRoster's commit and its record. ``pin``
    (git_store.Pin): the worktree's own Git folders, never its ``.git`` (T-160 PR-3c)."""
    parent = _open_parent(store.db, task_id, repository)
    if parent is None:
        return
    head = _is_own_commit_on(worktree, task_id, parent, pin)
    payload = {"repository": repository, "sha": head}
    if head:
        payload["recovered"] = True
    _record(store, lease, task_id, CREATED, payload)


def commit(store, lease, task_id, repository, worktree, step, pin=None):
    """Run DevRoster's commit ``step`` (returns a PublishResult) between its two records."""
    recover(store, lease, task_id, repository, worktree, pin)
    parent = git(worktree, "rev-parse", "HEAD", pin=pin)
    _record(store, lease, task_id, STARTED, {"repository": repository, "parent": parent})
    try:
        result = step()
    except BaseException:
        try:
            unchanged = git(worktree, "rev-parse", "HEAD", pin=pin) == parent
        except DomainError:
            unchanged = False
        if unchanged:  # nothing was committed: close the start so no later commit can claim it
            _record(store, lease, task_id, CREATED, {"repository": repository, "sha": None})
        raise
    sha = git(worktree, "rev-parse", "HEAD", pin=pin) if result.committed else None
    _record(store, lease, task_id, CREATED, {"repository": repository, "sha": sha})
    return result


# T-161: the GitHub repository a publish's gh calls name, recorded before the first of them.
TARGET = "PublishTargetChosen"
TARGET_CHANGED = (
    "처음 게시할 때 정한 GitHub 저장소({chosen})와 지금 push 주소의 저장소({found})가 달라 게시하지 않았습니다. "
    "원격 주소를 처음대로 돌리거나 작업을 다시 승인해 주세요."
)
TARGET_UNKNOWN = (
    "이 PR은 어느 GitHub 저장소에 만들었는지 기록이 없는 이전 게시라 확인하지 않았습니다. "
    "GitHub에서 PR을 직접 확인해 처리하고, DevRoster에서는 작업을 취소한 뒤 다시 진행해 주세요."
)


def chosen_target(db, task_id, key):
    """The repository the publish with idempotency ``key`` chose, or None (none recorded)."""
    for _, _, payload in _events(db, task_id, (TARGET,)):
        if isinstance(payload, dict) and payload.get("key") == key and isinstance(payload.get("github_repository"), str):
            return payload["github_repository"]
    return None


def same_target(db, task_id, key, found):
    """The recorded repository of this publish (None: none recorded), refused when ``found`` differs."""
    chosen = chosen_target(db, task_id, key)
    if chosen is not None and chosen.lower() != found.lower():
        raise DomainError(ErrorCode.POLICY_VIOLATION, TARGET_CHANGED.format(chosen=chosen, found=found))
    return chosen


def keep_target(store, lease, task_id, key, repository, found):
    """Record ``found`` for this publish the first time; a retry must find the same one."""
    chosen = same_target(store.db, task_id, key, found)
    if chosen is None:
        _record(store, lease, task_id, TARGET, {"key": key, "repository": repository, "github_repository": found})
        return found
    return chosen
