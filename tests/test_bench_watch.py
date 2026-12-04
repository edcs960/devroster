"""The change-watch benchmark (T-43) runs end to end on a tiny repository and reports every step."""

import importlib.util
import json
import os
import shutil
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "bench_watch.py"


@pytest.mark.skipif(shutil.which("git") is None, reason="git is needed to build the repository")
def test_the_benchmark_measures_every_watch_step_on_a_small_repository(tmp_path, monkeypatch):
    elsewhere = tmp_path / "elsewhere.git"  # an outside GIT_DIR must not be where objects go
    monkeypatch.setenv("GIT_DIR", str(elsewhere))
    spec = importlib.util.spec_from_file_location("bench_watch", SCRIPT)
    bench = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bench)
    out = tmp_path / "result.json"
    assert bench.main(["--files", "40", "--ignored", "20", "--no-wait", "--work", str(tmp_path / "w"), "--out", str(out)]) == 0
    result = json.loads(out.read_text(encoding="utf-8"))
    steps = {"capture", "ignored_snapshot", "capture_with_ignored", "evidence_digest", "worktree_tree"}
    for phase in ("old_first", "old_repeat", "one_percent_changed"):
        assert steps <= set(result[phase]), phase
        assert all(result[phase][name]["outcome"] == "ok" for name in steps), phase
    assert result["one_percent_changed"]["changed_files"] >= 1
    assert set(result["all_recent"]) == {"ignored_snapshot", "capture_with_ignored"}
    assert "over_item_limit" not in result and result["item_limit"] == 200_000
    assert not elsewhere.exists() and os.environ["GIT_DIR"] == str(elsewhere)  # restored afterwards


@pytest.mark.skipif(shutil.which("git") is None, reason="git is needed to build the repository")
def test_the_benchmark_removes_its_temporary_repository(tmp_path, monkeypatch, capsys):
    spec = importlib.util.spec_from_file_location("bench_watch", SCRIPT)
    bench = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bench)
    original = bench.tempfile.mkdtemp

    def mkdtemp(*args, **kwargs):  # only the benchmark's own folder goes where we look
        if kwargs.get("prefix") == "devroster-bench-":
            (tmp_path / "made").mkdir()
            return str(tmp_path / "made")
        return original(*args, **kwargs)

    monkeypatch.setattr(bench.tempfile, "mkdtemp", mkdtemp)
    assert bench.main(["--files", "5", "--ignored", "5", "--no-wait"]) == 0
    assert not (tmp_path / "made").exists() and "지우지 못했습니다" not in capsys.readouterr().err
