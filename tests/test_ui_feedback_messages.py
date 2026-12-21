"""DevRosterUI.errorMessage: a server's Korean message is shown as is, even when it names JSON;
only a browser's own (English) parse or network failure is replaced by a fixed Korean sentence."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = r"""
const fs = require('fs'), vm = require('vm');
const context = vm.createContext({ document: { addEventListener() {}, querySelector() { return null; } }, window: {} });
context.globalThis = context;
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), context);
const cases = JSON.parse(process.argv[2]);
let parsed;
try { JSON.parse('{"이름": 한글}'); } catch (error) { parsed = error; }  // a real parse failure quoting Hangul
const shown = cases.map(text => context.DevRosterUI.errorMessage(new Error(text)));
shown.push(context.DevRosterUI.errorMessage(parsed), String(parsed.message));
process.stdout.write(JSON.stringify(shown));
"""


def test_server_messages_that_name_json_are_not_mistaken_for_a_broken_response():
    if not shutil.which("node"):
        pytest.skip("Node required.")
    asset = Path(__file__).parents[1] / "agent_dev/ui/assets/ui-feedback.js"
    cases = [
        "Workflow 문서는 JSON 객체여야 합니다.",
        "Unexpected token < in JSON at position 0",
        "JSON.parse: unexpected character at line 1 column 1",
        "Failed to fetch",
    ]
    result = subprocess.run(
        ["node", "-e", SCRIPT, str(asset), json.dumps(cases, ensure_ascii=False)],
        check=True, capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    shown = json.loads(result.stdout)
    assert shown[0] == cases[0]
    assert shown[1] == shown[2] == "요청을 처리하지 못했습니다. 서버 응답을 읽지 못했습니다."
    assert shown[3].startswith("서버에 연결하지 못했습니다.")
    # JSON.parse quotes the Hangul it stopped at: still a parse failure, never the raw English.
    assert "한" in shown[5] and shown[4] == "요청을 처리하지 못했습니다. 서버 응답을 읽지 못했습니다."
