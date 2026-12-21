"""Current-evidence code review of a task's registered worktrees (RV-01).

Diffs come only from the task's frozen snapshot bindings, inside the approved
allowed paths, through bounded Git calls that never run external diff or
textconv drivers. Comments are anchored to lines the server itself observed in
the current diff; code decisions bind to the current diff digest and to an
actual current verification proof. Nothing here creates canonical approvals,
moves task state or relaxes publish gates.
"""

from __future__ import annotations

import bisect
import json
import re
import subprocess
from pathlib import Path, PurePosixPath
from typing import NamedTuple, NoReturn

from agent_dev.adapters import git_guard, git_store, own_commits, safe_write
from agent_dev.adapters.bounded_process import run_bounded
from agent_dev.adapters.source_explorer import forbidden
from agent_dev.adapters.state.sqlite.store import WorkflowRepository, identifier
from agent_dev.adapters.worktrees import WorktreeManager, foreign_commits
from agent_dev.domain import weakening_signals as weakening
from agent_dev.domain.content import content_digest, digest, redact
from agent_dev.domain.errors import DomainError, ErrorCode

MAX_FILES = 100
MAX_FILE_BYTES = 256 * 1024
MAX_TOTAL_BYTES = 1024 * 1024
MAX_NAME_BYTES = 256 * 1024
MAX_BODY = 4000
STAGES = ("committed", "staged", "unstaged", "untracked")
STAGE_LABELS = {
    "committed": "커밋됨",
    "staged": "스테이징",
    "unstaged": "작업 중",
    "untracked": "새 파일",
}
_HUNK = re.compile(rb"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_GIT_OPTIONS = (
    "--no-pager",
    "--literal-pathspecs",
    "-c",
    "core.quotepath=false",
    "-c",
    "color.ui=never",
    "-c",
    "diff.noprefix=false",
    "-c",
    "diff.mnemonicPrefix=false",
    "-c",
    "diff.relative=false",
)
_DIFF = ("--no-ext-diff", "--no-textconv", "--no-color", "-M")


def fail(message, code=ErrorCode.INVALID_INPUT) -> NoReturn:
    raise DomainError(code, message)


def _bounded(root, arguments, limit, timeout=30, pin=None):
    """Run git and stop reading once ``limit`` bytes arrive (never buffers more). A diff may read
    the work tree: no filter the settings name runs there (git_guard.filters_off). ``pin``
    (git_store.Pin): the worktree's own Git folders, never its ``.git`` (T-160 PR-3c)."""
    # no diff or pager program from the shell, no repository program (T-160)
    env = git_guard.filters_off(root, pin=pin) if arguments[0] == "diff" else git_guard.env(pin=pin)
    if arguments[0] == "diff":  # and no git in a submodule there (T-160 PR-3a)
        arguments = [arguments[0], git_guard.NO_SUBMODULES, *arguments[1:]]
    try:
        result = run_bounded(
            ["git", *git_guard.INTERNAL, *_GIT_OPTIONS, "-C", str(root), *arguments],
            cwd=root, env=env, timeout=timeout, limit=limit, stderr=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        fail("Git 변경 내용 조회 제한시간을 넘었습니다. 다시 시도해주세요.", ErrorCode.POLICY_VIOLATION)
    if result.returncode and not result.truncated:
        fail("Git 변경 내용을 읽지 못했습니다. 작업 저장소 상태를 확인해주세요.", ErrorCode.POLICY_VIOLATION)
    return result.output, result.truncated


def _decode(raw: bytes):
    try:
        return raw.decode("utf-8"), True
    except UnicodeDecodeError:
        return "", False


def _in_scope(path: str, allowed) -> bool:
    return any(path == p.rstrip("/") or path.startswith(p.rstrip("/") + "/") for p in allowed)


def _private(root: Path, path: str) -> bool:
    if any(forbidden(part) for part in PurePosixPath(path).parts):
        return True
    candidate = root
    for part in PurePosixPath(path).parts:
        candidate = candidate / part
        if candidate.is_symlink():
            return True
    return False


def _work_bytes(root, path: str, limit: int) -> bytes | None:
    """Up to ``limit + 1`` bytes of the regular file ``path`` in the worktree, or None when there is
    none to read: never through a link on the way, never a FIFO or device (T-157). A folder swapped
    for a link after ``_private`` looked would otherwise put a file outside into the patch, which
    the drift check sends to another AI."""
    try:
        found = safe_write.open_regular(root, path)
    except OSError:  # a link on the way (LinkInPath), a folder that cannot be read, ...
        return None
    if found is None:
        return None
    stream, _ = found
    with stream:
        return stream.read(limit + 1)


def _whole(raw: bytes) -> bytes:
    """Only NUL-terminated records: a list cut by a read limit loses its partial last name."""
    return raw[: raw.rfind(b"\0") + 1]


def _name_status(raw: bytes):
    fields = _whole(raw).split(b"\0")
    index = 0
    while index < len(fields) and fields[index]:
        status = fields[index].decode("ascii", "replace")
        width = 3 if status[:1] in {"R", "C"} else 2
        if index + width >= len(fields) or not all(fields[index + 1 : index + width]):
            return  # record cut by the read limit
        if width == 3:
            yield status[:1], fields[index + 1], fields[index + 2]
        else:
            yield status[:1], None, fields[index + 1]
        index += width


class ReviewContext:
    """Frozen task bindings plus the workspace secrets used for redaction."""

    def __init__(self, db, task_id, secrets=()):
        if not isinstance(task_id, str) or not task_id or len(task_id) > 200:
            fail("작업 ID를 확인해주세요.")
        self.db, self.task_id, self.secrets = db, task_id, tuple(secrets)
        self.store = WorkflowRepository(db, secrets=self.secrets)
        rows = db.rows("SELECT id,title,state,snapshot_id FROM tasks WHERE id=?", (task_id,))
        if not rows:
            fail("등록되지 않은 작업입니다.")
        self.task = rows[0]
        if not self.task["snapshot_id"]:
            fail("승인된 실행 스냅샷이 없는 작업입니다. 설계·계획 승인 후 검토할 수 있습니다.")
        self.snapshot = self.store.snapshot(task_id)
        self.resolved = self.snapshot["resolved"]
        self.bindings = {
            name: binding
            for name, binding in self.resolved.get("repositories", {}).items()
            if isinstance(binding, dict) and binding.get("worktree")
        }
        self.pins = {}  # module -> git_store.Pin, set by binding()

    def binding(self, module):
        if module not in self.bindings:
            fail("작업에 등록된 모듈이 아닙니다.")
        binding = self.bindings[module]
        # Every git below runs on the worktree's own Git folders, never its .git (T-160 PR-3c).
        self.pins[module] = pinned = git_store.own_worktree(binding, module)
        if not WorktreeManager.validate(binding, pinned):
            fail("작업 저장소가 등록된 브랜치와 다릅니다.", ErrorCode.POLICY_VIOLATION)
        allowed = binding.get("allowed_paths") or self.resolved.get("allowed_paths") or []
        return Path(binding["worktree"]).resolve(), binding, allowed

    def public(self, text: str) -> str:
        return redact(text, self.secrets)


def _entries(root, binding, pin=None):
    base = binding.get("base_commit")
    sources = []
    if base:
        sources.append(("committed", ["diff", *_DIFF, "--name-status", "-z", f"{base}..HEAD", "--"]))
    sources += [
        ("staged", ["diff", *_DIFF, "--cached", "--name-status", "-z", "--"]),
        ("unstaged", ["diff", *_DIFF, "--name-status", "-z", "--"]),
    ]
    budget, truncated = MAX_NAME_BYTES, False
    for stage, arguments in sources:
        raw, cut = _bounded(root, arguments, budget, pin=pin)
        budget -= len(raw)
        truncated |= cut
        for status, old, new in _name_status(raw):
            yield stage, status, old, new
        if cut or budget <= 0:
            break
    else:
        raw, cut = _bounded(root, ["ls-files", "-z", "--others", "--exclude-standard", "--"], budget, pin=pin)
        truncated |= cut
        for name in _whole(raw).split(b"\0"):
            if name:
                yield "untracked", "A", None, name
    if truncated:
        yield None, None, None, None


def _patch(root, binding, entry, pin=None):
    stage, path = entry["stage"], entry["path"]
    paths = [entry["old_path"], path] if entry.get("old_path") else [path]
    if stage == "untracked":
        data = _work_bytes(root, path, MAX_FILE_BYTES)
        if data is None:
            return b"", True  # not read: incomplete, never an empty file
        if len(data) > MAX_FILE_BYTES:
            return data[:MAX_FILE_BYTES], True
        if b"\0" in data[:8000]:
            return b"Binary file added\n", False
        lines = data.splitlines(keepends=True) or [b""]
        header = f"@@ -0,0 +1,{len(lines)} @@\n".encode()
        body = b"".join(b"+" + line if line.endswith(b"\n") else b"+" + line + b"\n" for line in lines)
        return header + body, False
    rangearg = {
        "committed": [f"{binding['base_commit']}..HEAD"],
        "staged": ["--cached"],
        "unstaged": [],
    }[stage]
    return _bounded(root, ["diff", *_DIFF, "-U3", *rangearg, "--", *paths], MAX_FILE_BYTES, pin=pin)


def _hunks(patch: bytes):
    hunks, current, old_line, new_line = [], None, 0, 0
    for raw in patch.split(b"\n"):
        match = _HUNK.match(raw)
        if match:
            old_line, new_line = int(match.group(1)), int(match.group(3))
            current = {"header": raw.decode("utf-8", "replace"), "lines": []}
            hunks.append(current)
            continue
        if current is None or not raw[:1] in {b"+", b"-", b" "}:
            continue
        text = raw[1:].decode("utf-8", "replace")
        if raw[:1] == b"+":
            current["lines"].append({"kind": "add", "new": new_line, "text": text})
            new_line += 1
        elif raw[:1] == b"-":
            current["lines"].append({"kind": "del", "old": old_line, "text": text})
            old_line += 1
        else:
            current["lines"].append({"kind": "ctx", "old": old_line, "new": new_line, "text": text})
            old_line += 1
            new_line += 1
    return hunks


def collect(context: ReviewContext, include_patches=False):
    """Bounded, scoped file list for every module plus the overall diff digest."""
    modules, total, complete = [], 0, True
    for module in sorted(context.bindings):
        root, binding, allowed = context.binding(module)
        pinned = context.pins[module]
        files, hidden = [], {"out_of_scope": 0, "private": 0, "unsupported": 0}
        for stage, status, old_raw, new_raw in _entries(root, binding, pinned):
            if stage is None or new_raw is None:
                complete = False
                continue
            path, ok = _decode(new_raw)
            old_path, old_ok = _decode(old_raw) if old_raw else (None, True)
            if not ok or not old_ok:
                hidden["unsupported"] += 1
                continue
            if not _in_scope(path, allowed) or old_path and not _in_scope(old_path, allowed):
                hidden["out_of_scope"] += 1
                continue
            if _private(root, path) or old_path and _private(root, old_path):
                hidden["private"] += 1
                continue
            if sum(len(m["files"]) for m in modules) + len(files) >= MAX_FILES:
                complete = False
                continue
            entry = {"stage": stage, "status": status, "path": path, "old_path": old_path}
            patch, cut = _patch(root, binding, entry, pinned)
            if total + len(patch) > MAX_TOTAL_BYTES:
                patch, cut = patch[: max(0, MAX_TOTAL_BYTES - total)], True
            total += len(patch)
            binary = patch.startswith(b"Binary file") or b"\nBinary files " in b"\n" + patch
            entry.update(
                digest=content_digest(patch),
                binary=binary,
                truncated=cut,
                size=len(patch),
            )
            complete &= not cut
            if include_patches:
                entry["_patch"] = patch
            files.append(entry)
        modules.append(
            {
                "id": module,
                "branch": binding.get("branch", ""),
                "base_commit": binding.get("base_commit", ""),
                "files": files,
                "hidden": hidden,
            }
        )
    summary = [
        [m["id"], m["base_commit"], [[f["stage"], f["path"], f["old_path"], f["digest"]] for f in m["files"]]]
        for m in modules
    ]
    return {"modules": modules, "complete": complete, "digest": digest({"modules": summary, "complete": complete})}


def _find(collected, module, stage, path):
    for item in collected["modules"]:
        if item["id"] == module:
            for entry in item["files"]:
                if entry["stage"] == stage and entry["path"] == path:
                    return entry
    return None


def file_diff(context: ReviewContext, module, stage, path):
    if stage not in STAGES:
        fail("변경 단계를 확인해주세요.")
    collected = collect(context, include_patches=True)
    entry = _find(collected, module, stage, path)
    if entry is None:
        fail("현재 변경 목록에 없는 파일입니다. 목록을 새로고침해주세요.", ErrorCode.STALE_VERSION)
    patch = entry.pop("_patch")
    hunks = [] if entry["binary"] else _hunks(patch)
    for hunk in hunks:
        hunk["header"] = context.public(hunk["header"])
        for line in hunk["lines"]:
            line["text"] = context.public(line["text"])
    return dict(_public_entry(context, entry), module=module, hunks=hunks, review_digest=collected["digest"])


def _public_entry(context, entry):
    return {
        key: (context.public(value) if isinstance(value, str) and key in {"path", "old_path"} else value)
        for key, value in entry.items()
        if not key.startswith("_")
    }


def _anchor_exists(diff, side, line):
    for hunk in diff["hunks"]:
        for item in hunk["lines"]:
            if side == "new" and item.get("new") == line and item["kind"] in {"add", "ctx"}:
                return item
            if side == "old" and item.get("old") == line and item["kind"] in {"del", "ctx"}:
                return item
    return None


def _threads(context, collected):
    rows = context.db.rows(
        "SELECT * FROM review_threads WHERE task_id=? AND kind='diff' ORDER BY created_at,id",
        (context.task_id,),
    )
    result = []
    for row in rows:
        anchor = json.loads(row["anchor_json"])
        entry = _find(collected, anchor.get("module"), anchor.get("stage"), anchor.get("path"))
        current = entry is not None and entry["digest"] == row["evidence_digest"]
        state = row["state"]
        result.append(
            {
                "id": row["id"],
                "anchor": anchor,
                "body": row["body"],
                "resolution": row["resolution"],
                "state": state,
                "display_state": "stale" if state == "open" and not current else state,
                "current": current,
                "version": row["version"],
                "created_at": row["created_at"],
            }
        )
    return result


def verification_state(context: ReviewContext, conn=None):
    """Latest verification proven against the current source, or a reason it is not."""
    if conn is not None:
        return _verification_state(context, conn)
    own = context.db.connect()
    try:
        return _verification_state(context, own)
    finally:
        own.close()


def _verification_state(context, conn):
    from agent_dev.adapters.traceability import _artifact_report
    from agent_dev.adapters.worktrees import commit_fingerprint, evidence_digest

    run = conn.execute(
        "SELECT * FROM verification_runs WHERE task_id=? ORDER BY rowid DESC LIMIT 1",
        (context.task_id,),
    ).fetchone()
    if run is None:
        return {"current": False, "state": "none", "reason": "아직 검증을 실행하지 않았습니다."}
    gates = [
        {"gate": g["gate"], "passed": bool(g["passed"]), "required": bool(g["required"]), "exit_code": g["exit_code"]}
        for g in conn.execute(
            "SELECT gate,passed,required,exit_code FROM verification_results WHERE run_id=? ORDER BY gate",
            (run["id"],),
        ).fetchall()
    ]
    base = {"run_id": run["id"], "state": run["state"], "created_at": run["created_at"], "gates": gates}
    if run["state"] != "passed":
        return dict(base, current=False, reason="최신 검증 실행이 통과하지 않았습니다.")
    try:
        source = evidence_digest(context.bindings)
        revisions = commit_fingerprint(context.bindings)
    except (DomainError, OSError, subprocess.SubprocessError):
        return dict(base, current=False, reason="현재 소스 근거를 확인할 수 없습니다.")
    commands = context.resolved.get("verification", {}).get("commands", [])
    expected = digest({"commands": commands, "source": source})
    if expected != run["policy_digest"]:
        return dict(base, current=False, reason="검증 이후 소스 또는 검증 정책이 바뀌었습니다. 다시 검증해주세요.")
    report = _artifact_report(conn, context.db, context.task_id, run["id"])
    if (
        not report
        or not report.get("passed")
        or report.get("snapshot_digest") != context.snapshot["digest"]
        or report.get("source_digest") != source
        or report.get("source_commits") != revisions
        or report.get("policy_digest") != expected
    ):
        return dict(base, current=False, reason="검증 보고서가 현재 스냅샷·소스와 일치하지 않습니다.")
    return dict(base, current=True, reason="현재 소스에 대한 최신 검증 통과 기록입니다.")


def _decisions(context, collected):
    rows = context.db.rows(
        "SELECT * FROM review_decisions WHERE task_id=? AND kind='code' ORDER BY created_at DESC",
        (context.task_id,),
    )
    return [dict(row, current=row["evidence_digest"] == collected["digest"]) for row in rows]


def _publish(context):
    rows = context.db.rows(
        "SELECT repository,branch,commit_sha,pr_number,ci_state,merge_state FROM publish_records WHERE task_id=?",
        (context.task_id,),
    )
    return [
        dict(row, note="저장된 기록입니다. 원격 CI 최신 상태는 연결된 GitHub에서 명시적으로 다시 확인해야 합니다.")
        for row in rows
    ]


def bootstrap(context: ReviewContext):
    collected = collect(context)
    return {
        "task": {"id": context.task["id"], "title": context.public(context.task["title"]), "state": context.task["state"]},
        "modules": [
            dict(m, files=[_public_entry(context, f) for f in m["files"]]) for m in collected["modules"]
        ],
        "complete": collected["complete"],
        "review_digest": collected["digest"],
        "limits": {"files": MAX_FILES, "file_bytes": MAX_FILE_BYTES, "total_bytes": MAX_TOTAL_BYTES},
        "stages": STAGE_LABELS,
        "threads": _threads(context, collected),
        "decisions": _decisions(context, collected),
    }


def _foreign(context):
    """Modules whose task branch holds commits DevRoster did not make (warning only)."""
    found, own = {}, own_commits.shas(context.db, context.task_id)
    for module in sorted(context.bindings):
        result = foreign_commits(context.bindings[module], context.task_id, context.secrets, own=own)
        if result["count"] or result.get("error"):
            found[module] = dict(result, commits=[dict(c, subject=context.public(c["subject"])) for c in result["commits"]])
    return found


def evidence(context: ReviewContext):
    collected = collect(context)
    return {
        "review_digest": collected["digest"],
        "complete": collected["complete"],
        "verification": verification_state(context),
        "publish": _publish(context),
        "decisions": _decisions(context, collected),
        "foreign_commits": _foreign(context),
    }


SIGNAL_TEXT = 200
# A run of 40+ base64 characters anywhere in a line (key bodies are often quoted, joined with
# "\n" + or indented); long hashes are hidden too, which only costs example text.
_KEY_CHUNK = re.compile(r"[A-Za-z0-9+/]{40,}")
_KEY_TAIL = re.compile(r"[A-Za-z0-9+/]{1,80}={0,2}")
_KEY_BEGIN = re.compile(r"-----BEGIN [A-Z ]{0,40}PRIVATE KEY-----")
_KEY_END = re.compile(r"-----END [A-Z ]{0,40}PRIVATE KEY-----")


def _multi_line_spans(text, secrets):
    """Spans of registered multi-line secrets and private key blocks in ``text``, found in
    one forward pass; a key block without its END line runs to the end of the text."""
    spans = []
    for secret in secrets:
        start = text.find(secret)
        while start != -1:
            spans.append((start, start + len(secret)))
            start = text.find(secret, start + len(secret))
    position = 0
    while True:
        begin = _KEY_BEGIN.search(text, position)
        if begin is None:
            break
        end = _KEY_END.search(text, begin.end())
        if end is None:
            spans.append((begin.start(), len(text)))
            break
        spans.append((begin.start(), end.end()))
        position = end.end()
    return spans


def _mask_lines(context, lines):
    """Mask one side of a file's changed lines before any rule or example sees them.

    Each line is masked on its own (single-line secrets and tokens). Lines touched by a
    registered multi-line secret or a private key block spanning consecutive lines are hidden
    whole, as are lines holding any line of a registered multi-line secret or a bare key
    chunk, because an unchanged neighbour may have split the block out of this diff.
    Linear in the size of the lines."""
    multi = [secret for secret in context.secrets if secret and "\n" in secret]
    fragments = {part.strip() for secret in multi for part in secret.splitlines() if part.strip()}
    hidden, run = set(), []

    def flush():
        if run:
            text = "\n".join(t for _, t, _ in run)
            starts, offset = [], 0
            for _, t, _ in run:
                starts.append(offset)
                offset += len(t) + 1
            # Mark covered line ranges, then sweep once (overlapping spans cost nothing extra).
            marks = [0] * (len(run) + 1)
            for begin, end in _multi_line_spans(text, multi):
                first = bisect.bisect_right(starts, begin) - 1
                last = bisect.bisect_right(starts, max(begin, end - 1)) - 1
                if last > first or end == len(text):
                    marks[first] += 1
                    marks[last + 1] -= 1
            depth = 0
            for index in range(len(run)):
                depth += marks[index]
                if depth:
                    hidden.add(run[index][2])
        run.clear()

    for position, (number, text) in enumerate(lines):
        if run and number != run[-1][0] + 1:
            flush()
        run.append((number, text, position))
    flush()
    chunks = {lines[p][0] for p in range(len(lines)) if _KEY_CHUNK.search(lines[p][1])}
    # The last line of a key body is short; next to a hidden key line, a line of nothing but
    # base64 (after quotes, "\n", + and commas) is part of the same body.
    tails = {
        number
        for number, text in lines
        if number not in chunks
        and {number - 1, number + 1} & chunks
        and _KEY_TAIL.fullmatch(re.sub(r"\\n|[\s\"'`+,;]", "", text))
    }
    masked = []
    for position, (number, text) in enumerate(lines):
        if position in hidden or number in chunks or number in tails or any(f in text for f in fragments):
            masked.append((number, "****"))
        else:
            masked.append((number, context.public(text)))
    return masked


def _final_entries(root, base, pin=None):
    """Base (or HEAD) against the working tree, then untracked files: the change's final state."""
    raw, cut = _bounded(root, ["diff", *_DIFF, "--name-status", "-z", base, "--"], MAX_NAME_BYTES, pin=pin)
    for status, old, new in _name_status(raw):
        yield ("A" if status == "C" else status), (None if status == "C" else old), new
    if cut:
        yield None, None, None
        return
    raw, cut = _bounded(root, ["ls-files", "-z", "--others", "--exclude-standard", "--"], MAX_NAME_BYTES, pin=pin)
    for name in _whole(raw).split(b"\0"):
        if name:
            yield "U", None, name
    if cut:
        yield None, None, None


def _final_patch(root, base, status, path, old_path, limit, pin=None):
    """(patch, incomplete, bytes read). A cut patch loses its last, partial line, so a
    registered secret split by the cut is never shown half (masking needs whole values)."""
    if status == "U":
        data = _work_bytes(root, path, limit)
        if data is None:
            return b"", True, 0
        read = len(data)
        if read > limit or b"\0" in data[:8000]:
            return b"", True, read
        lines = data.splitlines(keepends=True) or [b""]
        body = b"".join(b"+" + line if line.endswith(b"\n") else b"+" + line + b"\n" for line in lines)
        return f"@@ -0,0 +1,{len(lines)} @@\n".encode() + body, False, read
    paths = [old_path, path] if old_path else [path]
    patch, cut = _bounded(root, ["diff", *_DIFF, "-U0", base, "--", *paths], limit, pin=pin)
    read = len(patch)
    if b"\nBinary files " in b"\n" + patch:
        return b"", True, read
    if cut:
        patch = patch[: patch.rfind(b"\n") + 1]
    return patch, cut, read


class FinalFile(NamedTuple):
    module: str
    root: Path
    base: str
    pin: object
    status: str  # git's letter; U = untracked
    path: str
    old_path: str | None
    linked: bool  # a link on the way to (or in place of) a file that is still there: never read


def final_files(context: ReviewContext, modules=None, private=False):
    """Every changed file in scope from base to final state; None for a cut name list or a name that
    cannot be decoded (count it as not checked). Private names only with ``private``, as ``linked``.
    ``linked``: never read (a file behind a link). A gone or type-changed file is listed as it is."""
    for module in sorted(context.bindings if modules is None else modules):
        root, binding, allowed = context.binding(module)
        pinned = context.pins[module]
        base = binding.get("base_commit") or "HEAD"
        for status, old_raw, new_raw in _final_entries(root, base, pinned):
            if new_raw is None:
                yield None
                continue
            path, ok = _decode(new_raw)
            old_path, old_ok = _decode(old_raw) if old_raw else (None, True)
            if not ok or not old_ok or status not in {"A", "M", "D", "R", "T", "U"}:
                if not (ok and old_ok):
                    yield None
                continue
            if not _in_scope(path, allowed) or old_path and not _in_scope(old_path, allowed):
                continue
            if (hidden := any(forbidden(p) for n in (path, old_path) if n for p in PurePosixPath(n).parts)) and not private:
                continue
            linked = hidden or status not in {"D", "T"} and _private(root, path)
            yield FinalFile(module, root, base, pinned, status, path, old_path, linked)


def base_blob(root, base, path, limit, pin=None) -> bytes | None:
    """``path`` at the base commit (cat-file blob runs no filter), or None when bigger than ``limit``."""
    raw, cut = _bounded(root, ["cat-file", "blob", f"{base}:{path}"], limit, pin=pin)
    return None if cut else raw


def work_file(root, path, limit) -> bytes | None:
    """``path`` in the work tree as a regular file reached without links, or None (bigger than ``limit`` too)."""
    raw = _work_bytes(root, path, limit)
    return None if raw is None or len(raw) > limit else raw


def weakening_signals(context: ReviewContext):
    """Test-weakening warnings over the final state of every module (display only, no gate)."""
    changes, unchecked, budget, read, masks = [], 0, MAX_TOTAL_BYTES, 0, {}
    for found in final_files(context):
        if found is None:
            unchecked += 1  # the name list itself was cut; the count is a lower bound
            continue
        module, root, base, pinned, status, path, old_path, linked = found
        if linked:
            continue
        kinds = {weakening.kind_of(path), weakening.kind_of(old_path)} - {None}
        if not kinds:
            continue
        change = weakening.FileChange(module, path, "A" if status == "U" else status, old_path)
        if kinds == {"asset"} or status == "T":
            change.incomplete = status == "T" and "test" in kinds
            changes.append(change)
            continue
        if budget <= 0 or read >= MAX_FILES * 3:
            unchecked += 1
            continue
        patch, cut, used = _final_patch(root, base, status, path, old_path, min(MAX_FILE_BYTES, budget), pinned)
        budget -= max(used, 1)
        read += 1
        for hunk in _hunks(patch):
            for line in hunk["lines"]:
                if line["kind"] == "del":
                    change.removed.append((line["old"], line["text"]))
                elif line["kind"] == "add":
                    change.added.append((line["new"], line["text"]))
        # Rules read the raw lines (masking must never hide a skip or a removed assertion);
        # only what is shown is masked, with the whole side in view for multi-line secrets.
        masks[(module, path)] = {
            "old": dict(_mask_lines(context, change.removed)),
            "new": dict(_mask_lines(context, change.added)),
        }
        whole = True
        if "shared_config" in kinds:
            change.sections, used, whole = _sections(
                root, base, status, path, old_path, min(MAX_FILE_BYTES, budget), pinned
            )  # fmt: skip
            budget -= used
        change.incomplete = cut or not whole
        changes.append(change)
    result = weakening.signals(changes, unchecked)
    fragments = {
        part.strip() for secret in context.secrets if secret and "\n" in secret for part in secret.splitlines() if part.strip()
    }

    def shown(text):
        if any(f in text for f in fragments) or _KEY_CHUNK.search(text):
            return "****"
        return context.public(text)[:SIGNAL_TEXT]

    for item in result["items"]:
        side_masks = masks.get((item["module"], item["path"]), {})
        for example in item["examples"]:
            masked = side_masks.get(example["side"], {}).get(example["line"])
            # Mask the whole line first, then cut, so a secret across the cut is never half-shown.
            example["text"] = masked[:SIGNAL_TEXT] if masked is not None else shown(example["text"])
        for key in ("path", "old_path"):
            if isinstance(item.get(key), str):
                item[key] = context.public(item[key])
        if item.get("moved_to"):
            item["moved_to"] = [context.public(p) for p in item["moved_to"]]
        for key in ("names", "added_names"):
            if item.get(key):
                item[key] = [shown(n) for n in item[key]]
    return result


_SECTION = re.compile(r"^\s*\[([^\]\n]{1,200})\]")


def _sections(root, base, status, path, old_path, limit, pin=None):
    """For pyproject.toml / setup.cfg: the [section] each line of the old and new file sits in,
    so a changed value inside [tool.pytest...] counts even when the line names nothing."""
    texts, used = {}, 0
    if status not in {"A", "U"} and limit > 0:
        raw, cut = _bounded(root, ["cat-file", "blob", f"{base}:{old_path or path}"], limit, pin=pin)
        used += len(raw)
        texts["old"] = None if cut else raw
    remaining = limit - used
    if status != "D" and remaining > 0:
        raw = _work_bytes(root, path, remaining)
        used += len(raw or b"")
        texts["new"] = None if raw is None or len(raw) > remaining else raw
    sections = {}
    whole = all(raw is not None for raw in texts.values()) and len(texts) == (status not in {"A", "U"}) + (status != "D")
    for side, raw in texts.items():
        if raw is None:
            continue
        current = ""
        for number, line in enumerate(raw.decode("utf-8", "replace").splitlines(), 1):
            match = _SECTION.match(line)
            if match:
                current = match.group(1)
            sections[(side, number)] = current
    return sections, used, whole


def _text(value, label, limit=MAX_BODY, required=True):
    if not isinstance(value, str) or len(value) > limit or required and not value.strip():
        fail(f"{label}을 1–{limit}자로 입력해주세요.")
    return value.strip()


def _actor(payload):
    actor = payload.get("actor", "local-user")
    if not isinstance(actor, str) or not re.fullmatch(r"[A-Za-z0-9가-힣._@-]{1,80}", actor):
        fail("작성자 이름을 확인해주세요.")
    return actor


def add_comment(context: ReviewContext, payload):
    module, stage, path = payload.get("module"), payload.get("stage"), payload.get("path")
    side, line = payload.get("side"), payload.get("line")
    if side not in {"old", "new"} or type(line) is not int or line < 1:
        fail("코멘트 위치를 확인해주세요.")
    body = context.public(_text(payload.get("body"), "코멘트"))
    diff = file_diff(context, module, stage, path)
    if payload.get("review_digest") != diff["review_digest"]:
        fail("변경 내용이 바뀌었습니다. 새로고침한 뒤 다시 작성해주세요.", ErrorCode.STALE_VERSION)
    item = _anchor_exists(diff, side, line)
    if item is None:
        fail("현재 변경 내용에 없는 줄입니다.")
    anchor = {
        "module": module,
        "stage": stage,
        "path": path,
        "old_path": diff.get("old_path"),
        "side": side,
        "line": line,
        "line_digest": content_digest(item["text"].encode()),
    }
    thread_id = identifier()
    with context.db.transaction() as conn:
        conn.execute(
            "INSERT INTO review_threads(id,task_id,kind,module_id,anchor_json,evidence_digest,state,body,resolution,version,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (thread_id, context.task_id, "diff", module, json.dumps(anchor, ensure_ascii=False), diff["digest"], "open", body, "", 0, context.store.clock()),
        )
        context.store._event(conn, context.task_id, "ReviewCommentAdded", {"thread_id": thread_id, "anchor": anchor})
    return {"thread_id": thread_id, "state": "open", "version": 0}


def set_comment_state(context: ReviewContext, payload):
    thread_id, state, expected = payload.get("thread_id"), payload.get("state"), payload.get("expected_version")
    if state not in {"open", "resolved"} or type(expected) is not int:
        fail("코멘트 상태와 버전을 확인해주세요.")
    resolution = context.public(_text(payload.get("resolution", ""), "처리 내용", required=state == "resolved"))
    with context.db.transaction() as conn:
        row = conn.execute(
            "SELECT * FROM review_threads WHERE id=? AND task_id=?", (thread_id, context.task_id)
        ).fetchone()
        if row is None:
            fail("이 작업의 코멘트가 아닙니다.")
        if row["version"] != expected:
            fail("다른 화면에서 코멘트가 바뀌었습니다. 새로고침해주세요.", ErrorCode.STALE_VERSION)
        conn.execute(
            "UPDATE review_threads SET state=?,resolution=?,version=? WHERE id=?",
            (state, resolution, expected + 1, thread_id),
        )
        context.store._event(conn, context.task_id, "ReviewThreadUpdated", {"thread_id": thread_id, "state": state, "version": expected + 1})
    return {"thread_id": thread_id, "state": state, "version": expected + 1}


def decide(context: ReviewContext, payload):
    decision = payload.get("decision")
    if decision not in {"approved", "rejected"}:
        fail("검토 결과를 선택해주세요.")
    note = context.public(_text(payload.get("note", ""), "의견", required=decision == "rejected"))
    actor = _actor(payload)
    collected = collect(context)
    if payload.get("review_digest") != collected["digest"]:
        fail("변경 내용이 바뀌었습니다. 최신 변경을 확인한 뒤 결정해주세요.", ErrorCode.STALE_VERSION)
    # Hashing every source file is slow; prove it before taking the write lock and only
    # confirm inside the transaction that no newer verification run appeared meanwhile.
    proof = verification_state(context) if decision == "approved" else None
    with context.db.transaction() as conn:
        context.store.assert_change_allowed(context.task_id, conn)
        if decision == "approved":
            assert proof is not None
            if not collected["complete"]:
                fail("변경 내용이 검토 한도를 넘어 일부만 표시됩니다. 범위를 줄인 뒤 승인할 수 있습니다.", ErrorCode.POLICY_VIOLATION)
            open_count = conn.execute(
                "SELECT COUNT(*) FROM review_threads WHERE task_id=? AND kind='diff' AND state='open'",
                (context.task_id,),
            ).fetchone()[0]
            if open_count:
                fail(f"처리하지 않은 코멘트 {open_count}개가 있습니다.", ErrorCode.POLICY_VIOLATION)
            if not proof["current"]:
                fail(f"현재 변경에 대한 검증 통과 기록이 필요합니다: {proof['reason']}", ErrorCode.POLICY_VIOLATION)
            latest = conn.execute(
                "SELECT id FROM verification_runs WHERE task_id=? ORDER BY rowid DESC LIMIT 1",
                (context.task_id,),
            ).fetchone()
            if latest is None or latest[0] != proof["run_id"]:
                fail("결정하는 동안 검증이 다시 실행되었습니다. 최신 결과를 확인해주세요.", ErrorCode.STALE_VERSION)
        exists = conn.execute(
            "SELECT 1 FROM review_decisions WHERE task_id=? AND kind='code' AND evidence_digest=? AND actor=?",
            (context.task_id, collected["digest"], actor),
        ).fetchone()
        if exists:
            fail("같은 변경 내용에 이미 결정을 남겼습니다.", ErrorCode.STALE_VERSION)
        decision_id = identifier()
        conn.execute(
            "INSERT INTO review_decisions(id,task_id,evidence_digest,kind,actor,decision,note,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (decision_id, context.task_id, collected["digest"], "code", actor, decision, note, context.store.clock()),
        )
        context.store._event(
            conn,
            context.task_id,
            "ReviewDecisionRecorded",
            {"decision_id": decision_id, "kind": "code", "decision": decision, "evidence_digest": collected["digest"]},
        )
    return {"decision_id": decision_id, "decision": decision, "review_digest": collected["digest"]}
