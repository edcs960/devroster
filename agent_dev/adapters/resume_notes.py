"""Hand a person's note to a stopped task (T-176): the checks around the store's transaction.

Called by the web API and the command line directly (never by workflow_definitions, which
the modules imported here reach: that would be an import cycle). A note is checked against the
same conditions as a run before anything is kept: a workspace whose records came with the folder,
a missing AI, the execute switch, unreadable secrets, a run in progress, and the outer limits
(attempts, run time, a budget pause, the daily cap, a skill check) refuse it unchanged. A budget
pause is never approved with a note: the person resumes without one first.
"""

import logging
import os
import re
import stat
from contextlib import ExitStack

from agent_dev.adapters import workspace_trust
from agent_dev.adapters.preparation import require_ai
from agent_dev.adapters.secrets import merged, require_readable
from agent_dev.domain import resume_note
from agent_dev.domain.content import digest, redact
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.execution_limits import limits

FILE_BYTES = 65536
REQUEST_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")


def apply(runtime, task_id, text, *, actor, request_id, block_version, task_version) -> dict:
    """Apply ``text`` to the stop that blocks ``task_id``: ``{note_id, target, phases,
    generation, beyond_limit}``. The versions are what the person saw (None only from the
    command line: the stop of now)."""
    if not isinstance(actor, str) or not actor.strip() or len(actor) > 120:
        raise DomainError(ErrorCode.INVALID_INPUT, "메모를 낸 사람 이름은 1~120자여야 합니다.")
    if not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id):
        raise DomainError(ErrorCode.INVALID_INPUT, "요청 ID는 영문·숫자·_·- 1~80자여야 합니다.")
    if any(v is not None and type(v) is not int for v in (block_version, task_version)):
        raise DomainError(ErrorCode.INVALID_INPUT, "막힘 버전과 작업 버전은 정수여야 합니다.")
    workspace_trust.require(runtime.root, "작업 실행")
    require_ai(runtime.root)
    runtime.require_flag("execute")
    masks = require_readable(runtime.root)  # decoys included; unreadable refuses (SecretsUnreadable)
    runtime.store.secrets = merged(runtime.store.secrets, masks)
    # Kept masked; the home folder stays as written (shown and sent to an AI masked, D9).
    note = redact(resume_note.clean(text), tuple(runtime.store.secrets))
    if len(note) > resume_note.NOTE_CHARS:  # a mask can be longer than the value it hides
        raise DomainError(
            ErrorCode.INVALID_INPUT,
            f"비밀값을 가리고 나니 메모가 {resume_note.NOTE_CHARS}자를 넘습니다. 메모를 조금 줄여 주세요.",
        )
    store = runtime.store
    with ExitStack() as stack:
        try:
            lease = stack.enter_context(runtime.safety.lease(f"task:{task_id}"))
        except DomainError as exc:
            if exc.code == ErrorCode.LEASE_CONFLICT:
                raise DomainError(ErrorCode.LEASE_CONFLICT, "실행 중에는 메모를 붙일 수 없습니다.") from exc
            raise
        resolved = store.snapshot(task_id)["resolved"]
        due = store.budget_pause(task_id, resolved.get("usage_policy"))[0]
        refused = resume_note.limit_refusal(store.execution_usage(task_id), limits(resolved.get("execution_limits")), due)
        if refused:
            raise DomainError(ErrorCode.POLICY_VIOLATION, refused)
        result = store.apply_resume_note(
            task_id, lease, note, actor=actor, request_id=request_id,
            block_version=block_version, task_version=task_version,
        )  # fmt: skip
        if result.pop("replayed", False):  # a resend: recorded the first time
            return result
        try:  # a handoff record; the note stays applied if it cannot be written
            runtime.artifacts.checkpoint(task_id, lease, "resume note: " + str(result["target"]))
        except Exception:
            logging.getLogger(__name__).exception("The checkpoint after a note could not be written")
        return result


def read_note_file(path) -> tuple[str, str]:
    """A note file's text and digest: a regular file of at most 64 KB, checked on the file
    really opened (a FIFO does not block the open, a symbolic link is refused where the OS can)."""
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    refused = DomainError(ErrorCode.INVALID_INPUT, "메모 파일은 64KB 이하의 일반 UTF-8 글 파일이어야 합니다(링크·장치 안 됨).")
    try:
        handle = os.open(path, flags)
    except OSError as exc:
        raise refused from exc
    try:
        info = os.fstat(handle)
        if not stat.S_ISREG(info.st_mode) or info.st_size > FILE_BYTES:
            raise refused
        data = b""
        while len(data) <= FILE_BYTES:
            chunk = os.read(handle, FILE_BYTES + 1 - len(data))
            if not chunk:
                break
            data += chunk
    finally:
        os.close(handle)
    if len(data) > FILE_BYTES:
        raise refused
    try:
        text = data.decode("utf-8").removeprefix("﻿")
    except UnicodeDecodeError as exc:
        raise refused from exc
    return text, digest(text)


def apply_from_cli(runtime, args) -> dict:
    """``task resume --note FILE``: the note applied to the stop of now, before the run."""
    if not getattr(args, "note", None):
        return {}
    text = getattr(args, "note_text", None)
    if text is None:
        text = read_note_file(args.note)[0]
    result = apply(
        runtime, args.task_id, text, actor=getattr(args, "actor", None) or "local-user",
        request_id=args.request_id, block_version=None, task_version=None,
    )  # fmt: skip
    return {"resume_note": {key: result[key] for key in ("note_id", "target", "phases", "beyond_limit")}}
