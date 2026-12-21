"""Repository settings the setup screen does not show survive its save (T-161 PR-2).

The screen builds each repository binding again from its modules (path, allowed paths, base ref).
Settings written only in the profile JSON (the remote, the default branch, the required CI checks,
the GitHub repository, whether publishing is required) would otherwise be dropped on every save:
a GitHub completion then never passes. They are carried over from the saved binding of the same
repository, matched by its resolved folder, never by its name (a module renamed keeps them, a
binding pointed at another repository does not inherit them). A relative path is read from the
project root, as the runtime reads it. Saved bindings of one folder that disagree on these settings
stop the save rather than letting their order pick one; a saved path that cannot be resolved is
not a candidate. To clear one of them, delete it from the profile JSON.
"""

from __future__ import annotations

import os

from agent_dev.domain.errors import DomainError, ErrorCode

HIDDEN = ("remote", "default_branch", "required_ci_checks", "github_repository", "publish_required")

CONFLICT = (
    "같은 폴더({folder})를 가리키는 저장소 설정들의 remote·default_branch·required_ci_checks·"
    "github_repository·publish_required 값이 서로 달라 저장하지 않았습니다. "
    "프로필 JSON에서 값을 하나로 맞춰 주세요."
)


def _folder(binding, root) -> str | None:
    path = binding.get("path") if isinstance(binding, dict) else None
    if not isinstance(path, str) or not path:
        return None
    try:
        return os.path.normcase(os.path.realpath(os.path.join(os.fspath(root), path)))
    except (OSError, ValueError):  # a NUL byte, a path the system refuses: never matched
        return None


def keep_hidden(old_profile, repositories, root) -> None:
    """Copy into each new binding the hidden keys of the saved bindings of the same folder."""
    old = old_profile.get("repositories") if isinstance(old_profile, dict) else None
    if not isinstance(old, dict):
        return
    saved: dict[str, list[dict]] = {}
    for binding in old.values():
        folder = _folder(binding, root)
        if folder is not None:
            saved.setdefault(folder, []).append(
                {key: binding[key] for key in HIDDEN if key in binding}
            )
    for binding in repositories.values():
        folder = _folder(binding, root)
        found = saved.get(folder) if folder is not None else None
        if not found:
            continue
        if any(other != found[0] for other in found[1:]):
            raise DomainError(ErrorCode.INVALID_INPUT, CONFLICT.format(folder=binding["path"]))
        binding.update(found[0])
