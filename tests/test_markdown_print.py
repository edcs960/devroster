"""Printable HTML from Markdown: a small subset, every piece of text escaped."""

from agent_dev.domain.markdown_print import body, document


def test_markup_from_the_text_is_shown_never_run():
    html = body(
        "## 제목 <b>x</b>\n"
        "문단 <script>alert(1)</script> [링크](javascript:alert(1)) ![그림](http://example.test/a.png)\n"
        "| <img src=x onerror=alert(1)> | b |\n|---|---|\n| <a href=x>y</a> | 2 |\n"
        "```\n<iframe src=x></iframe>\n```\n"
        "> <svg onload=alert(1)>\n"
        "- `<code>` **<i>굵게</i>**\n"
    )
    for raw in ("<script", "<img", "<a ", "<iframe", "<svg", "<i>", "<b>"):
        assert raw not in html
    assert "&lt;script&gt;" in html and "&lt;img src=x onerror=alert(1)&gt;" in html
    assert "[링크](javascript:alert(1))" in html  # Links stay text.
    assert "<code>&lt;code&gt;</code>" in html and "<strong>&lt;i&gt;굵게&lt;/i&gt;</strong>" in html


def test_headings_lists_tables_code_and_quotes():
    html = body(
        "# 하나\n### 셋 ###\n\n첫 줄\n둘째 줄\n\n- 가\n  이어짐\n* 나\n\n1. 첫째\n2) 둘째\n\n"
        "| 이름 | 설명 \\| 파이프 |\n| :--- | ---: |\n| a | b |\n| c |\n\n> 인용 **강조**\n\n~~~\n  들여쓰기\n~~~\n"
    )
    assert "<h1>하나</h1>" in html and "<h3>셋</h3>" in html
    assert "<p>첫 줄<br>둘째 줄</p>" in html
    assert "<ul><li>가 이어짐</li><li>나</li></ul>" in html
    assert "<ol><li>첫째</li><li>둘째</li></ol>" in html
    assert "<th>설명 | 파이프</th>" in html
    assert "<tr><td>c</td><td></td></tr>" in html  # A short row is padded, never shifted.
    assert "<blockquote><p>인용 <strong>강조</strong></p></blockquote>" in html
    assert "<pre><code>  들여쓰기</code></pre>" in html


def test_malformed_input_never_breaks_the_page():
    for text in ("```\nnot closed", "| a |\n|---|\n", "|", "#nospace", "-", "\r\n\r\n", "**unclosed", "> "):
        html = body(text)
        assert "<script" not in html
    assert body("#nospace") == "<p>#nospace</p>"
    assert body("```\nnot closed") == "<pre><code>not closed</code></pre>"


def test_the_document_has_no_scripts_or_external_resources_and_shows_the_banner():
    page = document("제목 <x>", "본문", banner="초안 <확정 전>")
    assert "<script" not in page and "http" not in page and "url(" not in page
    assert "<title>제목 &lt;x&gt;</title>" in page
    assert '<p class="draft">초안 &lt;확정 전&gt;</p>' in page
