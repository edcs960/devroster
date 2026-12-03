"""Relative links and anchors in the user documents resolve (T-37).

README, CONTRIBUTING, SECURITY and docs/**/*.md: every relative link points at a file or folder
that exists, and every ``#anchor`` matches a heading of the target (GitHub's rule) or an explicit
``<a id>``/``<a name>``. Code blocks and inline code are skipped. A link to a source file counts
too, so renaming a module means fixing the documents that point at it.
Reference definitions (not footnotes), HTML ``href`` and ``<img src>`` count too; a target must
stay inside the repository and match its file names' case exactly. A known difference from GitHub
(no such heading in the documents today): numbers like ² are kept.
"""

import html
import os
import re
import unicodedata
from functools import cache
from pathlib import Path
from urllib.parse import unquote

import pytest

ROOT = Path(__file__).resolve().parents[1]
DOCUMENTS = sorted([ROOT / "README.md", ROOT / "CONTRIBUTING.md", ROOT / "SECURITY.md",
                    *(ROOT / "docs").rglob("*.md")])  # fmt: skip
FENCE = re.compile(r"^\s{0,3}(`{3,}|~{3,})")
LINK = re.compile(r"!?\[(?:[^\[\]]|\[[^\]]*\])*\]\(\s*(?:<([^>]*)>|([^)\s]+))(?:\s+\"[^\"]*\")?\s*\)")
REFERENCE = re.compile(r"^\s{0,3}\[(?!\^)[^\]]+\]:\s*(?:<([^>]*)>|(\S+))")  # [^1]: is a footnote
HREF = re.compile(r"<a\s[^>]*href=\"([^\"]+)\"")
IMAGE = re.compile(r"<img\s[^>]*src=\"([^\"]+)\"")
EXPLICIT = re.compile(r"<a\s+(?:id|name)=\"([^\"]+)\"")
HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")


def _markup_removed(text: str) -> str:
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"<[^>]+>", "", text).replace("*", "")
    text = re.sub(r"(?<!\w)_(\S(?:.*?\S)?)_(?!\w)", r"\1", text)  # _emphasis_, not snake_case
    return html.unescape(text)


def slug(heading: str) -> str:
    """GitHub's heading anchor: markup removed (links keep their text, emphasis and tags go,
    entities decoded) outside code spans, whose text stays as written; lower case,
    letters/digits/marks/-/_ and spaces kept, spaces to hyphens."""
    parts = re.split(r"(`[^`]*`)", heading)
    text = "".join(part[1:-1] if part.startswith("`") and part.endswith("`") and len(part) > 1
                   else _markup_removed(part) for part in parts)  # fmt: skip
    kept = "".join(ch for ch in text.lower()
                   if ch.isalnum() or ch in "-_ " or unicodedata.category(ch).startswith("M"))  # fmt: skip
    return kept.replace(" ", "-")


def prose_lines(text: str, keep_code: bool = False):
    """Lines outside fenced code blocks (a fence closes only with the same character, at least
    as long), with inline code removed unless ``keep_code`` (a heading's anchor keeps its text)."""
    fence = None
    for line in text.splitlines():
        match = FENCE.match(line)
        if fence is None and match:
            fence = match.group(1)
            continue
        if fence is not None:
            if match and match.group(1)[0] == fence[0] and len(match.group(1)) >= len(fence):
                fence = None
            continue
        yield line if keep_code else re.sub(r"`[^`]*`", "", line)


@cache
def anchors(path: Path) -> frozenset:
    found, seen = set(), {}
    for line in prose_lines(path.read_text(encoding="utf-8"), keep_code=True):
        found.update(EXPLICIT.findall(re.sub(r"`[^`]*`", "", line)))  # not one shown as code
        match = HEADING.match(line)
        if match:
            base = slug(match.group(2))
            count = seen.get(base, 0)
            found.add(base if count == 0 else f"{base}-{count}")
            seen[base] = count + 1
    return frozenset(found)


def _exists_exactly(path: Path, root: Path) -> bool:
    """The path exists with this exact case under ``root`` (macOS file systems ignore case)."""
    try:
        parts = path.relative_to(root).parts
    except ValueError:
        return False
    folder = root
    for part in parts:
        try:
            if part not in os.listdir(folder):
                return False
        except OSError:
            return False
        folder = folder / part
    return True


def _targets(line):
    for match in LINK.finditer(line):
        yield match.group(1) if match.group(1) is not None else match.group(2)
    reference = REFERENCE.match(line)
    if reference:
        yield reference.group(1) if reference.group(1) is not None else reference.group(2)
    yield from HREF.findall(line)
    yield from IMAGE.findall(line)


def broken_links(path: Path, root: Path = ROOT) -> list[str]:
    problems = []
    for line in prose_lines(path.read_text(encoding="utf-8")):
        for target in _targets(line):
            if re.match(r"^[a-z][a-z0-9+.-]*:", target, re.IGNORECASE):  # http:, mailto:, …
                continue
            file_part, _, anchor = target.partition("#")
            destination = Path(os.path.normpath(path.parent / unquote(file_part))) if file_part else path
            if not _exists_exactly(destination, root):
                problems.append(f"{path.relative_to(root)}: {target} (파일 없음)")
            elif anchor and destination.suffix == ".md" and unquote(anchor) not in anchors(destination):
                problems.append(f"{path.relative_to(root)}: {target} (앵커 없음)")
    return problems


def test_every_relative_link_and_anchor_resolves():
    problems = [problem for path in DOCUMENTS for problem in broken_links(path)]
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize("heading, anchor", [
    ("1-1. 저장소 설정 신뢰 (Workspace Trust)", "1-1-저장소-설정-신뢰-workspace-trust"),
    ("5단계 — 검증과 작업 언어", "5단계--검증과-작업-언어"),
    ("0.5.0에서 0.5.1로 올릴 때", "050에서-051로-올릴-때"),
    ("0.5.1에서 0.6.0으로 올릴 때", "051에서-060으로-올릴-때"),
    ("`devroster` 명령", "devroster-명령"),
    ("8-2. 프로젝트 훅 (.ai/hooks)", "8-2-프로젝트-훅-aihooks"),
    ("신뢰하지 않는 저장소(Codex 제외)", "신뢰하지-않는-저장소codex-제외"),
])  # fmt: skip
def test_slug_follows_githubs_rule(heading, anchor):
    assert slug(heading) == anchor


@pytest.mark.parametrize("heading, anchor", [
    ("제목 _강조_ 있음", "제목-강조-있음"),
    ("A &amp; B", "a--b"),
    ("exec_policy 설정", "exec_policy-설정"),
])  # fmt: skip
def test_slug_drops_emphasis_and_entities(heading, anchor):
    assert slug(heading) == anchor


def test_links_the_simple_reader_would_miss(tmp_path):
    (tmp_path / "outside.md").write_text("# 밖\n", encoding="utf-8")  # exists, but outside the repository
    tmp_path = tmp_path / "repo"
    tmp_path.mkdir()
    (tmp_path / "Page.md").write_text("# 제목\n````\n~~~\n# 코드\n````\n# 뒤\n```\n<a id=\"hidden\"></a>\n```\n", encoding="utf-8")
    (tmp_path / "docs").mkdir()
    doc = tmp_path / "docs" / "a.md"
    doc.write_text("[a][r]\n[r]: missing.md\n<a href=\"gone.md\">x</a>\n[b](<missing file.md>)\n"
                   "[c](../Page.md#뒤) [d](../page.md) [e](../../outside.md) [f](../Page.md#hidden)\n", encoding="utf-8")  # fmt: skip
    assert anchors(tmp_path / "Page.md") == {"제목", "뒤"}
    assert broken_links(doc, tmp_path) == [
        "docs/a.md: missing.md (파일 없음)", "docs/a.md: gone.md (파일 없음)",
        "docs/a.md: missing file.md (파일 없음)", "docs/a.md: ../page.md (파일 없음)",
        "docs/a.md: ../../outside.md (파일 없음)", "docs/a.md: ../Page.md#hidden (앵커 없음)",
    ]


def test_repeated_headings_explicit_anchors_and_code_blocks(tmp_path):
    page = tmp_path / "page.md"
    page.write_text("# 같은 제목\n## 같은 제목\n```sh\n# 코드 속 줄\n```\n<a id=\"here\"></a>\n", encoding="utf-8")
    assert anchors(page) == {"같은-제목", "같은-제목-1", "here"}
    other = tmp_path / "other.md"
    other.write_text("[a](page.md#같은-제목-1) [b](page.md#here) [c](page.md#코드-속-줄) [d](missing.md)\n"
                     "`[e](nowhere.md)`\n```\n[f](nowhere.md)\n```\n", encoding="utf-8")  # fmt: skip
    assert broken_links(other, tmp_path) == ["other.md: page.md#코드-속-줄 (앵커 없음)", "other.md: missing.md (파일 없음)"]


def test_footnotes_code_spans_and_images(tmp_path):
    page = tmp_path / "page.md"
    page.write_text("# `<T>` 형식과 `a_b_`\n`<a id=\"shown\"></a>` 예시\n", encoding="utf-8")
    assert anchors(page) == {"t-형식과-a_b_"}  # code spans as written, an <a id> shown as code is not one
    other = tmp_path / "other.md"
    other.write_text("본문[^1]\n[^1]: 각주 설명\n<img src=\"missing.png\">\n", encoding="utf-8")
    assert broken_links(other, tmp_path) == ["other.md: missing.png (파일 없음)"]

