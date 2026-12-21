"""Markdown reading shared by design criteria (T-173, T-192): comments and code fences found in
one pass, list and checkbox marks, table cells and delimiter rows. Pure functions over text.
"""

import re
from bisect import bisect_left, bisect_right

OPEN = re.compile(r"\s*(?:(?:[-*+]|\d+[.)])\s+)?(`{3,}|~{3,})")  # a fence may start a list item
LIST = re.compile(r"(\s*)(?:[-*+]|\d+[.)])(?:\s+|$)")
NUMBER = re.compile(r"(\d+)[.)]")
BREAK = re.compile(r" {0,3}([-*_])(?:[ \t]*\1){2,}[ \t]*")
BULLET = re.compile(r"[-*+](?:\s+|$)")
BOX = re.compile(r"\[[ xX]\](?:\s+|$)")
CELL_RULE = re.compile(r":?-+:?")
LINE_END = re.compile(r"\r\n|\r|\n")  # Markdown's line ends only: U+2028 and the like are text
CLOSE = re.compile(r"\s*(`{3,}|~{3,})\s*")


def scan(raw: list[str]) -> tuple[list[str], list[int], list[list[tuple[int, int]]]]:
    """Lines with HTML comments taken out, for each line 0 (text), -1 (a fence line) or the
    number of the fence it is inside, and the spans of each line that are kept. Comments and fences are read in one pass, so a fence inside
    a comment is comment and a ``<!--`` inside code (a fence or inline code) is code. A fence
    (indented, or right after a list mark) closes with the same character at least as long. A
    comment that starts after text on its line must close on that line. A fence or a comment that
    never closes is plain text, so an unbalanced one in a pasted brief hides nothing after it."""
    joined = "\n".join(raw)
    starts = [0]
    for line in raw:
        starts.append(starts[-1] + len(line) + 1)
    lines, kinds = list(raw), [0] * len(raw)
    spans: list[list[tuple[int, int]]] = [[(0, len(line))] for line in raw]
    number, block, inside = 0, 0, False
    last_close = joined.rfind("-->")
    closers: dict[str, list[tuple[int, int]]] = {"`": [], "~": []}
    for n, text in enumerate(raw):
        if found := CLOSE.fullmatch(text):
            closers[found.group(1)[0]].append((n, len(found.group(1))))
    # The longest closing fence from each place on: a fence with nothing long enough after it is
    # known at once, and a search that starts always ends at its close, past which the next
    # opening fence lies, so every closing fence is passed over once in all.
    longest: dict[str, list[int]] = {}
    for char, found_closers in closers.items():
        tail = [0] * (len(found_closers) + 1)
        for k in range(len(found_closers) - 1, -1, -1):
            tail[k] = max(tail[k + 1], found_closers[k][1])
        longest[char] = tail
    while number < len(raw):
        line = raw[number]
        opened = None if inside else OPEN.match(line)
        if opened and opened.group(1)[0] == "`" and "`" in line[opened.end() :]:
            opened = None  # ```name``` on one line is inline code, not a fence
        if opened:
            fence = opened.group(1)
            char, size = fence[0], len(fence)
            end = None
            k = bisect_right(closers[char], (number, size + 10**9))
            if longest[char][k] >= size:
                while closers[char][k][1] < size:
                    k += 1
                end = closers[char][k][0]
            if end is not None:
                block += 1
                kinds[number] = kinds[end] = -1
                kinds[number + 1 : end] = [block] * (end - number - 1)
                number = end + 1
                continue
        out: list[tuple[int, int]] = []
        pos, lead, line_close, tick_runs = 0, len(line) - len(line.lstrip()), line.rfind("-->"), ticks(line)
        while pos < len(line):
            if inside:
                close_at = line.find("-->", pos)
                if close_at < 0:
                    break
                pos, inside = close_at + 3, False
                continue
            open_at = comment_start(line, pos, tick_runs)
            if open_at < 0:
                out.append((pos, len(line)))
                break
            if open_at > lead:
                # Started after text on its line: a comment only if it closes on that line, so a
                # marker in a title or a one-line requirement never hides the sections after it.
                if open_at + 4 <= line_close:
                    out.append((pos, open_at))
                    pos, inside = open_at + 4, True
                else:
                    out.append((pos, open_at + 4))
                    pos = open_at + 4
            elif starts[number] + open_at + 4 > last_close:
                out.append((pos, len(line)))
                break
            else:
                out.append((pos, open_at))
                pos, inside = open_at + 4, True
        lines[number], spans[number] = "".join(line[a:b] for a, b in out), out
        number += 1
    return lines, kinds, spans


def ticks(line: str) -> tuple[list[tuple[int, int]], list[int | None]]:
    """The runs of backticks on a line and, for each, the next run of the same length."""
    runs = [(m.start(), m.end()) for m in re.finditer(r"`+", line)]
    partner: list[int | None] = [None] * len(runs)
    later: dict[int, int] = {}
    for i in range(len(runs) - 1, -1, -1):
        size = runs[i][1] - runs[i][0]
        partner[i], later[size] = later.get(size), i
    return runs, partner


def comment_start(line: str, pos: int, ticks: tuple[list[tuple[int, int]], list[int | None]]) -> int:
    """Where the first ``<!--`` at or after ``pos`` outside inline code is, or -1. Read left to
    right: a run of backticks up to the next run of the same length is code, what comes first
    wins (a backtick inside a comment pairs with nothing), and a run with no partner is text.
    Each run and each marker is passed once over the whole line."""
    runs, partner = ticks
    k = bisect_left(runs, (pos, -1))
    mark = line.find("<!--", pos)
    while mark >= 0 and k < len(runs) and runs[k][0] < mark:
        j = partner[k]
        if j is None:
            k += 1
            continue
        end, k = runs[j][1], j + 1
        if mark < end:
            mark = line.find("<!--", end)
    return mark


def pipes(text: str) -> list[int]:
    """Where the cell pipes are: a pipe after an even run of backslashes (none counts). One pass,
    so long runs of spaces or backslashes cost no more than their length."""
    found: list[int] = []
    slashes = 0
    for at, char in enumerate(text):
        if char == "|" and slashes % 2 == 0:
            found.append(at)
        slashes = slashes + 1 if char == "\\" else 0
    return found


def is_rule(text: str) -> bool:
    """A table delimiter row: pipes, and every cell ``---`` with optional ``:`` at its ends."""
    return bool(pipes(text)) and all(CELL_RULE.fullmatch(cell) for cell in split_cells(text))


def mark_end(text: str) -> int:
    """Where a line's words start once its list mark, the bullets right after it ("- - [ ]")
    and a checkbox come off: 0 for a line with no list mark."""
    mark = LIST.match(text)
    if not mark:
        return 0
    at = mark.end()
    while bullet := BULLET.match(text, at):  # "- - [ ]": every mark in a row comes off
        at = bullet.end()
    box = BOX.match(text, at)
    return box.end() if box else at


def plain_text(text: str) -> str:
    return " ".join(text[mark_end(text) :].split())


def cell_spans(text: str) -> list[tuple[int, int]]:
    """Each cell's (start, end) in ``text``, split at pipes not escaped with a backslash; outer
    pipes are optional and a last pipe closing the row adds no cell."""
    begin = len(text) - len(text.lstrip())
    stop = len(text.rstrip())
    if text.startswith("|", begin):
        begin += 1
    stripped = text[begin:stop]
    found: list[tuple[int, int]] = []
    at = 0
    for pipe in pipes(stripped):
        found.append((begin + at, begin + pipe))
        at = pipe + 1
    if at < len(stripped) or not found:
        found.append((begin + at, begin + len(stripped)))
    return found


def split_cells(text: str) -> list[str]:
    """Cells split at pipes not escaped with a backslash; outer pipes are optional."""
    return [text[a:b].strip().replace("\\|", "|") for a, b in cell_spans(text)]


def position(kept: list[tuple[int, int]], at: int) -> int:
    """Where the character ``at`` of a line's text read (comments out) is in the line as written."""
    for a, b in kept:
        if at < b - a:
            return a + at
        at -= b - a
    return kept[-1][1] + at if kept else at


Piece = tuple[str, int, int]  # text read, start and end in the line as written


def pieces(text: str, kept: list[tuple[int, int]], mode: str) -> list[list[list[Piece]]]:
    """How a line's text is read, word by word, each word in pieces placed in the line as
    written (T-192). ``text`` is the line with comments taken out and ``kept`` the spans of the
    written line it is made of; ``mode`` is "w" (all its words), "t" (its words once the list
    marks come off) or "c" (table cells: the words of each cell that is not empty, an escaped
    pipe read as a pipe). A word a comment cuts is in one piece per side of it; an escaped pipe
    is a piece of its own, two characters written for the one read. The cells come back in
    order, each a list of words (one cell for "w" and "t")."""
    starts = [0]
    for a, b in kept:
        starts.append(starts[-1] + b - a)

    def placed(at: int) -> int:
        run = min(bisect_right(starts, at) - 1, len(kept) - 1)
        return kept[run][0] + at - starts[run]

    def split(a: int, b: int) -> list[Piece]:
        found: list[Piece] = []
        while a < b:
            run = min(bisect_right(starts, a) - 1, len(kept) - 1)
            end = min(b, starts[run + 1])
            found.append((text[a:end], placed(a), placed(a) + end - a))
            a = end
        return found

    ranges = cell_spans(text) if mode == "c" else [(mark_end(text) if mode == "t" else 0, len(text))]
    cells: list[list[list[Piece]]] = []
    for a, b in ranges:
        words: list[list[Piece]] = []
        at = a
        while at < b:
            if text[at].isspace():
                at += 1
                continue
            end = at
            while end < b and not text[end].isspace():
                end += 1
            word: list[Piece] = []
            k = at
            while mode == "c" and (pipe := text.find("\\|", k, end)) >= 0:
                word += split(k, pipe)
                word.append(("|", placed(pipe), placed(pipe + 1) + 1))
                k = pipe + 2
            word += split(k, end)
            words.append(word)
            at = end
        if words or mode != "c":
            cells.append(words)
    return cells


def column(space: str) -> int:
    """How far in leading whitespace reaches, a tab going on to the next multiple of 4."""
    return len(space.expandtabs(4))
