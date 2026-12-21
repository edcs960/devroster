"""safe-anything on the review screen: which findings this task's change brought (T-63 stage 2).

For each module the base commit (``basis``) and the work tree are copied into two staged copies
(scan_staging: never the folders themselves), scanned offline under isolation (security_scan) and
compared (domain.scan_compare) through the git diff between them. Base files are read as raw blobs
(``ls-tree`` + ``cat-file``: no attributes, filters or export-ignore), work files through
``read_regular_file`` (no FIFO, device or link, bounded). Line keys are keyed hashes made for one
comparison and never stored; only classified findings (six fields + class and stage) are kept,
in the management folder. Warnings only: approvals, decisions and gates do not change. Runs on a
background thread; the screen polls.
"""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
import stat
import subprocess
import threading
import time
from pathlib import Path, PurePosixPath

from agent_dev.adapters import git_guard, safe_write
from agent_dev.domain import scan_compare
from agent_dev.domain.content import content_digest, digest
from agent_dev.domain.errors import DomainError

LIST_LIMIT = 4 * 1024 * 1024
DIFF_LIMIT = 16 * 1024 * 1024
_OPTIONS = ("--no-pager", "--literal-pathspecs", "-c", "core.quotepath=false",
            "-c", "color.ui=never", "-c", "diff.noprefix=false", "-c", "diff.mnemonicPrefix=false",
            "-c", "diff.relative=false", "-c", "diff.srcPrefix=a/", "-c", "diff.dstPrefix=b/",
            "-c", "diff.autoRefreshIndex=false")  # fmt: skip
STAGE_LABELS = {"committed": "커밋됨·미병합"}
STORED = ("완료", "비교 확인 필요")  # a failed or not-run side is scanned again next time
STALE_AFTER = 30 * 60  # a job still "running" after this is treated as gone
_lock = threading.Lock()
_jobs: dict = {}  # task key -> {"state", "result", "started"}


def basis(binding) -> str:
    """The commit findings are compared with (the task's start). T-62 B1 replaces this."""
    return str(binding.get("base_commit") or "")


def _git(root, arguments, limit, pin=None):
    """``pin`` (git_store.Pin): the worktree's own Git folders, never its ``.git`` (T-160 PR-3c)."""
    from agent_dev.adapters.bounded_process import run_bounded

    try:  # optional locks off: with diff.autoRefreshIndex=false the index is never rewritten
        env = git_guard.filters_off(root, pin=pin) if arguments[0] == "diff" else git_guard.env(pin=pin)  # a diff reads the work tree
    except DomainError:
        raise OSError("git settings unreadable") from None
    if arguments[0] == "diff":  # and no git in a submodule there (T-160 PR-3a)
        arguments = [arguments[0], git_guard.NO_SUBMODULES, *arguments[1:]]
    result = run_bounded(["git", *git_guard.INTERNAL, *_OPTIONS, "-C", str(root), *arguments], cwd=root, env=env, timeout=60,
                         limit=limit, stderr=subprocess.DEVNULL)  # fmt: skip
    if result.returncode and not result.truncated:
        raise OSError("git failed")
    return result.output, bool(result.truncated)


def _scope(allowed) -> list:
    return [str(path).strip("/") for path in allowed or [] if str(path).strip("/")]


def _in_scope(path: str, allowed) -> bool:
    return any(path == p or path.startswith(p + "/") for p in allowed)  # no scope: nothing (as review)


def _records(raw: bytes) -> list:
    return [item.decode("utf-8", "replace") for item in raw[: raw.rfind(b"\0") + 1].split(b"\0") if item]


BATCH = 200  # blobs per ``git show``


def _stage_base(staged, root, base, allowed, pin=None) -> bool:
    """The base commit's regular files in scope as raw blobs (no attributes or filters), sizes from
    the listing so nothing over a limit is read, read in batches. Complete?"""
    from agent_dev.adapters import scan_staging

    listed, cut = _git(root, ["ls-tree", "-r", "-l", "-z", "--full-tree", base, "--", *allowed], LIST_LIMIT, pin)
    wanted, total = [], 0
    for record in _records(listed):
        meta, _, path = record.partition("\t")
        mode, kind, sha, size = ([*meta.split(), "", "", "", ""])[:4]
        if not path or not _in_scope(path, allowed):
            continue
        if kind != "blob" or mode not in ("100644", "100755") or not size.isdigit():
            staged.count("링크" if mode == "120000" else "일반 파일 아님")
        elif scan_staging.secret_name(name := path.rsplit("/", 1)[-1]) or name.lower() in scan_staging.SUPPRESSION_FILES:
            scan_staging.add(staged, path, b"")  # counted as add() counts it; never read, never in the budget
        elif int(size) > scan_staging.FILE_LIMIT:
            staged.count("큰 파일")
        elif len(wanted) >= scan_staging.COUNT_LIMIT:
            staged.count("파일 수 상한")
        elif total + int(size) > scan_staging.TOTAL_LIMIT:
            staged.count("전체 크기 상한")
        else:
            wanted.append((path, sha, int(size)))
            total += int(size)
    blobs: dict = {}
    unique = list(dict.fromkeys((sha, size) for _, sha, size in wanted))
    for start in range(0, len(unique), BATCH):
        batch = unique[start : start + BATCH]
        expected = sum(size for _, size in batch)
        data, too_big = _git(root, ["show", "--no-textconv", *(sha for sha, _ in batch)], expected + 1, pin)
        if too_big or len(data) != expected:
            raise OSError("git show gave other bytes than listed")
        offset = 0
        for sha, size in batch:
            blobs[sha], offset = data[offset : offset + size], offset + size
    for path, sha, _ in wanted:
        scan_staging.add(staged, path, blobs[sha])
    return not cut


def _through_link(root, name) -> bool:
    parts = PurePosixPath(name).parts
    return any((Path(root) / Path(*parts[:depth])).is_symlink() for depth in range(1, len(parts)))


def _work_files(root, allowed, pin=None) -> tuple[list, bool]:
    listed, cut = _git(root, ["ls-files", "-co", "--exclude-standard", "-z", "--", *allowed], LIST_LIMIT, pin)
    return sorted(dict.fromkeys(name for name in _records(listed) if _in_scope(name, allowed))), cut


def _read_work(root, name):
    """(bytes or None, reason) of one work file, never through a link, a FIFO or a device: the
    folders on the way are walked without following a link (T-157), so one swapped for a link
    after ``_through_link`` looked is not gone through either."""
    from agent_dev.adapters import scan_staging

    if _through_link(root, name):
        return None, "링크"
    limit = scan_staging.FILE_LIMIT + 1
    try:
        found = safe_write.open_regular(Path(root).resolve(), name)
    except safe_write.LinkInPath:
        return None, "링크"
    except FileNotFoundError:
        return None, ""  # deleted in the work tree: the base side has it
    except OSError:
        return None, "읽지 못한 파일"
    if found is None:  # gone, a link or not a regular file: named as before
        if safe_write.link_on_way(Path(root).resolve(), name):  # lstat below follows folder links
            return None, "링크"
        try:
            kind = os.lstat(Path(root) / name).st_mode
        except FileNotFoundError:
            return None, ""
        except OSError:
            return None, "읽지 못한 파일"
        return None, "링크" if stat.S_ISLNK(kind) else "일반 파일 아님"
    stream, _ = found
    with stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        return None, "큰 파일"
    return data, ""


def _stage_work(staged, root, allowed, pin=None) -> bool:
    from agent_dev.adapters import scan_staging

    names, cut = _work_files(root, allowed, pin)
    for name in names:
        data, reason = _read_work(root, name)
        if data is not None:
            scan_staging.add(staged, name, data)
        elif reason:
            staged.count(reason)
    return not cut


def _lines(staged, path) -> list:
    try:
        return (staged.root / "orig" / path).read_bytes().split(b"\n")
    except OSError:
        return []


def _keyer(base_staged, work_staged):
    secret = secrets.token_bytes(32)  # this comparison only; never stored
    cache: dict = {}

    def key(side, path, line):
        staged = base_staged if side == "base" else work_staged
        if (side, path) not in cache:
            cache[(side, path)] = _lines(staged, path)
        lines = cache[(side, path)]
        text = lines[line - 1].strip() if 0 < line <= len(lines) else b""
        return hmac.new(secret, text, hashlib.sha256).digest()

    return key


def _stages(collected, module) -> dict:
    found: dict = {}
    for item in collected.get("modules", []):
        if item["id"] == module:
            for entry in item["files"]:
                found.setdefault(entry["path"], set()).add(entry["stage"])
                if entry.get("old_path"):
                    found.setdefault(entry["old_path"], set()).add(entry["stage"])
    return found


def _stage_label(stages) -> str:
    if not stages:
        return ""
    if len(stages) > 1:
        return "파일에 여러 단계 변경"
    return STAGE_LABELS.get(next(iter(stages)), "미커밋")


def _changes(root, base, allowed, pin=None):
    """The diff from ``base`` to the work tree: files from name-status, lines from a -U0 patch."""
    status, status_cut = _git(root, ["diff", "--no-ext-diff", "--name-status", "-z", "-M", base, "--", *allowed],
                              LIST_LIMIT, pin)  # fmt: skip
    patch, diff_cut = _git(root, ["diff", "--no-ext-diff", "--no-textconv", "--no-color", "--text", "-M", "-U0",
                                  base, "--", *allowed], DIFF_LIMIT, pin)  # fmt: skip
    changes = scan_compare.parse_diff(patch, scan_compare.parse_name_status(status))
    untracked, untracked_cut = _git(root, ["ls-files", "--others", "--exclude-standard", "-z", "--", *allowed],
                                    LIST_LIMIT, pin)  # fmt: skip
    changes.new_files.update(name for name in _records(untracked) if _in_scope(name, allowed))
    return changes, not (diff_cut or status_cut or untracked_cut)


def _fail(state, reason):
    return {"state": state, "reason": reason, "items": [], "counts": {}}


def scan_module(root, binding, allowed, stages, pin=None) -> dict:
    """One module's classified findings (never raises; a failure is a result). ``pin``: the
    worktree's own Git folders (T-160 PR-3c), found when the review started."""
    from agent_dev.adapters import scan_staging, security_scan

    base = basis(binding)
    if not base:
        return _fail("비교 확인 필요", "작업 시작 커밋을 알 수 없습니다.")
    allowed = _scope(allowed)
    if not allowed:
        return _fail("비교 확인 필요", "이 모듈에 허용 경로가 없습니다.")
    try:
        with scan_staging.staging() as (base_staged, base_home), scan_staging.staging() as (work_staged, work_home):
            base_whole = _stage_base(base_staged, root, base, allowed, pin)
            work_whole = _stage_work(work_staged, root, allowed, pin)
            locations, forbidden = security_scan.boundary(root)
            before = security_scan.run(base_staged, base_home, locations=locations, forbidden=forbidden)
            after = security_scan.run(work_staged, work_home, locations=locations, forbidden=forbidden)
            for side in (before, after):
                if side["state"] in ("실패", "미실행"):
                    return _fail(side["state"], side.get("reason", ""))
            changes, diff_whole = _changes(root, base, allowed, pin)
            ignore_changed = any(PurePosixPath(p).name == ".gitignore" for p in changes.touched())
            why = [text for bad, text in (
                (not (base_whole and work_whole), "파일 목록이 상한에 잘림"), (not diff_whole, "diff가 상한에 잘림"),
                (ignore_changed, ".gitignore 변경"),
                (before["state"] != "완료", f"작업 시작 커밋 쪽 {before['state']}"),
                (after["state"] != "완료", f"작업본 쪽 {after['state']}"),
                (before.get("tool") != after.get("tool"), "두 검사의 도구 버전이 다름")) if bad]  # fmt: skip
            trusted = not why
            items = scan_compare.compare(before["findings"], after["findings"], changes,
                                         _keyer(base_staged, work_staged), trusted=trusted)  # fmt: skip
    except Exception as exc:  # noqa: BLE001 -- a warning never breaks the review screen
        return _fail("실패", f"검사를 준비하지 못했습니다({type(exc).__name__}).")
    renamed = {v: k for k, v in changes.renames.items()}
    for item in items:
        item["stage"] = _stage_label(stages.get(item["path"]) or stages.get(renamed.get(item["path"], "")) or set())
    return {
        "state": "완료" if trusted else "비교 확인 필요",
        "reason": "" if trusted else f"신규·해소를 단정하지 않았습니다({', '.join(why)}).",
        "items": items, "counts": scan_compare.counts(items), "tool": after.get("tool", ""),
        "excluded": {"기준": before.get("excluded", {}), "작업본": after.get("excluded", {})}, "note": security_scan.NOTE,
    }  # fmt: skip


def _work_key(root, base, allowed, stages, pin=None) -> str:
    """What the result depends on: base, work contents (bounded, no FIFO/link), stages, method, tool."""
    from agent_dev.adapters import security_scan

    scope = _scope(allowed)
    names = _work_files(root, scope, pin)[0] if scope else []
    files = []
    for name in names:
        data, reason = _read_work(root, name)
        files.append([name, content_digest(data) if data is not None else reason or "missing"])
    tool = security_scan.current_tool(security_scan.boundary(root)[1])  # never a project's own scanner
    return digest({"base": base, "files": files, "method": security_scan.METHOD, "tool": tool, "scope": scope,
                   "stages": {k: sorted(v) for k, v in sorted(stages.items())}})  # fmt: skip


def _run(task_key, token, workspace, modules):
    from agent_dev.adapters import security_scan

    result = {}
    try:
        for module, (root, binding, allowed, stages, pinned) in modules.items():
            target = f"{task_key}:{module}"
            try:
                key = _work_key(root, basis(binding), allowed, stages, pinned)
                stored = security_scan.latest(workspace, "review", target, key)
            except Exception:  # noqa: BLE001
                key, stored = "", None
            if stored is not None and not stored["stale"] and stored.get("state") in STORED:
                result[module] = stored
                continue
            value = scan_module(root, binding, allowed, stages, pinned)
            try:
                if key and _work_key(root, basis(binding), allowed, stages, pinned) != key:
                    value = dict(value, state="비교 확인 필요", reason="검사 중 파일이 바뀌었습니다. 다시 검사해주세요.")
                elif key and value["state"] in STORED:
                    security_scan.record(workspace, "review", target, key, value)
            except Exception:  # noqa: BLE001, S110 -- storing is best effort; the result is shown anyway
                pass
            result[module] = value
    finally:  # a job never stays "running", whatever happened; a newer job's result is kept
        with _lock:
            if _jobs.get(task_key, {}).get("token") == token:
                _jobs[task_key] = {"state": "done", "result": result, "token": token}


def start(context, workspace) -> dict:
    """Start (or reuse) this task's scan; the inputs are read here, the scan runs on a thread."""
    from agent_dev.adapters import development_review

    task_key = f"{workspace}:{context.task_id}"
    with _lock:
        job = _jobs.get(task_key)
        if job and job["state"] == "running" and time.time() - (job.get("started") or 0) < STALE_AFTER:
            return {"state": "running"}
        token = secrets.token_hex(8)
        _jobs[task_key] = {"state": "running", "result": None, "started": time.time(), "token": token}  # claimed
    try:
        collected = development_review.collect(context)
        modules = {}
        for module in sorted(context.bindings):
            root, binding, allowed = context.binding(module)
            modules[module] = (root, binding, allowed, _stages(collected, module), context.pins[module])
    except BaseException:
        with _lock:
            if _jobs.get(task_key, {}).get("token") == token:
                _jobs.pop(task_key, None)
        raise
    threading.Thread(target=_run, args=(task_key, token, workspace, modules), name="devroster-review-scan", daemon=True).start()
    return {"state": "running"}


def status(workspace, task_id) -> dict:
    with _lock:
        job = _jobs.get(f"{workspace}:{task_id}")
    if not job:
        return {"state": "idle"}
    return {"state": job["state"], "modules": job["result"] or {}}
