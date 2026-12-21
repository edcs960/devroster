"""Per-attempt worktree deltas, shared by host and native CLI policy checks."""

import hashlib
import os
import stat
import subprocess
import tempfile
from pathlib import Path

from agent_dev.adapters import git_guard, git_shape, git_store, git_trust, safe_write
from agent_dev.core.cli_home import run_folder
from agent_dev.domain.content import content_digest
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.role_policy import REVERTS, listed, path_refusal, validate_changes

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

        git_trust.check_bindings(bindings)  # T-160 D2: stopped before a role costs anything
        git_store.own_worktrees(bindings)  # T-160 PR-3a: a replaced .git is shown before a role costs anything
        result[IGNORED] = snapshot(bindings)
    for name, binding in bindings.items():
        root = Path(binding["worktree"]).resolve()
        pinned = git_store.pin(binding, name)  # its own Git folders, never its .git (T-160 PR-3c)
        files = (
            subprocess.run(
                [
                    "git",
                    *git_guard.INTERNAL,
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
                env=git_guard.env(pin=pinned),
            )
            .stdout.decode(errors="surrogateescape")
            .split("\0")
        )
        state = {}
        # Sorted, so files of one folder come in a row and the folder is opened once (Reader).
        with safe_write.Reader(root) as reader:
            for relative in sorted(set(files) - {""}, key=_by_folder):
                path = root / relative
                if os.path.islink(path) or not path.resolve().is_relative_to(root):
                    raise DomainError(
                        ErrorCode.POLICY_VIOLATION, "작업 폴더에 밖을 가리키는 심볼릭 링크가 있습니다."
                    )
                # Read without following a link on the way (T-156): a folder swapped for a link
                # after the check above never brings a file outside into the comparison.
                try:
                    found = reader.open_regular(relative)
                except safe_write.LinkInPath:
                    raise DomainError(
                        ErrorCode.POLICY_VIOLATION, f"작업 폴더의 폴더가 심볼릭 링크로 바뀌어 읽지 않았습니다: {relative}"
                    ) from None
                if found is None:
                    state[relative] = None
                    continue
                stream, info = found
                with stream:
                    state[relative] = (content_digest(stream.read()), bool(info.st_mode & 0o111))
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


def changed_names(before, after) -> list[str]:
    """``repo:path`` of every listed file that differs between two captures, sorted (T-170)."""
    names = {name for name in (*before, *after) if name != IGNORED}
    return sorted(
        f"{name}:{path}".encode("utf-8", "replace").decode("utf-8")
        for name in names for path in _delta(before.get(name, {}), after.get(name, {}))
    )  # fmt: skip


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


def _git(root, *arguments, env, check=True):
    """A git on the worktree ``root``: ``env`` is its pinned environment (T-160 PR-3c)."""
    return subprocess.run(
        ["git", *git_guard.INTERNAL, "-C", str(root), *arguments],
        capture_output=True,
        text=True, encoding="utf-8", errors="surrogateescape",
        timeout=120,
        check=check,
        env=env,
    )


def _listed(root, pinned):
    output = subprocess.run(
        ["git", *git_guard.INTERNAL, "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        capture_output=True, check=True, timeout=30, env=git_guard.env(pin=pinned),
    ).stdout.decode(errors="surrogateescape")
    return sorted(set(output.split("\0")) - {""}, key=_by_folder)


def _by_folder(relative):
    """Files of one folder together (``a/b.txt``, ``a/c.txt``, then ``a/b/c``): the reader opens
    each folder once instead of again after each subfolder (T-157 1-12)."""
    return relative.rpartition("/")[0], relative


def worktree_tree(binding, pinned=None):
    """A tree of the worktree's files as they are on disk now, index untouched.

    Blobs are the files' own bytes, as ``hash-object --no-filters`` gave: ``git add`` would store
    the line-ending-converted form (core.autocrlf, .gitattributes eol/text), and putting a file
    back from it would not give its bytes before the attempt.

    Git never opens the worktree's paths (T-156): each file is opened here without following a
    link on the way (``safe_write``) and its blob id worked out while it is read, and only the
    blobs the object store lacks are handed to ``git fast-import``, read here again. A folder
    swapped for a link to a folder outside between the listing and the read can no longer put a
    file from there into the object store or the baseline (which a resume would then write into
    the worktree); a path under a link is left out, as Git leaves it out.
    """
    root = Path(binding["worktree"]).resolve()
    pinned = pinned or git_store.pin(binding)  # its fast-import writes where GIT_DIR says (T-160 PR-3c)
    env = _object_env(pinned)
    algorithm = _git(root, "rev-parse", "--show-object-format", env=env).stdout.strip() or "sha1"
    entries = {}
    with safe_write.Reader(root) as reader:
        for relative in _listed(root, pinned):
            found = _blob(reader, relative, algorithm)
            if found is not None:
                entries[relative] = found
    _store_missing(root, entries, algorithm, env)
    records = [f"{'100755' if executable else '100644'} {sha}\t{relative}\0"
               for relative, (sha, executable) in entries.items()]  # fmt: skip
    # The index in DevRoster's CLI folder, not the temporary folder a Codex role may write: an
    # index changed between update-index and write-tree would change the baseline tree (T-157).
    with run_folder("git-index") as folder:
        index_env = dict(env, GIT_INDEX_FILE=str(folder / "index"))
        subprocess.run(
            ["git", *git_guard.INTERNAL, "-C", str(root), "update-index", "-z", "--add", "--index-info"],
            input="".join(records).encode(errors="surrogateescape"),
            capture_output=True, check=True, timeout=120, env=index_env,
        )
        return _git(root, "write-tree", env=index_env).stdout.strip()


BLOB_CHUNK = 1 << 20  # bytes read at a time: a large file is never held whole


def _object_env(pinned):
    """Git reads the objects as they are here: no fetching from a promisor remote (a partial
    clone would download a blob to answer whether it exists) and no replace refs (a role could
    make a missing object look present and stop the baseline); the worktree's own Git folders."""
    return git_guard.env(pin=pinned)


def _blob(reader, relative, algorithm):
    """(blob id, executable) of the regular file at ``relative``, or None when it is not one (a
    link, a folder, gone, under a link: left out of the tree). The bytes are the file's at its
    opened size: a file still being written (a log) is cut there, one that shrank is padded, so
    it never stops the baseline (the blob stored is what ``_send`` sends, and the tree names it)."""
    try:
        found = reader.open_regular(relative)
    except safe_write.LinkInPath:
        return None
    if found is None:
        return None
    stream, info = found
    digest = hashlib.new(algorithm, b"blob %d\0" % info.st_size)
    read = 0
    with stream:
        while read < info.st_size and (chunk := stream.read(min(BLOB_CHUNK, info.st_size - read))):
            read += len(chunk)
            digest.update(chunk)
    if read < info.st_size:
        digest.update(bytes(info.st_size - read))
    return digest.hexdigest(), bool(info.st_mode & 0o111)


def _store_missing(root, entries, algorithm, env):
    """Write the blobs of ``entries`` the object store lacks in one ``git fast-import`` call, each
    read here again and sent as exactly the size its open file had (a file that shrank meanwhile
    is padded, one that grew is cut), so the stream always ends cleanly. A path whose bytes
    changed since its id was worked out gets the id of what was sent: the tree always names
    blobs that exist."""
    if not entries:
        return
    groups: dict[str, list[str]] = {}
    for relative, (sha, _executable) in entries.items():
        groups.setdefault(sha, []).append(relative)
    known = subprocess.run(
        ["git", *git_guard.INTERNAL, "-C", str(root), "cat-file", "--batch-check"],
        input="".join(sha + "\n" for sha in groups).encode(), capture_output=True, check=True,
        timeout=120, env=env,
    ).stdout.decode(errors="replace").splitlines()  # fmt: skip
    missing = [line.split()[0] for line in known if line.endswith(" missing")]
    if not missing:
        return
    # The stream goes through an unnamed temporary file (never held whole in memory) and then to
    # one fast-import call.
    with run_folder("git-blobs") as folder, tempfile.TemporaryFile(prefix="devroster-blobs-", dir=folder) as stream:
        with safe_write.Reader(root) as reader:
            for sha in missing:
                paths = groups[sha]
                sent = _send(stream, reader, paths[0], algorithm)
                if sent == sha:
                    continue
                # The first file changed: each path of this content is sent on its own.
                for relative in paths:
                    again = sent if relative == paths[0] else _send(stream, reader, relative, algorithm)
                    if again is None:
                        entries.pop(relative)  # gone or no longer a file: left out
                    else:
                        entries[relative] = (again, entries[relative][1])
        stream.write(b"done\n")
        stream.seek(0)
        subprocess.run(
            ["git", *git_guard.INTERNAL, "-C", str(root), "fast-import", "--quiet", "--done"],
            stdin=stream, capture_output=True, check=True, env=env, timeout=120 * max(1, len(missing) // 200),
        )  # fmt: skip


def _send(pipe, reader, relative, algorithm):
    """Send one blob of ``relative`` to fast-import; its id, or None when nothing was sent."""
    try:
        found = reader.open_regular(relative)
    except safe_write.LinkInPath:
        return None
    if found is None:
        return None
    stream, info = found
    size = info.st_size
    digest = hashlib.new(algorithm, b"blob %d\0" % size)
    pipe.write(b"blob\ndata %d\n" % size)
    sent = 0
    with stream:
        while sent < size and (chunk := stream.read(min(BLOB_CHUNK, size - sent))):
            pipe.write(chunk)
            digest.update(chunk)
            sent += len(chunk)
    if sent < size:  # shrank meanwhile: the declared length is kept
        padding = bytes(size - sent)
        pipe.write(padding)
        digest.update(padding)
    pipe.write(b"\n")
    return digest.hexdigest()


def _modes(binding, pinned=None):
    """Permission bits of every listed file, so a put-back file gets its own (0600 stays 0600)."""
    root = Path(binding["worktree"]).resolve()
    result = {}
    with safe_write.Reader(root) as reader:  # _listed is sorted: one open per folder
        for relative in _listed(root, pinned or git_store.pin(binding)):
            try:
                info = reader.regular_status(relative)  # never through a link (T-156)
            except safe_write.LinkInPath:
                continue  # under a link: left out, as the tree leaves it out
            if info is not None:
                result[relative] = stat.S_IMODE(info.st_mode)
    return result


def save_baseline(bindings, attempt_id, before, extra=None):
    import json

    if not bindings:
        return
    folder = _attempts_dir(bindings)
    folder.mkdir(parents=True, exist_ok=True)
    pins = git_store.own_worktrees(bindings)  # a replaced .git shown (T-160 PR-3a); objects go where the pin says
    git_shape.require_bindings(bindings)  # T-160 PR-3b: no object folder a link to another repository
    trees = {name: worktree_tree(binding, pins.get(name)) for name, binding in bindings.items()}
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
        # written before has neither: its files are put back as git restore would make them (the
        # repository's filters applied), written the same way, never through a link (T-157).
        "format": 2,
        "modes": {name: _modes(binding, pins.get(name)) for name, binding in bindings.items()},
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


def restorable(bindings, baseline, changed):
    """Check everything that could stop putting ``changed`` back, writing nothing: per repository,
    the paths the baseline holds and, for a 0.5.0 baseline, the environment its put-backs read
    through. Raises as ``restore_paths`` would."""
    stored = {}
    for name, paths in changed.items():
        root, tree = Path(bindings[name]["worktree"]).resolve(), baseline["trees"][name]
        pinned = git_store.pin(bindings[name], name)
        # A tree Git has since pruned would make every path look new and get it deleted.
        _git(root, "cat-file", "-e", tree + "^{tree}", env=_object_env(pinned))
        known = [p for p in paths if _git(root, "cat-file", "-e", f"{tree}:{p}", check=False, env=_object_env(pinned)).returncode == 0]
        through = None
        if baseline.get("format") != 2:
            filtered = _filtered(root, tree, known, pinned)
            if filtered:
                raise FilteredPaths(", ".join(filtered[:5]) + (f" 외 {len(filtered) - 5}개" if len(filtered) > 5 else ""))
            through = git_guard.filters_off(root, pin=pinned)  # settings it cannot read stop it here, in Korean
        stored[name] = (known, through, pinned)
    return stored


def restore_paths(bindings, baseline, changed, backup):
    """Put ``changed`` paths back to the attempt's start; current files are copied to ``backup``.
    Everything that could stop it is checked before anything is written (``restorable``)."""
    stored = restorable(bindings, baseline, changed)
    for name, paths in changed.items():
        root = Path(bindings[name]["worktree"]).resolve()
        tree = baseline["trees"][name]
        for relative in paths:
            # Read without following a link on the way (T-154): a parent swapped for a link raises
            # instead of copying a file from outside the worktree into the backup.
            safe_write.copy_regular(root, relative, Path(backup) / name / relative)
        known, through, pinned = stored[name]
        # New paths go first: on a case-insensitive file system "config.py" may be the same file
        # as "Config.py", and deleting it after the restore would remove the restored file.
        for relative in paths:
            current = root / relative
            if relative not in known and (current.is_file() or current.is_symlink()):
                safe_write.unlink(root, relative)  # a file or link only, never through a link (T-154)
        if baseline.get("format") != 2:
            # A baseline 0.5.0 saved: the bytes git restore wrote (its filters and line endings),
            # written as every other put-back is, never by git through the worktree (T-157).
            for relative in known:
                _put_back(root, tree, relative, None, pinned, filters=through)
            continue
        modes = baseline.get("modes", {}).get(name, {})
        expected = baseline.get("capture", {}).get(name, {})
        for relative in known:
            size = _put_back(root, tree, relative, modes.get(relative), pinned)
            recorded = expected.get(relative)
            written = safe_write.read_regular(root, relative, size) if recorded else None
            if recorded and (written is None or content_digest(written) != recorded[0]):
                # Never report a path as put back when its bytes differ from the attempt's start.
                raise PutBackDiffers(f"put-back content differs: {relative}")


class PutBackDiffers(OSError):
    """The bytes read back after a put-back are not the attempt's start."""


class FilteredPaths(OSError):
    """A 0.5.0 baseline would put these paths back through a Git filter (LFS and the like), whose
    command the repository's settings name: never run outside an isolation (T-160 D3)."""


def _filtered(root, tree, paths, pinned):
    """Of ``paths``, those the baseline's attributes give a filter driver, read as ``cat-file
    --filters`` reads them (the tree's attributes, and info/attributes; measured, Git 2.50.1)."""
    if not paths:
        return []
    env = _object_env(pinned)
    env["GIT_ATTR_SOURCE"] = tree
    run = subprocess.run(
        ["git", *git_guard.INTERNAL, "-C", str(root), "check-attr", "-z", "--stdin", "filter"],
        input="\0".join(paths).encode("utf-8", "surrogateescape") + b"\0",
        capture_output=True, timeout=60, check=True, env=env,
    )  # fmt: skip
    fields = run.stdout.split(b"\0")
    return [
        path.decode("utf-8", "surrogateescape")
        for path, value in zip(fields[0:-1:3], fields[2::3], strict=False)
        if value not in (b"unspecified", b"unset")
    ]


def unrestored_why(error) -> str:
    """Why a worktree write stopped, in Korean (T-157): only a folder made a link is said to be one;
    a missing permission, a put-back that reads back different, a pruned baseline and any other
    write failure (a full disk) are each said as what they are."""
    if isinstance(error, safe_write.LinkInPath):
        return "작업 폴더 안의 폴더가 링크로 바뀌어"
    if isinstance(error, PutBackDiffers):
        return "되돌린 파일을 다시 읽어 보니 실행 시작 때와 내용이 달라"
    if isinstance(error, FilteredPaths):
        return f"Git 필터(LFS 등)가 걸린 파일({error})이라 자동으로 되돌리지 않아"
    if isinstance(error, subprocess.TimeoutExpired):
        return "Git이 제때 답하지 않아"
    if isinstance(error, (KeyError, subprocess.SubprocessError)):
        return "기준점의 Git 기록을 찾지 못했거나 Git이 실패해"
    if isinstance(error, PermissionError):
        return "작업 폴더의 파일이나 폴더에 권한이 없어(쓰기 권한, 또는 목록 권한 없이 들어가기만 되는 폴더)"
    return "파일을 쓰지 못해(디스크 공간 등)"


def unrestored_reason(error) -> str:
    return (
        f"중단된 실행의 변경을 보관하거나 되돌리는 중에 {unrestored_why(error)} 멈췄습니다. "
        "작업 폴더를 확인한 뒤 이어서 실행하세요."
    )


def _put_back(root, tree, relative, mode, pinned, filters=None) -> int:
    """Write the blob stored for ``relative`` (without Git's filters unless ``filters``: then as
    git restore would, line endings applied; ``filters`` is the git_guard.filters_off environment, so
    no filter driver runs: restore_paths stopped for those, and their commands are emptied here
    too), then its permission bits."""
    env = _object_env(pinned)
    if filters is not None:
        env = dict(filters)
        read = ["cat-file", "--filters", f"{tree}:{relative}"]
        # The attributes the baseline had, not a .gitattributes the role added or changed (it
        # would pick the line endings or the filter the file is put back through). An older Git
        # that does not know the variable reads the worktree's, as git restore did (T-157).
        env["GIT_ATTR_SOURCE"] = tree
    else:
        read = ["cat-file", "blob", _git(root, "rev-parse", f"{tree}:{relative}", env=env).stdout.strip()]
    data = subprocess.run(
        ["git", *git_guard.INTERNAL, "-C", str(root), *read], capture_output=True, check=True, timeout=120, env=env,
    ).stdout
    if mode is None:
        entry = _git(root, "ls-tree", tree, "--", relative, env=_object_env(pinned)).stdout.split()
        mode = 0o755 if entry and entry[0] == "100755" else 0o644
    # A folder the role (or anything else writing in the worktree) swapped for a symbolic link
    # would send the write outside it: written without following a link on the way (T-154), and a
    # target that is a link is replaced, never written through.
    safe_write.write(root, relative, data, mode)  # its own error kept: unrestored_why names it (T-157)
    return len(data)  # what the check reads back at most: a file grown since is a difference


def ignored_paths(root, paths, pinned):
    """Of ``paths`` (relative), those Git ignores in this worktree (a structured edit there would
    be written after the role's check and never reviewed or published)."""
    if not paths:
        return []
    run = subprocess.run(
        ["git", *git_guard.INTERNAL, "-C", str(root), "check-ignore", "-z", "--stdin"],
        input="\0".join(paths).encode("utf-8", "surrogateescape") + b"\0",
        capture_output=True, timeout=60, check=False, env=git_guard.env(pin=pinned),
    )  # fmt: skip
    if run.returncode not in (0, 1):
        from agent_dev.adapters.ignored_watch import UNREADABLE

        raise DomainError(ErrorCode.POLICY_VIOLATION, UNREADABLE.format(path=str(root)))
    return sorted({p for p in run.stdout.decode("utf-8", "surrogateescape").split("\0") if p})

