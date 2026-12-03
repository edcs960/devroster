import importlib.util
from pathlib import Path

import pytest

from agent_dev import defaults

RULE_DIRS = ("roles", "phases", "skills", "prompts")


def bundled_rule_files():
    yield defaults.DEFAULTS_DIR / "AGENTS.md"
    for name in RULE_DIRS:
        yield from sorted((defaults.DEFAULTS_DIR / name).rglob("*.md"))




def test_designer_is_canonical_and_design_is_not_bundled():
    assert not (defaults.DEFAULTS_DIR / "roles/design.md").exists()
    assert defaults.role_path("agent/design.md") == defaults.role_path("agent/designer.md")


def test_bundled_rules_do_not_hardcode_project_documents():
    for path in bundled_rule_files():
        text = path.read_text(encoding="utf-8")
        assert "deliverables/" not in text, path
        assert ".vscode/mcp.json" not in text, path
        assert "agent-dev-fmea/" not in text, path






def test_operating_rules_bundle_every_global_rule():
    text = defaults.operating_rules()
    for label, relative in defaults.GLOBAL_RULE_FILES:
        assert f"# `{label}`" in text
        assert (defaults.DEFAULTS_DIR / relative).read_text(encoding="utf-8")[:200] in text


def test_profiles_and_templates_fall_back_to_bundled_defaults(tmp_path):
    local = tmp_path / "config/templates/fmea"
    assert defaults.workspace_or_default(tmp_path, "config/templates/fmea", defaults.DEFAULTS_DIR) == (
        defaults.DEFAULTS_DIR / "config/templates/fmea"
    )
    local.mkdir(parents=True)
    assert defaults.workspace_or_default(tmp_path, "config/templates/fmea", defaults.DEFAULTS_DIR) == local


def _sync_module():
    path = Path(__file__).resolve().parents[1] / "scripts/sync_defaults.py"
    spec = importlib.util.spec_from_file_location("sync_defaults", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_sync_writes_root_copies_and_reports_no_drift(tmp_path):
    sync = _sync_module()
    assert sync.main(["--root", str(tmp_path), "--check"]) == 1
    assert sync.main(["--root", str(tmp_path)]) == 0
    assert sync.main(["--root", str(tmp_path), "--check"]) == 0
    assert (tmp_path / "agent/designer.md").is_file()
    assert (tmp_path / ".agents/skills/dev-pipeline/references/handoff-checkpoint.md").is_file()


def test_development_root_copies_match_bundled_rules():
    sync = _sync_module()
    if not (sync.DEFAULT_ROOT / "AGENTS.md").is_file():
        pytest.skip("not running inside the development repository layout")
    assert sync.drift(sync.DEFAULT_ROOT) == []


def test_claude_md_delegates_to_agents_md():
    assert (defaults.DEFAULTS_DIR / "CLAUDE.md").read_text(encoding="utf-8").strip() == "@AGENTS.md"




def test_operating_rules_are_the_core_rules_only():
    """T-68: the shared rules carry business rules and intent; procedures are role skills."""
    rules = defaults.operating_rules()
    assert rules == "# `AGENTS.md`\n\n" + (defaults.DEFAULTS_DIR / "AGENTS.md").read_text(encoding="utf-8")
    for gone in ("## 작업 모드", "자동화 사용 권장", "에이전트 핸드오프", "latest-checkpoint", "agent/", "Codex는",
                 "## 6. 디자인 참고 자료", "도구 인벤토리"):
        assert gone not in rules, gone
    # Kept on purpose (T-68 review R1, R7, R8): not every node path carries the code contract.
    assert "미실행(실행 환경 제한)" in rules
    assert "Reviewer는 앞 역할 산출물의 재발 방지 점검 표" in rules
    assert "그 상한 안에서" in rules
    # R11 (Codex): every node with design references needs these, not only role-skill roles.
    assert "확정되지 않은 참고 자료는" in rules and "읽기 전용 자료" in rules
    assert "`screen_design_rule`을 따른다" in rules  # approved designs keep their own rule (R12)
    assert "[truncated]" not in rules


def test_core_rules_and_role_skills_stay_small():
    raw = (defaults.DEFAULTS_DIR / "AGENTS.md").read_bytes()
    assert len(raw) <= 6 * 1024 and raw.count(b"\n") <= 90
    assert len(defaults.operating_rules("fmea").encode("utf-8")) <= 8 * 1024
    for item in defaults.role_skills()["items"].values():
        assert len(item["text"].encode("utf-8")) <= 2048, item["path"]  # T-75's 2 KB guideline


def test_role_skills_are_valid_and_name_known_roles():
    from agent_dev.adapters.skill_store import catalog
    from agent_dev.domain.content import redact
    from agent_dev.domain.role_policy import ROLES

    bundle = defaults.role_skills()
    assert set(bundle["items"]) == {"context-gathering", "design-reference", "evidence-check"}
    for name, item in bundle["items"].items():
        assert item["path"] == f"builtin:{name}/SKILL.md" and item["description"]
        assert item["roles"] and set(item["roles"]) <= ROLES, name
        assert redact(item["text"]) == item["text"]
        assert name not in catalog()["skills"]  # never shadows a catalog skill
    assert "developer" in bundle["items"]["design-reference"]["roles"]  # UI developers (R5)
    assert defaults.role_skills()["digest"] == bundle["digest"]


def test_root_claude_md_keeps_tool_sections(tmp_path):
    sync = _sync_module()
    assert sync.main(["--root", str(tmp_path)]) == 0
    claude = tmp_path / "CLAUDE.md"
    claude.write_text("@AGENTS.md\n\n## graphify\n\nUse the graph.\n", encoding="utf-8")
    assert sync.main(["--root", str(tmp_path), "--check"]) == 0
    claude.write_text("@OLD.md\n\n## graphify\n\nUse the graph.\n", encoding="utf-8")
    assert sync.main(["--root", str(tmp_path), "--check"]) == 1
    assert sync.main(["--root", str(tmp_path)]) == 0
    assert claude.read_text(encoding="utf-8") == "@AGENTS.md\n\n## graphify\n\nUse the graph.\n"
    # Other root copies stay byte-for-byte.
    (tmp_path / "AGENTS.md").write_text("changed", encoding="utf-8")
    assert sync.main(["--root", str(tmp_path), "--check"]) == 1
