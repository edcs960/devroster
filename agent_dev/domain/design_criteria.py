"""Design document sections and acceptance criteria (T-173).

A section is a heading whose text holds one of the category words and the lines under it up to
the next heading of the same or a higher level. A category passes when the text under its
headings is not empty after the markers are taken off; for acceptance, when at least one
criterion is left. Between two headings, criteria are list items, else table data rows, else
paragraphs, numbered ``DC-01``, ``DC-02`` ... in document order. Callers mask the whole document
before this reads it.

Masking the design itself (T-192): ``masked`` reads the whole document as the criteria are read
and maps each criterion back to the places it was read from, piece by piece, so a registered
value the reading joins (over list marks, checkboxes, table cells, a fence inside an item or a
comment) is masked whole where it is written. ``holds`` says whether anything would be masked,
``shown`` masks only then, and ``REFUSED`` is what a direct-design plan holding a value is
refused with before its approval.
"""

import json
import re
from array import array
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from functools import lru_cache
from html.parser import HTMLParser
from typing import cast

from agent_dev.domain import markdown_read
from agent_dev.domain.content import holds_value, redact, value_spans

LABELS: dict[str, tuple[str, ...]] = {
    "scope": ("scope", "범위"),
    "acceptance": ("acceptance", "수용 기준", "기대 동작", "검증 기준"),
    "constraints": ("constraints", "제약", "정책", "안전 경계"),
}
MAX_CRITERIA = 100
TEXT_LIMIT = 1000

_ATX = re.compile(r" {0,3}(#{1,6})(?:[ \t]|$)")  # a Markdown heading line


@dataclass(frozen=True)
class Line:
    text: str
    fence: int  # the code fence this line is inside (0: none; fence lines themselves are left out)
    heading: bool  # a heading under the section: it starts a new block
    opened: int = 0  # inside a fence: the column the fence opens at (after a list mark, past it)
    number: int = -1  # the line's place in the document (T-192: where a criterion's words are)

    @property
    def fenced(self) -> bool:
        return self.fence > 0


@dataclass(frozen=True)
class Check:
    missing: tuple[str, ...]  # no heading, or nothing under it
    empty: tuple[str, ...]  # a heading with nothing under it
    criteria: tuple[dict[str, str], ...]
    too_many: bool


def _read(content: str) -> tuple[list[str], list[int], list[tuple[int, int, set[str]]]]:
    lines, kinds, _ = markdown_read.scan(markdown_read.LINE_END.split(content))
    return lines, kinds, _headings(lines, kinds)


def _headings(lines: list[str], kinds: list[int]) -> list[tuple[int, int, set[str]]]:
    found: list[tuple[int, int, set[str]]] = []
    loose: list[tuple[int, int, set[str]]] = []  # "#범위": no Markdown heading, but names a section
    for number, line in enumerate(lines):
        stripped = line.strip()
        if kinds[number] or not stripped.startswith("#"):
            continue
        lower = stripped.lower()
        names = {name for name, words in LABELS.items() if any(w in lower for w in words)}
        if atx := _ATX.match(line):
            found.append((number, len(atx.group(1)), names))
        elif names:
            loose.append((number, min(len(stripped) - len(stripped.lstrip("#")), 6), names))
    # Such a line is a heading only for a section no Markdown heading names (a document written
    # that way before); otherwise "#123 정책 위반" or an indented "# 범위 스크립트" is text.
    marked = {name for _, _, names in found for name in names}
    tops = [item for item in found if item[1] == 1]  # Markdown headings only count for the title
    found = sorted(found + [item for item in loose if item[2] - marked])
    if found and found[0][1] == 1 and len(tops) == 1:
        # The document title: a category it names that has its own heading is read there.
        title = found[0][2]
        found[0] = (found[0][0], 1, {n for n in title if not any(n in h[2] for h in found[1:])})
    return found


def section_lines(content: str) -> dict[str, list[Line]]:
    """The lines read for each category, in document order. Scope and constraints keep all
    their subsections; acceptance leaves out a subsection about scope or constraints."""
    return _sections(*_read(content))


def _opened(lines: list[str], kinds: list[int]) -> dict[int, int]:
    """Each fence: the column it opens at."""
    opened: dict[int, int] = {}
    for number in range(len(lines) - 1):
        if kinds[number] < 0 < kinds[number + 1]:
            mark = markdown_read.LIST.match(lines[number])
            lead = mark.group(0) if mark else lines[number][: len(lines[number]) - len(lines[number].lstrip())]
            opened[kinds[number + 1]] = markdown_read.column(lead)
    return opened


def _line(lines: list[str], kinds: list[int], number: int, heading: bool, opened: dict[int, int]) -> Line:
    line = lines[number]
    if kinds[number] < 0:
        # A fence line ends a paragraph or a table like a blank line; one that starts a list
        # item keeps the mark, so the code under it is that item's.
        mark = markdown_read.LIST.match(line)
        line = mark.group(0) if mark else ""
    return Line(line, max(kinds[number], 0), heading, opened.get(kinds[number], 0), number)


def _sections(lines: list[str], kinds: list[int], found: list[tuple[int, int, set[str]]]) -> dict[str, list[Line]]:
    headings = {number: (level, names) for number, level, names in found}
    picked: dict[str, list[Line]] = {name: [] for name in LABELS}
    opened = _opened(lines, kinds)
    stack: list[tuple[int, set[str]]] = []
    for number in range(len(lines)):
        if kinds[number] >= 0 and number in headings:
            level, names = headings[number]
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, names))
        line: Line | None = None
        for name in LABELS:
            if _belongs(stack, name):
                line = line or _line(lines, kinds, number, number in headings, opened)
                picked[name].append(line)
    return picked


def _belongs(stack: list[tuple[int, set[str]]], name: str) -> bool:
    outer = next((i for i, (_, names) in enumerate(stack) if name in names), None)
    if outer is None:
        return False
    if name != "acceptance":
        return True
    others = set(LABELS) - {name}
    return all(not names & others for _, names in stack[outer + 1 :])


def as_sent(secrets: tuple[str, ...]) -> tuple[str, ...]:
    """Each value, and the text it stands for when it is written with JSON escapes: a value like
    ``key\\nrest`` (a backslash and n) is masked in a sent prompt's JSON where the design has a
    line break there, so the design's criteria are masked and withheld for that text too. Only a
    text the prompt's JSON writes exactly as that value counts ("\\/" or "\\u0041" are never
    written, a lone surrogate is never sent): nothing else is masked than what sending masks."""
    found = list(secrets)
    for value in secrets:
        if "\\" in value:
            try:
                text: object = json.loads(f'"{value}"')
            except ValueError:
                continue
            if isinstance(text, str) and text.strip() and json.dumps(text, ensure_ascii=False)[1:-1] == value:
                found.append(text)
    return tuple(dict.fromkeys(found))


REFUSED = (
    "설계 문서에 등록된 비밀값이 들어 있습니다(주석·목록 표시·표 칸을 사이에 두고 이어진 것 포함). "
    "설계 원본으로 `design refine`을 다시 실행해 새 판을 만들고 `design approve`로 승인한 뒤, "
    "그 판으로 계획을 새로 만들어(`plan create`) 승인하세요."
)


_ROUNDS = 4  # rounds of masking before lines are masked whole, besides one for each value


def _unify(value: str) -> str:
    return value.replace("\r\n", "\n").replace("\r", "\n")


def _values(secrets: tuple[str, ...]) -> tuple[str, ...]:
    """What ``masked`` and ``holds`` look for: each value as sent, with LF line ends, and with its
    whitespace made single spaces (the criteria read it so). A value of only ``*`` or whitespace
    is left out: it would find the mask itself, or every gap between words (T-192)."""
    sent = as_sent(secrets)
    found = (*sent, *(_unify(value) for value in sent), *(" ".join(value.split()) for value in sent))
    return tuple(str(value) for value in dict.fromkeys(found) if value.strip("*").strip())


def masked(text: str, secrets: tuple[str, ...] = ()) -> str:
    """Line ends unified to LF in the text and in every value, then masked until nothing more is
    found: each value, each place it is written with other whitespace or across a comment, and
    each place the criteria reading joins into one (words on two lines, list marks or table cells
    between them, T-192), masked whole as written. Masking one place can join two others, so the
    text is read again; past ``4 + values`` rounds, each line a value is still found on is masked
    from its first word to its end, which always ends (T-173, T-192)."""
    values = _values(secrets)
    current = _unify(text)
    for _ in range(_ROUNDS + len(values)):
        written, _, _ = _found(current, values)
        after = str(redact(current, (*values, *written)))
        if after == current:
            return current
        current = after
    return _by_line(current, values)


def _by_line(current: str, values: tuple[str, ...]) -> str:
    """Each round masks every line a value is still found on, from its first word on, or the
    whole line once only a mask is left there: no line is masked twice the same way, so the
    rounds end within twice the number of lines."""
    for _ in range(2 * current.count("\n") + 3):
        written, places, _ = _found(current, values)
        after = str(redact(current, (*values, *written)))
        if after == current:
            return current
        lines = current.split("\n")
        bases = _bases(lines)
        hit: set[int] = set()
        for start, end in (*places, *value_spans(current, values)):
            hit.update(range(bisect_right(bases, start) - 1, bisect_right(bases, max(end - 1, start))))
        changed = False
        for number in hit:
            line = lines[number]
            at = markdown_read.mark_end(line)
            at += len(line[at:]) - len(line[at:].lstrip())
            if line.strip() and line != "****":
                lines[number], changed = (line[:at] + "****" if line[at:] != "****" else "****"), True
        if not changed:
            return after
        current = "\n".join(lines)
    return str(redact(current, values))


def holds(text: str, secrets: tuple[str, ...]) -> bool:
    """Whether ``masked`` finds anything of ``secrets`` in the text: a value as written, with other
    whitespace, across a comment, or joined by the criteria reading (T-192). Key formats and
    line ends alone do not count."""
    return _found(_unify(text), _values(secrets))[2]


def shown(text: str, secrets: tuple[str, ...]) -> str:
    """The text as it may be shown: unchanged, byte for byte, unless it holds a value, then masked."""
    return masked(text, secrets) if holds(text, secrets) else text


@lru_cache(maxsize=8)
def _found(plain: str, values: tuple[str, ...]) -> tuple[tuple[str, ...], tuple[tuple[int, int], ...], bool]:
    """For a text with LF line ends: the places to mask as written besides the values, their
    texts, and whether the text holds a value at all. A value is also found with other
    whitespace between its words (an indented second line), across a comment, and where the
    criteria reading joins it; each such place is masked as written, so one masking finds every
    spelling of every value together: masking a short value that starts a longer one first could
    leave the rest of the longer one behind."""
    if not values:
        return (), (), False  # nothing to look for: the text is not read again
    places: list[tuple[int, int]] = []
    for value in values:
        if len(value.split()) < 2:
            continue
        pattern, at = _loose(value), 0
        while hit := pattern.search(plain, at):
            places.append(hit.span())
            at = hit.start() + 1  # places that overlap are each found
    if "<!--" in plain:
        places += _across_comments(plain, values)
    # Only words joined over whitespace or table cells, or a pipe read from ``\|``, make a text
    # the document does not have; a comment inside a word is found above.
    if any(any(char.isspace() for char in value) or "|" in value for value in values):
        places += _joined(plain, values)
    written = tuple(dict.fromkeys(plain[start:end] for start, end in places))
    return written, tuple(places), bool(written) or holds_value(plain, values)


def _bases(lines: list[str]) -> list[int]:
    bases = [0]
    for line in lines:
        bases.append(bases[-1] + len(line) + 1)
    return bases


Source = tuple[tuple[int, str], ...]  # the lines a criterion is read from: (number, how)
Segments = tuple["array[int]", "array[int]", bytes, "array[int]", "array[int]"]  # read from, read to, kind, written from, written to


def _joined(plain: str, values: tuple[str, ...]) -> list[tuple[int, int]]:
    """Each place where a value is found in a criterion as the whole document is read (every
    block, as the criteria of any category are read) and the text written there is not the text
    read: from the first word read to the last, as written (T-192)."""
    raw, kinds, spans, every = _document(plain)
    read = _sourced(every)
    starts = [0]
    for text, _ in read:
        starts.append(starts[-1] + len(text) + 1)
    hits: dict[int, list[tuple[int, int]]] = {}
    for start, end in value_spans("\n".join(text for text, _ in read), values):
        k = bisect_right(starts, start) - 1
        if end <= starts[k] + len(read[k][0]):  # one that runs into the next criterion is no hit
            hits.setdefault(k, []).append((start - starts[k], end - starts[k]))
    bases = _bases(raw)
    fences = [number for number, kind in enumerate(kinds) if kind < 0]
    places: list[tuple[int, int]] = []
    for k, found in hits.items():
        text, source = read[k]
        segments = _segments(plain, every, spans, bases, source, text)
        for start, end in found:
            place = _place(segments, start, end) if segments else _wide(raw, every, spans, bases, source)
            if place and plain[place[0] : place[1]] != text[start:end]:
                places.append(_paired(raw, bases, fences, *place))
    return places


def _document(plain: str) -> tuple[list[str], list[int], list[list[tuple[int, int]]], list[Line]]:
    """Every line of a text with LF line ends as the criteria read it: the lines as written, their
    kinds and kept spans (``markdown_read.scan``), and each line read, headings marked."""
    raw = plain.split("\n")
    lines, kinds, spans = markdown_read.scan(raw)
    heads = {number for number, _, _ in _headings(lines, kinds)}
    opened = _opened(lines, kinds)
    return raw, kinds, spans, [_line(lines, kinds, number, number in heads, opened) for number in range(len(lines))]


def _segments(plain: str, every: list[Line], spans: list[list[tuple[int, int]]], bases: list[int], source: Source, text: str) -> Segments | None:
    """A criterion read piece by piece: each run of text taken as written ("p"), each pipe read
    from ``\\|`` ("e"), each space put between words or lines ("g") and each `` | `` put between
    table cells ("s"), with the place written each stands for, in arrays (a long criterion has
    one entry per piece, kept small). None when the pieces do not give the text read, in order,
    or a piece is not what is written there."""
    froms: array[int] = array("q")
    tos: array[int] = array("q")
    starts: array[int] = array("q")
    ends: array[int] = array("q")
    kinds = bytearray()
    at, last = 0, -1

    def add(read: str, kind: str, a: int, b: int) -> bool:
        nonlocal at
        if text[at : at + len(read)] != read:
            return False
        froms.append(at)
        tos.append(at + len(read))
        kinds.append(ord(kind))
        starts.append(a)
        ends.append(b)
        at += len(read)
        return True

    for number, mode in source:
        for c, words in enumerate(markdown_read.pieces(every[number].text, spans[number], mode)):
            for w, word in enumerate(words):
                if last >= 0 and not add(" | " if c and not w else " ", "s" if c and not w else "g", last, bases[number] + word[0][1]):
                    return None
                for piece, a, b in word:
                    a, b = bases[number] + a, bases[number] + b
                    escaped = mode == "c" and piece == "|"
                    if a < last or plain[a:b] != ("\\|" if escaped else piece) or not add(piece, "e" if escaped else "p", a, b):
                        return None
                    last = b
    return (froms, tos, bytes(kinds), starts, ends) if at == len(text) else None


def _place(segments: Segments, start: int, end: int) -> tuple[int, int] | None:
    """Where a hit in a criterion is written. A hit that starts or ends on a space put between
    words is cut back to the words inside it, so a value with a space at its end does not take
    the next line's list mark; one on a cell gap keeps the pipes."""
    froms, tos, kinds, starts, ends = segments
    i = bisect_right(froms, start) - 1
    j = bisect_right(froms, end - 1) - 1
    if kinds[i] == ord("g"):
        i += 1
    if kinds[j] == ord("g"):
        j -= 1
    if j < i:
        return None
    a = starts[i] + start - froms[i] if kinds[i] == ord("p") and froms[i] <= start else starts[i]
    b = starts[j] + end - froms[j] if kinds[j] == ord("p") and end <= tos[j] else ends[j]
    return (a, b) if a < b else None


def _wide(raw: list[str], every: list[Line], spans: list[list[tuple[int, int]]], bases: list[int], source: Source) -> tuple[int, int]:
    """A criterion whose pieces could not be placed: from the first word of its first line (past
    indentation, list marks and comments) to the end of its last line."""
    number, mode = source[0]
    text = every[number].text
    at = markdown_read.mark_end(text) if mode == "t" else 0
    at += len(text[at:]) - len(text[at:].lstrip())
    first = bases[number] + (markdown_read.position(spans[number], at) if at < len(text) else len(raw[number]))
    last = source[-1][0]
    return first, bases[last] + len(raw[last])


def _paired(raw: list[str], bases: list[int], fences: list[int], start: int, end: int) -> tuple[int, int]:
    """A place widened to the fence pairing a fence line in it: to the end of a closing fence
    after it, or to the mark of an opening fence before it, so masking leaves no fence open."""
    first = bisect_right(bases, start) - 1
    last = bisect_right(bases, end - 1) - 1
    i, j = bisect_left(fences, first), bisect_right(fences, last)
    if i < j:
        if i % 2:  # a closing fence: the one it closes starts before the place
            opener = fences[i - 1]
            mark = markdown_read.OPEN.match(raw[opener])
            start = min(start, bases[opener] + (mark.start(1) if mark else 0))
        if j % 2:  # an opening fence: the one closing it comes after the place
            closer = fences[j]
            end = max(end, bases[closer] + len(raw[closer]))
    return start, end


def _across_comments(plain: str, values: tuple[str, ...]) -> list[tuple[int, int]]:
    """Each place where a value is found once comments are read out, as written in ``plain``
    (comment and all): masked whole there, no piece of it is left when the comment is dropped,
    even when a shorter value inside it is masked as well."""
    raw = plain.split("\n")
    _, _, spans = markdown_read.scan(raw)
    pieces: list[str] = []
    reads: list[int] = []  # each kept run: where it starts in the text read ...
    places: list[int] = []  # ... and where it starts in ``plain``
    size = base = 0
    for line, kept in zip(raw, spans, strict=True):
        for a, b in [*kept, (len(line), len(line) + 1)]:  # the runs kept, then the line end
            if b > a:
                pieces.append(line[a:b] if b <= len(line) else "\n")
                reads.append(size)
                places.append(base + a)
                size += b - a
        base += len(line) + 1
    read = "".join(pieces)

    def place(at: int) -> int:
        run = bisect_right(reads, at) - 1
        return places[run] + at - reads[run]

    hits: list[tuple[int, int]] = []
    for value in values:
        pattern, at = (_loose(value) if len(value.split()) > 1 else re.compile(re.escape(value))), 0
        while hit := pattern.search(read, at):
            start, end = place(hit.start()), place(hit.end() - 1) + 1
            if end - start != hit.end() - hit.start():  # a comment lies inside it
                hits.append((start, end))
            at = hit.start() + 1
    # Places that overlap or touch are joined first: each long comment is copied once, however
    # many matches run across it, and the joined place still holds every one of them whole.
    joined: list[tuple[int, int]] = []
    for start, end in sorted(hits):
        if joined and start <= joined[-1][1]:
            joined[-1] = (joined[-1][0], max(joined[-1][1], end))
        else:
            joined.append((start, end))
    return joined


def _loose(value: str) -> re.Pattern[str]:
    return re.compile(r"\s+".join(re.escape(word) for word in value.split()))


def _cells(text: str) -> str:
    return " | ".join(cell for cell in markdown_read.split_cells(text) if cell)


def _tables(block: list[Line]) -> list[tuple[int, int, list[int]]]:
    """Each table as (header, delimiter, data rows). A table needs a delimiter row
    (``--- | ---``, outer pipes optional) of the header's width under a header row; a list item
    line is never a header."""
    found: list[tuple[int, int, list[int]]] = []
    taken: set[int] = set()
    for i, line in enumerate(block):
        text = line.text
        if line.fenced or i == 0 or not markdown_read.is_rule(text):
            continue
        header = block[i - 1]
        if header.fenced or not markdown_read.pipes(header.text) or markdown_read.LIST.match(header.text) or i - 1 in taken:
            continue
        if len(markdown_read.split_cells(header.text)) != len(markdown_read.split_cells(text)):
            continue  # a header and a delimiter of different widths are not a table
        rows: list[int] = []
        for j in range(i + 1, len(block)):
            if not _row(block, j):
                break
            rows.append(j)
        found.append((i - 1, i, rows))
        taken |= {i - 1, i, *rows}
    return found


class _Shown(HTMLParser):
    """The first letter or digit a reader sees: inline HTML tags (quoted attributes and all)
    dropped, character references read ("&#49;&#52;일" is "14일")."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.first = ""

    def handle_data(self, data: str) -> None:
        if not self.first:
            self.first = next((c for c in data if c.isalnum()), "")


def _dated(words: str) -> bool:
    """The words start with a date: the first letter or digit shown is a digit. Nothing shown
    within reach (a tag cut at the limit is not flushed as text) reads as main reads it."""
    shown = _Shown()
    shown.feed(words[:4000])  # a date comes first: no line's whole text is read
    if len(words) <= 4000:
        shown.close()
    return not shown.first or shown.first.isdigit()


def _marks(block: list[Line], skip: set[int], tabled: frozenset[int] = frozenset()) -> tuple[dict[int, int], set[int]]:
    """The lines that start a list item, with their column, and the lines that end the list going
    on; both readers use this one rule. As in Markdown, a number other than 1 right under a line of
    text goes on with that text ("2026. 12. 13." is a date) unless a numbered list is going on or
    it carries that list's numbering on (one more than its last number, in its column). A list
    goes on over blank lines until text comes back to its column; a thematic break
    (``- - -`` too, before it could read as a list mark) ends it, and any number may start a list
    right after one."""
    marks: dict[int, int] = {}
    ends: set[int] = set()
    ordered: bool | None = None  # the list going on: numbered, bulleted, or none
    start: int | None = None  # the outermost mark column since the last break: items end back there
    last: tuple[int, int] | None = None  # the last number used as a mark, and its column
    blank = False  # a blank line right above: any number may start a list
    gap = False  # a blank line since the item's last words: text back at the column ends it
    for i, line in enumerate(block):
        if i in skip:
            # An empty table's lines (a delimiter row alone too) are no criterion text: they stop
            # the numbering (no date under them starts a list) but end no item, the blank line
            # above them still counts. One right after a blank line at the margin ends the
            # numbered list and its numbering: no number right under the table goes on with it.
            if blank and markdown_read.column(line.text[: len(line.text) - len(line.text.lstrip())]) < 2:
                ordered, last = None, None
            blank = False
            continue
        if not line.text.strip() and not line.fenced:
            blank = gap = True
            continue
        if not line.fenced and markdown_read.BREAK.fullmatch(line.text):
            ends.add(i)
            ordered, last, start = None, None, None  # the numbering before a break is carried on by nothing after it
            blank = gap = True  # what follows a break starts afresh, as at the top of a block
            continue
        m = None if line.fenced else markdown_read.LIST.match(line.text)
        number = markdown_read.NUMBER.match(line.text, m.end(1)) if m else None
        digits = number.group(1).lstrip("0") or "0" if number else ""
        value = None if number is None else int(digits) if len(digits) <= 9 else -1  # -1: too long to go on with
        column = markdown_read.column(m.group(1)) if m else 0
        # Only the numbering, not a numbered list, to go on with (past a sub-list or a note):
        # a line goes on with it as the next number in its column whose first letter or digit is
        # no digit ("2. 14(금)", "2. **14일**", "2. <b>14일</b>" are dates); any other goes on with the text above it,
        # as main reads it.
        # "1" as written starts a list, as main reads it: "１" (full width) is no list start.
        carried = m is not None and value is not None and digits != "1" and not blank and i and not ordered
        if (
            m is not None and value is not None and carried
            and (last != (value - 1, column) or _dated(line.text[m.end() :]))
        ):
            m = None
        if m:
            marks[i] = column
            if start is None or column < start:
                start = column  # the first mark, or one further out: items end back at this column
            # A number carried on keeps only the numbering going: the next line must carry it too.
            ordered = number is not None and not carried
            if value is not None:
                last = (value, column)
            elif last and column <= last[1]:
                last = None  # bullets in the numbered list's column: that numbering is over
        elif gap:
            # Text back at the list's column ends the item (code by where its fence opens); only
            # text at the margin ends the numbering, so a note under an indented list does not.
            here = line.opened if line.fenced else markdown_read.column(line.text[: len(line.text) - len(line.text.lstrip())])
            if start is None or here <= start:
                ends.add(i)
            if not line.fenced and here < 2 and blank:
                # Only text right after the blank line ends the numbering: a note under an
                # empty table (no criterion text) ends the item but leaves the list going on.
                ordered = None
                if i in tabled or line.text.lstrip().startswith("|"):
                    last = None  # a table (outer pipes or not) is no note the next number goes on after
        blank = gap = False
    return marks, ends


def _list_items(block: list[Line], skip: set[int], plain: set[int], tabled: frozenset[int] = frozenset()) -> list[tuple[str, list[int]]]:
    found, ends = _marks(block, skip, tabled)
    if not found:
        return []
    # Each part between thematic breaks is a list of its own, with its own outermost column.
    # One pass in document order, so many breaks cost no more than their number.
    cuts = sorted(i for i in ends if not block[i].fenced and markdown_read.BREAK.fullmatch(block[i].text))
    part_of: dict[int, int] = {}
    tops: dict[int, int] = {}
    k = 0
    for i in sorted(found):
        while k < len(cuts) and cuts[k] < i:
            k += 1
        part_of[i], tops[k] = k, min(tops.get(k, found[i]), found[i])
    starts = {i for i, part in part_of.items() if found[i] == tops[part]}
    items: list[list[int]] = []
    current: list[int] | None = None
    for i, line in enumerate(block):
        if i in starts:
            current = [i]
            items.append(current)
        elif current is None or i in skip:
            continue
        elif i in ends:
            current = None
        elif line.text.strip():
            current.append(i)
    return [(" ".join(" ".join(block[i].text.split()) if i in plain else _text(block[i]) for i in item), item) for item in items]


def _text(line: Line) -> str:
    """A line's words; list and checkbox marks come off outside code only."""
    return " ".join(line.text.split()) if line.fenced else markdown_read.plain_text(line.text)


def _paragraphs(block: list[Line], skip: set[int], plain: set[int], drop: set[int]) -> list[tuple[str, list[int]]]:
    """Paragraphs; a line in ``plain`` (a number that is no list mark) keeps all its words, and a
    line in ``drop`` (a delimiter row outside a table: marks only) is left out of its paragraph."""
    groups: list[list[tuple[int, Line]]] = [[]]
    fence = 0
    for i, line in enumerate(block):
        if not line.text.strip() and not line.fenced or line.fence != fence or i in skip:
            groups.append([])  # each fence is its own paragraph, even right after another
        fence = line.fence
        if i not in skip and i not in drop and line.text.strip():
            groups[-1].append((i, line))
    return [(" ".join(" ".join(line.text.split()) if i in plain else _text(line) for i, line in group), [i for i, _ in group]) for group in groups]


def _row(block: list[Line], i: int) -> bool:
    return i < len(block) and not block[i].fenced and bool(block[i].text.strip()) and bool(markdown_read.pipes(block[i].text))


def _block_items(block: list[Line]) -> list[tuple[str, Source]]:
    """Each criterion of a block with the lines it is read from and how each is read: "w" (all
    its words), "t" (its words once the list marks come off) or "c" (its table cells)."""
    tables = _tables(block)
    taken = {i for header, rule, rows in tables for i in (header, rule, *rows)}
    # A table under a list item is part of that item; only a list-free block reads table rows.
    # Delimiter rows and rows of empty cells are left out (data rows too), and so is the header
    # of a table without data, so such a table adds nothing.
    rules = {i for i, line in enumerate(block) if not line.fenced and markdown_read.is_rule(line.text)}
    skip = set(rules)
    rows: list[tuple[str, list[int]]] = []
    for header, _, found in tables:
        data = [j for j in found if j not in rules and _cells(block[j].text)]
        skip |= set(found) - set(data)
        if not data:
            skip.add(header)
        rows += [(_cells(block[j].text), [j]) for j in data]
    marks, _ = _marks(block, skip, frozenset(taken))
    plain = {i for i, line in enumerate(block) if i not in marks and not line.fenced and markdown_read.LIST.match(line.text)}
    breaks = {i for i, line in enumerate(block) if not line.fenced and markdown_read.BREAK.fullmatch(line.text)}
    # A delimiter row with no header above it is no table, and no text either.
    for cells, found in ((False, _list_items(block, skip, plain, frozenset(taken))), (True, rows), (False, _paragraphs(block, taken, plain, rules | breaks))):
        read = [(" ".join(text.split()), lines) for text, lines in found]
        read = [(text, lines) for text, lines in read if text]
        if read:
            return [
                (text, tuple((block[i].number, "c" if cells else "w" if i in plain or block[i].fenced else "t") for i in lines))
                for text, lines in read
            ]
    return []


def _sourced(lines: list[Line]) -> list[tuple[str, Source]]:
    blocks: list[list[Line]] = [[]]
    for line in lines:
        if line.heading:
            blocks.append([])
        else:
            blocks[-1].append(line)
    return [item for block in blocks for item in _block_items(block)]


def items(lines: list[Line]) -> list[str]:
    """Between two headings: list items, else table data rows, else paragraphs; empty ones are
    dropped. The blocks are read one by one and joined in document order."""
    return [text for text, _ in _sourced(lines)]


def extract(content: str, secrets: tuple[str, ...] = ()) -> list[dict[str, str]]:
    """Every criterion, numbered. The caller masked the whole text; joining lines can bring a
    value split over two lines together, so each criterion is masked again before the cut."""
    return _numbered(items(section_lines(content)["acceptance"]), secrets)


def _numbered(found: list[str], secrets: tuple[str, ...]) -> list[dict[str, str]]:
    secrets = as_sent(secrets)
    masks = tuple(dict.fromkeys((*secrets, *(" ".join(value.split()) for value in secrets if value.strip()))))
    return numbered([str(redact(text, masks))[:TEXT_LIMIT] for text in found])


WITHHELD = "승인 뒤 등록된 값이 설계에 있어 이 기준 글은 뺐습니다. 설계 원문(approved_design)의 같은 순서 기준을 보세요."


def frozen(resolved: dict[str, object], secrets: tuple[str, ...]) -> list[dict[str, str]]:
    """The criteria a snapshot froze, numbered by place, as they may be shown now. A value
    registered after the snapshot may sit in a text cut at the limit, where masking the whole
    value no longer finds its piece: while the approved design holds such a value, every text is
    withheld (the IDs stay) and the design, masked whole when it is sent, is where to read them."""
    texts = resolved.get("design_criteria")
    found = [str(text) for text in cast(list[object], texts)] if isinstance(texts, list) else []
    design = resolved.get("design", "")
    if found and (holds(design, secrets) if isinstance(design, str) else holds_value(design, as_sent(secrets))):
        found = [WITHHELD] * len(found)
    return numbered(found)


def withheld_in(context: str, secrets: tuple[str, ...], masks: tuple[str, ...] = ()) -> str:
    """A prompt's JSON as it may be sent with the lists read now: when an approved design in it
    holds one of ``secrets`` (registered while the run went on, decoy forms included), every DC
    criterion text DevRoster gave Test Automation (the context's own ``acceptance_criteria``, or a
    session node's) is withheld and the IDs stay; when it holds one of ``masks`` (the registered
    values, no decoy forms), the design itself is sent masked (T-192). Otherwise the text is
    returned unchanged, byte for byte."""
    if '"approved_design"' not in context:
        return context
    try:
        data: object = json.loads(context)
    except ValueError:
        return context
    if not isinstance(data, dict):
        return context
    top = cast(dict[str, object], data)
    nodes = top.get("nodes")
    parts = [top, *(cast(dict[str, object], n) for n in cast(list[object], nodes) if isinstance(n, dict))] if isinstance(nodes, list) else [top]
    designs = [(part, design) for part in parts if isinstance(design := part.get("approved_design"), str)]
    changed = False
    if any(holds(design, secrets) for _, design in designs):
        for part in parts:
            criteria = part.get("acceptance_criteria")
            for item in cast(list[object], criteria) if isinstance(criteria, list) else []:
                entry = cast(dict[str, object], item) if isinstance(item, dict) else {}
                if str(entry.get("id", "")).startswith("DC-") and entry.get("text") != WITHHELD:
                    entry["text"], changed = WITHHELD, True
    for part, design in designs:
        if masks and holds(design, masks):
            part["approved_design"], changed = masked(design, masks), True
    return json.dumps(data, ensure_ascii=False) if changed else context


def numbered(texts: list[str]) -> list[dict[str, str]]:
    """Criteria numbered by their place (DC-01 ...). A snapshot keeps the texts only, so masking
    what is stored never turns two IDs into one (a value like ``01``)."""
    return [{"id": f"DC-{n:02d}", "text": str(text)} for n, text in enumerate(texts, 1)]


def check(content: str, secrets: tuple[str, ...] = ()) -> Check:
    lines, kinds, headings = _read(content)  # read once: the document can be long
    named = {name for _, _, names in headings for name in names}
    picked = _sections(lines, kinds, headings)
    read = {name: items(picked[name]) for name in LABELS}
    criteria = _numbered(read["acceptance"], secrets)
    filled = {name: bool(read[name]) for name in LABELS}
    missing = tuple(name for name in LABELS if not filled[name])
    empty = tuple(name for name in missing if name in named)
    return Check(missing, empty, tuple(criteria[:MAX_CRITERIA]), len(criteria) > MAX_CRITERIA)
