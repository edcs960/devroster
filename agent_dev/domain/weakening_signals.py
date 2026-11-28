"""Test-weakening signals in a change: removed assertions or tests, added skips, deleted test files.

Warnings only; nothing here blocks a review. Input is the change from the base commit to
the final working state (one entry per file, removed and added lines with their line
numbers). Rules are line based and per language. They compare counts and exact
(whitespace-normalized) text, so they cannot judge what an assertion means:

- an assertion removed and the identical one added in the same file (re-indented,
  reordered, wrapped in a block) cancels silently;
- an identical one added in another test file of the same module turns the warning into
  a notice ("moved, probably"); another module never cancels;
- a commented-out assertion is not an assertion, so commenting one out still warns;
- removed assertions not outnumbering added ones in a file is a notice ("changed");
- folding assertions into a helper or merging tests into a parametrized one still warns.
"""

from __future__ import annotations

import re
from collections import Counter, deque
from dataclasses import dataclass, field
from pathlib import PurePosixPath

MAX_EXAMPLES = 20
MAX_ITEMS = 200
MAX_NAMES = 50

_LANG = {
    ".py": "py",
    ".js": "js", ".jsx": "js", ".ts": "js", ".tsx": "js", ".mjs": "js", ".cjs": "js",
    ".go": "go",
    ".java": "jvm", ".kt": "jvm",
    ".cs": "cs",
    ".rs": "rs",
    ".rb": "rb",
}
_TEST_DIRS = {"test", "tests", "__tests__", "spec", "specs", "testing"}
_TEST_NAME = re.compile(
    r"(?:test_.+\.py|.+_test\.py|conftest\.py"
    r"|.+\.(?:test|spec)\.(?:js|jsx|ts|tsx|mjs|cjs)"
    r"|.+_test\.go"
    r"|.+(?:Test|Tests|IT)\.(?:java|kt)"
    r"|.+Tests?\.cs"
    r"|.+_(?:spec|test)\.rb)"
)
_CONFIG_NAME = re.compile(
    r"(?:conftest\.py|pytest\.ini|tox\.ini|\.mocharc(?:\..+)?"
    r"|(?:jest|vitest|playwright|cypress)\.config\.(?:js|ts|mjs|cjs|mts|cts|json)|karma\.conf\.(?:js|ts))"
)
# pyproject.toml / setup.cfg are test configuration only where a changed line says so.
_SHARED_CONFIG = {"pyproject.toml", "setup.cfg"}
_CONFIG_WORDS = re.compile(
    r"pytest|addopts|testpaths|python_files|python_functions|python_classes|norecursedirs|--deselect|--ignore|\bmarkers\b"
)
# conftest.py is test code, and also where collection is narrowed.
_CONFTEST_WORDS = re.compile(r"collect_ignore|pytest_collection_modifyitems|pytest_ignore_collect|deselect|addopts")

_B = r"(?<![\w$])"  # not preceded by an identifier character
_ASSERT = {
    "py": re.compile(
        _B + r"(?:assert\b|(?:self|cls)\.(?:assert\w*|fail\w*)\s*\(|pytest\.(?:raises|fail|warns)\s*\("
        r"|\w+\.assert_\w+\s*\()"
    ),
    "js": re.compile(_B + r"(?:expect\s*[(.]|assert\s*[(.]|should\s*\.|t\.(?:is|not|deepEqual|true|false|throws|ok|equal)\w*\s*\()"),
    "go": re.compile(
        _B + r"(?:t\.(?:Error|Errorf|Fatal|Fatalf|Fail|FailNow)\s*\(|(?:assert|require)\.[A-Z]\w*\s*\()"
    ),
    "jvm": re.compile(_B + r"(?:assert[A-Z]\w*\s*\(|Assert(?:ions)?\.\w+\s*\(|assert\s|fail\s*\(|verify\s*\()"),
    "cs": re.compile(_B + r"(?:Assert\.\w+\s*\(|\w+\.Should\(\)|Debug\.Assert\s*\()"),
    "rs": re.compile(_B + r"(?:assert(?:_eq|_ne)?!|panic!)"),
    "rb": re.compile(_B + r"(?:expect\s*[({]|assert(?:_\w+)?\b|refute(?:_\w+)?\b|\.should\b)"),
}
_SKIP = {
    "py": re.compile(
        r"pytest\.mark\.(?:skip|xfail)\b|" + _B + r"pytest\.(?:skip|xfail)\s*\(|unittest\.(?:skip|expectedFailure)\b"
        r"|@(?:skip|expectedFailure)\b(?!If|Unless)|\.skipTest\s*\(|raise\s+(?:unittest\.)?SkipTest\b"
    ),
    "js": re.compile(
        # Modifier chains count too: test.concurrent.skip.each(...), it.failing.only(...)
        _B + r"(?:it|test|describe|context|suite|bench)(?:\.\w{1,20}){0,4}?\.(?:skip|only|todo|fails)\b"
        r"|" + _B + r"(?:x|f)(?:it|test|describe|context)\s*\("
    ),
    "go": re.compile(_B + r"t\.Skip(?:f|Now)?\s*\("),
    "jvm": re.compile(r"@(?:Disabled|Ignore)\b|" + _B + r"assumeTrue\s*\(\s*false\b"),
    "cs": re.compile(r"\[\s*(?:Ignore|Skip)\b|\bSkip\s*=\s*(?!null\b)\S"),
    "rs": re.compile(r"#\[\s*ignore\b"),
    "rb": re.compile(_B + r"(?:xit|xdescribe|xcontext|skip|pending)\b"),
}
_CONDITIONAL_SKIP = {
    "py": re.compile(
        r"pytest\.mark\.skipif\b|" + _B + r"pytest\.importorskip\s*\(|unittest\.skip(?:If|Unless)\b|@skip(?:If|Unless)\b"
    ),
    "js": re.compile(_B + r"(?:it|test|describe)(?:\.\w{1,20}){0,4}?\.(?:skipIf|runIf)\b"),
    "go": re.compile(r"(?!x)x"),
    "jvm": re.compile(r"@(?:Disabled|Enabled)(?:If|On)\w*|" + _B + r"assume(?:True|False|That)\s*\("),
    "cs": re.compile(r"(?!x)x"),
    "rs": re.compile(r"(?!x)x"),
    "rb": re.compile(r"(?!x)x"),
}
_NAME = {
    "py": re.compile(r"^\s*(?:async\s+)?def\s+(test\w*)\s*\("),
    "js": re.compile(_B + r"(?:it|test)(?:\.\w+)?\s*\(\s*(['\"`])(.{1,200}?)\1"),
    "go": re.compile(r"^\s*func\s+((?:Test|Benchmark|Fuzz)\w*)\s*\("),
    "jvm": re.compile(r"^\s*(?:(?:public|private|protected|internal)\s+)?(?:void|fun)\s+(test\w*|`[^`]{1,200}`)\s*\("),
    "cs": re.compile(r"(?!x)x"),
    "rs": re.compile(r"(?!x)x"),
    "rb": re.compile(_B + r"it\s+(['\"])(.{1,200}?)\1"),
}
_LABELS = {
    "assertions_reduced": "assert 감소",
    "assertions_moved": "다른 파일로 옮긴 것으로 보이는 assert",
    "assertions_changed": "assert 바뀜",
    "tests_removed": "테스트 삭제",
    "skip_added": "건너뛰기 추가",
    "skip_added_conditional": "조건부 건너뛰기 추가",
    "test_file_deleted": "테스트 파일 삭제",
    "test_file_moved": "다른 파일로 옮긴 것으로 보이는 테스트 파일 삭제",
    "test_file_renamed_out": "테스트가 아닌 이름으로 바꿈",
    "test_file_type_changed": "테스트 파일을 링크 등 다른 형식으로 바꿈",
    "code_wrapped_in_comment": "블록 주석·문자열 경계 변경(기존 코드가 주석이 될 수 있음)",
    "test_asset_changed": "테스트 자료 변경",
    "test_config_changed": "테스트 설정 변경",
    "incomplete": "일부만 검사",
}
WARNINGS = {
    "assertions_reduced",
    "tests_removed",
    "skip_added",
    "test_file_deleted",
    "test_file_renamed_out",
    "test_file_type_changed",
    "code_wrapped_in_comment",
}
LABELS = dict(_LABELS)


@dataclass
class FileChange:
    """One file of the change from base to the final working state."""

    module: str
    path: str
    status: str  # A, M, D, R, T (type change, e.g. replaced by a symlink; not read). Copies count as A.
    old_path: str | None = None
    removed: list = field(default_factory=list)  # [(old_line, text)]
    added: list = field(default_factory=list)  # [(new_line, text)]
    incomplete: bool = False  # patch truncated, binary or not read
    sections: dict = field(default_factory=dict)  # (side, line) -> [section] of shared config files


def kind_of(path: str | None) -> str | None:
    """"test" (runnable test code), "config", "asset" (other files under a test folder) or None."""
    if not path:
        return None
    pure = PurePosixPath(path)
    name = pure.name
    if _CONFIG_NAME.fullmatch(name) and name != "conftest.py":
        return "config"
    if name in _SHARED_CONFIG:
        return "shared_config"
    in_test_dir = any(part.lower() in _TEST_DIRS for part in pure.parts[:-1])
    if _TEST_NAME.fullmatch(name) or in_test_dir and pure.suffix in _LANG:
        return "test"
    if in_test_dir or "__snapshots__" in pure.parts or pure.suffix == ".snap":
        return "asset"
    return None


def language(path: str) -> str | None:
    return _LANG.get(PurePosixPath(path).suffix)


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip()).rstrip(";,").rstrip()


def _comment(lang: str, stripped: str) -> bool:
    """A whole-line comment. A closed leading block comment with code after it
    (`/* flaky */ describe.skip(...)`) is code."""
    for begin, end in (("/*", "*/"), ("<!--", "-->")):
        if stripped.startswith(begin):
            close = stripped.find(end, len(begin))
            return close == -1 or not stripped[close + len(end) :].strip()
    if stripped.startswith(("//", "*")):
        return True
    if stripped.startswith("#"):
        return not (lang == "rs" and stripped.startswith(("#[", "#!")))
    return lang == "py" and stripped.startswith(('"""', "'''"))


_LINE_COMMENT = {"py": "#", "rb": "#"}  # every other language here uses // (and /* */)
_QUOTES = {"rs": '"'}  # Rust ' starts lifetimes as often as chars


def _code(lang: str, text: str) -> str:
    """The code of a line: string contents blanked and the trailing comment dropped, so an
    assertion turned into text (`print("assert x")`, `pass  # assert x`) is not code any more.
    Quotes stay, so `Skip = "..."` and `it.skip('...')` still read as code."""
    marker, quotes = _LINE_COMMENT.get(lang, "//"), _QUOTES.get(lang, "\"'`")
    out, quote, index = [], "", 0
    while index < len(text):
        char = text[index]
        if quote:
            if char == "\\":
                out.append("  ")
                index += 2
                continue
            if char == quote:
                quote = ""
                out.append(char)
            else:
                out.append(" ")
        elif char in quotes:
            quote = char
            out.append(char)
        elif text.startswith(marker, index) or marker == "//" and text.startswith("/*", index):
            break
        else:
            out.append(char)
        index += 1
    return "".join(out)


def _matches(pattern, lang: str, text: str, code: bool = False) -> bool:
    """Whether a (non-comment) line matches. When unsure, the rules lean towards a warning:
    removed assertions and skips match anywhere in the line, while added assertions, which
    offset removals, count only in real code (``code=True``: strings and trailing comments
    blanked, see ``_code``)."""
    stripped = text.strip()
    if not stripped or _comment(lang, stripped):
        return False
    return bool(pattern.search(_code(lang, stripped) if code else stripped))


def _names(lang: str, lines) -> list:
    pattern, found = _NAME[lang], []
    for line, text in lines:
        stripped = text.strip()
        if not stripped or _comment(lang, stripped):
            continue
        match = pattern.search(text)
        if match:
            found.append((line, text, match.group(match.lastindex or 1)))
    return found


def _cancel(removed, added, key):
    """Multiset cancel of identical items; returns what is left on each side."""
    pool = Counter(key(item) for item in added)
    left_removed = []
    for item in removed:
        if pool[key(item)]:
            pool[key(item)] -= 1
        else:
            left_removed.append(item)
    used = Counter(key(item) for item in added)
    used.subtract(pool)
    left_added = []
    for item in added:
        if used[key(item)]:
            used[key(item)] -= 1
        else:
            left_added.append(item)
    return left_removed, left_added


def _examples(side, lines):
    return [{"side": side, "line": line, "text": text} for line, text in lines[:MAX_EXAMPLES]]


@dataclass
class _Parsed:
    change: FileChange
    lang: str | None
    removed_asserts: list
    added_asserts: list
    removed_names: list
    added_names: list


def _parse(change: FileChange) -> _Parsed:
    lang = language(change.path) or language(change.old_path or "")
    if lang is None:
        return _Parsed(change, None, [], [], [], [])
    pattern = _ASSERT[lang]
    return _Parsed(
        change,
        lang,
        [(n, t) for n, t in change.removed if _matches(pattern, lang, t)],
        [(n, t) for n, t in change.added if _matches(pattern, lang, t, code=True)],
        _names(lang, change.removed),
        _names(lang, change.added),
    )


def _item(kind, change: FileChange, **extra):
    base = {
        "kind": kind,
        "level": "warning" if kind in WARNINGS else "notice",
        "label": LABELS[kind],
        "module": change.module,
        "path": change.path,
        "old_path": change.old_path,
    }
    base.update(extra)
    base.setdefault("examples", [])
    return base


def signals(changes: list[FileChange], unchecked: int = 0) -> dict:
    """Signals for one change. ``unchecked`` counts test files that were not read at all."""
    items: list = []
    tests = [c for c in changes if "test" in (kind_of(c.path), kind_of(c.old_path))]
    parsed = [_parse(c) for c in tests]
    by_module: dict = {}
    for entry in parsed:
        by_module.setdefault(entry.change.module, []).append(entry)

    for module_entries in by_module.values():
        items.extend(_module_signals(sorted(module_entries, key=lambda e: e.change.path)))

    for change in changes:
        kinds = (kind_of(change.path), kind_of(change.old_path))
        if "test" in kinds:
            if PurePosixPath(change.path).name == "conftest.py":
                lines = _config_lines(change, _CONFTEST_WORDS)
                if lines:
                    items.append(_config_item(change, lines))
            continue
        if change.incomplete and ({"config", "shared_config"} & set(kinds)):
            # A cut configuration patch may hide its test settings past the cut.
            items.append(_item("incomplete", change, unchecked=0))
        if "config" in kinds or "shared_config" in kinds and _config_lines(change):
            lines = _config_lines(change) if "shared_config" in kinds else None
            items.append(_config_item(change, lines))
        elif "asset" in kinds:
            items.append(_item("test_asset_changed", change, status=change.status))

    if unchecked:
        items.append(
            {
                "kind": "incomplete",
                "level": "notice",
                "label": LABELS["incomplete"],
                "module": "",
                "path": "",
                "old_path": None,
                "unchecked": unchecked,
                "examples": [],
            }
        )
    items.sort(key=lambda i: (i["level"] != "warning", i["module"], i["path"], i["kind"]))
    truncated = len(items) > MAX_ITEMS
    items = items[:MAX_ITEMS]
    return {
        "items": items,
        "warnings": sum(i["level"] == "warning" for i in items),
        "notices": sum(i["level"] == "notice" for i in items),
        "checked": len(tests),
        "truncated": truncated,
        "complete": not unchecked and not any(c.incomplete for c in changes),
    }


def _config_lines(change: FileChange, words=_CONFIG_WORDS):
    return [
        (side, line, text)
        for side, lines in (("old", change.removed), ("new", change.added))
        for line, text in lines
        if words.search(text) or words.search(change.sections.get((side, line), ""))
    ]


def _config_item(change, lines):
    if lines is None:
        lines = [("old", n, t) for n, t in change.removed] + [("new", n, t) for n, t in change.added]
    examples = [{"side": side, "line": line, "text": text} for side, line, text in lines[:MAX_EXAMPLES]]
    return _item("test_config_changed", change, status=change.status, examples=examples)


def _module_signals(entries):
    """Same-file cancel first, then each added assertion is move evidence for at most one removal."""
    key = lambda item: normalize(item[1])
    left = {}
    for entry in entries:
        if entry.lang is None:
            left[id(entry)] = ([], [])
        elif entry.change.status == "D":
            left[id(entry)] = (list(entry.removed_asserts), [])
        else:
            left[id(entry)] = _cancel(entry.removed_asserts, entry.added_asserts, key)
    # Assertions added in one file and removed in another of the same module: consumed once.
    pool: dict = {}
    for entry in entries:
        for item in left[id(entry)][1]:
            pool.setdefault(key(item), deque()).append((entry, item))
    moved: dict = {id(entry): [] for entry in entries}
    moved_to: dict = {id(entry): set() for entry in entries}
    used: set = set()  # ids of added items already used as move evidence
    for entry in entries:
        for item in left[id(entry)][0]:
            # Same-file cancel already removed identical lines, so a candidate is always
            # another file's; each one is taken once (linear in the number of lines).
            candidates = pool.get(key(item))
            if candidates:
                owner, candidate = candidates.popleft()
                used.add(id(candidate))
                moved[id(entry)].append(item)
                moved_to[id(entry)].add(owner.change.path)
    rest = {}
    for entry in entries:
        removed, added = left[id(entry)]
        taken = Counter(key(i) for i in moved[id(entry)])
        removed_rest = []
        for item in removed:
            if taken[key(item)]:
                taken[key(item)] -= 1
            else:
                removed_rest.append(item)
        added_rest = [item for item in added if id(item) not in used]
        rest[id(entry)] = (removed_rest, added_rest)
    names = _name_moves(entries)
    out = []
    for entry in entries:
        out.extend(_file_signals(entry, rest[id(entry)], moved[id(entry)], sorted(moved_to[id(entry)]), names[id(entry)]))
    return out


def _name_moves(entries):
    """Removed test names left after the same file, then each new name elsewhere used once."""
    name = lambda item: item[2]
    left = {}
    for entry in entries:
        if entry.change.status == "D":
            left[id(entry)] = (list(entry.removed_names), [])
        else:
            left[id(entry)] = _cancel(entry.removed_names, entry.added_names, name)
    pool: dict = {}
    for entry in entries:
        for item in left[id(entry)][1]:
            pool.setdefault(name(item), deque()).append((entry, item))
    used: set = set()
    gone: dict = {id(entry): [] for entry in entries}
    for entry in entries:
        for item in left[id(entry)][0]:
            candidates = pool.get(name(item))
            if candidates:  # never the same file: identical names there were cancelled
                used.add(id(candidates.popleft()[1]))
            else:
                gone[id(entry)].append(item)
    return {
        id(entry): (gone[id(entry)], [item for item in left[id(entry)][1] if id(item) not in used])
        for entry in entries
    }


def _file_signals(entry: _Parsed, rest, moved_lines, moved_to, names_left):
    change, out = entry.change, []
    if change.incomplete:
        out.append(_item("incomplete", change, unchecked=0))
    if change.status == "T":
        # The test is no longer a regular file; its new target is never read.
        out.append(_item("test_file_type_changed", change))
        return out
    if entry.lang is None:
        if change.status == "D":
            out.append(_item("test_file_deleted", change, removed=0, moved=0, names=[]))
        return out

    if change.status == "R" and kind_of(change.old_path) == "test" and kind_of(change.path) != "test":
        out.append(_item("test_file_renamed_out", change))

    if change.status == "D":
        removed = entry.removed_asserts
        names = [name for _, _, name in names_left[0]]
        if not removed and not entry.removed_names and PurePosixPath(change.path).name == "__init__.py":
            # Only a package marker is treated as a support file; any other code file under a
            # test folder may hold tests these rules cannot name (e.g. C# [Fact] methods).
            out.append(_item("test_asset_changed", change, status="D"))
            return out
        moved = len(moved_lines)
        kind = "test_file_moved" if removed and moved * 5 >= len(removed) * 4 and not names else "test_file_deleted"
        out.append(
            _item(
                kind,
                change,
                removed=len(removed),
                moved=moved,
                moved_to=moved_to[:MAX_NAMES],
                names=names[:MAX_NAMES],
                examples=_examples("old", removed),
            )
        )
        return out

    removed, added = rest
    if moved_lines:
        out.append(
            _item(
                "assertions_moved",
                change,
                removed=len(moved_lines),
                moved_to=moved_to[:MAX_NAMES],
                examples=_examples("old", moved_lines),
            )
        )
    if len(removed) > len(added):
        out.append(
            _item(
                "assertions_reduced",
                change,
                removed=len(removed),
                added=len(added),
                examples=_examples("old", removed) + _examples("new", added),
            )
        )
    elif removed:
        out.append(
            _item(
                "assertions_changed",
                change,
                removed=len(removed),
                added=len(added),
                examples=_examples("old", removed) + _examples("new", added),
            )
        )

    gone, new = names_left
    if gone:
        # A renamed test looks the same as a removed one plus a new one; the new names are
        # shown next to the warning so the reviewer can tell.
        out.append(
            _item(
                "tests_removed",
                change,
                names=[name for _, _, name in gone][:MAX_NAMES],
                added_names=[name for _, _, name in new][:MAX_NAMES],
                examples=_examples("old", [(n, t) for n, t, _ in gone]),
            )
        )

    # Boundaries added around existing code, or removed so that code falls into a comment.
    wrapped = _wrapped(entry.lang, change.added, change.removed)
    unwrapped = _wrapped(entry.lang, change.removed, change.added)
    if wrapped or unwrapped:
        out.append(
            _item(
                "code_wrapped_in_comment",
                change,
                count=len(wrapped) + len(unwrapped),
                examples=_examples("new", wrapped) + _examples("old", unwrapped),
            )
        )
    out.extend(_skip_signals(entry))
    return out


_TRIPLE = ('"""', "'''")
_BLOCK_LANGS = {"js", "go", "jvm", "cs", "rs"}


def _boundary(lang, text):
    """("open"|"close"|"both", ...) when the line opens or closes a block comment (Python: a
    triple-quoted string) without closing it on the same line, else None."""
    stripped = text.strip()
    if lang == "py":
        return "both" if any(stripped.count(q) % 2 for q in _TRIPLE) else None
    if lang == "rb":  # =begin / =end must start the line
        return "open" if re.match(r"=begin\b", text) else "close" if re.match(r"=end\b", text) else None
    start, end = stripped.find("/*"), stripped.rfind("*/")
    if start != -1 and "*/" not in stripped[start + 2 :]:
        return "open"
    if end != -1 and "/*" not in stripped[:end]:
        return "close"
    return None


def _wrapped(lang, added, removed=()):
    """Added block-comment (or Python triple-quote) boundaries that are not one wholly new
    block. Wrapping an existing test in `/*` ... `*/`, or moving an existing `*/` below it,
    turns the test off without removing a line, so such a boundary is a warning; a new JSDoc
    or docstring (every line between its boundaries added) is not, unless a line inside it is
    a line the other side holds (existing code re-indented into the comment). Called with the
    sides swapped, it checks removed boundaries the same way."""
    if lang not in {"py", "rb"} and lang not in _BLOCK_LANGS:
        return []
    numbers = {n for n, _ in added}
    text_of = dict(added)
    old = {normalize(t) for _, t in removed if re.search(r"\w", t)}
    marks = [(n, t, _boundary(lang, t)) for n, t in added]
    marks = [m for m in marks if m[2]]
    found, index = [], 0
    while index < len(marks):
        first = marks[index]
        if index + 1 < len(marks):
            second = marks[index + 1]
            pair = first[2] in {"open", "both"} and second[2] in {"close", "both"}
            inside = range(first[0] + 1, second[0])
            if pair and all(n in numbers for n in inside) and not any(normalize(text_of[n]) in old for n in inside):
                index += 2
                continue
        found.append((first[0], first[1]))
        index += 1
    return found


def _skip_signals(entry: _Parsed):
    change, lang, out = entry.change, entry.lang, []
    assert lang is not None
    key = lambda item: normalize(item[1])
    hard, soft = _SKIP[lang], _CONDITIONAL_SKIP[lang]
    for kind, pattern in (("skip_added", hard), ("skip_added_conditional", soft)):
        removed = [(n, t) for n, t in change.removed if _matches(pattern, lang, t)]
        added = [(n, t) for n, t in change.added if _matches(pattern, lang, t)]
        if kind == "skip_added_conditional":
            # Any unconditional skip on the line wins, even next to a condition or a string
            # that mentions one, so it can never be hidden as a mere notice.
            added = [(n, t) for n, t in added if not _matches(hard, lang, t)]
        _, left = _cancel(removed, added, key)
        if left:
            out.append(_item(kind, change, count=len(left), examples=_examples("new", left)))
    return out
