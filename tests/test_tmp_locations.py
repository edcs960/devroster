"""T-159 1단계: DevRoster's own short-lived files are kept in its CLI folder, not the system
temporary folder an isolated AI role of another task may read or write, and removed afterwards."""

import os
import sys
import tempfile
import time
from pathlib import Path
from zipfile import ZipFile

import pytest

from agent_dev.adapters import backup, command_line, security_scan
from agent_dev.adapters.source_explorer import SourceExplorer
from agent_dev.adapters.source_jobs import SourceJobs
from agent_dev.adapters.workflow_runtime import WorkflowRuntime
from agent_dev.adapters.workspace import initialize
from agent_dev.core.cli_home import app_home
from agent_dev.domain.errors import DomainError


def _in_cli(path, name):
    return Path(path).parent == app_home() / "cli" / name


def test_the_scanner_version_is_asked_with_a_home_in_the_cli_folder(monkeypatch):
    seen = []

    def scanner(home, forbidden=()):
        seen.append((home, home.is_dir()))

    monkeypatch.setattr(security_scan, "scanner", scanner)
    assert security_scan.current_tool() is None
    (home, existed), = seen
    assert existed and _in_cli(home, "scan-home") and not home.exists()


def test_the_rollback_drill_copies_are_kept_in_the_cli_folder(tmp_path, monkeypatch):
    """The export and the restored copy hold the whole workspace database."""
    seen = []
    real = command_line.Operations

    class Recording(real):
        def export(self, path):
            seen.append(Path(path))
            return super().export(path)

    monkeypatch.setattr(command_line, "Operations", Recording)
    assert command_line.rollback_drill(WorkflowRuntime(tmp_path / "workspace"))["passed"]
    (export,) = seen
    assert _in_cli(export.parent, "rollback-drill") and not export.parent.exists()


def test_a_bundle_is_inspected_in_the_cli_folder(tmp_path, monkeypatch):
    archive = tmp_path / "bundle.zip"
    with ZipFile(archive, "w"):
        pass
    seen = []

    def stage(zipped, folder):
        seen.append(folder)
        raise ValueError("not a bundle")

    monkeypatch.setattr(backup, "_stage", stage)
    with pytest.raises(DomainError):
        backup.inspect_bundle(archive)
    (folder,) = seen
    assert _in_cli(folder, "bundle-inspect") and not folder.exists()


@pytest.mark.skipif(os.name == "nt", reason="graph extraction runs on POSIX only (killpg)")
def test_the_graph_extraction_log_is_kept_in_the_build_folder(tmp_path, monkeypatch):
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))  # passed on to the fake graphify: never the real one
    project = tmp_path / "project"  # beside the fake home, not inside it
    project.mkdir()
    initialize(project)
    (project / "src").mkdir()
    (project / "src/a.py").write_text("def a(): pass\n", encoding="utf-8")
    binary = tmp_path / "fake-graphify"
    binary.write_text(f"#!{sys.executable}\nimport sys\nsys.exit(3)\n", encoding="utf-8")
    binary.chmod(0o700)
    monkeypatch.setattr("agent_dev.adapters.source_jobs.shutil.which", lambda _: str(binary))
    folders = []
    real = tempfile.TemporaryFile

    def recording(*args, **kwargs):
        folders.append(kwargs.get("dir"))
        return real(*args, **kwargs)

    monkeypatch.setattr(tempfile, "TemporaryFile", recording)
    jobs = SourceJobs(project)
    job = jobs.start("source")
    try:
        for _ in range(200):
            if jobs.status(job["id"])["state"] not in {"queued", "running"}:
                break
            time.sleep(0.05)
        assert jobs.status(job["id"])["state"] == "error"
    finally:
        jobs.close()
    (folder,) = folders
    assert folder is not None and Path(folder).parent == SourceExplorer(project).graph_path("source").parent


def test_a_linked_scan_folder_is_refused_before_any_copy_is_made(tmp_path, monkeypatch):
    """The scanner's copy never lands where a link in the CLI folder points (the scan reads that
    folder again inside its isolation, T-159)."""
    from agent_dev.adapters import scan_staging

    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "mgmt"))
    (tmp_path / "mgmt" / "cli").mkdir(parents=True)
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / "mgmt" / "cli" / "scan").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    with pytest.raises(OSError, match="실제 폴더가 아님"), scan_staging.staging():
        pass
    assert list((tmp_path / "elsewhere").iterdir()) == []
