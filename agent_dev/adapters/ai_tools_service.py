"""Operations behind the AI tools screen and `devroster ai`.

No values of API keys leave this module: reads report which keys are set, never what they are.
"""

from pathlib import Path

from agent_dev.adapters import workspace_trust
from agent_dev.adapters.ai_providers import API_PROVIDERS, CLI_PROVIDERS, PROVIDERS, metadata
from agent_dev.adapters.credential_store import CredentialStore
from agent_dev.adapters.environment import validate_key
from agent_dev.adapters.global_ai import (
    CREDENTIAL_CONNECTION,
    GlobalAi,
    normalize_tools,
    shared_keys,
)
from agent_dev.domain.errors import DomainError, ErrorCode


def _key_names(values):
    tools = values.get("tools", {})
    return sorted(
        {
            tools[p]["credential_ref"]
            for p in API_PROVIDERS
            if p in tools and tools[p].get("credential_ref")
        }
        | {PROVIDERS[p]["credential_ref"] for p in API_PROVIDERS if PROVIDERS[p]["credential_ref"]}
    )


def state() -> dict:
    store = GlobalAi()
    shared = store.read()
    keys = shared_keys()
    return {
        "revision": shared["revision"],
        "digest": shared["digest"],
        "values": shared["values"] or normalize_tools({}),
        "auth": store.auth(),
        "keys": {name: bool(keys.get(name)) for name in _key_names(shared["values"])},
        # Keys kept as an environment variable name instead of a value (no value on disk).
        "key_sources": key_sources(),
        "providers": metadata(),
        "projects": projects_using(),
        # Which login Gemini CLI will use (kinds and names only, never a value), computed now.
        "gemini_login": gemini_login_state(),
    }


def gemini_login_state() -> dict:
    from agent_dev.adapters.gemini_login import login_state, probe_environment

    return login_state(probe_environment())


def refresh_gemini_auth() -> dict:
    """Record Gemini CLI's local readiness now (files only, no process)."""
    state = gemini_login_state()
    GlobalAi().record_auth({"gemini_cli": state["ready"]})
    return state


def save(values, expected_revision) -> dict:
    result = GlobalAi().save(values, expected_revision)
    try:
        check_auth()  # Refresh login state for the commands just saved (best effort).
    except (DomainError, OSError):
        pass
    return dict(state(), saved_revision=result["revision"])


def _command(provider) -> str:
    tools = GlobalAi().read()["values"].get("tools", {})
    return str(tools.get(provider, {}).get("command") or PROVIDERS[provider]["command"])


def check_auth() -> dict:
    """Probe the app-private CLI logins with the shared commands and store the results."""
    from agent_dev.adapters import cli_auth

    return GlobalAi().record_auth({p: cli_auth.auth_probe(p, _command(p)) for p in CLI_PROVIDERS})


def login(operation, payload, owner=None) -> dict:
    from agent_dev.adapters import cli_auth, cli_login

    if operation == "start":
        provider = str(payload.get("provider", ""))
        if provider not in cli_login.LOGIN_ARGS:
            raise DomainError(ErrorCode.INVALID_INPUT, "로그인할 CLI 도구를 선택해주세요.")
        return cli_login.start(provider, _command(provider), owner=owner)
    job = (cli_login.cancel if operation == "cancel" else cli_login.status)(
        payload.get("job_id"), owner=owner
    )
    if job["done"]:
        job["logged_in"] = cli_login.auth_result(job["job_id"], cli_auth.auth_probe, owner=owner)
        provider = job.get("provider")
        if provider in CLI_PROVIDERS and type(job["logged_in"]) is bool:
            GlobalAi().record_auth({provider: job["logged_in"]})
    return job


def key_sources() -> dict:
    try:
        return CredentialStore.shared_sources(CREDENTIAL_CONNECTION)
    except (DomainError, OSError, ValueError):
        return {}


def set_key(name, value=None, *, delete=False) -> dict:
    validate_key(name)
    if delete:
        CredentialStore.remove_shared_key(CREDENTIAL_CONNECTION, name)
    else:
        CredentialStore.save_shared(CREDENTIAL_CONNECTION, name, value)
    if name in {"GEMINI_API_KEY", "GOOGLE_API_KEY"}:
        refresh_gemini_auth()  # a saved or removed key changes Gemini's runner candidacy at once
    return state()["keys"]


def projects_using() -> list:
    """Registered projects whose latest profile uses the shared AI tools."""
    from agent_dev.adapters.project_setup import ProjectSetup
    from agent_dev.adapters.workspace_registry import roots

    rows = []
    try:
        registered = roots()
    except (TypeError, ValueError, OSError):
        return rows
    for root in registered:
        try:
            profile = ProjectSetup(Path(root)).current_profile()[2]
        except (DomainError, OSError, ValueError, KeyError):
            continue
        if isinstance((profile or {}).get("ai_tools"), dict):
            rows.append({"name": Path(root).name, "root": str(root)})
    return rows


def _inside_project(command, setup) -> bool:
    """Whether a runner command names a file inside this project's folders (T-58, D5). A bare
    name follows the user's PATH and stays; anything that cannot be resolved counts as inside.

    Compared by file identity (device and inode) of the command's existing ancestors, so a path
    spelled with other letter case on a case-insensitive disk, ``..`` or a link still matches."""
    import os

    text = str(command or "")
    if not any(mark in text for mark in ("/", "\\", "~")):
        return False
    folders = [setup.root, setup.config, setup.managed, setup.locations.cache_root, setup.locations.worktree_root]
    try:
        target = (setup.root / Path(text).expanduser()).resolve()
        roots = {(info.st_dev, info.st_ino) for info in (os.stat(f) for f in folders if os.path.exists(f))}
        names = [Path(f).resolve() for f in folders]
        for folder in (target, *target.parents):
            if os.path.exists(folder):
                info = os.stat(folder)
                if (info.st_dev, info.st_ino) in roots:
                    return True
    except (OSError, RuntimeError, ValueError):
        return True
    if os.name == "nt":
        target = Path(os.path.normcase(target))
        names = [Path(os.path.normcase(folder)) for folder in names]
    return any(target == folder or target.is_relative_to(folder) for folder in names)


def import_project(root, *, apply=False) -> dict:
    """Move a project onto the shared AI tools without changing what it runs.

    With no shared AI yet, the project's runner settings become shared revision 1. The
    project then selects its enabled runners in their current order. Differences with an
    existing shared revision are reported so nothing changes silently.
    """
    from agent_dev.adapters import cli_auth
    from agent_dev.adapters.project_setup import ProjectSetup

    setup = ProjectSetup(Path(root))
    value = setup.read()
    _, _, profile = setup.current_profile()
    order = [r["provider"] for r in (profile or {}).get("runners", []) if r.get("enabled")]
    order = order or ([value["ai"]["provider"]] if value["ai"]["runners"][value["ai"]["provider"]]["enabled"] else [])
    store = GlobalAi()
    shared = store.read()
    differences = []
    if shared["revision"]:
        tools = shared["values"]["tools"]
        for provider in order:
            own, common = value["ai"]["runners"][provider], tools[provider]
            for field in sorted(set(own) | set(common)):
                if field != "enabled" and own.get(field) != common.get(field):
                    differences.append(
                        {"provider": provider, "field": field, "project": own.get(field), "shared": common.get(field)}
                    )
            if not common["enabled"]:
                differences.append(
                    {"provider": provider, "field": "enabled", "project": True, "shared": False}
                )
        new_shared = None
    else:
        runners = {provider: dict(row) for provider, row in value["ai"]["runners"].items()}
        for provider, row in runners.items():
            # Shared settings run for every project: never a file that lives in this one (D5).
            if provider in CLI_PROVIDERS and _inside_project(row.get("command"), setup):
                differences.append({"provider": provider, "field": "command", "reason": "project_local",
                                    "project": row.get("command"), "shared": PROVIDERS[provider]["command"]})
                row["command"] = PROVIDERS[provider]["command"]
        new_shared = normalize_tools({"tools": runners, "order": order + [p for p in PROVIDERS if p not in order]})
    report = {
        "project": value["project_id"],
        "selected": order,
        "creates_shared": new_shared is not None,
        "shared_revision": shared["revision"],
        "differences": differences,
        "applied": False,
        "trust_required": not workspace_trust.is_trusted(setup.config),
    }
    if not apply:
        return report
    # Copying a cloned folder's tools to every project and probing them runs its settings (T-58).
    workspace_trust.require(setup.config, "공통 AI 도구 전환")
    from agent_dev.adapters.project_roots import protected_root_problem

    # Before the shared settings are written or a CLI is probed (T-30): the project folder, every
    # module folder and the repository Git reports for it, as the save will check them.
    from agent_dev.adapters.project_setup import git_root

    folders = [setup.root]
    for module in value.get("modules", []):
        if isinstance(module, dict):
            path = (setup.root / str(module.get("path", ""))).expanduser().resolve()
            folders.append(path)
            if path.is_dir() and not protected_root_problem(path):
                folders.append(git_root(path))
    for folder in folders:
        problem = protected_root_problem(folder)
        if problem:
            raise DomainError(ErrorCode.INVALID_INPUT, problem)
    if new_shared is not None:
        saved = store.save(new_shared, 0)
        report["shared_revision"] = saved["revision"]
        store.record_auth({p: cli_auth.auth_probe(p, new_shared["tools"][p]["command"]) for p in order if p in CLI_PROVIDERS})
    value["ai_tools"] = {"selected": order}
    result = setup.save(value)
    report.update(applied=True, profile_version=result["settings"]["profile_version"])
    return report


def run(args):
    """`devroster ai show|set FILE|import`."""
    import json

    if args.action == "show":
        return state()
    if args.action == "set":
        values = json.loads(Path(args.source).read_text(encoding="utf-8"))
        return save(values, GlobalAi().read()["revision"] if args.expected_revision is None else args.expected_revision)
    return import_project(Path(args.root).resolve(), apply=args.apply)

