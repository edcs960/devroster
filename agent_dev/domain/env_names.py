"""Environment variable name comparison shared by the Gemini login judgment and the Gemini run
environment (T-58, D12).

Windows compares environment variable names without case (Node's ``process.env`` too), POSIX
compares them exactly; a Python ``dict`` always compares exactly. The judgment
(adapters.gemini_login), the run environment (runners.gemini_env) and the credential masking of
the app home ``.env`` all use these functions so the same input gives the same answer everywhere.
Callers pass ``windows`` (normally ``os.name == "nt"``) so the functions stay pure.
"""

from __future__ import annotations

from collections.abc import Mapping


def fold(name: str, *, windows: bool) -> str:
    """The form two names are compared in: upper case on Windows, unchanged elsewhere."""
    return name.upper() if windows else name


def fill_missing(base: Mapping[str, str], extra: Mapping[str, str], *, windows: bool) -> dict[str, str]:
    """A new dict: ``base`` plus each name of ``extra`` (in order, spelled as in ``extra``) that
    ``base`` and the earlier names of ``extra`` do not already have. ``base`` is not changed.

    This is how Gemini loads a ``.env``: a name already in the environment, even empty, stays."""
    merged = dict(base)
    present = {fold(name, windows=windows) for name in merged}
    for name, value in extra.items():
        key = fold(name, windows=windows)
        if key not in present:
            present.add(key)
            merged[name] = value
    return merged


def lookup(values: Mapping[str, str], name: str, *, windows: bool) -> str | None:
    """The value of ``name``, or None. On Windows the first spelling in order that matches
    without case, which is the one a ``.env`` load keeps."""
    if not windows:
        return values.get(name)
    return next(iter(matching(values, name, windows=True)), None)


def matching(values: Mapping[str, str], name: str, *, windows: bool) -> list[str]:
    """Every value whose name compares equal to ``name``, in order (several only on Windows)."""
    wanted = fold(name, windows=windows)
    return [value for candidate, value in values.items() if fold(candidate, windows=windows) == wanted]
