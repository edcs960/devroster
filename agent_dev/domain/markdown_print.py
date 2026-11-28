"""Printable HTML from the Markdown DevRoster writes (spec documents and delivery drafts).

A small, safe subset: ATX headings, paragraphs, one-level bullet and numbered lists, pipe tables,
fenced code, block quotes, inline code and **bold**. Every piece of text is escaped; links and
images stay as text, raw HTML is shown as text, nothing loads from elsewhere and there are no
scripts. The file is opened from disk and printed (browser to PDF), so the inline style sheet is
part of the document.
"""

from __future__ import annotations

import html
import re

STYLE = (
    "body{font-family:-apple-system,'Segoe UI','Apple SD Gothic Neo','Malgun Gothic',sans-serif;"
    "margin:32px;color:#1f2933;line-height:1.5}table{border-collapse:collapse;width:100%;margin:8px 0 16px}"
    "th,td{border:1px solid #c5ccd3;padding:4px 8px;text-align:left;vertical-align:top;font-size:13px}"
    "th{background:#eef1f4}h1{font-size:22px}h2{font-size:18px;margin-top:28px}h3,h4,h5,h6{font-size:15px}"
    "pre{background:#f5f7f9;border:1px solid #dde2e7;padding:8px;white-space:pre-wrap;word-break:break-word}"
    "code{font-family:Menlo,Consolas,monospace;font-size:12px}blockquote{border-left:3px solid #c5ccd3;"
    "margin:8px 0;padding:0 12px;color:#4a5560}.draft{border:2px solid #b54708;color:#b54708;"
    "padding:8px 12px;font-weight:700;margin-bottom:16px}"
    "@media print{body{margin:12mm}h2{break-after:avoid}tr,pre{break-inside:avoid}}"
)

_HEADING = re.compile(r"(#{1,6})\s+(.*?)\s*#*\s*$")
_BULLET = re.compile(r"[-*+]\s+(.*)")
_NUMBER = re.compile(r"\d{1,9}[.)]\s+(.*)")
_FENCE = re.compile(r"(`{3,}|~{3,})")
_DIVIDER = re.compile(r"\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?")
_INLINE = re.compile(r"`([^`]+)`|\*\*(.+?)\*\*")


def inline(text):
    """Escape one line and keep only `code` and **bold** as markup."""
    out, last = [], 0
    for match in _INLINE.finditer(text):
        out.append(html.escape(text[last : match.start()]))
        if match.group(1) is not None:
            out.append("<code>" + html.escape(match.group(1)) + "</code>")
        else:
            out.append("<strong>" + html.escape(match.group(2)) + "</strong>")
        last = match.end()
    out.append(html.escape(text[last:]))
    return "".join(out)


def _cells(line):
    line = line.strip()
    line = line.removeprefix("|")
    if line.endswith("|") and not line.endswith("\\|"):
        line = line[:-1]
    cells, current, escaped = [], [], False
    for char in line:
        if escaped:
            current.append(char)
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == "|":
            cells.append("".join(current).strip())
            current = []
        else:
            current.append(char)
    cells.append("".join(current).strip())
    return cells


def body(markdown):
    """The HTML body of a Markdown text (no document wrapper)."""
    lines = str(markdown).replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out, paragraph, index = [], [], 0

    def flush():
        if paragraph:
            out.append("<p>" + "<br>".join(inline(p) for p in paragraph) + "</p>")
            paragraph.clear()

    while index < len(lines):
        line = lines[index]
        stripped = line.strip()
        fence = _FENCE.match(stripped)
        if fence:
            flush()
            marker, code = fence.group(1), []
            index += 1
            while index < len(lines) and not lines[index].strip().startswith(marker):
                code.append(lines[index])
                index += 1
            out.append("<pre><code>" + html.escape("\n".join(code)) + "</code></pre>")
            index += 1
            continue
        if not stripped:
            flush()
            index += 1
            continue
        heading = _HEADING.fullmatch(stripped)
        if heading:
            flush()
            level = len(heading.group(1))
            out.append(f"<h{level}>{inline(heading.group(2))}</h{level}>")
            index += 1
            continue
        if (
            "|" in stripped
            and index + 1 < len(lines)
            and _DIVIDER.fullmatch(lines[index + 1].strip())
            and "|" in lines[index + 1]
        ):
            flush()
            head = _cells(stripped)
            rows = []
            index += 2
            while index < len(lines) and "|" in lines[index] and lines[index].strip():
                rows.append(_cells(lines[index]))
                index += 1
            width = len(head)
            out.append(
                "<table><thead><tr>"
                + "".join("<th>" + inline(c) + "</th>" for c in head)
                + "</tr></thead><tbody>"
                + "".join(
                    "<tr>" + "".join("<td>" + inline(c) + "</td>" for c in (row + [""] * width)[:width]) + "</tr>"
                    for row in rows
                )
                + "</tbody></table>"
            )
            continue
        if stripped.startswith(">"):
            flush()
            quoted = []
            while index < len(lines) and lines[index].strip().startswith(">"):
                quoted.append(lines[index].strip()[1:].strip())
                index += 1
            out.append("<blockquote>" + body("\n".join(quoted)) + "</blockquote>")
            continue
        for pattern, tag in ((_BULLET, "ul"), (_NUMBER, "ol")):
            if pattern.fullmatch(stripped):
                flush()
                items = []
                while index < len(lines):
                    item = pattern.fullmatch(lines[index].strip())
                    if item:
                        items.append(item.group(1))
                    elif lines[index].strip() and lines[index].startswith((" ", "\t")) and items:
                        items[-1] += " " + lines[index].strip()  # A wrapped or nested line.
                    else:
                        break
                    index += 1
                out.append(f"<{tag}>" + "".join("<li>" + inline(i) + "</li>" for i in items) + f"</{tag}>")
                break
        else:
            paragraph.append(stripped)
            index += 1
    flush()
    return "\n".join(out)


def document(title, markdown, banner=""):
    """A standalone printable page. ``banner`` (plain text) is shown boxed above the content."""
    top = f'<p class="draft">{html.escape(banner)}</p>' if banner else ""
    return (
        '<!doctype html><html lang="ko"><meta charset="utf-8">'
        f"<title>{html.escape(title)}</title><style>{STYLE}</style><body>\n"
        + top
        + body(markdown)
        + "\n</body></html>\n"
    )
