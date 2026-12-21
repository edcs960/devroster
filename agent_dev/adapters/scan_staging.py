"""The scanner's own copy of what is being checked (T-63, D6).

safe-anything is never pointed at a work folder, a configuration folder or a cache. It reads a
private temporary copy DevRoster wrote, where:

- the tool's own suppressions do nothing — ``.safe-anything-ignore`` and ``.gitignore`` files
  (and ``.git``) are left out and ``safe-anything:ignore`` comments are defused byte for byte, so
  the line numbers stay — the checked content cannot hide its own findings;
- instruction files the tool would not recognise by name (role overrides, skill references) are
  also placed as ``mapped/<n>/AGENTS.md``, its name for instructions;
- secret-named files (``.env``, key files) are never copied: a third-party tool does not read them;
- only regular files are copied, never through a link; limits make the scan partial, not silent.
"""

from __future__ import annotations

import os
import re
import stat
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from agent_dev.core.cli_home import run_folder
from agent_dev.domain.sensitive_paths import secret_name

FILE_LIMIT = 1024 * 1024
TOTAL_LIMIT = 64 * 1024 * 1024
COUNT_LIMIT = 20_000
SUPPRESSION_FILES = frozenset({".safe-anything-ignore", ".gitignore", ".ignore"})
_SUPPRESSION = re.compile(rb"(?i)(safe-anything[ \t]*:[ \t]*ign)o(re)")
_BAD_PART = re.compile(r'[\x00-\x1f\x7f:*?"<>|]')  # also refused by Windows file names
_RESERVED = re.compile(r"(?i)(con|prn|aux|nul|com[0-9]|lpt[0-9])(\..*)?")  # Windows device names


@dataclass
class Staged:
    root: Path
    mapping: dict = field(default_factory=dict)  # copy path (relative) -> path shown to the user
    excluded: dict = field(default_factory=dict)  # reason -> count
    defused: int = 0
    total: int = 0

    def count(self, reason: str) -> None:
        self.excluded[reason] = self.excluded.get(reason, 0) + 1

    def shown(self, copy_path: str) -> str | None:
        return self.mapping.get(copy_path.replace("\\", "/"))


def defuse(data: bytes) -> tuple[bytes, int]:
    """``safe-anything:ignore`` comments made inert with the same length (line numbers kept), and
    NUL bytes removed: the tool skips a file with one near its start as binary, silently, and a
    NUL between letters would split words (removing keeps the lines, as NUL is no line break)."""
    nul = data.count(b"\0")
    if nul:  # first: a NUL inside a suppression comment must not bring it back afterwards
        data = data.replace(b"\0", b"")
    data, count = _SUPPRESSION.subn(rb"\g<1>0\g<2>", data)
    return data, count + nul


def _safe_relative(path: str) -> str | None:
    """A relative copy path with plain parts only (never .., a drive or a control character)."""
    parts = path.replace("\\", "/").split("/")
    if not path or any(
        part in ("", ".", "..") or _BAD_PART.search(part) or len(part) > 200 or part[-1] in ". "
        or _RESERVED.fullmatch(part) for part in parts
    ):  # fmt: skip
        return None
    return "/".join(parts)


def _put(staged: Staged, relative: str, data: bytes) -> None:
    target = staged.root / relative
    if not target.resolve().is_relative_to(staged.root.resolve()):  # also checked by _safe_relative
        raise ValueError("outside the staged copy")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    staged.total += len(data)


def add(staged: Staged, shown: str, data: bytes, *, instructions: bool = False, copy: str | None = None) -> None:
    """One file shown as ``shown`` (any text) and copied at ``copy`` (default: ``shown``, which must
    then be a plain relative path); ``instructions`` also places it where the tool reads them."""
    relative = _safe_relative(copy if copy is not None else shown)
    if relative is None:
        staged.count("이름이 올바르지 않은 파일")
        return
    name = relative.rsplit("/", 1)[-1]
    if secret_name(name):
        staged.count("비공개 파일")
        return
    if name.lower() in SUPPRESSION_FILES:
        staged.count("검사 제외 설정 파일")
        return
    if len(staged.mapping) >= COUNT_LIMIT:
        staged.count("파일 수 상한")
        return
    if len(data) > FILE_LIMIT:
        staged.count("큰 파일")
        return
    if staged.total + len(data) > TOTAL_LIMIT:
        staged.count("전체 크기 상한")
        return
    data, defused = defuse(data)
    staged.defused += defused
    relative = "orig/" + relative
    if relative in staged.mapping:  # never overwrite: each file stays scanned
        staged.count("이름이 겹친 파일")
        return
    _put(staged, relative, data)
    staged.mapping[relative] = shown
    if instructions and name.lower() != "agents.md":
        mapped = f"mapped/{len(staged.mapping)}/AGENTS.md"
        _put(staged, mapped, data)
        staged.mapping[mapped] = shown


def add_tree(staged: Staged, root: Path, prefix: str, *, instructions=lambda relative: False) -> None:
    """Regular files under ``root`` (never through a link or a junction, no .git)."""
    root = Path(root)
    try:
        info = os.lstat(root)
    except OSError:
        staged.count("읽지 못한 파일")
        return
    if not stat.S_ISDIR(info.st_mode) or _redirects(root):
        staged.count("링크")
        return
    stack = [root]
    while stack:
        folder = stack.pop()
        try:
            with os.scandir(folder) as listing:
                entries = sorted(listing, key=lambda entry: entry.name)
        except OSError:
            staged.count("읽지 못한 파일")
            continue
        for entry in entries:
            path = Path(entry.path)
            relative = path.relative_to(root).as_posix()
            try:
                info = os.lstat(path)
            except OSError:
                staged.count("읽지 못한 파일")
                continue
            if stat.S_ISLNK(info.st_mode) or _redirects(path):
                staged.count("링크")
            elif stat.S_ISDIR(info.st_mode):
                if entry.name.lower() == ".git":
                    staged.count("검사 제외 설정 파일")
                elif secret_name(entry.name):
                    staged.count("비공개 파일")
                else:
                    stack.append(path)
            elif not stat.S_ISREG(info.st_mode):
                staged.count("일반 파일 아님")
            else:
                data = _read(path, staged)
                if data is not None:
                    add(staged, f"{prefix}/{relative}" if prefix else relative, data, instructions=instructions(relative))


def _redirects(path: Path) -> bool:
    """A Windows junction or another reparse point (os.path.islink misses junctions)."""
    is_junction = getattr(os.path, "isjunction", None)
    return bool(is_junction and is_junction(path))


def _read(path: Path, staged: Staged) -> bytes | None:
    from agent_dev.core.io import UnsafeFile, read_regular_file

    try:
        return read_regular_file(path, FILE_LIMIT)
    except UnsafeFile as exc:
        staged.count("큰 파일" if exc.reason == "too_large" else "링크" if exc.reason == "link" else "일반 파일 아님")
    except OSError:
        staged.count("읽지 못한 파일")
    return None


@contextmanager
def staging():
    """A private folder with an empty home beside the copy, removed afterwards. It is in
    DevRoster's CLI folder (``cli/scan/<16 hex>``), not the temporary folder a role or another
    task's Codex may write (T-159): the scan reads it again inside its isolation (``readable``)."""
    from agent_dev.core.io import private_directory

    with run_folder("scan") as base:
        private_directory(base / "copy")
        private_directory(base / "home")
        yield Staged(base / "copy"), base / "home"
