"""Per-attempt worktree deltas, shared by host and native CLI policy checks."""

import subprocess
from pathlib import Path

from agent_dev.core.io import replace_file
from agent_dev.domain.content import content_digest
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.role_policy import REVERTS, listed, path_refusal, validate_changes

# Every git call here skips the repository's core.fsmonitor command (a role could set one).
NO_FSMONITOR = ("-c", "core.fsmonitor=false")
# The ignored-file part of a capture (T-31): a repository name never holds NUL.
IGNORED = "\0ignored"


class Capture(dict):
    """A capture with its ignored-file part. Equality is the tracked files' (``capture() !=
    before`` callers keep their meaning); the ignored part is judged only by ``enforce``, against
    the first capture's own clock (racy content hashes)."""

    def _tracked(self):
        return {k: v for k, v in self.items() if k != IGNORED}

    def __eq__(self, other):
        if not isinstance(other, dict):
            return NotImplemented
        return self._tracked() == {k: v for k, v in other.items() if k != IGNORED}

    def __ne__(self, other):
        equal = self.__eq__(other)
        return equal if equal is NotImplemented else not equal

    __hash__ = None  # type: ignore[assignment]


def capture(bindings, ignored=False):
    """{repository: {path: (digest, executable)}} of the listed files; ``ignored``: with the
    Git-ignored part first (Git files, worktree items, linked dependencies)."""
    result = Capture() if ignored else {}
    if ignored:
        from agent_dev.adapters.ignored_watch import snapshot

        result[IGNORED] = snapshot(bindings)
    for name, binding in bindings.items():
        root = Path(binding["worktree"]).resolve()
        files = (
            subprocess.run(
                [
                    "git",
                    *NO_FSMONITOR,
                    "-C",
                    str(root),
                    "ls-files",
                    "-z",
                    "--cached",
                    "--others",
                    "--exclude-standard",
                ],
                capture_output=True,
                check=True,
                timeout=30,
            )
            .stdout.decode(errors="surrogateescape")
            .split("\0")
        )
        state = {}
        for relative in set(files) - {""}:
            path = root / relative
            if path.is_symlink() or not path.resolve().is_relative_to(root):
                raise DomainError(
                    ErrorCode.POLICY_VIOLATION, "Worktree contains an escaping symlink."
                )
            state[relative] = (
                (content_digest(path.read_bytes()), bool(path.stat().st_mode & 0o111))
                if path.is_file()
                else None
            )
        result[name] = state
    return result


def _rest_without_git(bindings, before):
    from agent_dev.adapters import ignored_watch

    try:
        return ignored_watch.shared_without_git(bindings, before)
    except Exception:  # noqa: BLE001 -- whatever failed, the hold is never lost
        return ignored_watch.hold_everything(bindings, before)


def _with_shared(message, held):
    keys = [f"{name}: {key}" for name, parts in held.items() for key in (parts.get("shared") or {})]
    if not keys:
        return message
    from agent_dev.domain.role_policy import listed

    return (f"{message} 같은 실행에서 원본 저장소에서 연결한 의존성 폴더도 바뀌어 함께 보류했습니다({listed(keys)}). "
            "원본 저장소에서 node_modules를 지우고 의존성을 다시 설치해야 풀립니다.")


def _merged(first, second):
    """Held parts of two refusals, per repository (the first one's parts win on a clash)."""
    merged = {name: dict(parts) for name, parts in second.items()}
    for name, parts in first.items():
        merged.setdefault(name, {}).update(parts)
    return merged


def _reason(exc):
    """A refusal text: our own message, or a fixed one for a raw read error (never its text)."""
    if isinstance(exc, DomainError):
        return str(exc)
    from agent_dev.adapters.ignored_watch import UNREADABLE

    return UNREADABLE.format(path=getattr(exc, "filename", None) or type(exc).__name__)


def _narrowed(role_policy, binding):
    """The role's policy inside one repository: its module's own paths narrow every scope."""
    extra = [binding.get("allowed_paths", [])]
    narrowed = dict(role_policy, scopes=role_policy.get("scopes", []) + extra)
    if "any_of" in role_policy:
        narrowed["any_of"] = [
            dict(member, scopes=member.get("scopes", []) + extra) for member in role_policy["any_of"]
        ]
    return narrowed


def _delta(previous, current):
    return [p for p in previous.keys() | current.keys() if previous.get(p) != current.get(p)]


def judge_ignored(bindings, before_ignored, accepted=None):
    """The ignored part since ``before_ignored`` (T-31): the Git files first, before any git
    command, then the worktree items removed (returned) and shared or flagged changes refused
    (``IgnoredChangesRefused``). Also used for stretches of attempts that never reached a check."""
    from agent_dev.adapters import ignored_watch

    try:
        ignored_watch.check_git(bindings, before_ignored)
    except ignored_watch.IgnoredChangesRefused as refusal:
        # The rest of this run is judged too, without git: the linked dependencies now, the
        # worktree items once the Git part is back (before anything runs again).
        held = _merged(refusal.held, _rest_without_git(bindings, before_ignored))
        raise ignored_watch.IgnoredChangesRefused(_with_shared(str(refusal), held), held, git=True, complete=False) from None
    except ignored_watch.READ_ERRORS as exc:
        # The Git part could not be read (too large, unreadable, a config Git cannot parse):
        # held at the trusted state, and no git command runs.
        held = _merged(ignored_watch.hold_git(before_ignored), _rest_without_git(bindings, before_ignored))
        raise ignored_watch.IgnoredChangesRefused(_with_shared(_reason(exc), held), held, git=True, complete=False) from None
    try:
        after_ignored = ignored_watch.snapshot(bindings, t0=before_ignored["t0"], known=before_ignored)
    except ignored_watch.READ_ERRORS as exc:
        # What changed is unknown: the linked dependencies are held first (until made again),
        # then the worktree items go; this check is not marked complete.
        held = ignored_watch.hold_after_failure(bindings, before_ignored)
        message = _reason(exc)
        for name, left in ignored_watch.clear_items(bindings, before_ignored).items():
            held.setdefault(name, {})["remove"] = dict(left, shared=[])
            what = left["worktree"] or ["(무시 파일 목록)"]
            message += " " + ignored_watch.NOT_REMOVED.format(path=ignored_watch.listed(what))
        raise ignored_watch.IgnoredChangesRefused(message, held, complete=False) from None
    return ignored_watch.settle(bindings, before_ignored, after_ignored, accepted)


def enforce(bindings, before, role_policy, module=None, reverts=False, report=None):
    """Refuse changes since ``before`` that the role may not make.

    ``reverts``: the caller keeps what is needed to undo them, so the message says that
    resuming puts the files back instead of asking the user to do it.
    With an ignored part in ``before`` (T-31) the Git files are judged first, before any git
    command, then the role's ignored worktree items are removed (``report["removed"]``) and
    shared or flagged changes refused (``IgnoredChangesRefused``), then the tracked files.
    """
    if IGNORED in before:
        removed = judge_ignored(bindings, before[IGNORED])
        if report is not None:
            report["removed"] = removed
    after = capture(bindings)
    for name, binding in bindings.items():
        delta = _delta(before.get(name, {}), after.get(name, {}))
        if not delta:
            continue
        if module and name != module:
            undo = (
                REVERTS.format(what="위 변경을")
                if reverts
                else "작업 폴더에서 그 변경을 되돌린 뒤 이어서 실행하세요."
            )
            raise DomainError(
                ErrorCode.POLICY_VIOLATION,
                f"이 단계는 '{module}' 모듈만 바꿀 수 있는데 '{name}' 모듈의 파일을 바꿨습니다: "
                f"{listed(delta)}. {undo} "
                "그 모듈도 바꿔야 하면 개발 흐름에서 그 모듈을 맡는 단계를 두고 계획을 새로 승인하세요.",
            )
        validate_changes(
            Path(binding["worktree"]), delta, _narrowed(role_policy, binding), reverts=reverts
        )
    return after


def refused_changes(bindings, before, role_policy, module=None):
    """{repository: [paths]} changed since ``before`` that ``enforce`` refuses."""
    after = capture(bindings)
    result = {}
    for name, binding in bindings.items():
        delta = _delta(before.get(name, {}), after.get(name, {}))
        if not (module and name != module):
            root, narrowed = Path(binding["worktree"]), _narrowed(role_policy, binding)
            delta = [p for p in delta if path_refusal(root, p, narrowed)]
        if delta:
            result[name] = sorted(delta)
    return result


def refused_between(bindings, before, after, role_policy, module=None):
    """{repository: [paths]} changed between two captures that ``enforce`` would refuse (a stretch
    of an attempt that never reached its check: compared stretch by stretch, so A→B→A is seen)."""
    result = {}
    for name, binding in bindings.items():
        delta = _delta(before.get(name, {}), after.get(name, {}))
        if not (module and name != module):
            root, narrowed = Path(binding["worktree"]), _narrowed(role_policy, binding)
            delta = [p for p in delta if path_refusal(root, p, narrowed)]
        if delta:
            result[name] = sorted(delta)
    return result


def refused_hold(node_id, attempt_id, baseline, before, refused):
    """The RefusedChangesHeld payload for paths a role was not allowed to change."""
    return {
        "attempt_id": attempt_id,
        "node_id": node_id,
        "baseline": baseline,
        "paths": refused,
        # Enough to tell on the next run whether the user already put a file back.
        # A path that is not listed did not exist before the attempt.
        "before": {
            name: {path: before[name][path] for path in paths if before.get(name, {}).get(path)}
            for name, paths in refused.items()
        },
    }


# Interrupted attempts ------------------------------------------------------------------
# A role that crashes never reaches enforce(), and the next run would capture its leftovers
# as the new baseline. Each attempt therefore stores where it started: the file digests
# (to find what changed) and a Git tree of the whole worktree (to put changed paths back
# without touching the index or the work of earlier roles, which stays uncommitted).


def _attempts_dir(bindings):
    first = next(iter(bindings.values()))
    return Path(first["worktree"]).resolve().parent / ".attempts"


def _git(root, *arguments, env=None, check=True):
    return subprocess.run(
        ["git", *NO_FSMONITOR, "-C", str(root), *arguments],
        capture_output=True,
        text=True, encoding="utf-8", errors="surrogateescape",
        timeout=120,
        check=check,
        env=env,
    )


def _listed(root):
    output = subprocess.run(
        ["git", *NO_FSMONITOR, "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        capture_output=True, check=True, timeout=30,
    ).stdout.decode(errors="surrogateescape")
    return sorted(set(output.split("\0")) - {""})


def worktree_tree(binding):
    """A tree of the worktree's files as they are on disk now, index untouched.

    Blobs are hashed without Git's filters (``--no-filters``): ``git add`` would store the
    line-ending-converted form (core.autocrlf, .gitattributes eol/text), and putting a file back
    from it would not give its bytes before the attempt.
    """
    import os
    import tempfile

    root = Path(binding["worktree"]).resolve()
    paths = [p for p in _listed(root) if (root / p).is_file() and not (root / p).is_symlink()]
    records = []
    for start in range(0, len(paths), 200):
        chunk = paths[start : start + 200]
        hashes = _git(root, "hash-object", "-w", "--no-filters", "--", *chunk).stdout.split()
        for relative, sha in zip(chunk, hashes, strict=True):
            mode = "100755" if (root / relative).stat().st_mode & 0o111 else "100644"
            records.append(f"{mode} {sha}\t{relative}\0")
    with tempfile.TemporaryDirectory(prefix="devroster-index-") as folder:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(folder) / "index"))
        subprocess.run(
            ["git", *NO_FSMONITOR, "-C", str(root), "update-index", "-z", "--add", "--index-info"],
            input="".join(records).encode(errors="surrogateescape"),
            capture_output=True, check=True, timeout=120, env=env,
        )
        return _git(root, "write-tree", env=env).stdout.strip()


def _modes(binding):
    """Permission bits of every listed file, so a put-back file gets its own (0600 stays 0600)."""
    import stat

    root = Path(binding["worktree"]).resolve()
    result = {}
    for relative in _listed(root):
        path = root / relative
        if path.is_file() and not path.is_symlink():
            result[relative] = stat.S_IMODE(path.stat().st_mode)
    return result


def save_baseline(bindings, attempt_id, before, extra=None):
    import json

    if not bindings:
        return
    folder = _attempts_dir(bindings)
    folder.mkdir(parents=True, exist_ok=True)
    trees = {name: worktree_tree(binding) for name, binding in bindings.items()}
    data = {
        # The ignored part (T-31): fingerprints and its clock, for checking this attempt later.
        "ignored": before.get(IGNORED),
        "capture": {
            name: {p: list(v) if v else None for p, v in files.items()}
            for name, files in before.items()
            if name != IGNORED
        },
        "trees": trees,
        # Format 2: trees hold the files' own bytes and modes their permission bits. A baseline
        # written before has neither and is put back with git restore as then.
        "format": 2,
        "modes": {name: _modes(binding) for name, binding in bindings.items()},
        # The policy this baseline's changes are judged with later (T-31 part 2: the direct
        # check's policy, readonly for a format repair), and its module.
        **(extra or {}),
    }
    (folder / f"{attempt_id}.json").write_text(json.dumps(data), encoding="utf-8")


def has_baseline(bindings, attempt_id):
    return bool(bindings) and (_attempts_dir(bindings) / f"{attempt_id}.json").is_file()


def backup_dir(bindings, name):
    """Where copies of files that are about to be put back are kept."""
    return _attempts_dir(bindings) / name


def load_baseline(bindings, attempt_id):
    import json

    path = _attempts_dir(bindings) / f"{attempt_id}.json" if bindings else None
    if path is None or not path.is_file():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    data["capture"] = {
        name: {p: tuple(v) if v else None for p, v in files.items()} for name, files in data["capture"].items()
    }
    return data


def changed_since(bindings, before):
    """{repository: [paths]} that differ from ``before``."""
    after = capture(bindings)
    result = {}
    for name in bindings:
        previous, current = before.get(name, {}), after.get(name, {})
        delta = sorted(p for p in previous.keys() | current.keys() if previous.get(p) != current.get(p))
        if delta:
            result[name] = delta
    return result


def restore_paths(bindings, baseline, changed, backup):
    """Put ``changed`` paths back to the attempt's start; current files are copied to ``backup``."""
    import shutil

    for name in changed:
        # A tree Git has since pruned would make every path look new and get it deleted.
        _git(Path(bindings[name]["worktree"]).resolve(), "cat-file", "-e", baseline["trees"][name] + "^{tree}")
    for name, paths in changed.items():
        root = Path(bindings[name]["worktree"]).resolve()
        tree = baseline["trees"][name]
        for relative in paths:
            current = root / relative
            if current.is_file() and not current.is_symlink():
                target = Path(backup) / name / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(current, target)
        known = [p for p in paths if _git(root, "cat-file", "-e", f"{tree}:{p}", check=False).returncode == 0]
        # New paths go first: on a case-insensitive file system "config.py" may be the same file
        # as "Config.py", and deleting it after the restore would remove the restored file.
        for relative in paths:
            current = root / relative
            if relative not in known and (current.is_file() or current.is_symlink()):
                current.unlink()
        if baseline.get("format") != 2:
            for relative in known:
                _git(root, "restore", "--source", tree, "--worktree", "--", ":(literal)" + relative)
            continue
        modes = baseline.get("modes", {}).get(name, {})
        expected = baseline.get("capture", {}).get(name, {})
        for relative in known:
            _put_back(root, tree, relative, modes.get(relative))
            recorded = expected.get(relative)
            if recorded and content_digest((root / relative).read_bytes()) != recorded[0]:
                # Never report a path as put back when its bytes differ from the attempt's start.
                raise OSError(f"put-back content differs: {relative}")


def _put_back(root, tree, relative, mode):
    """Write the blob stored for ``relative`` without Git's filters, then its permission bits."""
    import os
    import tempfile

    sha = _git(root, "rev-parse", f"{tree}:{relative}").stdout.strip()
    data = subprocess.run(
        ["git", *NO_FSMONITOR, "-C", str(root), "cat-file", "blob", sha], capture_output=True, check=True, timeout=120
    ).stdout
    path = root / relative
    # A folder the role replaced with a symbolic link would send the write outside the worktree.
    for parent in reversed(path.relative_to(root).parents[:-1]):
        if (root / parent).is_symlink():
            raise OSError(f"put-back path goes through a symbolic link: {relative}")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        path.unlink()
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".devroster-restore-")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
        if mode is None:
            entry = _git(root, "ls-tree", tree, "--", relative).stdout.split()
            mode = 0o755 if entry and entry[0] == "100755" else 0o644
        os.chmod(temporary, mode)
        replace_file(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def ignored_paths(root, paths):
    """Of ``paths`` (relative), those Git ignores in this worktree (a structured edit there would
    be written after the role's check and never reviewed or published)."""
    if not paths:
        return []
    run = subprocess.run(
        ["git", "-c", "core.fsmonitor=false", "-C", str(root), "check-ignore", "-z", "--stdin"],
        input="\0".join(paths).encode("utf-8", "surrogateescape") + b"\0",
        capture_output=True, timeout=60, check=False,
    )  # fmt: skip
    if run.returncode not in (0, 1):
        from agent_dev.adapters.ignored_watch import UNREADABLE

        raise DomainError(ErrorCode.POLICY_VIOLATION, UNREADABLE.format(path=str(root)))
    return sorted({p for p in run.stdout.decode("utf-8", "surrogateescape").split("\0") if p})

