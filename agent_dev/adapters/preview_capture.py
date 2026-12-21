"""The programs a preview capture runs outside the isolation, and where they may come from (T-194).

The capture worker (Node), its Playwright module and the browser run with the user's own rights,
outside the isolation the project's code runs in. None of them may be read from a place that code
could change (``capture_places``, judged against the project's own isolation policy through
``sandbox_view``). Settings are absolute paths; what is judged is the real path, and only that real
path is handed to the worker. Node is the one ``PATH`` finds, asked where it really is: a version
manager's shim answers with the Node it would run, which is judged and run instead (D12).
"""

from __future__ import annotations

import functools
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

from agent_dev.adapters import (
    capture_places,
    failure_log,
    gate_sandbox,
    registry_state,
    sandbox_ipc,
    sandbox_view,
    storage_registry,
)
from agent_dev.adapters.environment import read_environment
from agent_dev.core import ui_ports
from agent_dev.core.storage_locations import RUNTIME_DIR, management_root
from agent_dev.domain import exec_policy
from agent_dev.domain.errors import DomainError

BROWSER_KEYS = ("DEVROSTER_PLAYWRIGHT_MODULE", "DEVROSTER_BROWSER_EXECUTABLE")
CHECK_TIMEOUT = 5  # seconds for Node to say where it is
WORKER_TIMEOUT = 60
NODE_FLOOR = {22: (22, 15), 23: (23, 5)}  # module.registerHooks (D18); 24 and later have it, 21 and earlier not
ASK_NODE = "process.stdout.write(process.execPath + '\\n' + process.versions.node)"
_logger = logging.getLogger(__name__)
_asked: dict = {}  # (N0, its mtime) -> (N1, version): only Node's answer is kept, never a verdict (N-8)
_verdicts: dict = {}  # (config root, settings) -> the last capture's refusal code: shown, never trusted (I-3)
SOCKET_BUDGET = {"darwin": 103, "linux": 107}  # bytes of a socket path, its end aside (D10)
SOCKET_NAME_ROOM = len("/") + 36 + len("/SingletonSocket")  # the longest Chromium folder name measured
STALE_SECONDS = 3600  # a capture folder left by a killed capture, removed by the next one
# Test seams (D17), set by tests/conftest.py only: where the folders are made, and the browser slot
# preload the worker gets (never the test session's own variables).
PROFILE_PARENT = ""
SOCKET_PARENT = ""
TEST_ENV: dict = {}

UNSET = ("설치된 브라우저 실행기가 설정되지 않았습니다. 프로젝트 환경변수 " + " / ".join(BROWSER_KEYS)
         + "에 설치된 Playwright 모듈 폴더와 Chrome 실행파일을 등록하면 화면을 캡처할 수 있습니다. 자동 설치는 하지 않습니다.")  # fmt: skip
PLACE_HINT = ("홈 폴더 아래나 관리자만 쓸 수 있는 곳(예: /Applications, /usr/local)에 설치한 것을 지정하세요. 작업 폴더·"
              "프로젝트 격리 캐시·임시 폴더처럼 AI가 실행한 코드가 바꿀 수 있는 곳의 것은 쓰지 않습니다.")  # fmt: skip
SANDBOX_TEXT = (
    "이 컴퓨터에서는 브라우저 자체 샌드박스를 켤 수 없어 화면을 캡처하지 않습니다."
    + (" Ubuntu 23.10 이후는 기본으로 사용자 네임스페이스가 제한되어(AppArmor), 내려받은 Chromium에는 샌드박스를 켤 수 "
       "없습니다. 배포판으로 설치한 Google Chrome(/opt/google/chrome/chrome)을 DEVROSTER_BROWSER_EXECUTABLE에 지정하세요."
       if sys.platform.startswith("linux") else "")
    + " 다른 샌드박스나 컨테이너 안에서 앱을 실행했다면 그 밖에서 다시 실행하세요.")  # fmt: skip
TEXT = {
    "node_missing": "PATH에서 Node(node)를 찾지 못해 화면을 캡처하지 않습니다. Node 22.15 이상을 설치하세요. 설치했다면 그 폴더가 격리 안 코드가 바꿀 수 있는 곳이라 빠졌을 수 있으니 앱 로그를 확인하세요.",
    "node_place": "PATH에서 찾은 Node가 격리 안 코드가 바꿀 수 있는 곳에 있어 화면을 캡처하지 않습니다. " + PLACE_HINT,
    "node_shim": "PATH에서 찾은 Node가 실행할 때마다 다른 Node를 고르는 도구라 화면을 캡처하지 않습니다. 버전 관리자의 기본 Node를 정하거나 실제 Node가 든 폴더를 PATH 앞에 두세요.",
    "node_failed": "Node가 자기 위치를 답하지 못해 화면을 캡처하지 않습니다. 터미널에서 node --version이 되는지 확인하세요.",
    "node_old": "Node 버전이 낮아 화면을 캡처하지 않습니다. Node 22.15 이상(23은 23.5 이상)을 설치하세요.",
    "module_place": "Playwright 모듈 폴더(DEVROSTER_PLAYWRIGHT_MODULE)가 절대 경로가 아니거나 격리 안 코드가 바꿀 수 있는 곳에 있어 화면을 캡처하지 않습니다. " + PLACE_HINT,
    "browser_place": "브라우저 실행파일(DEVROSTER_BROWSER_EXECUTABLE)이 절대 경로가 아니거나 격리 안 코드가 바꿀 수 있는 곳에 있어 화면을 캡처하지 않습니다. " + PLACE_HINT,
    "place_unknown": "격리 설정이나 프로젝트 목록을 읽지 못해 실행 도구 위치를 확인할 수 없어 화면을 캡처하지 않습니다. 작업 격리 상태와 앱의 프로젝트 목록을 확인하세요.",
    "temp_place": "캡처용 임시 폴더를 격리 안 코드가 바꿀 수 없는 곳에 만들지 못해 화면을 캡처하지 않습니다. 앱 로그와 임시 폴더 권한을 확인하세요.",
    "socket_path_long": "캡처용 임시 폴더 경로가 너무 길어 브라우저를 띄울 수 없어 화면을 캡처하지 않습니다. 앱 로그를 확인하세요.",
    "sandbox_failed": SANDBOX_TEXT,
    "launch_failed": "브라우저를 띄우지 못해 화면을 캡처하지 않았습니다. 브라우저 실행파일(DEVROSTER_BROWSER_EXECUTABLE)이 Playwright 판과 맞는지, 앱 로그를 확인하세요.",
    "left_origin": "페이지가 등록된 주소 밖으로 이동해 화면을 캡처하지 않았습니다.",
    "no_port": "캡처 브라우저의 연결 중계에 쓸 빈 포트가 없어(11760~11799를 모두 쓰는 중) 화면을 캡처하지 않았습니다. 쓰지 않는 DevRoster 화면을 닫은 뒤 다시 시도하세요.",
    "proxy_unused": "캡처 브라우저가 연결 중계를 거치지 않아 화면을 캡처하지 않았습니다. 브라우저 실행파일(DEVROSTER_BROWSER_EXECUTABLE)이 Chrome이나 Chromium인지, 앱 로그를 확인하세요.",
    "udp_check_unavailable": "이 브라우저에서는 WebRTC·WebTransport 연결이 중계 밖으로 나가지 않는지 확인할 수 없어 화면을 캡처하지 않았습니다. 브라우저 실행파일을 최신 Chrome으로 지정하세요.",
    "webrtc_unguarded": "캡처 브라우저가 중계를 거치지 않는 UDP를 보내 화면을 캡처하지 않았습니다. 다른 프로그램이 확인용 포트로 보냈을 수도 있으니 다시 시도하고, 반복되면 브라우저 실행파일을 최신 Chrome으로 바꾸세요.",
    "worker": "화면을 캡처하지 못했습니다. 미리보기 서비스가 응답하는지, 앱 로그를 확인하세요.",
}  # fmt: skip


class Refused(Exception):
    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}")
        self.code = code


def _run(argv, **kwargs):
    """The process seam (looked up when called: tests watch ``subprocess.run``)."""
    return subprocess.run(argv, check=kwargs.pop("check", False), **kwargs)


# ---- what the isolation of this task could change ---------------------------------------------


class Places:
    """The verdict for this task: ``refused(path)`` -> why, or "" (D11)."""

    def __init__(self, view, frame, uid):
        # One answer per question for this verdict (a PATH entry's many links ask the same ones, L-2).
        self.view, self.frame, self.uid = functools.lru_cache(maxsize=1 << 16)(view), frame, uid

    def refused(self, path, *, inside=False, shallow=False) -> str:
        """``inside``: every entry under a folder target; ``shallow``: the entries right in it."""
        walk = capture_places.below if inside else capture_places.listed if shallow else None
        changed, why = capture_places.changeable(path, view=self.view, reopened=self.frame, uid=self.uid, below=walk,
                                                 always=shallow)  # fmt: skip
        return why if changed else ""


def _worktree_roots() -> tuple:
    """Every registered project's worktree folder (another task's worktree is written from inside too)."""
    rows = storage_registry.read()["workspaces"].values()
    roots = [str(Path(row["runtime_root"]) / "worktrees") for row in rows]
    roots += [str(Path(root) / RUNTIME_DIR / "worktrees") for root in registry_state.roots()]  # local layout
    return tuple(roots)


def places(context, *, platform=sys.platform) -> Places:
    """This task's preview isolation, rendered as at a preview start, read as a view."""
    try:
        resolved = context.store.snapshot(context.task_id)["resolved"]
        spec = gate_sandbox.spec_maker(context.store, context.config_root, resolved,
                                       resolved.get("repositories", {}), kind="preview")(True, 0)  # fmt: skip
        uid = None if sys.platform == "win32" else os.getuid()
        view = sandbox_view.write_view(spec, platform=platform, environ=dict(os.environ), uid=uid)
        frame = sandbox_view.reopened(spec, view, worktree_roots=_worktree_roots(), cli_root=str(management_root() / "cli"))
    except (sandbox_view.Unknown, DomainError, OSError, ValueError, TypeError, KeyError) as exc:
        failure_log.log(_logger, logging.WARNING, "capture place view", exc)
        raise Refused("place_unknown") from None
    return Places(view, frame, uid)


# ---- the settings and Node ---------------------------------------------------------------------


def _real(path) -> str:
    real = os.path.realpath(path)
    return capture_places.true_case(real) if sys.platform == "darwin" else real


def install_folder(executable: str) -> str:
    """The browser's own folder: the ``.app`` on macOS, else the folder holding it."""
    for parent in Path(executable).parents:
        if parent.suffix == ".app":
            return str(parent)
    return str(Path(executable).parent)


def find_node(path_value: str, *, windows: bool = os.name == "nt", sep: str = os.pathsep) -> str:
    """The first ``node`` (Windows ``node.exe``) on absolute ``PATH`` entries; never the current folder."""
    name = "node.exe" if windows else "node"
    for entry in (path_value or "").split(sep):
        if not entry or not os.path.isabs(entry):
            continue
        candidate = os.path.join(entry, name)
        if os.path.isfile(candidate) and (windows or os.access(candidate, os.X_OK)):
            return candidate
    return ""


def kept_path(path_value: str, judged: Places, *, sep: str = os.pathsep) -> str:
    """``PATH`` for Node and the worker: absolute entries that exist and pass D11, by their real path
    (O-3: never the written name, whose link could change after the verdict)."""
    kept = []
    for entry in (path_value or "").split(sep):
        if not entry or not os.path.isabs(entry) or not os.path.isdir(entry):
            continue  # a missing entry is dropped: something made there later is never searched (P3-2)
        real = _real(entry)
        if real in kept:
            continue
        if why := judged.refused(real, shallow=True):  # never searched; the log says why (L-4)
            failure_log.log(_logger, logging.WARNING, "capture PATH entry left out", RuntimeError(f"{real}: {why}"))
            continue
        kept.append(real)
    return sep.join(kept)


def _version_ok(version: str) -> bool:
    try:
        numbers = tuple(int(part) for part in version.strip().split(".")[:2])
    except ValueError:
        return False
    if len(numbers) != 2:
        return False
    return numbers[0] >= 24 or (numbers[0] in NODE_FLOOR and numbers >= NODE_FLOOR[numbers[0]])


def _ask(node: str, env: dict) -> tuple[str, str]:
    """(where Node runs from, its version), asked from ``/`` where no one else can leave a version file."""
    cwd = os.environ.get("SystemRoot", "C:\\Windows") if os.name == "nt" else "/"
    try:
        result = _run(["node", "-e", ASK_NODE], executable=node, env=env, cwd=cwd, capture_output=True,
                      text=True, encoding="utf-8", errors="replace", timeout=CHECK_TIMEOUT, check=False)  # fmt: skip
    except (OSError, subprocess.SubprocessError) as exc:
        failure_log.log(_logger, logging.WARNING, "capture node check", exc)
        raise Refused("node_failed") from None
    lines = (result.stdout or "").strip().splitlines()
    if result.returncode or len(lines) != 2 or not os.path.isabs(lines[0]):
        raise Refused("node_failed", f"exit {result.returncode}")
    return lines[0], lines[1]


def _interpreter(path: str) -> tuple:
    """The real paths of a ``#!`` script's absolute interpreter and absolute words after it
    (``/usr/bin/env node`` finds the rest on the judged ``PATH``)."""
    try:
        with open(path, "rb") as handle:
            line = handle.readline(4096)
    except OSError:
        return ()
    if not line.startswith(b"#!"):
        return ()
    words = line[2:].decode("utf-8", "replace").split()  # every absolute word: `env -S /x/python` too (J-5)
    return tuple(_real(word) for word in words if os.path.isabs(word))


def node_for(judged: Places, environ) -> tuple[str, str]:
    """(the Node to run, the ``PATH`` it and the worker get) — D12."""
    path_value = kept_path(environ.get("PATH", ""), judged)
    found = find_node(path_value)
    if not found:
        raise Refused("node_missing")
    first = _real(found)
    for path in (first, *_interpreter(first)):  # a script's interpreter runs as well (I-5)
        if why := judged.refused(path):
            raise Refused("node_place", why)
    env = exec_policy.environment("capture", environ, extra={"PATH": path_value})
    try:
        key = (first, os.stat(first).st_mtime_ns)
    except OSError:
        raise Refused("node_failed") from None
    answer = _asked.get(key)
    if answer is None or not os.path.isfile(answer[0]):
        where, version = _ask(first, env)
        real = _real(where)
        if real != first:
            if why := judged.refused(real):
                raise Refused("node_place", why)
            again, _ = _ask(real, env)
            if _real(again) != real:
                raise Refused("node_shim", f"{real} -> {again}")
        answer = (real, version)
        _asked[key] = answer
    real, version = answer
    if real != first and (why := judged.refused(real)):  # judged on every capture (N-8)
        raise Refused("node_place", why)
    if not _version_ok(version):
        raise Refused("node_old", version)
    return real, path_value


def _checked(context, module: str, executable: str) -> dict:
    if not os.path.isabs(module):
        raise Refused("module_place", "절대 경로가 아님")
    if not os.path.isabs(executable):
        raise Refused("browser_place", "절대 경로가 아님")
    module, executable = _real(module), _real(executable)
    if not os.path.isdir(module) or not os.path.isfile(executable):
        return {}
    judged = places(context)
    root = capture_places.module_root(module)
    for code, path, inside in (("module_place", root, True), ("module_place", module, False),
                               ("browser_place", install_folder(executable), True), ("browser_place", executable, False)):  # fmt: skip
        if why := judged.refused(path, inside=inside):
            raise Refused(code, why)
    node, path_value = node_for(judged, os.environ)
    return {"module": module, "module_root": root, "executable": executable, "node": node, "path": path_value,
            "judged": judged}  # fmt: skip


def _settings(context) -> tuple[str, str]:
    values = dict(read_environment(context.config_root, keys=list(BROWSER_KEYS)))
    module, executable = (os.environ.get(k) or values.get(k, "") for k in BROWSER_KEYS)
    return module, executable


def browser_config(context) -> dict:
    """``{"available": True, module, module_root, executable, node, path, judged}``, or ``{"available": False,
    "code", "reason"}`` (the reason in Korean; the cause only in the log). Judged on every capture."""
    module, executable = _settings(context)
    if not module or not executable:
        return {"available": False, "code": "unset", "reason": UNSET}
    key = (str(context.config_root), module, executable)
    try:
        found = _checked(context, module, executable)
    except Refused as refused:
        if _verdicts.get(key) != refused.code:  # logged when the reason changes, not on every capture
            failure_log.log(_logger, logging.WARNING, "capture tools refused", refused, root=context.config_root)
        _verdicts[key] = refused.code
        return {"available": False, "code": refused.code, "reason": TEXT[refused.code]}
    _verdicts.pop(key, None)
    if not found:
        return {"available": False, "code": "unset", "reason": UNSET}
    return {"available": True, **found}


def browser_state(context) -> dict:
    """What the review screen shows on a GET: the settings and the last capture's refusal. A GET
    never judges (rendering the policy makes folders; the verdict runs Node), T-194 I-3."""
    module, executable = _settings(context)
    if not module or not executable or not os.path.isdir(module) or not os.path.isfile(executable):
        return {"browser_available": False}  # only looked at: nothing made, nothing run
    code = _verdicts.get((str(context.config_root), module, executable))
    return {"browser_available": False, "browser_reason": TEXT[code]} if code else {"browser_available": True}


# ---- the worker ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class Folders:
    profile: str  # the worker's current folder and TMPDIR (Playwright's profile lives there)
    socket: str  # macOS MAC_CHROMIUM_TMPDIR (Chrome's sockets); the profile folder elsewhere


def _profile_parent(platform: str) -> str:
    if PROFILE_PARENT:
        return PROFILE_PARENT
    if platform == "darwin":
        return str(Path.home() / "Library" / "Caches" / "DevRoster" / "capture")
    if platform == "win32":
        return str(Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "DevRoster" / "capture")
    return "/tmp"  # the host's own /tmp, whatever TMPDIR says: the isolation sees a fresh one (D10)


def make_folders(judged: Places, platform: str = sys.platform) -> Folders:
    """The capture's own folders, judged by the same rule as the tools (D10 self-check)."""
    made: list[str] = []
    try:
        if platform in ("darwin", "win32"):
            os.makedirs(_profile_parent(platform), mode=0o700, exist_ok=True)
            made.append(tempfile.mkdtemp(dir=_profile_parent(platform)))
            if platform == "darwin":
                root = SOCKET_PARENT or sandbox_ipc.tmp_root()
                if why := sandbox_ipc.prepare_root(root):
                    raise Refused("temp_place", why)
                made.append(tempfile.mkdtemp(prefix="c-", dir=root))
        else:
            made.append(tempfile.mkdtemp(prefix="drc-", dir=_profile_parent(platform)))
        folders = Folders(_real(made[0]), _real(made[-1]) if platform != "win32" else "")
        budget = SOCKET_BUDGET.get(platform)
        if budget and len(os.fsencode(folders.socket)) + SOCKET_NAME_ROOM > budget:
            raise Refused("socket_path_long", folders.socket)
        for path in dict.fromkeys(p for p in (folders.profile, folders.socket) if p):
            if why := judged.refused(path):
                raise Refused("temp_place", why)
    except OSError as exc:
        remove_folders(made)
        raise Refused("temp_place", exc.strerror or str(exc)) from None
    except Refused:
        remove_folders(made)
        raise
    return folders


def remove_folders(paths) -> None:
    for path in paths:
        shutil.rmtree(path, ignore_errors=True)  # never follows a link inside


def sweep(platform: str = sys.platform, now: float | None = None) -> None:
    """Folders a killed capture left: this user's own, unchanged for an hour (D10)."""
    now = time.time() if now is None else now
    places = [(_profile_parent(platform), "drc-" if platform not in ("darwin", "win32") else "")]
    root = SOCKET_PARENT or sandbox_ipc.tmp_root()
    if platform == "darwin" and not sandbox_ipc.prepare_root(root):  # only a root that is this user's own (K-2)
        places.append((root, "c-"))
    uid = None if sys.platform == "win32" else os.getuid()
    for parent, prefix in places:
        try:
            entries = list(os.scandir(parent))
        except OSError:
            continue
        for entry in entries:
            try:
                info = entry.stat(follow_symlinks=False)
            except OSError:
                continue
            mine = uid is None or info.st_uid == uid
            if entry.name.startswith(prefix) and entry.is_dir(follow_symlinks=False) and mine \
                    and info.st_mtime < now - STALE_SECONDS:  # fmt: skip
                remove_folders([entry.path])


def worker_env(config: dict, folders: Folders, platform: str = sys.platform) -> dict:
    """System basics only (D8): no NODE_OPTIONS, NODE_PATH, PLAYWRIGHT_*, DYLD_*, proxies or secrets."""
    extra = {"PATH": config["path"], "TMPDIR": folders.profile, "TEMP": folders.profile, "TMP": folders.profile}
    if platform == "darwin":
        extra["MAC_CHROMIUM_TMPDIR"] = folders.socket
    return exec_policy.environment("capture", os.environ, extra={**extra, **TEST_ENV})


def relay_ports(agent_port: int) -> dict:
    """Where the worker's relay may listen and which ports it never joins (T-194 D2): the screen
    range (isolated code cannot reach it on macOS), refusing every screen port and the asking one."""
    return {"block": list(ui_ports.TEST_BLOCK or ui_ports.BLOCK), "refused": sorted({*ui_ports.reserved(), agent_port})}


def run_worker(config: dict, request: dict) -> tuple[int, dict]:
    """(exit code, last JSON line) of the fixed worker run by the judged Node with real paths only,
    in its own folders and environment (D8~D10)."""
    worker = files("agent_dev.adapters").joinpath("preview_worker.cjs")
    request = {**request, "module": config["module"], "module_root": config["module_root"],
               "executable": config["executable"]}  # fmt: skip
    sweep()
    try:
        folders = make_folders(config["judged"])
    except Refused as refused:
        failure_log.log(_logger, logging.WARNING, "capture folders refused", refused)
        return 1, {"code": refused.code}
    try:
        result = _run(["node", str(worker)], executable=config["node"], input=json.dumps(request),
                      env=worker_env(config, folders), cwd=folders.profile, capture_output=True, text=True,
                      encoding="utf-8", errors="replace", timeout=WORKER_TIMEOUT, check=False)  # fmt: skip
    finally:
        remove_folders(dict.fromkeys(p for p in (folders.profile, folders.socket) if p))
    output: dict = {"code": "worker"}
    try:
        output = json.loads(result.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):  # ended before it could answer (Node itself, a preload): the log tells why
        tail = (result.stderr or "")[-1000:] if isinstance(result.stderr, str) else ""
        failure_log.log(_logger, logging.WARNING, "capture worker gave no answer",
                        RuntimeError(f"exit {result.returncode}: {tail}"))  # fmt: skip
    return result.returncode, output if isinstance(output, dict) else {"code": "worker"}


def worker_failure(returncode: int, output: dict, shot_made: bool, root=None) -> str:
    """The Korean sentence for a capture that did not end well, or "" (D15): the worker's own text
    goes to the log only."""
    code = output.get("code")
    if code not in TEXT and not (returncode or output.get("error") or not shot_made):
        return ""
    if output.get("error"):
        failure_log.log(_logger, logging.WARNING, "capture worker", RuntimeError(str(output["error"])), root=root)
    return TEXT[code] if code in TEXT else TEXT["worker"]
