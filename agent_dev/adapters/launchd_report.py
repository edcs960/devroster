"""Where the launchd watch's notices go: the AI CLI run log and the CLI's stderr (T-197 (A))."""

from __future__ import annotations

import logging
import sys
import threading
from collections.abc import Callable

from agent_dev.domain import launchd_text as lt

LOGGER = logging.getLogger(__name__)


class RunLog:
    """At most one line per CLI call in its run log, with no name and no value: the log can be read
    inside the isolation, so a name would show the attacker what was seen (P10)."""

    def __init__(self, note: Callable[[str], None]):
        self.note, self.written = note, False
        self._lock = threading.Lock()

    def __call__(self, message: lt.Notice | str) -> None:
        if isinstance(message, lt.Notice):
            self.write()

    def write(self) -> None:
        with self._lock:
            if self.written:
                return
            self.written = True
        try:
            self.note(lt.RUN_LOG_LINE)
        except Exception:  # noqa: BLE001 - watching never fails a run
            LOGGER.warning("launchd 감시의 %s 단계를 건너뜀", lt.STEPS["run log"])


def to_stderr(message: lt.Notice | str) -> None:
    """The CLI's reporter: the notice in its CLI form, or the reminder line."""
    lines = lt.cli_lines(message) if isinstance(message, lt.Notice) else [f"[DevRoster 경고] {message}"]
    sys.stderr.write("".join(line + "\n" for line in lines))
    sys.stderr.flush()
