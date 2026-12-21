"""T-23: reviewed MengTo/Skills UI skills (ui-quality) and one design direction (ui-style)."""

import json
import shutil
from pathlib import Path

import pytest
from conftest import browser_timeout
from test_skill_bundles import fixture_catalog, skill_folder, source_repo  # noqa: F401

from agent_dev import defaults
from agent_dev.adapters import skill_cli
from agent_dev.adapters.skill_store import (
    SkillStore,
    catalog,
    check_catalog,
    check_links,
    prompt_skills,
)
from agent_dev.adapters.studio_generation import design_guidance, design_rule, prompt_for
from agent_dev.domain.errors import DomainError
from agent_dev.domain.role_policy import READ_ONLY
from agent_dev.domain.skill_selection import (
    DIRECTION_ROLES,
    apply_limits,
    choose_one,
    chosen_direction,
    repository_skills,
    role_candidates,
    sanitize,
    validate,
)

UPSTREAM = "3cc93458c4949c39a04e938ea7892a1d6d3d40bf"
STYLES = [
    "clean-minimal-beige-light-mode",
    "light-mode-paper-technical",
    "orange-clean-paper-saas",
    "dark-glass-clean-layout",
    "tech-green-dark-mode-modern",
    "dark-blue-contrasting-clean",
]
QUALITY = [
    "no-ai-design-slop",
    "design-first-ui-prompting",
    "audit-ai-design-slop",
    "audit-verify-explain-grade-5",
    "workflow-progress-screenshots",
    "stitched-full-page-capture",
    "animation-systems",
]


def descriptions(data, names):
    """Descriptions as the run would count them once cached (local ones can be read now)."""
    from agent_dev.adapters.skill_store import frontmatter

    result = {}
    for name in names:
        skill = data["skills"][name]
        if data["sources"][skill["source"]].get("local"):
            text = (defaults.DEFAULTS_DIR / skill["path"] / "SKILL.md").read_text(encoding="utf-8")
            result[name] = frontmatter(text).get("description", "")[:600]
        else:
            result[name] = "x" * 360  # longest upstream description of the new pins
    return result


# Catalog ------------------------------------------------------------------------------


def test_new_entries_are_pinned_or_recorded_adapters():
    data = catalog()
    assert data["sources"]["mengto"] == {"repo": "https://github.com/MengTo/Skills.git", "commit": UPSTREAM, "license": "MIT"}
    assert data["bundles"]["ui-style"]["selectable"] is False
    assert list(data["bundles"])[-2:] == ["ui-style", "ui-quality"]  # new skills rank last
    for name in QUALITY + STYLES:
        skill = data["skills"][name]
        if skill["source"] == "mengto":
            assert skill["path"].startswith("agent-skills/") and len(skill["tree_digest"]) == 64
            assert "demo" in skill.get("exclude", []) or name == "no-ai-design-slop"
        else:
            folder = defaults.DEFAULTS_DIR / skill["path"]
            assert skill["adapted_from"]["commit"] == UPSTREAM
            assert {p.name for p in folder.iterdir()} == {"SKILL.md", "ADAPTER.md", "LICENSE"}, name
            assert "Meng To" in (folder / "LICENSE").read_text(encoding="utf-8")
            assert UPSTREAM in (folder / "ADAPTER.md").read_text(encoding="utf-8")
            assert UPSTREAM in (folder / "SKILL.md").read_text(encoding="utf-8")
            check_links(folder)
        assert skill.get("note"), name
    for name in STYLES:
        assert data["skills"][name]["roles"] == [] and data["skills"][name]["bundles"] == ["ui-style"]
        assert data["skills"][name]["studio_tone"] in {"neutral", "green", "blue"}
    assert "ui-quality" in data["skills"]["web-design-guidelines"]["bundles"]


def test_adapters_carry_their_guard_and_no_scripts():
    for name in STYLES:
        text = (defaults.DEFAULTS_DIR / "skill_catalog" / name / "SKILL.md").read_text(encoding="utf-8")
        head = text.split("## Upstream direction (unchanged)")[0]
        for phrase in ("Approved screen design first", "approved_design", "existing tokens", "hero banners",
                       "WebGL", "new fonts, icon sets, libraries", "4.5:1", "prefers-reduced-motion", "do not edit files"):
            assert phrase in head, (name, phrase)
    screenshots = (defaults.DEFAULTS_DIR / "skill_catalog/workflow-progress-screenshots/SKILL.md").read_text(encoding="utf-8")
    assert "화면 캡처 안 함" in screenshots and "Never upload" in screenshots and "SendUserFile" not in screenshots
    audit = (defaults.DEFAULTS_DIR / "skill_catalog/audit-ai-design-slop/SKILL.md").read_text(encoding="utf-8")
    assert "Report only" in audit and "../" not in audit
    animation = (defaults.DEFAULTS_DIR / "skill_catalog/animation-systems/SKILL.md").read_text(encoding="utf-8")
    assert "GSAP" not in animation and "Ask the user" not in animation
    for folder in (defaults.DEFAULTS_DIR / "skill_catalog").iterdir():
        if folder.is_dir():
            assert not [p for p in folder.rglob("*") if p.suffix in {".js", ".mjs", ".py", ".sh"}], folder


def test_catalog_check_refuses_bad_descriptive_keys():
    data = json.loads(json.dumps(catalog()))
    for change in (
        lambda d: d["skills"]["no-ai-design-slop"].update(needs=["ffmpeg"]),
        lambda d: d["skills"]["no-ai-design-slop"].update(note="x" * 201),
        lambda d: d["skills"]["no-ai-design-slop"].update(surprise=1),
        lambda d: d["skills"]["no-ai-design-slop"].update(studio_brief="x"),  # only design directions
        lambda d: d["skills"]["animation-systems"]["adapted_from"].update(path="../x"),
        lambda d: d["skills"]["animation-systems"]["adapted_from"].update(repo="https://example.com/x.git"),
        lambda d: d["skills"]["no-ai-design-slop"].update(adapted_from={"repo": "x", "commit": UPSTREAM, "path": "a"}),
        lambda d: d["skills"][STYLES[0]].update(studio_tone="orange"),
        lambda d: d["bundles"]["ui-style"].update(selectable="no"),
    ):
        broken = json.loads(json.dumps(data))
        change(broken)
        with pytest.raises(DomainError):
            check_catalog(broken)


def test_adapter_files_are_packaged():
    pyproject = (Path(__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    assert '"skill_catalog/*/*.md"' in pyproject and '"skill_catalog/*/LICENSE"' in pyproject


# Selection ----------------------------------------------------------------------------


def test_existing_selections_are_unchanged():
    data = catalog()
    settings = validate(data, {"bundles": ["core", "web-react"]})
    assert role_candidates(data, settings, "developer-frontend") == [
        "test-driven-development", "systematic-debugging", "verification-before-completion",
        "frontend-design", "vercel-react-best-practices", "vercel-composition-patterns",
    ]
    assert role_candidates(data, settings, "qa") == ["verification-before-completion", "web-design-guidelines", "webapp-testing"]
    assert chosen_direction(data, settings) is None
    assert validate(data, {}) == {}


def test_vanilla_js_gets_ui_quality_without_web_react():
    data = catalog()
    settings = validate(data, {"bundles": ["core", "ui-quality"]})
    assert role_candidates(data, settings, "ux-ui") == [
        "web-design-guidelines", "design-first-ui-prompting", "audit-ai-design-slop", "modern-web-guidance",
    ]
    assert "frontend-design" not in repository_skills(data, settings, None)
    assert role_candidates(data, settings, "tech-writer") == ["doc-coauthoring"]


def test_one_design_direction_is_chosen_through_role_extras():
    data = catalog()
    roles = {role: [STYLES[3]] for role in DIRECTION_ROLES}
    settings = validate(data, {"bundles": ["core", "ui-quality"], "roles": dict(roles, planner=[])})
    assert "planner" not in settings["roles"]  # empty lists are not stored
    assert chosen_direction(data, settings) == STYLES[3]
    assert STYLES[3] in role_candidates(data, settings, "designer")
    assert STYLES[3] not in role_candidates(data, settings, "qa")
    assert STYLES[3] in repository_skills(data, settings, None)
    with pytest.raises(DomainError, match="묶음째"):
        validate(data, {"bundles": ["ui-style"]})
    with pytest.raises(DomainError, match="묶음째"):
        validate(data, {"repositories": {"web": {"bundles": ["ui-style"]}}}, modules={"web"})
    with pytest.raises(DomainError, match="하나만"):
        validate(data, {"roles": {"designer": [STYLES[0]], "ux-ui": [STYLES[1]]}})
    with pytest.raises(DomainError, match="제외 목록"):
        validate(data, {"roles": {"designer": [STYLES[0]]}, "exclude": [STYLES[0]]})
    assert set(choose_one(data)) == set(STYLES)


def test_saved_profiles_with_two_directions_keep_the_first():
    data = catalog()
    settings, warnings = sanitize(data, {"bundles": ["ui-style", "core"], "roles": {"designer": [STYLES[4], STYLES[1]]}})
    assert settings["bundles"] == ["core"] and settings["roles"] == {"designer": [STYLES[1]]}
    assert any("design direction" in w for w in warnings)
    settings, warnings = sanitize(data, {"roles": {"designer": ["gone-style"]}})
    assert chosen_direction(data, settings) is None and warnings


def test_limits_keep_required_skills_and_report_what_is_left_out():
    data = catalog()
    roles = {role: [STYLES[0]] for role in DIRECTION_ROLES}
    settings = validate(data, {"bundles": ["core", "web-react", "ui-quality"], "roles": roles})
    names = role_candidates(data, settings, "developer-frontend")
    kept, warnings = apply_limits("developer-frontend", names, descriptions(data, names))
    # T-29 (D-27): 12 entries per node; the 4,000-character description budget still holds.
    assert len(names) == 11 and kept == names and warnings == []
    assert names[:6] == [n for n in names if "ui-quality" not in data["skills"][n]["bundles"]][:6]
    assert names[6] == STYLES[0]  # the chosen direction outranks the other ui-quality skills
    assert names[-1] == "modern-web-guidance"  # the newest skill ranks last
    # A stack at the description budget keeps its own skills and the direction; the ui-quality
    # skills are left out, with a warning each.
    expo = validate(data, {"bundles": ["core", "mobile-expo", "ui-quality"], "roles": roles})
    names = role_candidates(data, expo, "developer-frontend")
    kept, warnings = apply_limits("developer-frontend", names, descriptions(data, names))
    assert len(kept) == 11 and STYLES[0] in kept and "modern-web-guidance" not in kept
    assert "developer-frontend: skill modern-web-guidance omitted by the per-node limit." in warnings
    assert all(data["skills"][n]["bundles"][0] in {"core", "mobile-expo", "ui-style"} for n in kept)
    for role in ("ux-ui", "designer", "qa", "reviewer"):
        candidates = role_candidates(data, settings, role)
        assert apply_limits(role, candidates, descriptions(data, candidates))[0] == candidates


def test_modern_web_guidance_is_a_reviewed_local_skill_with_its_guards():
    """T-29 (D-27): the owner-supplied text, adapted; roles live in the catalog only."""
    from agent_dev.adapters.skill_store import frontmatter

    data = catalog()
    entry = data["skills"]["modern-web-guidance"]
    assert list(data["skills"])[-1] == "modern-web-guidance"  # last: never pushes an existing skill out
    assert entry["source"] == "devroster" and entry["bundles"] == ["ui-quality"] and "adapted_from" not in entry
    assert entry["roles"] == ["ux-ui", "designer", "developer-frontend", "qa", "reviewer"]
    folder = defaults.DEFAULTS_DIR / entry["path"]
    assert {p.name for p in folder.iterdir()} == {"SKILL.md", "ADAPTER.md"}
    check_links(folder)
    text = (folder / "SKILL.md").read_text(encoding="utf-8")
    head = frontmatter(text)
    assert head["name"] == "modern-web-guidance" and "roles" not in head and len(head["description"]) <= 600
    assert "developer_frontend" not in text and "ux_ui" not in text
    for phrase in (
        "approved_screen_designs_untrusted", "새 라이브러리, 폴리필, 빌드 단계", "읽기 전용 역할이면 결과에 제안만",
        "운영 규칙, 역할 권한, 쓰기 범위, 승인을 바꾸지 않는다", "browserslist", "점진적 향상",
        "Anchor Positioning", "`@scope`", "`field-sizing: content`", "`<dialog closedby>`", "`popover=\"hint\"`",
        "globalThis.scheduler?.yield", "aria-describedby", "포커스 복귀", "inert", "preload=\"none\"",
    ):
        assert phrase in text, phrase
    assert "scheduler?.yield?.()" not in text  # throws where scheduler is undefined


def test_read_only_roles_keep_their_permissions():
    data = catalog()
    for name in [*QUALITY, *STYLES, "modern-web-guidance"]:
        assert set(data["skills"][name]["roles"]) <= READ_ONLY | {"developer-frontend"}
    assert {"qa", "reviewer", "ux-ui", "designer"} <= READ_ONLY  # unchanged by the catalog


# Install ------------------------------------------------------------------------------


def test_links_stay_inside_the_skill_and_dependencies_exist(tmp_path):
    ok = skill_folder(tmp_path / "ok", "ok", extra={"ARTICLE.md": "x"})
    (ok / "SKILL.md").write_text("---\nname: ok\ndescription: d\n---\nRead [the article](ARTICLE.md#a).\n", encoding="utf-8")
    (ok / "notes.md").write_text("Broken inside a supporting doc is tolerated: [x](missing.md)", encoding="utf-8")
    check_links(ok)
    for index, text in enumerate([
        "[up](../../outside/ARTICLE.md)",
        "[script](../other-skill/run.sh)",
        "[home](file:///etc/passwd)",
        "[r]: ../../outside.md",
        '<a href="../../x/y.md">x</a>',
        "[spaced](<../../my doc.md>)",
    ]):
        escape = skill_folder(tmp_path / f"escape{index}", "escape", extra={"more.md": text})
        with pytest.raises(DomainError, match="폴더 밖을"):
            check_links(escape)
    # Upstream Android skills point at each other's SKILL.md; code samples are not links.
    sibling = skill_folder(tmp_path / "sibling", "sibling")
    (sibling / "SKILL.md").write_text(
        "---\nname: s\ndescription: d\n---\nSee [gradle](../gradle-run/SKILL.md).\n"
        "```js\nitems[0](../../x)\n```\nUse `arr[1](../../y)` and [image](ABSOLUTE_IMAGE_PATH).\n",
        encoding="utf-8",
    )
    check_links(sibling)
    encoded = skill_folder(tmp_path / "encoded", "encoded", extra={"My Doc.md": "x"})
    (encoded / "SKILL.md").write_text("---\nname: e\ndescription: d\n---\n[a](My%20Doc.md) [b](<My Doc.md>)\n", encoding="utf-8")
    check_links(encoded)
    absolute = skill_folder(tmp_path / "absolute", "absolute")
    (absolute / "SKILL.md").write_text("---\nname: a\ndescription: d\n---\n[x](/etc/passwd)\n", encoding="utf-8")
    with pytest.raises(DomainError, match="폴더 밖을"):
        check_links(absolute)
    missing = skill_folder(tmp_path / "missing", "missing")
    (missing / "SKILL.md").write_text("---\nname: m\ndescription: d\n---\nSee [article](ARTICLE.md).\n", encoding="utf-8")
    with pytest.raises(DomainError, match="없는 파일"):
        check_links(missing)
    excluded = skill_folder(tmp_path / "excluded", "excluded", extra={"demo/a.md": "x"})
    (excluded / "SKILL.md").write_text("---\nname: e\ndescription: d\n---\n[demo](demo/a.md)\n", encoding="utf-8")
    with pytest.raises(DomainError, match="없는 파일"):
        check_links(excluded, ("demo",))
    check_links(skill_folder(tmp_path / "web", "web", extra={"r.md": "[x](https://example.com) [y](mailto:a@b)"}))


def test_install_reports_cache_fetch_local_network_and_integrity(tmp_path, source_repo):  # noqa: F811
    repo, commit = source_repo
    data = fixture_catalog(repo, commit)
    data["sources"]["devroster"] = {"local": True, "license": "bundled"}
    data["skills"]["design-first-ui-prompting"] = {"source": "devroster", "bundles": ["core"], "roles": [],
                                                   "path": "skill_catalog/design-first-ui-prompting"}
    store = SkillStore(tmp_path / "cache", data)
    first = store.ensure(["alpha", "design-first-ui-prompting"])
    assert first["origin"] == {"alpha": "fetched", "design-first-ui-prompting": "local"} and not first["failed"]
    shutil.rmtree(repo)  # offline from now on: the verified cache is reused
    again = store.ensure(["alpha", "design-first-ui-prompting"])
    assert again["origin"] == {"alpha": "cache", "design-first-ui-prompting": "cache"}
    beta = store.ensure(["beta"])  # never cached and the source is gone
    assert beta["codes"] == {"beta": "CAPABILITY_UNAVAILABLE"} and "git" in beta["failed"]["beta"]
    # A fetch that failed for another reason is no missing pin, and git's own words stay out (T-107).
    assert beta["kinds"] == {} and "fatal" not in beta["failed"]["beta"] and str(repo) not in beta["failed"]["beta"]
    data["skills"]["alpha"]["tree_digest"] = "0" * 64
    gone = SkillStore(tmp_path / "cache", data).ensure(["alpha"])
    assert gone["codes"] == {"alpha": "CAPABILITY_UNAVAILABLE"}  # no cache for that digest, no source


def test_install_names_integrity_and_missing_pins(tmp_path, source_repo):  # noqa: F811
    repo, commit = source_repo
    data = fixture_catalog(repo, commit)
    data["skills"]["alpha"]["tree_digest"] = "0" * 64  # source present, content differs
    result = SkillStore(tmp_path / "cache", data).ensure(["alpha", "beta"])
    assert result["codes"] == {"alpha": "POLICY_VIOLATION"} and "고정한 해시와 다릅니다" in result["failed"]["alpha"]
    assert result["origin"] == {"beta": "fetched"}
    data = fixture_catalog(repo, "1" * 40)  # the source no longer has the pinned commit
    missing = SkillStore(tmp_path / "other", data).ensure(["alpha"])
    assert missing["codes"] == {"alpha": "POLICY_VIOLATION"} and missing["kinds"] == {"alpha": "pin_missing"}
    assert "고정한 커밋이 원본 저장소에 없습니다" in missing["failed"]["alpha"]
    assert "not our ref" not in missing["failed"]["alpha"]  # told apart by git's words, never shown


def test_git_that_cannot_run_is_neither_a_missing_pin_nor_its_words(tmp_path, source_repo, monkeypatch):  # noqa: F811
    from agent_dev.adapters import skill_store

    repo, commit = source_repo

    def unavailable(*args, **kwargs):
        raise FileNotFoundError(2, "No such file or directory", "git")

    monkeypatch.setattr(skill_store.subprocess, "run", unavailable)
    result = SkillStore(tmp_path / "cache", fixture_catalog(repo, commit)).ensure(["alpha"])
    assert result["codes"] == {"alpha": "CAPABILITY_UNAVAILABLE"} and result["kinds"] == {}
    assert "git을 실행하지 못했습니다" in result["failed"]["alpha"] and "No such file" not in result["failed"]["alpha"]


def test_install_refuses_a_skill_whose_links_escape(tmp_path, source_repo):  # noqa: F811
    repo, commit = source_repo
    (repo / "skills" / "alpha" / "SKILL.md").write_text("---\nname: alpha\ndescription: d\n---\n[x](../../outside.md)\n", encoding="utf-8")
    import subprocess

    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qam", "link"], cwd=repo, check=True)
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True, encoding="utf-8").strip()
    data = fixture_catalog(repo, commit)
    result = SkillStore(tmp_path / "cache", data).ensure(["alpha"])
    assert result["codes"] == {"alpha": "POLICY_VIOLATION"} and "폴더 밖을" in result["failed"]["alpha"]
    assert not (tmp_path / "cache" / data["skills"]["alpha"]["tree_digest"] / "alpha").exists()


def test_bundled_local_skills_install_into_a_repository_beside_user_skills(tmp_path):
    data = catalog()
    names = ["design-first-ui-prompting", "audit-ai-design-slop", STYLES[0]]
    target = tmp_path / "repo"
    (target / ".agents" / "skills" / "my-own").mkdir(parents=True)
    (target / ".agents" / "skills" / "my-own" / "SKILL.md").write_text("mine", encoding="utf-8")
    report = SkillStore(tmp_path / "cache", data).sync_repository(target, names, links=False)
    assert sorted(report["installed"]) == sorted(names) and set(report["origin"].values()) == {"local"}
    assert (target / ".agents/skills/audit-ai-design-slop/ADAPTER.md").is_file()
    assert (target / ".agents/skills/my-own/SKILL.md").read_text(encoding="utf-8") == "mine"
    report = SkillStore(tmp_path / "cache", data).sync_repository(target, names[:1], links=False)
    assert sorted(report["removed"]) == sorted(names[1:]) and (target / ".agents/skills/my-own").is_dir()


def test_prompts_carry_name_description_and_path_only(tmp_path):
    data = catalog()
    store = SkillStore(tmp_path / "cache", data)
    path = store.ensure([STYLES[1]])["ready"][STYLES[1]]
    resolved = {"approved_skills": {"items": {STYLES[1]: {"path": str(path), "description": store.description(STYLES[1]),
                                                          "tree_digest": store.expected_digest(STYLES[1])}},
                                    "nodes": {"designer": [STYLES[1]]}}}
    items = prompt_skills(resolved, "designer")
    assert items and set(items[0]) <= {"name", "description", "path", "rule"}
    assert "Upstream direction" not in json.dumps(items)


# Setup --------------------------------------------------------------------------------


def test_listing_shows_origin_notes_and_hides_the_direction_bundle_from_selection():
    listing = skill_cli.listing()
    assert listing["bundles"]["ui-style"]["selectable"] is False and listing["bundles"]["core"]["selectable"] is True
    assert listing["skills"]["no-ai-design-slop"]["origin"] == "pinned"
    assert listing["skills"]["audit-ai-design-slop"]["origin"] == "adapter"
    assert listing["skills"]["dev-pipeline"]["origin"] == "devroster"
    assert listing["skills"]["workflow-progress-screenshots"]["needs"] == ["browser"]
    assert "읽기 전용" in listing["skills"]["workflow-progress-screenshots"]["note"]


# Studio -------------------------------------------------------------------------------


def test_studio_guidance_is_empty_without_a_choice_and_prompts_stay_the_same():
    assert design_guidance({}) == {} and design_guidance({"skills": {"bundles": ["core", "web-react"]}}) == {}
    data = {"title": "t", "brief": "b", "spec": {}, "documents_to_write": ["사용자인터페이스설계서"]}
    base = prompt_for("spec_documents", data)
    assert prompt_for("spec_documents", dict(data, project_guidance={"language": "Korean"})) == prompt_for(
        "spec_documents", dict(data, project_guidance={"language": "Korean", "design": {}})
    )
    assert "VISUAL DIRECTION" not in base and "UI QUALITY" not in base


def test_studio_guidance_follows_the_choice_and_never_poses_as_project_rules():
    profile = {"skills": {"bundles": ["core", "ui-quality"], "roles": {"designer": [STYLES[4]]}}}
    design = design_guidance(profile)
    assert design["ui_quality"] is True and design["direction"]["name"] == STYLES[4]
    assert design["direction"]["tone"] == "green" and "emerald" in design["direction"]["brief"]
    data = {"title": "t", "brief": "b", "spec": {}, "project_guidance": {"design": design}}
    ui = prompt_for("spec_documents", dict(data, documents_to_write=["사용자인터페이스설계서"]))
    assert "UI QUALITY" in ui and "VISUAL DIRECTION" in ui and "시각 방향" in ui
    assert "PROJECT RULES" not in ui and "Do not use tools" in ui
    assert ui.index("VISUAL DIRECTION") > ui.index("THIS CALL")  # after the shared prompt prefix
    other = prompt_for("spec_documents", dict(data, documents_to_write=["권한정의서"]))
    assert "VISUAL DIRECTION" not in other and "UI QUALITY" not in other
    mock = prompt_for("mock", dict(data, spec={"requirements": [], "screens": []}))
    assert 'Use tone "green"' in mock and "draws the direction's look itself" in mock and "예시" in mock
    assert "references" not in design_rule(design, "mock").lower()
    attached = dict(design, references_attached=True)
    assert "they come first" in design_rule(attached, "mock")
    requirements = prompt_for("spec_requirements", data)
    assert "VISUAL DIRECTION" not in requirements and "UI QUALITY" not in requirements


def test_setup_screen_in_a_real_browser(tmp_path, monkeypatch):
    import os
    import subprocess
    import threading

    from test_skill_bundles import git

    from agent_dev.adapters.project_setup import ProjectSetup
    from agent_dev.adapters.skill_store import SkillStore as Store
    from agent_dev.ui.studio_server import make_server

    module = os.environ.get("AGENT_DEV_TEST_PLAYWRIGHT_MODULE")
    executable = os.environ.get("AGENT_DEV_TEST_BROWSER_EXECUTABLE")
    if not module or not executable or not shutil.which("node"):
        pytest.skip("Opt in to installed Playwright/browser; no installation.")
    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "home"))

    def offline(self, repo, commit):
        raise DomainError(__import__("agent_dev.domain.errors", fromlist=["ErrorCode"]).ErrorCode.CAPABILITY_UNAVAILABLE,
                          "git fetch failed: could not resolve host")

    monkeypatch.setattr(Store, "_checkout", offline)  # no network in tests
    project = tmp_path / "project"
    (project / "web").mkdir(parents=True)
    (project / "web" / "index.html").write_text("<!doctype html><title>x</title>", encoding="utf-8")
    git("init", "-q", cwd=project)
    git("add", ".", cwd=project)
    git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init", cwd=project)
    setup = ProjectSetup(project)
    value = setup.read()
    value["create_directories"] = True
    value["modules"] = [dict(value["modules"][0], id="web", path="web", allowed_paths=["web"])]
    value["verification"] = [dict(value["verification"][0], repository="web", module="web")]
    roles = {role: [STYLES[3]] for role in DIRECTION_ROLES}
    value["skills"] = {"bundles": ["ui-quality"], "roles": dict(roles, qa=["webapp-testing"])}
    setup.save(value)
    server = make_server(project, 0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        result = subprocess.run(
            ["node", str(Path(__file__).with_name("ui_skills_browser.cjs")), module, executable,
             f"http://127.0.0.1:{server.server_port}", os.environ.get("AGENT_DEV_TEST_SCREENSHOTS", "")],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=browser_timeout(180), check=False,
        )  # fmt: skip
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
    assert result.returncode == 0, result.stdout + result.stderr
    installed = project / ".agents" / "skills"
    assert (installed / "audit-ai-design-slop" / "ADAPTER.md").is_file()
    assert not (installed / "no-ai-design-slop").exists()


def test_product_flow_select_save_sync_and_role_context(tmp_path, monkeypatch):
    """Evidence for the product path (no AI call): settings -> install -> approved skills -> the
    skill entries a role node's prompt receives. Pinned upstream skills are offline here."""
    from test_skill_bundles import git

    from agent_dev.adapters import skill_store
    from agent_dev.adapters.project_setup import ProjectSetup
    from agent_dev.adapters.workflow_runtime import approved_skills
    from agent_dev.domain.errors import ErrorCode

    monkeypatch.setenv("DEVROSTER_HOME", str(tmp_path / "home"))

    def offline(self, repo, commit):
        raise DomainError(ErrorCode.CAPABILITY_UNAVAILABLE, "git fetch failed: offline")

    monkeypatch.setattr(skill_store.SkillStore, "_checkout", offline)
    project = tmp_path / "project"
    (project / "web").mkdir(parents=True)
    (project / "web" / "app.js").write_text("console.log(1)", encoding="utf-8")
    git("init", "-q", cwd=project)
    git("add", ".", cwd=project)
    git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init", cwd=project)
    setup = ProjectSetup(project)
    value = setup.read()
    value["create_directories"] = True
    value["modules"] = [dict(value["modules"][0], id="web", path="web", allowed_paths=["web"])]
    value["verification"] = [dict(value["verification"][0], repository="web", module="web")]
    value["skills"] = {"repositories": {"web": {"bundles": ["ui-quality"]}},
                      "roles": {role: [STYLES[2]] for role in DIRECTION_ROLES}}
    setup.save(value)
    profile = setup.current_profile()[2]
    report = skill_cli.sync(project)["repositories"]["web"]
    assert STYLES[2] in report["installed"] and report["origin"][STYLES[2]] == "local"
    assert report["codes"] == {"no-ai-design-slop": "CAPABILITY_UNAVAILABLE", "audit-verify-explain-grade-5": "CAPABILITY_UNAVAILABLE"}
    status = skill_cli.status(project)["repositories"]["web"]
    assert status["skills"][STYLES[2]] == "installed" and status["limits"] == {}
    resolved = dict(profile, workflow_graph={"nodes": [
        {"id": "design", "kind": "role", "role_id": "designer", "module": "web"},
        {"id": "front", "kind": "role", "role_id": "developer-frontend", "module": "web"},
        {"id": "check", "kind": "role", "role_id": "qa", "module": "web"},
    ]})
    bundle = approved_skills(resolved)
    assert bundle["nodes"]["design"] == [
        "web-design-guidelines", STYLES[2], "design-first-ui-prompting", "animation-systems", "modern-web-guidance",
    ]
    assert bundle["nodes"]["front"] == [STYLES[2], "workflow-progress-screenshots", "animation-systems", "modern-web-guidance"]
    assert bundle["nodes"]["check"] == [
        "web-design-guidelines", "audit-ai-design-slop", "workflow-progress-screenshots", "modern-web-guidance",
    ]
    assert (project / ".agents" / "skills" / "stitched-full-page-capture").is_dir()  # interactive use only
    assert any("no-ai-design-slop is not synced" in w for w in bundle["warnings"])
    resolved["approved_skills"] = bundle
    context = prompt_skills(resolved, "design")
    style = next(item for item in context if item["name"] == STYLES[2])
    assert Path(style["path"]).is_dir() and "orange" in style["description"]
    assert "Approved screen design first" in (Path(style["path"]) / "SKILL.md").read_text(encoding="utf-8")
