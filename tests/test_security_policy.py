"""SECURITY.md (T-37): the reporting path, supported versions, response times and the summary
of existing security rules, with nothing private or internal in a file that goes public."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
POLICY = ROOT / "SECURITY.md"
PUBLIC = "https://github.com/edcs960/devroster/"


def text():
    return POLICY.read_text(encoding="utf-8")


def test_the_policy_has_every_part_and_an_english_summary():
    body = text()
    for heading in ("## 취약점 제보", "## 지원 버전", "## 대응 기간", "## 보안 규칙 요약", "## 취약점으로 보지 않는 것"):
        assert heading in body, heading
    summary = body.split("\n\n", 2)[1]
    for label in ("English summary", "Reporting a Vulnerability", "Supported Versions", "Response times"):
        assert label in summary, label
    assert PUBLIC + "security/advisories/new" in summary and "best effort" in summary
    for days in ("7일", "30일", "90일"):
        assert days in body


def test_only_public_repository_addresses_and_no_contact_or_board_ids():
    body = text()
    external = re.findall(r"https?://[^\s)>]+", body)
    assert external and all(url.startswith(PUBLIC) for url in external), external
    assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", body)  # no e-mail address: reports go through GitHub
    assert not re.search(r"(?<![A-Za-z0-9])[TDHU]-\d+(?!\d)", body)  # board ids stay internal


def test_readme_and_contributing_point_at_the_policy():
    for name in ("README.md", "CONTRIBUTING.md"):
        assert "(SECURITY.md)" in (ROOT / name).read_text(encoding="utf-8"), name
