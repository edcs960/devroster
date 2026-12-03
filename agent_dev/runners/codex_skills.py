"""Keep skill folders out of Codex role runs (T-104).

Codex reads every ``SKILL.md`` under ``.agents/skills`` and ``.codex/skills`` of the work folder
(up to its Git root), of each added folder and of the person's home, and lists them in the prompt
without asking; ``$name`` in a prompt pulls the whole file in. A repository is not trusted to
instruct a role, and the person's own skills do not belong in project work: approved project
skills reach the prompt through DevRoster (ai_rules). So before each run every such file is found
and turned off by path, the list and Codex's bundled skills are off, and Codex must prove (a
local check, no model call) that it honours the per-path setting — otherwise the run is refused.
"""

from __future__ import annotations

import json
import os
import stat
import subprocess
from pathlib import Path

from agent_dev.domain.errors import DomainError, ErrorCode

SKILL_DIRS = (".agents/skills", ".codex/skills")
MAX_FILES = 32
MAX_DEPTH = 8
MAX_CHARS = 6000  # one -c value; the Windows .cmd line limit is 8191
PROBE_OFF = "devroster-skill-probe-off"
PROBE_ON = "devroster-skill-probe-on"
TOO_MANY = (
    "작업 폴더나 홈의 스킬 폴더(.agents/skills, .codex/skills)에 파일이 너무 많거나 깊어 Codex 실행 전에 모두 끌 수 "
    "없습니다. 그 폴더를 정리한 뒤 다시 실행해주세요."
)
UNREADABLE = "스킬 폴더(.agents/skills, .codex/skills)를 확인하지 못해 Codex를 실행하지 않았습니다."
UNSUPPORTED = (
    "이 Codex CLI가 저장소·개인 스킬을 끄는 설정을 지원하지 않아 실행하지 않았습니다. Codex CLI를 업데이트해주세요."
)


def toml_string(value) -> str:
    """A TOML basic string (JSON escapes are valid TOML escapes, control characters included)."""
    text = str(value)
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise DomainError(ErrorCode.POLICY_VIOLATION, UNREADABLE) from None
    return json.dumps(text, ensure_ascii=False).replace("\x7f", "\\u007f")  # TOML forbids a raw DEL


def home_folder(env) -> Path:
    """The home Codex reads ``~/.agents/skills`` from."""
    env = os.environ if env is None else env
    value = env.get("USERPROFILE") if os.name == "nt" else None
    return Path(value or env.get("HOME") or Path.home())


def _roots(workspace, add_dirs, home):
    roots = []
    for base in [Path(workspace), *[Path(path) for path in add_dirs]]:
        folders = [base]
        if not (base / ".git").exists():  # Codex looks up to the Git root (not a worktree's case)
            for parent in base.parents:
                folders.append(parent)
                if (parent / ".git").exists():
                    break
        roots += [folder / name for folder in folders for name in SKILL_DIRS]
    roots.append(home / ".agents" / "skills")
    return list(dict.fromkeys(roots))


def _walk(folder: Path, depth: int, ancestors: frozenset, found: dict) -> None:
    if depth > MAX_DEPTH:
        raise DomainError(ErrorCode.POLICY_VIOLATION, TOO_MANY)
    try:
        with os.scandir(folder) as listing:
            entries = sorted(listing, key=lambda entry: entry.name)
    except (FileNotFoundError, NotADirectoryError):
        return
    except OSError:
        raise DomainError(ErrorCode.POLICY_VIOLATION, UNREADABLE) from None
    for entry in entries:
        path = Path(entry.path)
        try:
            info = os.stat(path)  # follows links, as Codex does
        except FileNotFoundError:
            continue  # a dangling link
        except OSError:
            raise DomainError(ErrorCode.POLICY_VIOLATION, UNREADABLE) from None
        if stat.S_ISDIR(info.st_mode):
            identity = (info.st_dev, info.st_ino)
            if identity in ancestors:
                raise DomainError(ErrorCode.POLICY_VIOLATION, TOO_MANY)  # a link loop
            _walk(path, depth + 1, ancestors | {identity}, found)
        elif entry.name.lower() == "skill.md":
            found[str(path)] = None
            found[str(path.resolve())] = None
            if len({Path(p).resolve() for p in found}) > MAX_FILES:
                raise DomainError(ErrorCode.POLICY_VIOLATION, TOO_MANY)


def skill_files(workspace, add_dirs=(), home=None) -> list[str]:
    """Every SKILL.md Codex would read, each as found and as resolved. No process runs here."""
    found: dict[str, None] = {}
    for root in _roots(workspace, add_dirs, home if home is not None else home_folder(None)):
        try:
            info = os.stat(root)
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError:
            raise DomainError(ErrorCode.POLICY_VIOLATION, UNREADABLE) from None
        if stat.S_ISDIR(info.st_mode):
            _walk(root, 1, frozenset({(info.st_dev, info.st_ino)}), found)
    return list(found)


def config_args(files) -> list[str]:
    """``-c`` overrides: no skill list, no bundled skills, and each found file turned off."""
    args = ["-c", "skills.include_instructions=false", "-c", "skills.bundled.enabled=false"]
    if files:
        value = "skills.config=[" + ", ".join(f"{{path={toml_string(path)},enabled=false}}" for path in files) + "]"
        if len(value) > MAX_CHARS:
            raise DomainError(ErrorCode.POLICY_VIOLATION, TOO_MANY)
        args += ["-c", value]
    return args


def _probe_folder() -> Path:
    from agent_dev.core.cli_home import app_home
    from agent_dev.core.io import write_text

    folder = app_home() / "cli" / "codex-skill-probe"
    work = folder / "work"
    (work / ".git").mkdir(parents=True, exist_ok=True)  # the probe's own Git root: nothing above
    for name in (PROBE_OFF, PROBE_ON):
        target = work / ".agents" / "skills" / name / "SKILL.md"
        text = f"---\nname: {name}\ndescription: DevRoster skill check ({name})\n---\nDevRoster skill check.\n"
        try:
            current = target.read_text(encoding="utf-8")
        except OSError:
            current = None
        if current != text:
            write_text(target, text)
    for name in ("home", "codex"):
        (folder / name).mkdir(parents=True, exist_ok=True)
    return folder


def ensure_supported(command: str, env) -> None:
    """Codex lists PROBE_ON and not PROBE_OFF when PROBE_OFF is turned off by path (no model call).

    Errors (not installed, an old version, a time-out) refuse the run: without the setting the
    repository's and the person's skills would reach the role."""
    from agent_dev.runners.common import cli_help

    try:
        folder = _probe_folder()
        off = folder / "work" / ".agents" / "skills" / PROBE_OFF / "SKILL.md"
        probe_env = dict(os.environ if env is None else env)
        probe_env.update(HOME=str(folder / "home"), USERPROFILE=str(folder / "home"), CODEX_HOME=str(folder / "codex"))
        result = cli_help(
            command,
            ["debug", "prompt-input", "-c", f"skills.config=[{{path={toml_string(off)},enabled=false}}]", "probe"],
            env=probe_env, cwd=str(folder / "work"), timeout=30,
        )  # fmt: skip
    except (OSError, subprocess.TimeoutExpired):
        raise DomainError(ErrorCode.CAPABILITY_UNAVAILABLE, UNSUPPORTED) from None
    if result.returncode or PROBE_ON not in result.stdout or PROBE_OFF in result.stdout:
        raise DomainError(ErrorCode.CAPABILITY_UNAVAILABLE, UNSUPPORTED)


def ignore_rules_args(command: str, env, *, resume: bool) -> list[str]:
    """``--ignore-rules`` (no project .codex/rules) when this Codex knows it, else nothing."""
    from agent_dev.runners.common import cli_help

    try:
        result = cli_help(command, ["exec", "resume", "--help"] if resume else ["exec", "--help"], env=env, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return []
    return ["--ignore-rules"] if result.returncode == 0 and "--ignore-rules" in result.stdout else []
