"""The CLI's JSON result reaches an output that is not UTF-8 (Windows cp1252 behind a pipe, found by
the 0.6.0 public CI's wheel check): it is printed escaped, never a crash."""

import io
import json
import sys
from types import SimpleNamespace

from agent_dev.adapters import command_line


def test_a_result_in_korean_prints_on_a_cp1252_output(monkeypatch):
    envelope = {"ok": True, "result": {"message": "계획을 승인했습니다"}}
    monkeypatch.setattr(command_line, "execute", lambda arguments: (SimpleNamespace(json=True), envelope, False))
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252", newline="\n"))
    command_line.main(["plan", "approve", "PLAN", "--json"])
    sys.stdout.flush()
    printed = raw.getvalue().decode("cp1252")
    assert json.loads(printed) == envelope and "\\uacc4" in printed
