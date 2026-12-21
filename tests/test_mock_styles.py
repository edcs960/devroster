"""T-23 2/2: design-direction themes for Studio mocks (D-25)."""

import re
from importlib.resources import files

import pytest

from agent_dev.domain.studio import MOCK_STYLES, StudioError, validate_mock

ASSETS = files("agent_dev.ui").joinpath("assets")
CSS = ASSETS.joinpath("mock.css").read_text(encoding="utf-8")

# (foreground variable, background variable, minimum WCAG ratio)
PAIRS = [
    ("text", "surface", 4.5), ("text", "card", 4.5), ("muted", "surface", 4.5), ("muted", "card", 4.5),
    ("link", "surface", 4.5), ("link", "card", 4.5), ("on-accent", "accent", 4.5),
    ("secondary-text", "secondary-bg", 4.5), ("strong", "surface", 4.5), ("metric", "card", 4.5),
    ("chip-text", "chip-bg", 4.5), ("muted", "th-bg", 4.5), ("text", "input-bg", 4.5),
    ("placeholder", "input-bg", 4.5), ("list-text", "surface", 4.5), ("list-text", "card", 4.5),
    ("feedback-text", "feedback-bg", 4.5), ("badge-text", "badge-bg", 4.5), ("note-text", "note-bg", 4.5),
    ("focus", "surface", 3), ("select", "surface", 3), ("input-border", "input-bg", 1.2),
]


def block(selector):
    found = re.search(re.escape(selector) + r"\{(.*?)\}", CSS, re.DOTALL)
    assert found, selector
    return dict(re.findall(r"--mock-([a-z-]+):([^;]+)", found.group(1)))


def luminance(value):
    value = value.strip().lstrip("#")
    assert re.fullmatch(r"[0-9a-f]{6}", value), "opaque six-digit colours only: " + value
    channels = [int(value[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(a, b):
    high, low = sorted((luminance(a), luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


@pytest.mark.parametrize("style", MOCK_STYLES)
def test_every_theme_sets_all_colours_and_meets_contrast(style):
    values = block(".mock-canvas.style-" + style)
    for fg, bg, minimum in PAIRS:
        assert fg in values and bg in values, (style, fg, bg)
        ratio = contrast(values[fg], values[bg])
        assert ratio >= minimum, f"{style}: {fg} on {bg} is {ratio:.2f}, needs {minimum}"


def test_defaults_are_the_original_look_and_tones_only_change_the_accent():
    base = block(".mock-canvas")
    original = {"surface": "#fff", "text": "#1c2741", "muted": "#64748b", "border": "#e3e8f2", "accent": "#4f46e5",
                "secondary-text": "#334155", "input-border": "#ccd5e5", "chip-bg": "#f4f5fc", "chip-text": "#475569",
                "th-bg": "#f7f9fc", "focus": "#a5b4fc", "badge-bg": "#4f46e5", "feedback-bg": "#eef2ff",
                "feedback-text": "#4338ca", "metric": "#1e293b", "shadow": "0 5px 20px #1f35551a"}
    for name, value in original.items():
        assert base[name].strip() == value, name
    for tone in ("blue", "green", "neutral"):
        assert list(block(".mock-canvas.tone-" + tone)) == ["accent"]
    # A direction owns the accent: its rules come after the tone rules (same specificity).
    assert CSS.index(".mock-canvas.tone-neutral") < CSS.index(".mock-canvas.style-")


def test_dark_themes_use_dark_controls_and_the_canvas_is_isolated():
    for style in ("dark-glass-clean-layout", "tech-green-dark-mode-modern", "dark-blue-contrasting-clean"):
        assert "color-scheme:dark" in re.search(re.escape(".mock-canvas.style-" + style) + r"\{(.*?)\}", CSS, re.DOTALL).group(1)
    first = re.search(r"\.mock-canvas\{(.*?)\}", CSS, re.DOTALL).group(1)
    for rule in ("letter-spacing:-0.01em", "word-break:keep-all", "overflow-wrap:anywhere", "text-transform:none"):
        assert rule in first
    assert ".hint" not in CSS and "'hint'" not in ASSETS.joinpath("mock_renderer.js").read_text(encoding="utf-8")
    assert "--accent" not in CSS.replace("--mock-accent", "")  # no clash with the app's tokens


def test_renderer_list_matches_the_domain_and_the_catalog():
    from agent_dev.adapters.skill_store import catalog
    from agent_dev.domain.skill_selection import choose_one

    renderer = ASSETS.joinpath("mock_renderer.js").read_text(encoding="utf-8")
    listed = re.search(r"const STYLES = \[(.*?)\];", renderer).group(1)
    assert re.findall(r"'([a-z-]+)'", listed) == list(MOCK_STYLES)
    assert set(choose_one(catalog())) == set(MOCK_STYLES)


def test_validate_mock_accepts_only_known_styles_and_never_null():
    import sys

    sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent))
    from test_studio import mockup, specifications

    spec = specifications()
    assert "style" not in validate_mock(mockup(), spec)
    assert validate_mock(dict(mockup(), style=MOCK_STYLES[3]), spec)["style"] == MOCK_STYLES[3]
    for bad in (None, "", "neon", 3):
        with pytest.raises(StudioError):
            validate_mock(dict(mockup(), style=bad), spec)


# Application ---------------------------------------------------------------------------

import copy
import json
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from test_studio import mockup, seed, studio, wait_done  # noqa: F401

from agent_dev.adapters import studio_generation
from agent_dev.adapters import studio_handoff as sh
from agent_dev.domain.content import digest

DARK = "dark-glass-clean-layout"
PAPER = "light-mode-paper-technical"


def approved(studio):  # noqa: F811
    data = seed(studio)
    pid = data["project"]["id"]
    for screen in ("SCR-list", "SCR-form"):
        data = studio.approve_screen(pid, data["project"]["version"], 1, screen, "확정 메모")
    return pid, data


def test_generation_takes_the_project_direction_never_the_models(studio, tmp_path, monkeypatch):  # noqa: F811
    direction = {"design": {"direction": {"name": DARK, "brief": "x", "tone": "neutral"}}}
    monkeypatch.setattr(studio_generation, "project_guidance", lambda root, kind: direction)
    monkeypatch.setattr(studio_generation, "price_policy", lambda root: None)

    def model(kind, data, *_):
        return dict(mockup(), style="tech-green-dark-mode-modern")  # the model tries to pick a look

    data = seed(studio)
    pid = data["project"]["id"]
    jobs = studio_generation.StudioJobs(studio, model, config_root=tmp_path)
    jobs.start(pid, data["project"]["version"], "mock")
    data = wait_done(studio, pid)
    assert data["mock"]["payload"]["style"] == DARK
    monkeypatch.setattr(studio_generation, "project_guidance", lambda root, kind: {})
    jobs.start(pid, data["project"]["version"], "mock")
    data = wait_done(studio, pid)
    assert "style" not in data["mock"]["payload"]  # no direction: the default look
    # A style changed by hand is replaced by the project direction on the next generation.
    data = studio.mock_style(pid, data["project"]["version"], data["mock"]["revision"], PAPER)
    monkeypatch.setattr(studio_generation, "project_guidance", lambda root, kind: direction)
    jobs.start(pid, data["project"]["version"], "mock")
    data = wait_done(studio, pid)
    assert data["mock"]["payload"]["style"] == DARK
    # A direction DevRoster cannot draw (not one of MOCK_STYLES) gives the default look.
    unknown = {"design": {"direction": {"name": "brand-new-direction", "brief": "x", "tone": "neutral"}}}
    monkeypatch.setattr(studio_generation, "project_guidance", lambda root, kind: unknown)
    jobs.start(pid, data["project"]["version"], "mock")
    data = wait_done(studio, pid)
    assert "style" not in data["mock"]["payload"]
    jobs.close()


@pytest.mark.parametrize(
    "failure",
    [OSError("locked"), sqlite3.OperationalError("database is locked"), KeyError("skills"), None],
)
def test_design_direction_is_only_a_hint(tmp_path, monkeypatch, failure):
    from agent_dev.adapters import project_setup

    class Setup:
        def __init__(self, root):
            pass

        def current_profile(self):
            if failure is not None:
                raise failure
            return None, None, {}

    monkeypatch.setattr(project_setup, "ProjectSetup", Setup)
    assert studio_generation.design_direction(tmp_path) is None


def test_editing_keeps_the_style_and_cannot_change_it(studio):  # noqa: F811
    pid, data = approved(studio)
    data = studio.mock_style(pid, data["project"]["version"], 1, DARK)
    payload = copy.deepcopy(data["mock"]["payload"])
    payload["screens"][0]["title"] = "메모 목록 화면"
    data = studio.save_mock(pid, data["project"]["version"], data["mock"]["revision"], payload)
    assert data["mock"]["payload"]["style"] == DARK
    payload = copy.deepcopy(data["mock"]["payload"])
    payload["style"] = PAPER
    with pytest.raises(StudioError, match="목업 스타일 바꾸기"):
        studio.save_mock(pid, data["project"]["version"], data["mock"]["revision"], payload)
    payload.pop("style")
    with pytest.raises(StudioError, match="목업 스타일 바꾸기"):
        studio.save_mock(pid, data["project"]["version"], data["mock"]["revision"], payload)


def test_style_change_is_a_new_revision_that_keeps_valid_approvals_and_comments(studio):  # noqa: F811
    data = seed(studio)
    pid = data["project"]["id"]
    data = studio.add_comment(pid, data["project"]["version"], 1, "SCR-list", "search", "참고만", "note")
    for screen in ("SCR-list", "SCR-form"):
        data = studio.approve_screen(pid, data["project"]["version"], 1, screen, "확정 메모")
    before = data["mock"]
    data = studio.mock_style(pid, data["project"]["version"], 1, DARK)
    assert data["mock"]["revision"] == 2 and data["mock"]["payload"]["style"] == DARK
    assert {k: v for k, v in data["mock"]["payload"].items() if k != "style"} == before["payload"]
    for approval in data["approvals"]:
        assert approval["note"] == "확정 메모"
        assert approval["digest"] == digest({"mock": data["mock"]["digest"], "spec": data["spec"]["digest"], "screen": approval["screen_id"]})
    assert [c["body"] for c in data["comments"]] == ["참고만"]
    styled = next(e for e in data["events"] if e["kind"] == "mock.styled")
    payload = styled["payload"] if isinstance(styled["payload"], dict) else json.loads(styled["payload"])
    assert payload["style_from"] is None and payload["style_to"] == DARK and payload["restamped"] == ["SCR-list", "SCR-form"]
    conn = sqlite3.connect(studio.store.path)
    conn.row_factory = sqlite3.Row
    assert sh._read_bundle(conn, pid)["mock_payload"]["style"] == DARK  # handoff reads it as approved
    # Back to the default look removes the key (one representation of "default").
    data = studio.mock_style(pid, data["project"]["version"], 2, None)
    assert "style" not in data["mock"]["payload"] and data["mock"]["digest"] == before["digest"]


def test_screens_with_open_change_requests_need_approval_again(studio):  # noqa: F811
    data = seed(studio)
    pid = data["project"]["id"]
    data = studio.approve_screen(pid, data["project"]["version"], 1, "SCR-list", "확정 메모")
    data = studio.add_comment(pid, data["project"]["version"], 1, "SCR-form", "save", "버튼 이름 변경")
    data = studio.mock_style(pid, data["project"]["version"], 1, PAPER)
    assert [a["screen_id"] for a in data["approvals"]] == ["SCR-list"]


@pytest.mark.parametrize("case", ["same", "unknown", "stale", "not-latest", "handed-off"])
def test_style_change_refusals(studio, case):  # noqa: F811
    pid, data = approved(studio)
    version, revision, style, handed = data["project"]["version"], 1, DARK, None
    if case == "same":
        data = studio.mock_style(pid, version, 1, DARK)
        version, revision = data["project"]["version"], 2
    elif case == "unknown":
        style = "neon"
    elif case == "stale":
        version -= 1
    elif case == "not-latest":
        data = studio.mock_style(pid, version, 1, DARK)
        version = data["project"]["version"]
    else:
        handed = lambda: True
    with pytest.raises(StudioError):
        studio.mock_style(pid, version, revision, style, handed)


def test_carry_takes_the_current_direction(studio):  # noqa: F811
    pid, data = approved(studio)
    data = studio.mock_style(pid, data["project"]["version"], 1, DARK)
    payload = copy.deepcopy(data["spec"]["payload"])
    payload["requirements"][0]["title"] = "메모 저장하기"
    data = studio.save_specs(pid, data["project"]["version"], payload)
    data = studio.approve_specs(pid, data["project"]["version"])
    data = studio.carry_mock(pid, data["project"]["version"], PAPER)
    assert data["mock"]["payload"]["style"] == PAPER
    data = studio.save_specs(pid, data["project"]["version"], dict(payload, questions=[]))
    data = studio.approve_specs(pid, data["project"]["version"])
    data = studio.carry_mock(pid, data["project"]["version"], None)
    assert "style" not in data["mock"]["payload"]


def test_wording_edit_keeps_the_style(studio):  # noqa: F811
    pid, data = approved(studio)
    data = studio.mock_style(pid, data["project"]["version"], 1, DARK)
    version = data["project"]["version"]
    items = [{"old": "한눈에", "new": "한 번에"}]
    preview = studio.wording_preview(pid, version, items)
    data = studio.wording_apply(pid, version, items, preview["digest"], True)
    assert data["mock"]["payload"]["style"] == DARK


def test_old_mocks_without_style_keep_their_digest(studio):  # noqa: F811
    pid, data = approved(studio)
    original = data["mock"]["digest"]
    data = studio.save_mock(pid, data["project"]["version"], 1)  # new review version, same payload
    assert data["mock"]["digest"] == original and "style" not in data["mock"]["payload"]


def test_handoff_texts_explain_the_style(studio):  # noqa: F811
    import io
    from zipfile import ZipFile

    pid, data = approved(studio)
    data = studio.mock_style(pid, data["project"]["version"], 1, DARK)
    with ZipFile(io.BytesIO(studio.bundle(pid, True))) as archive:
        handoff = archive.read("development-handoff.md").decode("utf-8")
        mock = json.loads(archive.read("mockup/mock.json").decode("utf-8"))
    assert "검토용 미리보기 모양" in handoff and DARK in handoff
    assert mock["style"] == DARK


# HTTP and browser ----------------------------------------------------------------------

from conftest import browser_timeout
from test_studio import http_studio, request  # noqa: F401


def test_http_mock_style_and_bootstrap_direction(http_studio):  # noqa: F811
    pid, data = approved(http_studio.studio.studio)
    status, body, _ = request(http_studio, "/api/studio/bootstrap")
    boot = json.loads(body)
    assert status == 200 and boot["design_direction"] is None
    headers = {"Content-Type": "application/json", "X-Studio-Token": boot["token"], "Origin": f"http://127.0.0.1:{http_studio.server_port}"}
    payload = {"id": pid, "version": data["project"]["version"], "revision": 1, "style": DARK}
    status, body, _ = request(http_studio, "/api/studio/mock-style", payload, headers)
    assert status == 200, body
    assert json.loads(body)["mock"]["payload"]["style"] == DARK
    status, body, _ = request(http_studio, "/api/studio/mock-style", payload, headers)
    assert status == 409  # stale version


def test_http_mock_style_is_refused_after_a_handoff(http_studio, monkeypatch):  # noqa: F811
    pid, data = approved(http_studio.studio.studio)
    monkeypatch.setattr(sh, "handed_off", lambda root, project: True)
    status, body, _ = request(http_studio, "/api/studio/bootstrap")
    boot = json.loads(body)
    headers = {"Content-Type": "application/json", "X-Studio-Token": boot["token"], "Origin": f"http://127.0.0.1:{http_studio.server_port}"}
    payload = {"id": pid, "version": data["project"]["version"], "revision": 1, "style": DARK}
    status, body, _ = request(http_studio, "/api/studio/mock-style", payload, headers)
    assert status == 409
    status, body, _ = request(http_studio, "/api/studio/project?id=" + pid)
    assert status == 200 and "style" not in json.loads(body)["mock"]["payload"]


def test_mock_style_in_a_real_browser(http_studio):  # noqa: F811
    import os
    import shutil
    import subprocess

    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    pid, _ = approved(http_studio.studio.studio)
    script = str(Path(__file__).with_name("mock_styles_browser.cjs"))
    result = subprocess.run(
        ["node", script, module, executable,
         f"http://127.0.0.1:{http_studio.server_port}", pid, str(ASSETS)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(180), check=False,
    )  # fmt: skip
    assert result.returncode == 0, result.stdout + result.stderr
    # The handoff ZIP preview draws the applied theme on its own (file://, no server).
    import io
    from zipfile import ZipFile

    service = http_studio.studio.studio
    folder = Path(service.store.path).parent / "zip-preview"
    with ZipFile(io.BytesIO(service.bundle(pid, True))) as archive:
        archive.extractall(folder)
    result = subprocess.run(
        ["node", script, module, executable, "zip", str(folder)],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(180), check=False,
    )  # fmt: skip
    assert result.returncode == 0, result.stdout + result.stderr


def test_studio_address_layout_and_handoff_panel_in_a_real_browser(http_studio):  # noqa: F811
    """T-24 U7 (K13·K14·K15)."""
    import os
    import shutil
    import subprocess
    import time

    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    service = http_studio.studio.studio
    first, _ = approved(service)
    second, _ = approved(service)
    script = str(Path(__file__).with_name("studio_address_browser.cjs"))
    run = lambda *mode: subprocess.run(
        ["node", script, module, executable, f"http://127.0.0.1:{http_studio.server_port}", first, second, *mode],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(240), check=False,
    )  # fmt: skip
    result = run()
    assert result.returncode == 0, result.stdout + result.stderr
    revision = service.store.detail(first)["spec"]["revision"]
    with sqlite3.connect(service.store.path) as db:
        db.execute("INSERT INTO reviews VALUES('R1',?,?,'[]','[]',1,0,?)", (first, revision, time.time()))
        db.execute(
            "INSERT INTO findings(id,review_id,project_id,spec_revision,lens,severity,anchor_kind,anchor_id,title,detail,"
            "suggestion,reviewers,agreement,state,created) VALUES('F1','R1',?,?,'scope','high','screen','SCR-list','t','d','s','[]',1,'open',?)",
            (first, revision, time.time()),
        )
    result = run("blocked")
    assert result.returncode == 0, result.stdout + result.stderr


def test_reversible_studio_checks_confirm_with_ctrl_enter_in_a_real_browser(http_studio):  # noqa: F811
    """T-71 (D-09): replacing unsaved brief text is not a dangerous check; leaving unsaved work is."""
    import os
    import shutil
    import subprocess

    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    project, _ = approved(http_studio.studio.studio)
    result = subprocess.run(
        ["node", str(Path(__file__).with_name("studio_confirm_browser.cjs")), module, executable,
         f"http://127.0.0.1:{http_studio.server_port}", project],
        capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(180), check=False,
    )  # fmt: skip
    assert result.returncode == 0, result.stdout + result.stderr


def test_only_the_reversible_studio_checks_are_marked_not_dangerous():
    """The three D-09 checks pass danger:false; every other Studio ask stays dangerous by default."""
    source = (Path(__file__).resolve().parents[1] / "agent_dev" / "ui" / "assets" / "studio.js").read_text(encoding="utf-8")
    assert source.count(",undefined,{danger:false}") == 3  # the ask() calls; other dialogs pass it already
    for confirm in ("'템플릿으로 바꾸기',undefined,{danger:false}", "'파일 내용으로 바꾸기',undefined,{danger:false}",
                    "'다시 생성',undefined,{danger:false}"):  # fmt: skip
        assert confirm in source, confirm
    assert "'변경 버리고 이동','계속 편집'))" in source  # leaving unsaved changes: dangerous
    setup = (Path(__file__).resolve().parents[1] / "agent_dev" / "ui" / "assets" / "setup.js").read_text(encoding="utf-8")
    for confirm in ("'역할 삭제',{danger:false}", "'기본 명령으로 바꾸기',{danger:false}"):  # undone by 되돌리기 before saving
        assert confirm in setup, confirm
