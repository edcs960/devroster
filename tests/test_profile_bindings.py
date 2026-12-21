"""T-161 PR-2: a setup screen save keeps the repository settings it does not show.

Matched by the repository's resolved folder: a renamed or reordered module keeps them, a module
pointed at another repository does not inherit them."""

import os
import subprocess
import sys

import pytest

from agent_dev.adapters import profile_bindings
from agent_dev.adapters.project_setup import ProjectSetup
from agent_dev.adapters.state.sqlite.database import Database
from agent_dev.adapters.state.sqlite.store import WorkflowRepository
from agent_dev.domain.errors import DomainError

HIDDEN = {
    "remote": "upstream",
    "default_branch": "trunk",
    "required_ci_checks": ["unit", "lint"],
    "github_repository": "github.com/o/r",
    "publish_required": False,
}


def _repository(folder):
    (folder / "src").mkdir(parents=True)
    (folder / "src/base.txt").write_text("base", encoding="utf-8")
    for arguments in (["init", "-q"], ["add", "."]):
        subprocess.run(["git", "-C", str(folder), *arguments], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(folder), "-c", "user.name=T", "-c", "user.email=t@example.test", "commit", "-qm", "base"],
        check=True, capture_output=True,
    )  # fmt: skip


def _module(name, path):
    return {
        "id": name,
        "path": str(path),
        "preset": "generic",
        "allowed_paths": ["src"],
        "base_ref": "HEAD",
    }


def _with(settings, modules):
    settings["modules"] = modules
    settings["verification"] = [
        {"name": "unit", "module": modules[0]["id"], "command": [sys.executable, "-c", "print(1)"], "cwd": ".",
         "timeout_seconds": 20, "required": True}
    ]  # fmt: skip
    return settings


def _saved_with_hidden(tmp_path, modules):
    """Saved once by the screen, then the hidden settings written into the profile JSON."""
    root = tmp_path / "app"
    service = ProjectSetup(root)
    settings = service.read()
    settings["create_directories"] = True
    service.save(_with(settings, modules))
    store = WorkflowRepository(Database(service.db_path))
    project_id = service.read()["project_id"]
    profile = service.current_profile()[2]
    for binding in profile["repositories"].values():
        binding.update(HIDDEN)
    version = store.db.rows("SELECT version FROM projects WHERE id=?", (project_id,))[0]["version"]
    store.revise_profile(project_id, profile, version)
    return service


def _bindings(service):
    return service.current_profile()[2]["repositories"]


def test_a_screen_save_keeps_the_settings_it_does_not_show(tmp_path):
    source = tmp_path / "source"
    _repository(source)
    service = _saved_with_hidden(tmp_path, [_module("app", source)])
    service.save(service.read())  # the screen saves what it shows
    (binding,) = _bindings(service).values()
    assert {key: binding[key] for key in HIDDEN} == HIDDEN


def test_a_renamed_or_reordered_module_keeps_them_by_folder(tmp_path):
    first, second = tmp_path / "one", tmp_path / "two"
    _repository(first)
    _repository(second)
    service = _saved_with_hidden(tmp_path, [_module("one", first), _module("two", second)])
    service.save(_with(service.read(), [_module("renamed", second), _module("first", first)]))
    bindings = _bindings(service)
    assert len(bindings) == 2
    for binding in bindings.values():
        assert {key: binding[key] for key in HIDDEN} == HIDDEN


def test_a_module_pointed_at_another_repository_does_not_inherit_them(tmp_path):
    source, other = tmp_path / "source", tmp_path / "other"
    _repository(source)
    _repository(other)
    service = _saved_with_hidden(tmp_path, [_module("app", source)])
    service.save(_with(service.read(), [_module("app", other)]))  # same name, another repository
    (binding,) = _bindings(service).values()
    assert not {"remote", "default_branch", "required_ci_checks", "github_repository"} & set(
        binding
    )
    assert binding["publish_required"] is True  # the screen's default


def test_keep_hidden_matches_resolved_folders_only(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    old = {"repositories": {"a": {"path": str(link), **HIDDEN}, "bad": {"path": ""}, "odd": "x"}}
    new = {
        "b": {"path": str(real), "publish_required": True},
        "c": {"path": str(tmp_path / "elsewhere")},
    }
    profile_bindings.keep_hidden(old, new, tmp_path)
    assert {key: new["b"][key] for key in HIDDEN} == HIDDEN
    assert new["c"] == {"path": str(tmp_path / "elsewhere")}
    for nothing in (None, {}, {"repositories": None}, {"repositories": []}):
        profile_bindings.keep_hidden(
            nothing, new, tmp_path
        )  # an older or empty profile: nothing to carry


def test_a_relative_path_is_read_from_the_project_root_not_the_process_folder(
    tmp_path, monkeypatch
):
    root, elsewhere = tmp_path / "root", tmp_path / "elsewhere"
    (root / "repo").mkdir(parents=True)
    (elsewhere / "repo").mkdir(parents=True)
    monkeypatch.chdir(elsewhere)  # the process folder holds a folder of the same name
    old = {"repositories": {"a": {"path": "repo", **HIDDEN}}}
    same = {"b": {"path": str(root / "repo")}}
    profile_bindings.keep_hidden(old, same, root)
    assert {key: same["b"][key] for key in HIDDEN} == HIDDEN
    other = {"b": {"path": str(elsewhere / "repo")}}
    profile_bindings.keep_hidden(old, other, root)
    assert other["b"] == {"path": str(elsewhere / "repo")}


def test_saved_bindings_of_one_folder_that_disagree_stop_the_save_in_any_order(tmp_path):
    (tmp_path / "repo").mkdir()
    first = {"path": "repo", **HIDDEN}
    second = {"path": str(tmp_path / "repo"), **HIDDEN, "remote": "origin"}
    for order in ((first, second), (second, first)):
        old = {"repositories": dict(zip("xy", order))}
        new = {"b": {"path": str(tmp_path / "repo")}}
        with pytest.raises(DomainError, match="값이 서로 달라 저장하지 않았습니다"):
            profile_bindings.keep_hidden(old, new, tmp_path)
    missing = {k: v for k, v in HIDDEN.items() if k != "remote"}
    old = {"repositories": {"x": {"path": "repo", **missing}, "y": {"path": "repo", **HIDDEN}}}
    with pytest.raises(DomainError):  # one lacks a key the other has: not silently the first one's
        profile_bindings.keep_hidden(old, {"b": {"path": "repo"}}, tmp_path)
    agree = {
        "repositories": {
            "x": {"path": "repo", **HIDDEN},
            "y": {"path": str(tmp_path / "repo"), **HIDDEN},
        }
    }
    new = {"b": {"path": "repo"}}
    profile_bindings.keep_hidden(agree, new, tmp_path)
    assert {key: new["b"][key] for key in HIDDEN} == HIDDEN


def test_a_saved_path_that_cannot_be_resolved_is_skipped(tmp_path, monkeypatch):
    (tmp_path / "repo").mkdir()
    old = {
        "repositories": {"nul": {"path": "bad\x00path", **HIDDEN}, "ok": {"path": "repo", **HIDDEN}}
    }
    new = {"b": {"path": "repo"}, "c": {"path": "also\x00bad"}}
    profile_bindings.keep_hidden(old, new, tmp_path)
    assert {key: new["b"][key] for key in HIDDEN} == HIDDEN
    assert new["c"] == {"path": "also\x00bad"}
    real = os.path.realpath

    def refuse(path, *args, **kwargs):
        if "refused" in str(path):
            raise OSError("refused")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(profile_bindings.os.path, "realpath", refuse)
    old = {"repositories": {"r": {"path": "refused", **HIDDEN}, "ok": {"path": "repo", **HIDDEN}}}
    new = {"b": {"path": "repo"}, "c": {"path": "refused"}}
    profile_bindings.keep_hidden(old, new, tmp_path)
    assert {key: new["b"][key] for key in HIDDEN} == HIDDEN
    assert new["c"] == {"path": "refused"}
