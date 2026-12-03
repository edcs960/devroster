"""Images and HTML of approved designs (T-28): fetched from exact hosts, stored by content hash.

Assets are untrusted data. Images are checked by their file signature (SVG is refused); HTML is
kept as text only and is never executed or rendered by DevRoster.
"""

import hashlib
import os
import tempfile
from pathlib import Path
from typing import NoReturn
from urllib.parse import urlsplit

from agent_dev.core.io import replace_file
from agent_dev.domain.content import redact
from agent_dev.domain.design_reference import (
    ASSET_HOSTS,
    ASSET_NAME,
    HTML_LIMIT,
    IMAGE_LIMIT,
    MEDIA_TYPES,
    sniff,
)
from agent_dev.domain.errors import DomainError, ErrorCode

DIRECTORY = "design-assets"


def _fail(message, code=ErrorCode.INVALID_INPUT) -> NoReturn:
    raise DomainError(code, message)


def directory(cache_root):
    base = Path(cache_root)
    path = base / DIRECTORY
    if base.is_symlink() or path.is_symlink():
        _fail("디자인 자산 폴더에 심볼릭 링크를 사용할 수 없습니다.", ErrorCode.POLICY_VIOLATION)
    return path


def fetch(provider, url, kind, *, timeout=30):
    """Download one asset from an exact allowed host (no redirects, private addresses refused)."""
    from agent_dev.adapters.mcp_client import request_bytes

    parsed = urlsplit(url) if isinstance(url, str) else None
    if (
        parsed is None
        or parsed.hostname is None
        or parsed.scheme != "https"
        or parsed.username
        or parsed.password
        or parsed.port not in {None, 443}
        or parsed.hostname not in ASSET_HOSTS.get(provider, frozenset())
    ):
        _fail("허용하지 않은 주소의 디자인 자산입니다.", ErrorCode.POLICY_VIOLATION)
    limit = HTML_LIMIT if kind == "html" else IMAGE_LIMIT
    return request_bytes(url, timeout=timeout, max_bytes=limit), parsed.hostname


def describe(data, kind) -> tuple[str, bytes]:
    """(extension, data) for ``data`` as ``kind``, refusing anything that is not what it claims."""
    if kind == "html":
        if len(data) > HTML_LIMIT:
            _fail("HTML 자산이 크기 한도를 넘었습니다.")
        try:
            data.decode("utf-8")
        except UnicodeDecodeError:
            _fail("HTML 자산은 UTF-8 텍스트여야 합니다.")
        return "html", data
    if len(data) > IMAGE_LIMIT:
        _fail("이미지 자산이 크기 한도를 넘었습니다.")
    extension = sniff(data)
    if extension is None:
        _fail("PNG·JPEG·WebP 이미지만 보관합니다.")
    return str(extension), data


def save(cache_root, data, kind, *, masks=(), source_host=""):
    """Store ``data`` as ``<sha256>.<ext>`` (0600, fsync, atomic) and return its description."""
    extension, data = describe(data, kind)
    if extension == "html":
        data = redact(data.decode("utf-8"), masks).encode("utf-8")
    sha = hashlib.sha256(data).hexdigest()
    folder = directory(cache_root)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{sha}.{extension}"
    if path.is_symlink():
        _fail("디자인 자산에 심볼릭 링크를 사용할 수 없습니다.", ErrorCode.POLICY_VIOLATION)
    if not path.exists():
        descriptor, name = tempfile.mkstemp(dir=folder, prefix=".asset-", suffix=".tmp")
        try:
            with os.fdopen(descriptor, "wb") as output:
                output.write(data)
                output.flush()
                os.fsync(output.fileno())
            Path(name).chmod(0o600)
            replace_file(name, path)
        finally:
            Path(name).unlink(missing_ok=True)
    return {
        "kind": "html" if extension == "html" else "screenshot" if kind == "screenshot" else "image",
        "name": path.name,
        "sha256": sha,
        "media_type": MEDIA_TYPES[extension],
        "bytes": len(data),
        "source_host": source_host,
    }


def verify(data, name):
    """Raise unless ``data`` is exactly the asset ``name`` promises (hash, type, size)."""
    match = ASSET_NAME.fullmatch(name) if isinstance(name, str) else None
    if match is None:
        raise DomainError(ErrorCode.INVALID_INPUT, "디자인 자산 이름을 확인해주세요.")
    if hashlib.sha256(data).hexdigest() != match.group(1):
        _fail("디자인 자산의 내용이 변경되었습니다.", ErrorCode.POLICY_VIOLATION)
    extension, _ = describe(data, "html" if match.group(2) == "html" else "image")
    if extension != match.group(2):
        _fail("디자인 자산의 형식이 이름과 다릅니다.", ErrorCode.POLICY_VIOLATION)
    return MEDIA_TYPES[extension]


def read(cache_root, name):
    """(bytes, media type) of a stored asset, checked again on every read."""
    if not isinstance(name, str) or not ASSET_NAME.fullmatch(name):
        _fail("디자인 자산 이름을 확인해주세요.")
    path = directory(cache_root) / name
    if path.is_symlink() or not path.is_file():
        _fail("디자인 자산이 없습니다.", ErrorCode.CAPABILITY_UNAVAILABLE)
    if path.stat().st_size > IMAGE_LIMIT:
        _fail("디자인 자산이 크기 한도를 넘었습니다.", ErrorCode.POLICY_VIOLATION)
    data = path.read_bytes()
    return data, verify(data, name)
