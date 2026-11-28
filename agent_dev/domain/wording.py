"""Wording edits (T-22 1/2): exact find-and-replace on the text people read, nothing else.

A wording edit makes new spec/mock revisions in which only display text differs. The rules
here prove that: replacements touch only the allowed places (D-22 ④), never an identifier,
never code, diagrams, quotes of the brief or link targets inside documents, and the result
has the same structure, ids, links and values as before. Whether the meaning stayed the same
is the user's confirmation, not something this module can know.
"""

import bisect
import copy
import re
import unicodedata

from agent_dev.domain.studio import (
    BRIEF_DOCUMENT,
    StudioError,
    skipped_documents,
    validate_mock,
    validate_specs,
)

MAX_PAIRS = 20
MAX_TEXT = 200
MAX_REPLACED = 500
CONTEXT = 30
# API/DB contracts and code values: names there are what the code uses (D-22 ④).
EXCLUDED_DOCUMENTS = (
    BRIEF_DOCUMENT,
    "인터페이스설계서",
    "엔티티관계모형기술서",
    "데이터베이스설계서",
    "코드공통코드정의서",
)
# Element kinds whose ``text`` is shown as words; elsewhere ``text`` is a value (an input's
# initial value, a metric's number…).
DISPLAY_KINDS = ("heading", "text", "button")
# Characters that make or change Markdown structure (code, links, HTML, tables, emphasis,
# headings): a wording edit neither adds nor removes them.
MARKDOWN = frozenset("`[]<>\\|*_~#&$")
_BOUNDARY = r"A-Za-z0-9_-"


def _odd_character(char):
    """Control, format and special space characters (anything but the plain space)."""
    category = unicodedata.category(char)
    return category in {"Cc", "Cf", "Zl", "Zp", "Co", "Cs"} or (category == "Zs" and char != " ")


_LONE_CR = re.compile(r"\r(?!\n)")


def _first_odd(document):
    """Where the first character Python and Markdown may read differently is, or None.

    Control, format and special space characters (the same rule as for pairs; tab, LF and a
    CR before LF excepted) and a lone CR. From there on nothing is replaced.
    """
    cr = _LONE_CR.search(document)
    first = cr.start() if cr else None
    for index, char in enumerate(document if first is None else document[:first]):
        if char not in "\t\n\r" and (char < " " or char > "~") and _odd_character(char):
            return index
    return first


def pairs(value):
    """Validated find/replace pairs: [{"old", "new"}], applied all at once."""
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_PAIRS:
        raise StudioError(f"바꿀 문구는 1~{MAX_PAIRS}쌍이어야 합니다.")
    result, seen = [], set()
    for item in value:
        if not isinstance(item, dict) or set(item) != {"old", "new"}:
            raise StudioError("바꿀 문구 형식이 잘못되었습니다.")
        old, new = item["old"], item["new"]
        if not isinstance(old, str) or not isinstance(new, str):
            raise StudioError("바꿀 문구 형식이 잘못되었습니다.")
        if not old.strip() or len(old) > MAX_TEXT or len(new) > MAX_TEXT:
            raise StudioError(f"찾을 문구는 비울 수 없고, 두 문구 모두 {MAX_TEXT}자 이하여야 합니다.")
        if any(c in old or c in new for c in "\r\n"):
            raise StudioError("문구 수정은 한 줄 안의 문구만 바꿉니다. 줄바꿈은 일반 수정으로 해주세요.")
        odd = [c for c in old + new if _odd_character(c)]
        if odd:
            raise StudioError(
                "문구 수정에는 제어 문자, 보이지 않는 문자, 특수 공백(전각·줄바꿈 없는 공백 등)을 쓸 수 없습니다. "
                f"문제 문자: U+{ord(odd[0]):04X}"
            )
        bad = sorted({c for c in old + new if c in MARKDOWN})
        if bad:
            raise StudioError(
                "문구 수정에는 Markdown 기호(" + " ".join(bad) + ")를 쓸 수 없습니다. 기호가 바뀌는 수정은 일반 수정으로 해주세요."
            )
        if old == new:
            raise StudioError(f"‘{old}’의 바꿀 문구가 같습니다.")
        if old in seen:
            raise StudioError(f"‘{old}’를 두 번 적었습니다.")
        seen.add(old)
        result.append({"old": old, "new": new})
    return result


def known_ids(spec, mock=None):
    """Every identifier a wording edit must never touch or invent."""
    ids = set()
    for requirement in spec.get("requirements", []):
        ids.add(requirement["id"])
        ids.update(f"{requirement['id']}:AC-{i + 1:02d}" for i in range(len(requirement.get("acceptance", []))))
    ids.update(s["id"] for s in spec.get("screens", []))
    ids.update(q["id"] for q in spec.get("questions", []))
    if mock:
        for screen in mock.get("screens", []):
            ids.add(screen["id"])
            for element in _walk(screen.get("elements", [])):
                ids.add(element["id"])
    return ids


def _walk(items):
    for item in items:
        yield item
        yield from _walk(item.get("children", []))


def _pattern(words):
    return re.compile("|".join(re.escape(w) for w in sorted(words, key=lambda w: (-len(w), w))))


_WORD = re.compile(rf"[{_BOUNDARY}]+")
_CRITERION = re.compile(r":AC-[0-9]{2}")


class _Found:
    """A found id, shaped like a regex match."""

    def __init__(self, value, start, end):
        self.value, self._start, self._end = value, start, end

    def start(self):
        return self._start

    def end(self):
        return self._end

    def span(self):
        return self._start, self._end

    def group(self, _=0):
        return self.value[self._start : self._end]


class _Ids:
    """Known ids found by one scan of words and a set lookup (linear in the text).

    An id counts only as a whole word (neighbours outside A-Z a-z 0-9 _ -); a criteria id
    ``REQ-x:AC-nn`` is the word plus its ``:AC-nn`` suffix.
    """

    def __init__(self, ids):
        self.ids = frozenset(ids)

    def finditer(self, value):
        for word in _WORD.finditer(value):
            criterion = _CRITERION.match(value, word.end())
            if criterion and value[word.start() : criterion.end()] in self.ids and (
                criterion.end() == len(value) or not _WORD.match(value, criterion.end())
            ):
                yield _Found(value, word.start(), criterion.end())
            elif word.group(0) in self.ids:
                yield _Found(value, word.start(), word.end())

    def search(self, value):
        return next(self.finditer(value), None)


# Requirement and screen ids follow a fixed form; text must not invent new ones either.
_ID_LIKE = re.compile(rf"(?<![{_BOUNDARY}])(?:REQ|SCR)-[A-Za-z0-9_-]+")
# Raw HTML whose content is code or verbatim text, protected across blank lines.
_HTML_ANY = re.compile(r"<[A-Za-z/!?]")
_QUOTES = re.compile(r"^(?:[ ]{0,3}>[ ]?)*")
_LIST = re.compile(r"(?:[-*+]|\d{1,9}[.)])[ ]+")


def _prefix(pattern, text):
    """The text an all-optional pattern matches at the start (always a match)."""
    match = pattern.match(text)
    return match.group(0) if match else ""


def _column(text):
    """(quote depth, container column, rest) of a line with tabs as four spaces.

    The container column is where list items and quotes put their content; the spaces a
    fence itself is indented by are not part of it (a closing fence counts from there).
    """
    text = text.expandtabs(4)
    quotes = _prefix(_QUOTES, text)
    pos, column = len(quotes), 0
    while True:  # walk by position: no copies of the rest of the line per marker
        start = pos
        while pos < len(text) and text[pos] == " ":
            pos += 1
        marker = _LIST.match(text, pos)
        if not marker:
            return quotes.count(">"), column, text[pos:]
        column, pos = column + marker.end() - start, marker.end()


def _opens(line):
    """(char, length, quote depth, container column) when the line opens a code fence."""
    depth, column, rest = _column(line)
    match = re.match(r"(`{3,}|~{3,})", rest)
    if not match:
        return None
    return (match.group(1)[0], len(match.group(1)), depth, column)


def _after_fence(line):
    """What follows the fence characters on a fence-like line."""
    rest = _column(line)[2]
    return re.sub(r"^(`{3,}|~{3,})", "", rest)


_DEFINITION_START = re.compile(r"^[ \t]*(?:>[ \t]?)*\[[^\]\n]+\]:", re.MULTILINE)
_DEFINITION = re.compile(r"^[ ]{0,3}\[([^\]\n]+)\]:[^\n]*", re.MULTILINE)
_BRACKET = re.compile(r"\[([^\[\]\n]*)\](?=(\[|\()?)")
_ADDRESSES = (
    re.compile(r"(?<![A-Za-z0-9])[A-Za-z][A-Za-z0-9+.-]{1,31}:[^\s]+"),  # URLs and other scheme: addresses
    re.compile(r"(?<![A-Za-z0-9])www\.[^\s]+"),  # www. autolinks
    re.compile(r"(?<![^\s@])[^\s@]+@[^\s@]+\.[^\s@]+"),  # e-mail addresses (token start only: linear)
)
_ATX_CLOSE = re.compile(r"(?<![ \t])[ \t]+#+[ \t]*\r?$", re.MULTILINE)  # starts only at a run's first blank
_PROTECTED = (
    _DEFINITION,  # reference definitions
    re.compile(r"^[ ]{0,3}>[^\n]*", re.MULTILINE),  # quotes (of the brief)
)


_QUOTE_LINE = re.compile(r"^[ ]{0,3}>", re.MULTILINE)
# Any block holding inline Markdown syntax (code spans, links, references, HTML, escapes)
# is left whole: parsing those exactly is where wording edits went wrong, and prose
# without them is what typo fixes are for.
_MARKUP = re.compile(r"[`\[\]<>\\*_~&$]")


def _blocks(document):
    """(start, end) of each paragraph-like block: lines between blank lines."""
    spans, start, offset = [], None, 0
    for line in document.splitlines(keepends=True):
        if line.strip():
            if start is None:
                start = offset
        elif start is not None:
            spans.append((start, offset))
            start = None
        offset += len(line)
    if start is not None:
        spans.append((start, offset))
    return spans


def _link_targets(document):
    """Every ``](…)`` destination with balanced parentheses; an unclosed one runs to the end."""
    spans, index = [], document.find("](")
    while index != -1:
        depth, cursor = 0, index + 1
        while cursor < len(document):
            char = document[cursor]
            if char == "\\":
                cursor += 2
                continue
            if char == "(":
                depth += 1
            elif char == ")":
                depth -= 1
                if depth == 0:
                    break
            cursor += 1
        spans.append((index, min(cursor + 1, len(document))))
        index = document.find("](", cursor)
    return spans


# The structural start of a line: indentation, quote, list, heading, rule and table marks
# (and leading numbers). A wording edit must leave it exactly as it was.
_LINE_PREFIX = re.compile(r"^[ \t>\-+*#=_|:~`.)0-9]*")


def _table_rule(line):
    """A table delimiter row (only pipes, dashes, colons and blanks, with a dash)."""
    return "-" in line and not line.strip(" \t|-:")


def _skeleton(document):
    """Per line: its exact structural start, blank or not, table rule or not, pipes, hard break."""
    return [
        (
            _prefix(_LINE_PREFIX, line),
            bool(line[len(_prefix(_LINE_PREFIX, line)) :].strip(" \t")),  # text left after the marks
            "|" in line and bool(line.rsplit("|", 1)[1].strip(" \t")),  # a cell after the last pipe
            bool(line.strip()),
            _table_rule(line),
            line.count("|"),
            line.endswith("  "),
        )
        for line in (raw.removesuffix("\r") for raw in document.split("\n"))
    ]


def check_structure(name, before, after):
    """Refuse a document whose lines start, split or tabulate differently after the edit."""
    old, new = _skeleton(before), _skeleton(after)
    if len(old) != len(new) or old != new:
        line = next((i + 1 for i, (a, b) in enumerate(zip(old, new, strict=False)) if a != b), min(len(old), len(new)))
        raise StudioError(
            f"{name} {line}번째 줄의 문서 구조(줄 시작 기호·빈 줄·표)가 바뀝니다. 이 수정은 일반 수정으로 해주세요."
        )


def _label(text):
    return " ".join(text.split()).casefold()


def protected_spans(document):
    """Code, diagrams, links and quotes in a Markdown document: never replaced.

    Conservative on purpose: anything that may be code or a link target (fenced or raw
    HTML code across blank lines, indented lines, any block with inline Markdown syntax,
    addresses) is left alone and reported, because a wording edit must never change what a
    document points to or runs.
    """
    # Any HTML (tags, comments): from the first one to the end of the document. What HTML
    # holds (code, markers that look like fences) cannot be told safely, so nothing after it
    # is replaced and the fence tracking below stops there.
    html = _HTML_ANY.search(document)
    odd = _first_odd(document)
    stop = min(html.start() if html else len(document), len(document) if odd is None else odd)
    definitions = _merged([
        (start, end) for start, end in _blocks(document) if _DEFINITION_START.search(document[start:end])
    ])
    spans, offset, fence = [], 0, None
    for line in document.splitlines(keepends=True):
        span = (offset, offset + len(line))
        offset += len(line)
        if span[0] >= stop:
            break
        if "`" not in line and "~" not in line:  # no fence can start or end here
            if fence is not None:
                spans.append(span)
            continue
        if fence is None and (re.match(r"(`{3,}|~{3,})", line) or _opens(line)) and _overlaps(span, definitions):
            spans.append((span[0], len(document)))  # a fence-like line inside a reference definition
            break
        if fence is not None:  # inside a fenced block opened at column 0
            spans.append(span)
            char, length = fence
            if re.fullmatch(rf"{re.escape(char)}{{{length},}}[ \t]*\r?\n?", line):
                fence = None
                continue
            other = _opens(line)
            if other and other[0] == char and other[1] >= length and not _after_fence(line).strip():
                # Could close the block in some reading (indented, in a container): from here on
                # nothing is certain, so nothing more is replaced.
                spans.append((span[0], len(document)))
                break
            continue
        plain = re.match(r"(`{3,}|~{3,})", line)
        if plain and plain.group(1)[0] == "`" and "`" in line[plain.end() :]:
            spans.append((span[0], len(document)))  # not a valid opener: what follows is unclear
            break
        if plain:
            fence = (plain.group(1)[0], len(plain.group(1)))
            spans.append(span)
        elif _opens(line):
            # A fence that is indented or inside a list or quote: where it ends depends on
            # containers this check does not track, so the rest of the document is left alone.
            spans.append((span[0], len(document)))
            break
    if html:
        spans.append((html.start(), len(document)))
    if odd is not None:
        spans.append((odd, len(document)))
    # Whole blocks holding a quote (lazy continuation lines belong to it), any HTML, or a
    # reference definition (its destination may be on the next line).
    for start, end in _blocks(document):
        block = document[start:end]
        if _MARKUP.search(block) or _QUOTE_LINE.search(block) or _DEFINITION_START.search(block):
            spans.append((start, end))
    spans += _link_targets(document)
    # Indented code, also inside lists and quotes and with tabs mixed in: any line whose
    # structural start holds four or more columns of blank space.
    offset = 0
    for line in document.splitlines(keepends=True):
        if "    " in _prefix(_LINE_PREFIX, line).expandtabs(4):
            spans.append((offset, offset + len(line)))
        offset += len(line)
    for pattern in _PROTECTED:
        spans += [m.span() for m in pattern.finditer(document)]
    # Addresses with the character on each side: whether text is an autolink depends on it.
    for pattern in _ADDRESSES:
        spans += [(max(0, m.start() - 1), m.end() + 1) for m in pattern.finditer(document)]
    # A closing # run of a heading with the blank before it (and the character before that).
    spans += [(max(0, m.start() - 1), m.end()) for m in _ATX_CLOSE.finditer(document)]
    # Reference links: the label in [text][label], and [label] / [label][] matching a definition.
    labels = {_label(m.group(1)) for m in _DEFINITION.finditer(document)}
    previous = None
    for match in _BRACKET.finditer(document):
        follows = match.group(2)
        if previous is not None and previous.end() == match.start():
            spans.append(match.span())  # second bracket of [text][label]
        elif follows != "(" and _label(match.group(1)) in labels:
            spans.append(match.span())
        previous = match if follows == "[" else None
    return spans


def _protected_text(document, spans=None):
    """The protected parts of a document, merged and in order: equal before and after an edit."""
    starts, ends = _merged(protected_spans(document) if spans is None else spans)
    return [document[start:end] for start, end in zip(starts, ends, strict=True)]


def _merged(spans):
    """Sorted, merged spans as (starts, ends) for bisect lookups."""
    merged = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [s for s, _ in merged], [e for _, e in merged]


def _overlaps(span, spans):
    """Whether ``span`` overlaps any of ``spans`` (a list, or the result of ``_merged``)."""
    starts, ends = spans if isinstance(spans, tuple) else _merged(spans)
    index = bisect.bisect_left(ends, span[0] + 1)
    return index < len(starts) and starts[index] < span[1]


class _Engine:
    def __init__(self, items, ids):
        self.table = {p["old"]: p["new"] for p in items}
        self.find = _pattern(self.table)
        self.ids = _Ids(ids)
        for new in self.table.values():
            hit = self.ids.search(new) or _ID_LIKE.search(new)
            if hit:
                raise StudioError(f"바꿀 문구에 ID ‘{hit.group(0)}’가 들어 있습니다. ID는 문구 수정으로 바꾸거나 만들 수 없습니다.")

    def hits(self, value):
        return list(self.find.finditer(value))

    def replace(self, value, protected=(), limit=None):
        """(new text, replaced, skipped): protected spans are left as they are.

        ``replaced`` holds (hit, start, end) with the replacement's place in the new text, so
        the preview shows each spot as it will really read after every pair is applied.
        """
        hits = self.hits(value)
        if not hits:
            return value, [], []
        id_matches = list(self.ids.finditer(value))
        id_spans = _merged([m.span() for m in id_matches])
        protected = _merged(protected)
        out, done, skipped, cursor, length = [], [], [], 0, 0
        for hit in hits:
            if limit is not None and len(done) >= limit + 1:
                raise StudioError(f"바뀌는 곳이 너무 많습니다({MAX_REPLACED}곳 이하). 일반 수정으로 진행해주세요.")
            if _overlaps(hit.span(), protected):
                skipped.append(hit)
                continue
            if _overlaps(hit.span(), id_spans):
                name = next(m.group(0) for m in id_matches if hit.start() < m.end() and m.start() < hit.end())
                raise StudioError(f"‘{hit.group(0)}’이(가) ID ‘{name}’와 겹칩니다. ID는 문구 수정으로 바꿀 수 없습니다.")
            kept, new = value[cursor : hit.start()], self.table[hit.group(0)]
            out += [kept, new]
            length += len(kept)
            done.append((hit, length, length + len(new)))
            length += len(new)
            cursor = hit.end()
        out.append(value[cursor:])
        result = "".join(out)
        if done and self.tokens(result) != self.tokens(value):
            raise StudioError(
                "바꾼 결과에서 ID나 주소(URL·이메일)가 바뀌거나 새로 생깁니다(앞뒤 글자와 붙는 경우 포함). 그 주변은 일반 수정으로 고쳐주세요."
            )
        return result, done, skipped

    def tokens(self, value):
        """Known ids, REQ-/SCR- forms and addresses in order: what a wording edit must keep."""
        found = [(m.start(), m.group(0)) for m in self.ids.finditer(value)]
        found += [(m.start(), m.group(0)) for m in _ID_LIKE.finditer(value)]
        for pattern in _ADDRESSES:  # an address must not grow into or swallow the text beside it
            found += [(m.start(), m.group(0)) for m in pattern.finditer(value)]
        return [token for _, token in sorted(found)]


def _samples(before, after, done):
    """Every replaced spot with its context, before and in the final text."""
    return [
        {
            "before": before[max(0, hit.start() - CONTEXT) : hit.end() + CONTEXT],
            "after": after[max(0, start - CONTEXT) : end + CONTEXT],
        }
        for hit, start, end in done
    ]


def _replace_document(engine, name, content, limit):
    """One document under the conservative protection rules; raises when an invariant breaks."""
    spans = protected_spans(content)
    after, done, skipped = engine.replace(content, spans, limit)
    if done and after != content:
        check_structure(name, content, after)
        if _protected_text(after) != _protected_text(content, spans):
            raise StudioError(
                f"{name}에서 바꾸지 않는 부분(코드·주소·링크·인용 등)의 경계가 바뀝니다. 이 수정은 일반 수정으로 해주세요."
            )
    return after, done, skipped


def document(name, content, items, ids=()):
    """Apply validated pairs to one Markdown document with the spec-document rules (T-22 2/2).

    Returns ``(text, count, samples, skipped)``; ``text`` is ``content`` when nothing changed.
    Raises StudioError when the result would break the document's structure or protected
    text, or when the pairs touch an identifier in ``ids``.
    """
    engine = _Engine(items, set(ids))
    after, done, skipped = _replace_document(engine, name, content, MAX_REPLACED)
    if len(done) > MAX_REPLACED:
        raise StudioError(f"{name}에서 바뀌는 곳이 너무 많습니다({MAX_REPLACED}곳 이하).")
    if not done or after == content:
        return content, 0, [], len(skipped)
    return after, len(done), _samples(content, after, done), len(skipped)


def plan(spec, mock, items, source):
    """What a wording edit changes, what it leaves alone, and the new payloads.

    ``spec``/``mock`` are the current confirmed payloads (``mock`` may be None); ``items``
    are validated pairs. Returns a dict with ``spec``/``mock`` (new payloads or None when
    that side is unchanged), ``changes``, ``documents``, ``excluded`` and ``replaced``.
    """
    engine = _Engine(items, known_ids(spec, mock))
    new_spec, new_mock = copy.deepcopy(spec), copy.deepcopy(mock) if mock else None
    changes, excluded, documents = [], [], []
    replaced = 0

    def edit(where, item_id, field, holder, key, extra=None):
        nonlocal replaced
        before = holder[key]
        after, done, _ = engine.replace(before, (), MAX_REPLACED - replaced)
        if done and after != before:
            replaced += len(done)
            change = {"where": where, "id": item_id, "field": field, "before": before, "after": after}
            changes.append(dict(change, **(extra or {})))
            holder[key] = after

    def leave(where, item_id, field, value, reason):
        count = len(engine.hits(value)) if isinstance(value, str) else 0
        if count:
            excluded.append({"where": where, "id": item_id, "field": field, "count": count, "reason": reason})

    for requirement in new_spec["requirements"]:
        rid = requirement["id"]
        edit("requirement", rid, "title", requirement, "title")
        edit("requirement", rid, "description", requirement, "description")
        for index in range(len(requirement["acceptance"])):
            edit("requirement", rid, "acceptance", requirement["acceptance"], index, {"index": index})
        leave("requirement", rid, "source_quote", requirement.get("source_quote"), "기획서 원문 근거")
    for screen in new_spec["screens"]:
        edit("screen", screen["id"], "title", screen, "title")
        edit("screen", screen["id"], "purpose", screen, "purpose")
    for question in new_spec.get("questions", []):
        for field in ("question", "answer"):
            leave("question", question["id"], field, question.get(field), "확인 질문과 답변")

    stand_ins = set(skipped_documents(new_spec)) | set(new_spec.get("failed_documents") or [])
    for name, content in new_spec["documents"].items():
        if name in EXCLUDED_DOCUMENTS:
            leave("document", name, "", content, "기획서 원문" if name == BRIEF_DOCUMENT else "API·DB·코드 값 문서")
            continue
        if name in stand_ins:
            leave("document", name, "", content, "작성하지 않았거나 생성에 실패한 문서")
            continue
        after, done, skipped = _replace_document(engine, name, content, MAX_REPLACED - replaced)
        if skipped:
            excluded.append(
                {"where": "document", "id": name, "field": "", "count": len(skipped), "reason": "코드·다이어그램·인용·링크"}
            )
        if done and after != content:
            replaced += len(done)
            documents.append(
                {
                    "name": name,
                    "count": len(done),
                    "samples": _samples(content, after, done),
                }
            )
            new_spec["documents"][name] = after

    if new_mock:
        for screen in new_mock["screens"]:
            edit("mock_screen", screen["id"], "title", screen, "title")
            for element in _walk(screen["elements"]):
                extra = {"screen": screen["id"]}
                edit("element", element["id"], "label", element, "label", extra)
                if "text" in element:
                    if element["kind"] in DISPLAY_KINDS:
                        edit("element", element["id"], "text", element, "text", extra)
                    else:
                        leave("element", element["id"], "text", element["text"], "입력 초기값·값")
                leave("element", element["id"], "placeholder", element.get("placeholder"), "입력 안내 문구")
                for field in ("options", "columns"):
                    for value in element.get(field, []):
                        leave("element", element["id"], field, value, "선택지·표 열")
                for row in element.get("rows", []):
                    for cell in row:
                        leave("element", element["id"], "rows", cell, "샘플 값")

    if replaced > MAX_REPLACED:
        raise StudioError(f"바뀌는 곳이 {replaced}곳으로 너무 많습니다({MAX_REPLACED}곳 이하). 일반 수정으로 진행해주세요.")
    if not replaced:
        raise StudioError("바꿀 수 있는 곳에서 찾을 문구를 찾지 못했습니다.")

    spec_changed = new_spec != spec
    mock_changed = bool(new_mock) and new_mock != mock
    check_shape(spec, new_spec, _spec_allowed)
    if mock:
        check_shape(mock, new_mock, _mock_allowed)
    if spec_changed:
        validate_specs(new_spec, source)
    if mock_changed:
        validate_mock(new_mock, new_spec)
    return {
        "spec": new_spec if spec_changed else None,
        "mock": new_mock if mock_changed else None,
        "changes": changes,
        "documents": documents,
        "excluded": excluded,
        "replaced": replaced,
    }


def _spec_allowed(path, parent):
    match path:
        case ("requirements", int(), "title" | "description"):
            return True
        case ("requirements", int(), "acceptance", int()):
            return True
        case ("screens", int(), "title" | "purpose"):
            return True
        case ("documents", str(name)):
            return name not in EXCLUDED_DOCUMENTS
    return False


def _mock_allowed(path, parent):
    if len(path) == 3 and path[0] == "screens" and path[2] == "title":
        return True
    if len(path) < 5 or path[0] != "screens" or path[2] != "elements":
        return False
    if path[-1] == "label":
        return True
    return path[-1] == "text" and parent.get("kind") in DISPLAY_KINDS


def check_shape(old, new, allowed, path=(), parent=None):
    """Raise unless ``new`` differs from ``old`` only in string leaves ``allowed`` accepts."""
    if type(old) is not type(new):
        raise StudioError("문구 수정이 구조를 바꾸려고 했습니다.")
    if isinstance(old, dict):
        if set(old) != set(new):
            raise StudioError("문구 수정이 구조를 바꾸려고 했습니다.")
        for key in old:
            check_shape(old[key], new[key], allowed, (*path, key), old)
    elif isinstance(old, list):
        if len(old) != len(new):
            raise StudioError("문구 수정이 구조를 바꾸려고 했습니다.")
        for index, (a, b) in enumerate(zip(old, new, strict=True)):
            check_shape(a, b, allowed, (*path, index), old)
    elif old != new and not (isinstance(old, str) and allowed(path, parent if isinstance(parent, dict) else {})):
        raise StudioError("문구 수정은 화면에 보이는 문구만 바꿀 수 있습니다.")


def check_spec_shape(old, new):
    """Raise unless two spec payloads differ only in the text a wording edit may change."""
    check_shape(old, new, _spec_allowed)


def check_mock_shape(old, new):
    """Raise unless two mock payloads differ only in the text a wording edit may change."""
    check_shape(old, new, _mock_allowed)


def _differences(old, new, path=(), parent=None):
    if isinstance(old, dict) and isinstance(new, dict):
        for key in old:
            if key in new:
                yield from _differences(old[key], new[key], (*path, key), old)
    elif isinstance(old, list) and isinstance(new, list):
        for index, (a, b) in enumerate(zip(old, new, strict=False)):
            yield from _differences(a, b, (*path, index), old)
    elif old != new:
        yield path, parent if isinstance(parent, dict) else {}, old, new


def field_changes(old_spec, new_spec, old_mock=None, new_mock=None):
    """Every allowed field that differs between two payloads of the same shape (T-22 2/2).

    Call after ``check_spec_shape``/``check_mock_shape``. Documents are listed by name only,
    never with their text. Element changes carry the screen they sit on.
    """
    changes = []
    for path, _, before, after in _differences(old_spec, new_spec):
        match path:
            case ("requirements", int(i), "title" | "description" as field):
                changes.append({"where": "requirement", "id": old_spec["requirements"][i]["id"], "field": field, "before": before, "after": after})
            case ("requirements", int(i), "acceptance", int(index)):
                changes.append({"where": "requirement", "id": old_spec["requirements"][i]["id"], "field": "acceptance", "index": index, "before": before, "after": after})
            case ("screens", int(i), "title" | "purpose" as field):
                changes.append({"where": "screen", "id": old_spec["screens"][i]["id"], "field": field, "before": before, "after": after})
            case ("documents", str(name)):
                changes.append({"where": "document", "id": name, "field": ""})
    if old_mock and new_mock:
        for path, parent, before, after in _differences(old_mock, new_mock):
            screen = old_mock["screens"][path[1]]["id"]
            if len(path) == 3:
                changes.append({"where": "mock_screen", "id": screen, "field": "title", "before": before, "after": after})
            else:
                changes.append(
                    {
                        "where": "element",
                        "id": parent.get("id", ""),
                        "field": path[-1],
                        "screen": screen,
                        "requirement_ids": list(parent.get("requirement_ids", [])),
                        "before": before,
                        "after": after,
                    }
                )
    return changes


def affected(spec, changes):
    """Requirement ids whose wording changed: their own text, or the screens that show them.

    Returns ``{requirement id: reason}`` with reason ``"requirement"`` or ``"screen"`` (own text
    wins). An element counts for its screen's requirements and its own. Documents alone affect
    nothing.
    """
    screens = {s["id"]: s.get("requirement_ids", []) for s in spec.get("screens", [])}
    result = {}
    for change in changes:
        if change["where"] == "requirement":
            result[change["id"]] = "requirement"
        elif change["where"] in {"screen", "mock_screen", "element"}:
            screen = change["id"] if change["where"] != "element" else change.get("screen", "")
            for rid in [*screens.get(screen, []), *change.get("requirement_ids", [])]:
                result.setdefault(rid, "screen")
    return result
