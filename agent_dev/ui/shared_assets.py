"""Exact, workspace-independent allowlists of the product's screens, scripts and styles."""

import base64
import hashlib
import re
from importlib.resources import files

SHARED_CSS = ("ui-tokens.css", "ui-base.css", "ui-components.css")
_SHARED_PATHS = frozenset("/" + name for name in SHARED_CSS)


def shared_asset_name(path: str) -> str | None:
    return path[1:] if path in _SHARED_PATHS else None


def _launch_script() -> str:
    """T-182 D37 ①: the start script's path carries its content hash, so no cache an older listener
    left on this origin can answer it; any other ``/launch-*.js`` is not served."""
    data = files("agent_dev.ui").joinpath("assets", "launch.js").read_bytes()
    return "/launch-" + hashlib.sha256(data).hexdigest()[:16] + ".js"


LAUNCH_SCRIPT = _launch_script()
NAVIGATION_ASSETS = {
    "/session.js": ("session.js", "text/javascript"),
    LAUNCH_SCRIPT: ("launch.js", "text/javascript"),
    "/journey.css": ("journey.css", "text/css"),
    "/navigation.css": ("navigation.css", "text/css"),
    "/navigation.js": ("navigation.js", "text/javascript"),
    "/ui-progress.js": ("ui-progress.js", "text/javascript"),
    "/ui-feedback.js": ("ui-feedback.js", "text/javascript"),
    "/step-approval.js": ("step-approval.js", "text/javascript"),
    "/blocked-report.js": ("blocked-report.js", "text/javascript"),
    "/ready-run.js": ("ready-run.js", "text/javascript"),
    "/PretendardStdVariable.woff2": ("PretendardStdVariable.woff2", "font/woff2"),
    "/branding.js": ("branding.js", "text/javascript"),
    "/brand-mark.svg": ("brand-mark.svg", "image/svg+xml"),
}

# T-182 D22: the one list of what the screen servers answer outside /api/ (the app, the standalone
# setup, Studio and dashboard servers serve parts of it; together, all of it). PR④'s session check
# lets these through; a test keeps every server's own tables equal to these.
SCREENS = (
    "agent", "ai", "changes", "deliverables", "home", "integrations", "messengers", "references",
    "review", "settings", "setup", "source", "studio", "traceability", "usage", "wiki", "workflows",
)  # fmt: skip
PAGE_PATHS = frozenset(
    {"/", "/favicon.ico", "/dashboard", "/dashboard/", *("/" + n for n in SCREENS), *("/" + n + "/" for n in SCREENS)}
)  # fmt: skip
ASSET_PATHS = {
    **{"/" + name: name for name in SHARED_CSS},
    **{path: name for path, (name, _) in NAVIGATION_ASSETS.items()},
    **{"/" + name: name for name in (
        "agent.css", "agent.js", "ai.js", "changes.css", "changes.js", "dashboard.css", "dashboard.js",
        "deliverables.css", "deliverables.js", "home.js", "integrations.css", "integrations.js",
        "messengers.css", "messengers.js", "mock.css", "mock_renderer.js", "references.css",
        "references.js", "review.css", "review.js", "settings.js", "setup.css", "setup.js",
        "source.css", "source.js", "studio.css", "studio.js", "traceability.js", "usage.css",
        "usage.js", "wiki.css", "wiki.js", "workflows.css", "workflows.js",
    )},
}  # fmt: skip
_SCRIPT = re.compile(rb'<script src="(/[A-Za-z0-9_.-]+\.js)"')


def with_integrity(page: bytes) -> bytes:
    """T-182 D37: each same-origin screen script carries the SHA-256 of the bytes served for it, so
    a script that is not the one this version ships never runs. A script outside ASSET_PATHS
    gets none (a test keeps every screen's scripts in it)."""
    assets = files("agent_dev.ui").joinpath("assets")

    def pin(match):
        name = ASSET_PATHS.get(match.group(1).decode("ascii"))
        if name is None:
            return match.group(0)
        digest = base64.b64encode(hashlib.sha256(assets.joinpath(name).read_bytes()).digest())
        return match.group(0) + b' integrity="sha256-' + digest + b'"'

    return _SCRIPT.sub(pin, page)
