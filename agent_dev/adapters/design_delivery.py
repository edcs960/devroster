"""Approved designs handed to one role node (T-28 2/4).

Every call re-checks the frozen records and assets and writes fresh copies into a per-node
folder, so a role that edited an earlier copy cannot change what the next role reads. The
copies are untrusted data; the frozen digests decide what may be delivered.
"""

import os
import re
import secrets
import shutil
import stat
from pathlib import Path
from typing import NoReturn

from agent_dev.adapters import design_assets
from agent_dev.adapters.design_references import read_approval
from agent_dev.domain.content import canonical
from agent_dev.domain.design_reference import MIN_SUMMARY, SUMMARY_BUDGET
from agent_dev.domain.errors import DomainError, ErrorCode

DIRECTORY = "design-delivery"
_NAME = re.compile(r"[A-Za-z0-9_.-]{1,120}")
RECOVERY = (
    "확정 디자인 기록 또는 이미지가 승인 뒤에 바뀌었거나 없습니다. 화면 참고 자료에서 다시 확정한 뒤 "
    "새 작업을 승인해주세요."
)


def _refuse(message=RECOVERY) -> NoReturn:
    raise DomainError(ErrorCode.POLICY_VIOLATION, message)


def root(cache_root):
    base = Path(cache_root)
    folder = base / DIRECTORY
    if base.is_symlink() or folder.is_symlink():
        _refuse("디자인 전달 폴더에 심볼릭 링크를 사용할 수 없습니다.")
    return folder


def _check_name(value, what):
    if not isinstance(value, str) or not _NAME.fullmatch(value) or value in {".", ".."}:
        _refuse(what + " ID를 확인해주세요.")


def task_folder(cache_root, task_id):
    """``design-delivery/<task_id>``: the one folder a runner may be given (read access)."""
    _check_name(task_id, "작업")
    base = root(cache_root)
    base.mkdir(parents=True, exist_ok=True)
    folder = base / task_id
    if folder.is_symlink():
        _refuse("디자인 전달 폴더에 심볼릭 링크를 사용할 수 없습니다.")
    folder.mkdir(exist_ok=True)
    if folder.is_symlink() or folder.resolve().parent != base.resolve():
        _refuse("디자인 전달 폴더 위치가 바뀌었습니다.")
    return folder


# Folders and files are created through directory handles that never follow a link, so a
# folder swapped for a link after a check cannot redirect a write or a delete. Windows has no
# directory handles in Python: there no copies are written and roles get the structure only.
_HANDLES = (
    os.open in os.supports_dir_fd
    and os.mkdir in os.supports_dir_fd
    and os.unlink in os.supports_dir_fd
    and os.stat in os.supports_dir_fd
    and shutil.rmtree.avoids_symlink_attacks
)


def files_supported():
    return _HANDLES


_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_DIRECTORY = getattr(os, "O_DIRECTORY", 0)


class _Folder:
    def __init__(self, path, fd: int):
        self.path, self.fd = Path(path), fd

    def child(self, name, *, create=True, exclusive=False):
        path = self.path / name
        if create:
            try:
                os.mkdir(name, 0o700, dir_fd=self.fd)
            except FileExistsError:
                if exclusive:
                    raise
        try:
            fd = os.open(name, os.O_RDONLY | _DIRECTORY | _NOFOLLOW, dir_fd=self.fd)
        except OSError:
            _refuse("디자인 전달 폴더에 심볼릭 링크를 사용할 수 없습니다.")
        return _Folder(path, fd)

    def write(self, name, data):
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW, 0o600, dir_fd=self.fd)
        with os.fdopen(fd, "wb") as output:
            output.write(data)
        return str(self.path / name)

    def remove_old(self, prefix, keep):
        """Delete earlier call folders of one node; a link is removed as a link, never followed.
        Best effort: a folder that cannot be removed is left (it is never read again)."""
        for name in os.listdir(self.fd):
            if name == keep or not re.fullmatch(re.escape(prefix) + r"-[0-9a-f]{16}", name):
                continue
            try:
                if stat.S_ISLNK(os.stat(name, dir_fd=self.fd, follow_symlinks=False).st_mode):
                    os.unlink(name, dir_fd=self.fd)
                else:
                    shutil.rmtree(name, dir_fd=self.fd)
            except OSError:
                continue

    def close(self):
        os.close(self.fd)


def _open(cache_root, task_id):
    """The task folder as a directory handle (POSIX only)."""
    task_folder(cache_root, task_id)
    base = os.open(str(Path(cache_root)), os.O_RDONLY | _DIRECTORY | _NOFOLLOW)
    try:
        delivery = _Folder(Path(cache_root), base).child(DIRECTORY, create=False)
        try:
            return delivery.child(task_id, create=False)
        finally:
            delivery.close()
    finally:
        os.close(base)


def prepare(cache_root, task_id, node_id, ids, frozen, token_mode="balanced"):
    """Items for ``approved_screen_designs_untrusted`` and their freshly written files: a new,
    unpredictable folder for every call; earlier ones of the node are removed."""
    _check_name(node_id, "단계")
    _check_name(task_id, "작업")
    frozen = {item["id"]: item for item in frozen or []}
    if not files_supported():
        # Without no-follow directory handles (Windows) no copy is written: structure only.
        return _fill(cache_root, None, ids, frozen, token_mode)
    task = _open(cache_root, task_id)
    try:
        call_name = node_id + "-" + secrets.token_hex(8)
        node = task.child(call_name, exclusive=True)
        try:
            task.remove_old(node_id, call_name)
            return _fill(cache_root, node, ids, frozen, token_mode)
        finally:
            node.close()
    finally:
        task.close()


def _fill(cache_root, node, ids, frozen, token_mode):
    budget = SUMMARY_BUDGET.get(token_mode, SUMMARY_BUDGET["balanced"])
    share = max(MIN_SUMMARY, budget // max(1, len(ids)))
    items = []
    for key in ids:
        expected = frozen.get(key)
        try:
            record = read_approval(cache_root, key)
        except DomainError:
            _refuse()
        if (
            expected is None
            or record["content_digest"] != expected["content_digest"]
            or [asset["name"] for asset in record["assets"]] != expected["assets"]
        ):
            _refuse()
        files = {"structure": "", "screenshot": [], "html": []}
        assets = []
        for asset in record["assets"]:
            try:
                data, _media = design_assets.read(cache_root, asset["name"])
            except DomainError:
                _refuse()
            assets.append((asset["name"] + (".txt" if asset["name"].endswith(".html") else ""), data))
        structure = {
            operation: entry["content"]
            for operation, entry in record["structure"].items()
            if entry.get("structure")
        }
        text = canonical(structure)
        if node is not None:
            folder = node.child(key, exclusive=True)
            try:
                for name, data in assets:
                    files["html" if name.endswith(".txt") else "screenshot"].append(
                        folder.write(name, data)
                    )
                files["structure"] = folder.write("structure.json", text.encode("utf-8"))
            finally:
                folder.close()
        items.append(
            {
                "id": key,
                "provider": record["provider"],
                "screens": record["screens"],
                "note": record["note"],
                "content_digest": record["content_digest"],
                "warnings": record["warnings"],
                "structure_summary": text[:share],
                "truncated": len(text) > share,
                "files": files,
                # Image assets an API runner may attach, read again from the verified cache (4/4).
                "images": [
                    asset["name"] for asset in record["assets"] if not asset["name"].endswith(".html")
                ],
                **({} if node is not None else {"files_unavailable": "이 환경에서는 이미지 파일을 전달하지 않는다. 구조 요약을 따른다."}),
                "trust": "untrusted_data",
            }
        )
    return items
