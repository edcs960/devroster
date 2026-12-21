"""`devroster skills ...`: catalog, stack suggestions, repository status and sync."""

from pathlib import Path

from agent_dev.adapters import git_guard
from agent_dev.adapters.project_setup import ProjectSetup
from agent_dev.adapters.skill_store import SkillStore, cache_root, catalog, detect
from agent_dev.domain.errors import DomainError, ErrorCode
from agent_dev.domain.skill_selection import (
    apply_limits,
    repository_skills,
    role_candidates,
    sanitize,
    suggest,
)


def _profile(root):
    setup = ProjectSetup(root)
    project_id, version, profile = setup.current_profile()
    if not profile:
        raise DomainError(
            ErrorCode.INVALID_INPUT, "프로젝트 설정을 먼저 저장해주세요 (devroster setup)."
        )
    # Module folders (stack detection) and where their skills are installed (git top level).
    modules = {
        module: (setup.root / binding["path"]).resolve()
        for module, binding in profile.get("repositories", {}).items()
    }
    return setup, project_id, version, profile, modules


def install_root(path: Path) -> Path:
    """Agents look for skills up to the git top level, so install there (monorepo modules)."""
    import subprocess

    try:
        top = subprocess.run(
            ["git", *git_guard.INTERNAL, "-C", str(path), "rev-parse", "--show-toplevel"],
            capture_output=True,
            text=True, encoding="utf-8", errors="replace",
            timeout=30,
            check=False, env=git_guard.env(),
        ).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        top = ""
    return Path(top).resolve() if top else path


def listing():
    data = catalog()
    return {
        "bundles": {
            name: {
                "description": bundle["description"],
                "skills": [n for n, s in data["skills"].items() if name in s["bundles"]],
                "selectable": bundle.get("selectable", True),
            }
            for name, bundle in data["bundles"].items()
        },
        "skills": {
            name: {
                "bundles": skill["bundles"],
                "roles": skill["roles"],
                "source": skill["source"],
                "license": data["sources"][skill["source"]]["license"],
                # pinned: upstream folder at a fixed commit and digest; adapter: reviewed local
                # copy of an upstream skill; devroster: written for DevRoster.
                "origin": "pinned"
                if not data["sources"][skill["source"]].get("local")
                else "adapter"
                if skill.get("adapted_from")
                else "devroster",
                "note": skill.get("note", ""),
                "needs": skill.get("needs", []),
            }
            for name, skill in data["skills"].items()
        },
    }


def suggestions(root, modules=None):
    """Per module of the setup screen: detected stack markers and proposed bundles.

    ``modules`` ([{id, path}]) are the unsaved modules on screen; saved modules otherwise.
    """
    setup = ProjectSetup(root)
    value = setup.read()
    current = value.get("skills") or {}
    if modules is not None:
        if not isinstance(modules, list) or len(modules) > 50 or not all(
            isinstance(m, dict) and isinstance(m.get("id"), str) and isinstance(m.get("path"), str)
            for m in modules
        ):
            raise DomainError(ErrorCode.INVALID_INPUT, "모듈 목록을 확인해주세요.")
        modules = [m for m in modules if m["id"] and m["path"]]
    result = {}
    for module in value.get("modules", []) if modules is None else modules:
        path = (setup.root / module["path"]).resolve()
        markers = detect(path)
        result[module["id"]] = {
            "path": str(path),
            "markers": markers,
            "suggested": suggest(markers),
            "selected": list(
                dict.fromkeys(
                    current.get("bundles", [])
                    + current.get("repositories", {}).get(module["id"], {}).get("bundles", [])
                )
            ),
        }
    return result


def _plan(root):
    _, project_id, version, profile, modules = _profile(root)
    repositories = {module: install_root(path) for module, path in modules.items()}
    data = catalog()
    settings, _ = sanitize(data, profile.get("skills", {}))
    plan = {
        module: repository_skills(data, settings, module) if settings else []
        for module in repositories
    }
    return project_id, version, repositories, plan, data, settings


TEXT_SUFFIXES = (".md", ".mdx", ".mdc", ".markdown", ".txt", ".text", ".rst", ".adoc", ".prompt", ".yaml", ".yml",
                 ".html", "")  # fmt: skip


def _instruction_like(relative: str) -> bool:
    """A skill file an agent could be told to read as instructions (the tool knows SKILL.md)."""
    name = relative.rsplit("/", 1)[-1]
    if relative == "SKILL.md":
        return False  # the tool reads it by its own name
    stem = name.lstrip(".")  # .guide.md is text too; ignore files are left out by scan_staging
    if stem != name and "." not in stem:
        return False  # a dot file with no suffix (.npmrc, .editorconfig) is settings, not prose
    suffix = stem[stem.rfind("."):].lower() if "." in stem else ""
    return suffix in TEXT_SUFFIXES


def scans(store, names, root=None) -> dict:
    """safe-anything warnings per catalog skill already in the verified cache (T-63 1b): warnings
    only, kept per tree digest; a skill not downloaded yet is not fetched for a scan."""
    from agent_dev.adapters import scan_staging, security_scan

    locations, forbidden = security_scan.boundary(root) if root is not None else (None, ())
    found = {}
    for name in sorted(set(names)):
        try:
            folder, digest = store.cached(name), store.expected_digest(name)
        except (DomainError, OSError, ValueError, KeyError):
            found[name] = security_scan.failed_result("스킬 캐시를 확인하지 못해 검사하지 않았습니다.")
            continue
        if folder is None:
            found[name] = security_scan.not_run_result("검증된 캐시에 없는 스킬(아직 받지 않았거나 바뀜)이라 검사하지 않았습니다.")
            continue
        found[name] = security_scan.cached_scan(
            "catalog", "skill", name, digest,
            lambda staged, folder=folder, name=name: scan_staging.add_tree(
                staged, folder, name, instructions=_instruction_like),
            locations=locations, forbidden=forbidden,
        )  # fmt: skip
    return found


def status(root):
    project_id, version, repositories, plan, data, settings = _plan(root)
    store = SkillStore(cache_root(), data)
    cached = {}
    names = {name for path in repositories.values() for name in _union(repositories, plan, path)}
    return {
        "project_id": project_id,
        "profile_version": version,
        "scans": scans(store, names, root),
        "repositories": {
            module: {
                "path": str(path),
                "skills": store.status(path, _union(repositories, plan, path)),
                "limits": _limits(data, settings, store, module, cached),
            }
            for module, path in repositories.items()
        },
    }


def _limits(data, settings, store, module, cached):
    """Per role, the skills the per-node limit leaves out in this module, by the run's rule:
    only cached (verified) skills are candidates, so the list is exact after a sync."""
    from agent_dev.domain.role_policy import ROLES

    if not settings:
        return {}

    def description(name):
        if name not in cached:
            cached[name] = store.description(name) if store.cached(name) else None
        return cached[name]

    result = {}
    for role in sorted(ROLES | set(settings.get("roles", {}))):
        names = [n for n in role_candidates(data, settings, role, module) if description(n) is not None]
        kept, _ = apply_limits(role, names, {n: description(n) or "" for n in names})
        omitted = [n for n in names if n not in kept]
        if omitted:
            result[role] = omitted
    return result


def _union(repositories, plan, path):
    """Modules sharing one repository install the union of their skills there."""
    return list(dict.fromkeys(n for m, p in repositories.items() if p == path for n in plan[m]))


def sync(root, *, dry_run=False, replace_modified=False):
    """Install each repository's selected skills; managed skills no longer selected are removed.
    Copies the user edited are kept unless ``replace_modified`` (T-68 U1)."""
    project_id, version, repositories, plan, data, _ = _plan(root)
    if dry_run:
        return {"project_id": project_id, "profile_version": version, "plan": plan}
    store = SkillStore(cache_root(), data)
    reports = {}
    seen = set()
    for module, path in repositories.items():
        if path in seen:
            continue  # Two modules can share one repository folder; install the union once.
        seen.add(path)
        names = _union(repositories, plan, path)
        reports[module] = dict(store.sync_repository(path, names, replace_modified=replace_modified), path=str(path))
    setup = ProjectSetup(root)
    from agent_dev.adapters.state.sqlite.database import Database
    from agent_dev.adapters.state.sqlite.store import WorkflowRepository

    if setup.db_path.is_file():
        WorkflowRepository(Database(setup.db_path)).event(
            project_id,
            "SkillsSynced",
            {
                "profile_version": version,
                "repositories": {
                    module: {
                        k: report[k] for k in ("installed", "unchanged", "removed", "conflicts", "kept")
                    }
                    | {"failed": sorted(report["failed"])}
                    for module, report in reports.items()
                },
            },
        )
    names = {name for path in repositories.values() for name in _union(repositories, plan, path)}
    return {"project_id": project_id, "profile_version": version, "repositories": reports, "scans": scans(store, names, root)}


def run(args):
    root = Path(args.root).resolve()
    if args.action == "catalog":
        return listing()
    if args.action == "suggest":
        return suggestions(root)
    if args.action == "status":
        return status(root)
    return sync(root, dry_run=args.dry_run, replace_modified=getattr(args, "replace_modified", False))
