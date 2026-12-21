"""Writes a standard exception's cause to the log, masked (T-107 D17).

``public_failure.render`` masks; this module knows the home folders (the domain reads no
environment) and writes the record. Never pass ``exc_info``: it prints the raw text unmasked.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path

from agent_dev.adapters import os_vault
from agent_dev.adapters.credential_store import CredentialStore
from agent_dev.adapters.secrets import registered_secrets
from agent_dev.adapters.workspace import configuration_root
from agent_dev.domain import public_failure


def homes() -> tuple[str, ...]:
    """This user's home folder as it may appear in a path: as given, resolved, and (Windows)
    with the other separator."""
    found = set()
    for raw in (os.path.expanduser("~"), str(Path.home())):
        for value in (raw, os.path.realpath(raw)):
            found |= {value, value.replace("\\", "/"), value.replace("/", "\\")}
    return tuple(sorted(v for v in found if len(v) > 1))


def registered(root: Path | str | None) -> tuple[str, ...]:
    """The values registered for the project at ``root`` (any folder of it), or without a
    project (a management folder move) this device's shared connection values, as far as they
    can be read without asking the OS store: values held in this process (read earlier, e.g. by
    the request that failed). A locked or slow keychain never delays an error reply. Never
    fails: a log line must not turn into a second error."""
    readers: list[Callable[[], Iterable[str]]] = [lambda: CredentialStore.shared_state()[0]]
    if root is not None:  # a project's list holds the shared values too
        readers.insert(0, lambda: registered_secrets(configuration_root(Path(root))))
    with os_vault.held_only():
        for read in readers:
            values = _quietly(read)
            if values is not None:
                return values
    return ()  # the common secret shapes are still masked


def _quietly(read: Callable[[], Iterable[str]]) -> tuple[str, ...] | None:
    try:
        return tuple(read())
    except Exception:  # noqa: BLE001 — not a project (any more) or unreadable: the next reader
        return None


def public_text(
    exc: BaseException, *, subject: str, what: str, secrets: Sequence[str] = (), root: Path | str | None = None
) -> str:
    """The user's sentence for ``exc`` (``public_failure.describe``), after writing a standard
    exception's cause to this module's log: for results that keep the failure as text."""
    if public_failure.own_sentence(exc) is None:
        log(logging.getLogger(__name__), logging.WARNING, what, exc, secrets, root=root)
    return public_failure.describe(exc, subject=subject)


def log(
    logger: logging.Logger, level: int, what: str, exc: BaseException, secrets: Sequence[str] = (), *, root: Path | str | None = None
) -> None:
    """``what`` (no user data: a request path without its query, an action name) and the
    diagnostic and traceback of ``exc``, masked with ``secrets`` and the values registered for
    the project at ``root``."""
    values = tuple(secrets) + registered(root)
    logger.log(level, "%s\n%s", what, public_failure.render(exc, values, homes()))


def mask(text: str, secrets: Sequence[str] = (), *, root: Path | str | None = None) -> str:
    """Other text bound for the log (a tool's own output): masked the same way."""
    return public_failure.mask(text, tuple(secrets) + registered(root), homes())
