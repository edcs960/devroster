"""Local project-folder registry; never stores project data or credentials."""

import sqlite3
from pathlib import Path

from agent_dev.adapters import failure_log
from agent_dev.adapters.project_roots import protected_root_problem
from agent_dev.adapters.project_setup import ProjectSetup
from agent_dev.adapters.registry_state import LIMIT, read_state, root_path, roots, state_file
from agent_dev.adapters.workspace_locator import remembered_configuration
from agent_dev.core.io import atomic_json, locked
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.public_failure import Refusal


def register_root(root, *, remember=False):
    service = ProjectSetup(root_path(str(root)))
    root = str(service.root)
    if not Path(root).is_dir():
        raise ValueError("존재하는 프로젝트 폴더를 선택해주세요.")
    # The source folder decides (an external configuration folder lives in the managed folder).
    problem = protected_root_problem(service.root)
    if problem:  # a DomainError so the screen shows the reason, not the generic input error
        raise DomainError(ErrorCode.INVALID_INPUT, problem)
    with locked(state_file()):
        value = read_state()
        entries = roots()
        if root not in entries and len(entries) >= LIMIT:
            raise ValueError("등록 가능한 프로젝트는 최대 100개입니다.")
        entries = [root, *(entry for entry in entries if entry != root)]
        configurations = value.setdefault("configurations", {})
        if not isinstance(configurations, dict):
            raise TypeError("앱의 프로젝트 설정 위치 목록 형식을 확인해주세요.")
        # A registration is not a configuration move. Older app.json files may
        # only have the last-used engine folder, so preserve that mapping too.
        previous = value.get("root")
        if isinstance(previous, str):
            try:
                previous_path = root_path(previous)
                previous_root = str(ProjectSetup(previous_path).root)
            except (OSError, ValueError, DomainError):
                pass  # A damaged remembered folder must not prevent registering another.
            else:
                configurations.setdefault(previous_root, str(previous_path))
        existing = configurations.get(root)
        try:
            existing_path = root_path(existing) if existing is not None else None
        except ValueError:
            existing_path = None
        if (
            existing_path is None
            or not existing_path.exists()
            or service.config == service.managed
        ):
            configurations[root] = str(service.config)
        value.update(version=1, roots=entries)
        if remember:
            value["root"] = root
        atomic_json(state_file(), value)


def configuration_for(root):
    def remembered():
        value = read_state()
        return value.get("configurations", {}), value.get("root")

    return remembered_configuration(root_path(str(root)), remembered, checked=root_path)


def project_list(current):
    current_service = ProjectSetup(current)
    current = str(current_service.root)
    paths = [current, *(path for path in roots() if path != current)]
    projects = []
    for path in paths:
        row = {
            "root": path,
            "name": Path(path).name,
            "current": path == current,
            "available": False,
            "configured": False,
        }
        where = path  # masks the log with this project's values: its configuration folder once known
        try:
            if not Path(path).is_dir():
                raise Refusal("폴더가 없거나 이동되었습니다. 폴더를 원래 자리로 옮기거나 목록에서 지우세요.")
            problem = protected_root_problem(path)
            if problem:  # registered before T-30: listed with the reason, not usable
                raise Refusal(problem)  # its own sentence (public_failure.OWN_SENTENCE)
            service = current_service if path == current else ProjectSetup(configuration_for(path))
            where = str(service.config)
            settings = service.read()
            row.update(
                name=settings["name"],
                configuration_root=settings["configuration_root"],
                available=True,
                configured=settings["revision"] > 0,
            )
        except (OSError, ValueError, KeyError, RuntimeError, DomainError, sqlite3.Error) as exc:
            # The user sees a Korean sentence; a standard exception's text goes to the masked log (D17).
            row["error"] = failure_log.public_text(exc, subject="프로젝트 설정을 읽지 못했습니다", what="project list row", root=where)
        projects.append(row)
    return {"active_root": current, "projects": projects}
