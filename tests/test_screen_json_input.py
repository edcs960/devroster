"""A malformed JSON field on the integrations and workflow screens names the field (T-107):
before, the parse error read as "서버 응답을 읽지 못했습니다" although no request was sent."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ASSETS = Path(__file__).resolve().parents[1] / "agent_dev/ui/assets"
SCREENS = ("integrations.js", "workflows.js")


@pytest.mark.parametrize("name", SCREENS)
def test_user_json_fields_go_through_the_named_parser(name):
    source = (ASSETS / name).read_text(encoding="utf-8")
    assert "const jsonInput=" in source
    assert not re.search(r"JSON\.parse\(\$\('(command|bound|read-arguments|metadata|node-config)'\)", source)
    assert "JSON.parse(await file.text())" not in source


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
@pytest.mark.parametrize("name", SCREENS)
def test_the_parser_names_the_field_in_korean(name):
    line = next(l for l in (ASSETS / name).read_text(encoding="utf-8").splitlines() if l.startswith("const jsonInput="))
    script = line + """
let said = '';
try { jsonInput('{"a":', '실행 명령'); } catch (error) { said = error.message; }
console.log(JSON.stringify([jsonInput('{"a":1}', 'x'), said]));"""
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8", check=True, timeout=30).stdout
    assert json.loads(out) == [{"a": 1}, "JSON 형식이 올바르지 않습니다(실행 명령). 고친 뒤 다시 시도하세요."]
