"""Project hooks in `.ai/hooks/hooks.json`, run by DevRoster itself for every AI tool.

A hook is a command the project wants run at a DevRoster moment (after code edits, before
verification, before publishing, ...). DevRoster runs it, not the AI tool, so it behaves the
same whether Claude, Codex, Gemini or an API model did the work. Three moments block on
failure (after_edit, before_verify, before_publish); the rest only record their result.

A repository can carry anyone's hooks, so nothing runs until the local user approves the
exact content: the digest of every file in the `.ai/hooks` folder (hooks.json and its scripts). A
changed folder needs a new approval before a task can be approved, and a folder that changes
after approval does not run.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import ntpath
import os
import stat
import subprocess
import time
from pathlib import Path, PureWindowsPath

from agent_dev.adapters import honeytoken_checks, launchd_watch, sandbox_settings
from agent_dev.adapters.source_explorer import redirects
from agent_dev.domain.content import redact
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.failure_repeat import shown_tail

HOOKS_DIR = ".ai/hooks"
HOOKS_FILE = ".ai/hooks/hooks.json"
APPROVAL_FILE = "ai-hooks-approval.json"
# Moment -> "block" (failure stops that step) or "record" (failure is only recorded).
EVENTS = {
    "after_edit": "block",
    "before_verify": "block",
    "before_publish": "block",
    "after_verify": "record",
    "after_publish": "record",
    "on_problem": "record",
    "phase_start": "record",
    "phase_end": "record",
    "studio_confirmed": "record",
}
MAX_FILE_BYTES = 64 * 1024
MAX_HOOKS_PER_EVENT = 10
DEFAULT_TIMEOUT = 120
MAX_TIMEOUT = 600
LOCAL_PORTS_DIGEST = "local_ports-v1:"  # T-199 D17
UNAPPROVED = (
    "프로젝트 훅(.ai/hooks)이 아직 승인되지 않았거나 승인 후 바뀌었습니다. "
    "프로젝트 설정 > AI 지침 > 프로젝트 훅에서 내용을 확인하고 승인해주세요."
)
UNREADABLE = ".ai/hooks의 폴더나 파일을 읽지 못했습니다. 읽기 권한을 확인해주세요."
WINDOWS_NAMES = os.name == "nt"  # tests switch this on elsewhere
OUTPUT_TAIL = 4000
# A failed row of these moments carries its repeat basis (T-200 D4): only after_edit failures are keyed.
REPEAT_EVENTS = ("after_edit",)
# Only what a build tool needs to start; secrets and provider keys are never passed on.


def _fail(message: str) -> DomainError:
    return DomainError(ErrorCode.INVALID_INPUT, message)


def _renamed_on_windows(name: str) -> bool:
    """Whether Windows opens this name as another file: `a.txt.` is read as `a.txt`, `NUL` as a device."""
    reserved = getattr(ntpath, "isreserved", None)  # Python 3.13+
    return name != name.rstrip(". ") or (reserved(name) if reserved else PureWindowsPath(name).is_reserved())


def _order(path):
    """``tree_digest``'s order; names Windows compares as equal are told apart by their spelling."""
    return path, path.as_posix()


def _read_folder(folder: Path) -> tuple[bytes, dict[str, str], list[str]]:
    """One reading of the whole hook folder (T-202): (hooks.json, {path: sha256} in digest order, top names).

    Unlike a skill's ``tree_digest`` nothing is left out: a hook can run any file here by name, so a folder
    that cannot be listed, a link or a pipe is refused instead of skipped. hooks.json is returned as the
    bytes its row was made from, so what is shown and what is approved are the same reading."""
    try:
        if redirects(folder.lstat()):
            raise _fail(".ai/hooks 폴더는 심볼릭 링크나 정션일 수 없습니다.")
        name = Path(HOOKS_FILE).name
        files, folders, top = [], [folder], []
        while folders:
            current = folders.pop()
            for item in current.iterdir():
                item.name.encode()  # a name that is not UTF-8 has no row to stand in
                if current is folder and item.name.casefold() == name:
                    top.append(item.name)
                if WINDOWS_NAMES and _renamed_on_windows(item.name):  # before lstat, which may find nothing there
                    raise _fail(".ai/hooks 안에 Windows가 다른 파일로 여는 이름(끝의 점·공백, 예약 이름)이 있습니다. 이름을 바꿔주세요.")
                info = item.lstat()
                if redirects(info):
                    raise _fail(".ai/hooks 안에 심볼릭 링크나 정션이 있습니다.")
                if stat.S_ISDIR(info.st_mode):
                    folders.append(item)
                elif stat.S_ISREG(info.st_mode):
                    files.append(item)
                else:
                    raise _fail(".ai/hooks에는 일반 파일과 폴더만 둘 수 있습니다.")
        shown = name if name in top else top[0] if len(top) == 1 else ""
        raw, rows = None, {}
        for item in sorted(files, key=_order):
            relative = item.relative_to(folder).as_posix()
            with item.open("rb") as file:
                if relative != shown:
                    rows[relative] = hashlib.file_digest(file, "sha256").hexdigest()  # any size, never held whole
                    continue
                raw = file.read(MAX_FILE_BYTES + 1)
            if len(raw) > MAX_FILE_BYTES:
                raise _fail("hooks.json이 64KiB를 넘습니다.")
            rows[relative] = hashlib.sha256(raw).hexdigest()
    except OSError:
        raise _fail(UNREADABLE) from None
    except UnicodeEncodeError:
        raise _fail(".ai/hooks 안에 이름이 UTF-8이 아닌 파일이나 폴더가 있습니다. 이름을 바꿔주세요.") from None
    if raw is None:
        raise _fail("hooks.json이 읽는 동안 바뀌었습니다. 다시 열어 확인해주세요.")
    return raw, rows, top


def _digest(raw: bytes, rows: dict[str, str], top: list[str], ports: bool) -> str:
    """The folder's digest, in the format ``tree_digest`` writes: approvals of ordinary folders still match.

    Hooks with local ports carry their own prefix (T-199 D17) and count hooks.json by its exact name only:
    another entry spelled the same in another case is refused instead of guessed (T-199, fourth review)."""

    def folded(kept):
        return hashlib.sha256("\n".join(f"{path}\0{sha}" for path, sha in kept.items()).encode()).hexdigest()

    if not ports:
        return folded(rows)
    name = Path(HOOKS_FILE).name
    if top != [name]:
        fix = "대소문자만 다르게 쓴 파일을 지워주세요" if name in top else "이름을 소문자로 바꿔주세요"
        raise _fail(f"로컬 포트를 허용하는 훅 파일의 이름은 정확히 hooks.json이어야 합니다. {fix}.")
    rest = folded({path: sha for path, sha in rows.items() if path != name})
    return LOCAL_PORTS_DIGEST + hashlib.sha256(f"{rest}\n{hashlib.sha256(raw).hexdigest()}".encode()).hexdigest()


def read_hooks(root) -> dict:
    """{"events": {event: [hook]}, "digest": str}; empty when the project has no hooks."""
    path = Path(root) / HOOKS_FILE
    try:
        info = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return {"events": {}, "digest": ""}
    except OSError:  # not "no hooks": that would silently drop the hooks that block a step (T-202)
        raise _fail(UNREADABLE) from None
    if redirects(info):
        raise _fail("hooks.json은 심볼릭 링크일 수 없습니다.")
    if not stat.S_ISREG(info.st_mode):
        raise _fail("hooks.json은 일반 파일이어야 합니다.")
    raw, files, top = _read_folder(path.parent)
    try:
        text = raw.decode("utf-8")
        value = json.loads(text)
    except (UnicodeDecodeError, ValueError):
        raise _fail("hooks.json은 UTF-8 JSON이어야 합니다.") from None
    except RecursionError:
        raise _fail("hooks.json의 괄호가 너무 깊게 겹쳐 있어 읽을 수 없습니다.") from None
    if redact(text) != text:
        raise _fail("hooks.json에 비밀값으로 보이는 내용이 있습니다. 환경변수 이름만 쓰세요.")
    if not isinstance(value, dict):
        raise _fail("hooks.json은 {\"이벤트\": [훅, ...]} 형태여야 합니다.")
    events = {}
    for event, hooks in value.items():
        if event not in EVENTS:
            raise _fail(f"알 수 없는 훅 시점입니다: {event} (사용 가능: {', '.join(EVENTS)})")
        if not isinstance(hooks, list) or len(hooks) > MAX_HOOKS_PER_EVENT:
            raise _fail(f"{event}에는 훅 목록(최대 10개)을 적어주세요.")
        rows = []
        for index, hook in enumerate(hooks):
            command = hook.get("run") if isinstance(hook, dict) else None
            if (
                not isinstance(command, list)
                or not command
                or len(command) > 64
                or not all(isinstance(a, str) and a and len(a) <= 1000 for a in command)
            ):
                raise _fail(f"{event}[{index}]의 run은 명령과 인수의 배열이어야 합니다 (셸 문자열 금지).")
            timeout = hook.get("timeout", DEFAULT_TIMEOUT)
            if type(timeout) is not int or not 1 <= timeout <= MAX_TIMEOUT:
                raise _fail(f"{event}[{index}]의 timeout은 1~600초입니다.")
            name = hook.get("name") or " ".join(command)[:80]
            network = hook.get("network", False)
            if not isinstance(network, bool):
                raise _fail(f"{event}[{index}]의 network는 true/false입니다.")
            what = f"{event}[{index}]의 local_ports"  # T-199: the same checks as a verification command's
            ports = sandbox_settings.checked_ports(hook["local_ports"], network, what) if "local_ports" in hook else ()
            rows.append({"name": str(name)[:80], "run": command, "timeout": timeout,
                         **({"network": True} if network else {}), **({"local_ports": list(ports)} if ports else {})})  # fmt: skip
        if rows:
            events[event] = rows
    # T-199 D17: hooks with local_ports are approved again, an approval made before the key was known never covers them
    marked = any("local_ports" in row for rows in events.values() for row in rows)
    return {"events": events, "digest": _digest(raw, files, top, marked) if events else ""}


def approved_digest(config_root) -> str:
    """The approved hook digest, kept in the management folder (workspace_trust).

    An approval file inside the project (APPROVAL_FILE, written by older versions) is
    ignored: a repository could ship one. An untrusted workspace has no approval.
    """
    from agent_dev.adapters import workspace_trust

    if not workspace_trust.is_trusted(config_root):
        return ""
    return workspace_trust.hook_approval(config_root)


def approve(config_root, project_root, digest_value: str, actor: str = "local-user") -> dict:
    """Approve exactly the hooks the user reviewed; a newer folder must be reviewed again."""
    if Path(config_root).resolve() == Path(project_root).resolve():
        # Approval is personal and local; it must never land in the repository itself.
        raise _fail("DevRoster 작업 공간으로 설정한 프로젝트에서만 훅을 승인할 수 있습니다.")
    current = read_hooks(project_root)
    if not current["events"]:
        raise _fail("승인할 훅이 없습니다.")
    if digest_value != current["digest"]:
        raise DomainError(ErrorCode.STALE_VERSION, "확인한 뒤 훅이 바뀌었습니다. 다시 확인해주세요.")
    from agent_dev.adapters import workspace_trust

    workspace_trust.require(config_root, "훅 승인")
    from agent_dev.adapters import trust_approvals

    trust_approvals.approve_hooks(config_root, digest_value, actor)
    return {"digest": digest_value}


def snapshot_value(project_root, config_root) -> dict | None:
    """Hooks frozen into an approved task; refuses unapproved or changed hooks."""
    hooks = read_hooks(project_root)
    if not hooks["events"]:
        return None
    if approved_digest(config_root) != hooks["digest"]:
        raise DomainError(ErrorCode.APPROVAL_REQUIRED, UNAPPROVED)
    return hooks


def _command(project_root: Path, command: list[str]) -> list[str]:
    first = command[0].replace("\\", "/")
    if first.startswith(("./.ai/hooks/", ".ai/hooks/")):
        # Scripts run from the approved project folder, not from a worktree copy.
        script = (project_root / first.removeprefix("./")).resolve()
        if not script.is_relative_to((project_root / HOOKS_DIR).resolve()):
            raise _fail("훅 스크립트는 .ai/hooks 안에 있어야 합니다.")
        return [str(script), *command[1:]]
    return list(command)


def _approved_here(bundle: dict, config_root) -> Path | None:
    """The project folder to run ``bundle`` in, only if it is this workspace's project folder,
    the hook file there holds exactly these hooks, and this computer approved them (T-94).

    A bundle comes from an approved task's input; a folder copied with its DB brings such inputs
    along, so the bundle alone never decides what runs or where."""
    if config_root is None:
        return None
    if not bundle.get("root"):
        return None  # never "the current folder"
    try:
        source = _own_source(bundle, config_root)
        if source is None:
            return None
        current = read_hooks(source)
    except (DomainError, OSError, ValueError, TypeError):
        return None
    same = current["events"] == bundle.get("events") and current["digest"] == bundle.get("digest")
    if not same or not current["digest"] or approved_digest(config_root) != current["digest"]:
        return None
    return source


def _own_source(bundle: dict, config_root) -> Path | None:
    """This workspace's project folder when ``bundle`` names it, else None."""
    from agent_dev.adapters.workspace_locator import project_root as source_of

    source = Path(source_of(Path(config_root))).resolve()
    return source if Path(str(bundle["root"])).resolve() == source else None


def _not_approved_reason(bundle: dict, config_root) -> str:
    """Why approved hooks do not run here. A hooks.json approved by an earlier version can hold
    a key in a format masked now (T-133): it is refused for that, not "changed after approval".
    Only this workspace's own project folder is read for the reason."""
    try:
        source = _own_source(bundle, config_root) if bundle.get("root") and config_root is not None else None
        path = source / HOOKS_FILE if source is not None and not redirects((source / HOOKS_DIR).lstat()) else None
        # Judged on the file itself (T-155), not on the wording of another check's error.
        if path is not None and path.is_file() and not path.is_symlink() and path.stat().st_size <= MAX_FILE_BYTES:
            text = path.read_bytes().decode("utf-8", errors="replace")
            if redact(text) != text:
                return ("hooks.json에 비밀값으로 보이는 내용이 있어 훅을 실행하지 않았습니다. "
                        "환경변수 이름만 쓰도록 고친 뒤 다시 승인하면 새 작업에서 사용됩니다.")  # fmt: skip
    except (DomainError, OSError, ValueError, TypeError):
        pass  # a workspace marker that cannot be read: the plain reason below, never a raised error
    return "승인한 뒤 .ai/hooks가 바뀌어 훅을 실행하지 않았습니다. 다시 승인한 뒤 새 작업에서 사용됩니다."


def run(event: str, bundle: dict | None, project_root, cwd, context: dict, secrets=(), *, config_root,
        sandbox=None) -> list[dict]:  # fmt: skip
    """Run the event's hooks in order. Blocking events stop at the first failure.

    ``config_root`` is the workspace whose approval counts; without a match nothing runs.
    ``sandbox``: spec(network, timeout) from the task's snapshot (T-60); None runs as before.
    A ``require`` that cannot be met raises SandboxUnavailable before any hook runs: the task
    stops instead of a failing hook sending the code role back.

    A failed ``REPEAT_EVENTS`` row also carries ``repeat_basis`` (the hook's own output, masked,
    before DevRoster's lines, and whether it was cut; T-200): whoever records the rows writes
    ``recorded(rows)``, never the rows themselves."""
    if not bundle or event not in bundle.get("events", {}):
        return []
    from agent_dev.adapters.bounded_process import run_bounded

    approved = _approved_here(bundle, config_root)
    if approved is not None:
        project_root = approved
    if approved is None:
        return [{
            "event": event,
            "name": "승인 확인",
            "ok": False,
            "exit_code": None,
            "seconds": 0,
            "output": _not_approved_reason(bundle, config_root),
        }]
    from agent_dev.adapters.process_launcher import environment

    env = environment(
        "hook",
        extra={
            "DEVROSTER_EVENT": event,
            "DEVROSTER_PROJECT_ROOT": str(project_root),
            **{f"DEVROSTER_{k.upper()}": str(v) for k, v in context.items() if v is not None},
        },
    )
    from agent_dev.adapters import gate_sandbox

    if sandbox is not None:
        gate_sandbox.require_available(sandbox(False, 600))
    results = []
    for hook in bundle["events"][event]:
        started = time.monotonic()
        isolation, cut, fixed = None, False, True
        try:
            command = _command(project_root, hook["run"])
            spec = sandbox(hook.get("network") is True, hook["timeout"], **gate_sandbox.local_ports_of(hook)) if sandbox else gate_sandbox.Spec()
            wrapped = gate_sandbox.wrap(command, spec, env=env, cwd=Path(cwd))
            isolation = wrapped.isolation
            # Releases the project cache, held while the hook ran (T-111), then ends the launchd watch (T-197).
            with launchd_watch.watched(wrapped, "hook"):
                process = run_bounded(
                    wrapped.argv, cwd=Path(cwd), env=env, timeout=hook["timeout"], limit=1_000_000, tail=OUTPUT_TAIL,
                    # Isolated hooks run under the supervisor too: they end with DevRoster (T-60).
                    watch_parent=sandbox is not None, cpu_seconds=spec.cpu_seconds, keep=wrapped.held,
                )  # fmt: skip
            code = 125 if process.overflow else process.returncode
            raw, cut, fixed = process.output.decode("utf-8", errors="replace")[-OUTPUT_TAIL:], process.truncated, False
        except subprocess.TimeoutExpired:
            code, raw = 124, f"제한 시간({hook['timeout']}초)을 넘겨 중단했습니다."
        except DomainError as exc:
            if isinstance(exc, gate_sandbox.SandboxUnavailable):
                raise  # never a failed hook row: that would send the code role back (T-60, D20)
            code, raw = 126, str(exc)[-OUTPUT_TAIL:]
        except OSError:
            code, raw = 127, "명령을 실행할 수 없습니다. 실행 파일 이름과 경로를 확인해주세요."
        # The tail first, then the isolation line: a long output never cuts the line off.
        # A fixed text keeps the line too (T-200 D6) and never gets a hint.
        output = gate_sandbox.with_evidence(raw, isolation, code != 0 and not fixed, hook=True)
        honeytoken_checks.note(output, "hook_output")  # T-143 D16: recorded, then masked below
        result = {
            "event": event,
            "name": hook["name"],
            "ok": code == 0,
            "exit_code": code,
            "seconds": round(time.monotonic() - started, 2),
            "output": redact(output, tuple(secrets)),
            **({"isolation": isolation} if isolation and isolation.get("state") != "off" else {}),
        }
        if code != 0 and event in REPEAT_EVENTS:
            result["repeat_basis"] = {"text": redact(raw, tuple(secrets)), "cut": cut}
        results.append(result)
        if not result["ok"] and EVENTS[event] == "block":
            break
    return results


def recorded(rows: list[dict]) -> list[dict]:
    """The rows as recorded: copies without ``repeat_basis`` (returned to the caller, never stored)."""
    return [{key: value for key, value in row.items() if key != "repeat_basis"} for row in rows]


def failure_text(results: list[dict]) -> str:
    failed = next((r for r in results if not r["ok"]), None)
    if not failed:
        return ""
    shown = shown_tail(failed["output"], 1500, failed.get("isolation"))  # the isolation lines stay (T-200 D7)
    return f"{failed['event']} 훅 '{failed['name']}' 실패 (종료 코드 {failed['exit_code']}): {shown}"


def overview(project_root, config_root) -> dict:
    try:
        hooks = read_hooks(project_root)
        error = ""
    except DomainError as exc:
        hooks, error = {"events": {}, "digest": ""}, str(exc)
    return {
        "events": hooks["events"],
        "digest": hooks["digest"],
        "approved": bool(hooks["digest"]) and approved_digest(config_root) == hooks["digest"],
        "modes": EVENTS,
        "error": error,
    }


# Record-only moments follow the task's own events, so every code path that reaches the
# moment triggers them. They run on a worker thread after the event, never inside its
# transaction, and their failure is only recorded.
OBSERVED = {
    "PhaseStarted": "phase_start",
    "PhaseFinished": "phase_end",
    "VerificationFinished": "after_verify",
    "PublishRecorded": "after_publish",
    "ExecutionBlocked": "on_problem",
    "FindingDetected": "on_problem",
    "UsageThresholdReached": "on_problem",
}


class HookObserver:
    def __init__(self, runner):
        import queue
        import threading

        self.runner = runner  # (task_id, event, context) -> results; records HookRun itself.
        self.queue: queue.Queue = queue.Queue()
        self.lock = threading.Lock()
        self.worker = None
        self.errors: list[str] = []

    def notify(self, task_id, kind, payload):
        event = OBSERVED.get(kind)
        if not event:
            return
        context = {"kind": kind}
        for key in ("phase_id", "state", "passed", "code", "reason"):
            if key in payload:
                context["phase" if key == "phase_id" else "result" if key in {"state", "passed"} else key] = payload[key]
        self.queue.put((task_id, event, context))
        import threading

        with self.lock:
            if self.worker is None or not self.worker.is_alive():
                # Not a daemon: a short CLI run waits for its hooks before exiting.
                self.worker = threading.Thread(target=self._drain, name="devroster-hooks")
                self.worker.start()

    def _drain(self):
        import queue

        while True:
            try:
                task_id, event, context = self.queue.get(timeout=0.5)
            except queue.Empty:
                return
            try:
                self.runner(task_id, event, context)
            except Exception as exc:  # noqa: BLE001 -- a record-only hook never breaks the task.
                self.errors.append(f"{event}: {type(exc).__name__}")


LOG_FILE = "ai-hooks-log.jsonl"
LOG_KEEP = 200


def _config(root) -> Path:
    from agent_dev.adapters.workspace_locator import settings_root

    return settings_root(root)


def log_results(config_root, event: str, results: list[dict], context: dict) -> None:
    """Keep the last runs of hooks that have no task to record them on (Studio)."""
    path = Path(config_root) / LOG_FILE
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    entry = {"at": time.time(), "event": event, "context": context, "results": recorded(results)}
    lines.append(json.dumps(entry, ensure_ascii=False))
    path.write_text("\n".join(lines[-LOG_KEEP:]) + "\n", encoding="utf-8")


def recent(config_root, limit: int = 20) -> list[dict]:
    path = Path(config_root) / LOG_FILE
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines()[-limit:]:
        try:
            rows.append(json.loads(line))
        except ValueError:
            continue
    return list(reversed(rows))


def studio_event(root, context: dict):
    """studio_confirmed: run approved hooks in the background after a Studio confirmation."""
    import threading

    from agent_dev.adapters.workspace_locator import project_root

    try:
        config = _config(root)
        source = project_root(config)
    except (DomainError, OSError, ValueError):
        return None
    try:
        hooks = read_hooks(source)
    except DomainError:  # its text may name what the file holds: a fixed text here
        refused = {"event": "studio_confirmed", "name": "훅 확인", "ok": False, "exit_code": None, "seconds": 0,
                   "output": "훅 파일을 읽지 못해 Studio 훅을 실행하지 않았습니다. 설정 화면의 프로젝트 훅에서 이유를 확인해주세요."}  # fmt: skip
        with contextlib.suppress(OSError, ValueError):  # keeping the result never fails the confirmation
            log_results(config, "studio_confirmed", [refused], context)
        return None
    if "studio_confirmed" not in hooks["events"] or approved_digest(config) != hooks["digest"]:
        return None
    bundle = dict(hooks, root=str(source))

    def work():
        results = run("studio_confirmed", bundle, source, source, context, config_root=config)
        log_results(config, "studio_confirmed", results, context)

    thread = threading.Thread(target=work, name="devroster-studio-hooks")
    thread.start()
    return thread
