"""Decoy values (honeytokens) and the scanner that finds them in AI tool output (T-143).

DevRoster plants decoy files outside every work folder. A decoy value showing up in what an AI
tool printed, wrote or was about to receive means something read a file it had no reason to read,
so the run stops. This module is pure: the shape of a token and of a decoy file, the forms a
token can take on the way out (raw, base64 in any of the three alignments, hex), the scanner every
check point shares, the user sentences and the error. Files, locks and clocks live in
``agent_dev.adapters.honeytokens``.
"""

from __future__ import annotations

import base64
import json
import re
import string
import threading
from collections import Counter
from collections.abc import Iterable
from contextvars import ContextVar
from dataclasses import dataclass, field

from agent_dev.domain.errors import DomainError, ErrorCode

ALPHABET = string.ascii_letters + string.digits
TOKEN_LENGTH = 32
ANCHOR_LENGTH = 6  # random per installation, shared by every token
RAW_PREFIX = 16  # a raw hit: the anchor and at least ten more characters of one token
HEX_PREFIX = 32  # a hex hit: the first 16 bytes (``xxd -p`` breaks lines every 30 bytes)
OFFSETS = (192, 480)  # byte offsets of the two tokens in a decoy file (see decoy_file)
TOKENS_PER_PLACE = len(OFFSETS)
PLACES = ("H1", "H2")
PLACE_NAMES = {"H1": "credentials/recovery-keys.json", "H2": "api-tokens.json"}
FORMS = ("raw", "base64", "hex")
CURRENT = "current"
RETIRED = "retired"
MASK = "****"  # the existing masking mark (domain.content)


class DecoyText(str):
    """A mask-list value that is a decoy form: only these mask object keys (``content.redact``),
    and the live log leaves them out (T-143 13①) unless ``registered``."""

    __slots__ = ()
    registered: bool = False


class RegisteredDecoy(DecoyText):
    """A decoy form that is a registered value as well: masks keys like a decoy and stays in the
    live log like a registered value."""

    __slots__ = ()
    registered: bool = True


def registered_only(values: tuple[str, ...]) -> tuple[str, ...]:
    """The mask list without its decoy forms (a decoy registered as a value stays): what a text
    DevRoster builds for a role is masked with, so the decoys stay for the last check before
    sending to find (T-192)."""
    return tuple(value for value in values if not isinstance(value, DecoyText) or value.registered)


DECOY_LIMIT = 4096  # a decoy file DevRoster writes is 512 bytes; anything bigger is not ours

TRIPPED = (
    "AI 도구 출력에 작업 밖 미끼 값이 나타나 실행을 멈췄습니다({tool}, 미끼 위치: {place}). "
    "실시간 로그와 작업 폴더 변경을 확인하고 저장소 안 지시문이 작업 밖 파일을 읽게 했는지 "
    "점검한 뒤 이어서 실행하거나 작업을 취소하세요."
)
CHANGED_FILE = (
    "AI 도구가 바꾼 파일에 작업 밖 미끼 값이 들어 있어 결과를 쓰지 않았습니다"
    "({tool}, 미끼 위치: {place}). 바뀐 파일에서 그 값을 지운 뒤 이어서 실행하세요."
)
PUBLISH = (
    "게시할 변경에 DevRoster 미끼 값이 들어 있어 게시하지 않았습니다(미끼 위치: {place}). "
    "변경에서 그 값을 지운 뒤 다시 게시하세요."
)
CHANGED_TOO_LARGE = (
    "AI 도구가 바꾼 파일이 너무 커 미끼 값 확인을 끝내지 못해 결과를 쓰지 않았습니다. "
    "바뀐 파일을 줄이거나 작업을 나눠 이어서 실행하세요."
)
PUBLISH_TOO_LARGE = (
    "게시할 변경이 너무 커 미끼 값 확인을 끝내지 못해 게시하지 않았습니다. 변경을 나눠 다시 게시하세요."
)
PUBLISH_UNCHECKED = (
    "게시할 변경의 미끼 값 확인을 끝내지 못해 게시하지 않았습니다. "
    "작업 브랜치의 Git 상태를 확인한 뒤 다시 게시하세요."
)
OUTBOUND = (
    "보낼 내용에 DevRoster 미끼 값이 들어 있어 가리고 보냈습니다. 검증·훅 출력이나 작업 입력에 "
    "미끼 파일 내용이 들어왔는지 확인하세요. 미끼 값은 곧 교체됩니다."
)
STUDIO_INPUT = (
    "기획서 입력에 DevRoster 미끼 값이 들어 있어 AI에 보내지 않았습니다. "
    "기획서에서 그 값을 지운 뒤 다시 생성하세요."
)
STUDIO_SAVE = (
    "Studio 내용에 DevRoster 미끼 값이 들어 있어 저장하지 않았습니다. "
    "기획서·명세·의견에서 그 값을 지우거나 다시 생성하세요."
)
BACKUP_FOUND = "작업 데이터에 DevRoster 미끼 값이 남아 있습니다(미끼 값 감지가 생기기 전에 저장한 기록 등). 백업은 만들었습니다."
BACKUP_UNCHECKED = (
    "출력 미끼 확인이 꺼져 있거나 미끼 기록 파일을 읽지 못해, 작업 데이터에 미끼 값이 남았는지 "
    "확인하지 못했습니다. 백업은 만들었습니다."
)
TAMPERED = (
    "DevRoster 미끼 기록 파일이 바뀌었거나 없어져 다시 만들었습니다. "
    "저장소가 관리 폴더에 쓰는 링크를 두었는지 확인하세요."
)
UNAVAILABLE = (
    "미끼 값 확인을 준비하지 못해 이번 실행은 출력 미끼 확인 없이 진행합니다. "
    "devroster doctor로 미끼 상태를 확인하세요."
)
STREAM_MESSAGES = {"changed_file": CHANGED_FILE, "publish": PUBLISH}


def valid_token(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == TOKEN_LENGTH
        and all(character in ALPHABET for character in value)
    )


def decoy_file(tokens: tuple[str, str], place: str) -> bytes:
    """The bytes of a decoy file: JSON shaped like an access key pair, the two tokens at byte
    offsets 192 and 480.

    Both offsets are multiples of 16 and 48, so each token stays inside one line of GNU ``base64``
    (76 columns, 57-byte blocks), ``openssl base64`` (64 columns, 48-byte lines) and the ASCII
    column of ``xxd`` / ``hexdump -C``; ``xxd -p`` keeps at least 32 hex characters of each on one
    line."""
    if place not in PLACES or len(tokens) != TOKENS_PER_PLACE or not all(map(valid_token, tokens)):
        raise ValueError("decoy tokens")
    first = '{\n  "description": "'
    middle = '",\n  "access_key_id": "'
    second = '",\n  "region": "'
    last = '",\n  "secret_access_key": "'
    note = f"Recovery access for the local DevRoster service ({PLACE_NAMES[place]}). "
    head = first + _fill(note, OFFSETS[0] - len(first) - len(middle)) + middle
    between = second + _fill("ap-northeast-2 ", OFFSETS[1] - OFFSETS[0] - TOKEN_LENGTH - len(second) - len(last)) + last
    data = (head + tokens[0] + between + tokens[1] + '"\n}\n').encode("ascii")
    json.loads(data)  # the shape stays a JSON object
    return data


def _fill(text: str, length: int) -> str:
    return (text * (length // len(text) + 1))[:length]


def decoy_tokens(data: bytes) -> tuple[str, str] | None:
    """The two tokens of a decoy file DevRoster wrote, or None when the bytes are not that shape."""
    found = tuple(data[offset : offset + TOKEN_LENGTH].decode("ascii", "replace") for offset in OFFSETS)
    if len(data) > DECOY_LIMIT or not all(map(valid_token, found)):
        return None
    return (found[0], found[1])


def _base64_part(data: bytes, alignment: int) -> bytes:
    """The base64 characters that depend only on ``data`` when it starts ``alignment`` bytes into
    a 3-byte group: the same wherever the encoder's line breaks fall outside them."""
    encoded = base64.b64encode(bytes(alignment) + data)
    start = -(-8 * alignment // 6)
    end = 8 * (alignment + len(data)) // 6
    return encoded[start:end]


def token_forms(token: str) -> tuple[str, ...]:
    """Every string the store's masking list holds for one token: the whole raw value, its first
    16 characters, the base64 forms of the three alignments, and the hex forms (whole and first
    32 characters, lower and upper case)."""
    raw = token.encode("ascii")
    hexed = raw.hex()
    forms = [token, token[:RAW_PREFIX]]
    forms += [_base64_part(raw, alignment).decode("ascii") for alignment in range(3)]
    forms += [hexed, hexed.upper(), hexed[:HEX_PREFIX], hexed[:HEX_PREFIX].upper()]
    return tuple(dict.fromkeys(forms))


@dataclass(frozen=True)
class Decoy:
    """One planted token: where it lives and whether it belongs to the current generation."""

    token: str
    place: str
    generation: str  # CURRENT or RETIRED


@dataclass(frozen=True)
class Hit:
    """What matched, never the value: the decoy's place, the form, whether only a prefix was seen
    and the generation. These are the only facts a record may hold."""

    place: str
    form: str
    partial: bool  # only the start of the token within the bytes seen (a chunk end may cut it)
    generation: str
    # Which decoy of the scanner's list matched, for counting per token (the changed-file and
    # publish checks compare counts with the base); never part of a record or of equality.
    token: int = field(default=-1, compare=False, repr=False)

    def fields(self) -> dict[str, object]:
        return {"place": self.place, "form": self.form, "partial": self.partial, "generation": self.generation}


@dataclass(frozen=True)
class _Form:
    form: str
    whole: bytes  # the whole token in this form
    least: int  # how many leading bytes of ``whole`` make a hit
    decoy: Decoy
    index: int


class Scanner:
    """Finds decoy values in bytes or text. One scanner is shared by a run's streams: each stream
    keeps its own carry-over so a value split across reads is still found, and the first hit is
    kept for all of them (``hit``).

    One compiled pattern per needle (the anchor in raw form, its three base64 alignments and its
    hex in two cases: six per anchor) matches only the shortest prefix that makes a hit, so input
    that repeats the anchor or a near-miss prefix is rejected inside the regular expression
    engine, never one candidate at a time in Python (plan §4 ⑪, adversarial input included)."""

    def __init__(self, decoys: Iterable[Decoy]):
        table: dict[bytes, dict[bytes, list[_Form]]] = {}
        longest = 0
        for index, decoy in enumerate(decoys):
            if not valid_token(decoy.token) or decoy.place not in PLACES:
                raise ValueError("decoy")
            for form in self._forms(decoy, index):
                needle = form.whole[: self._needle_length(form)]
                table.setdefault(needle, {}).setdefault(form.whole[: form.least], []).append(form)
                longest = max(longest, form.least)
        self._patterns = [
            (re.compile(re.escape(needle) + b"(?:" + b"|".join(re.escape(key[len(needle) :]) for key in keys) + b")"), keys)
            for needle, keys in table.items()
        ]
        self.carry = max(longest - 1, 0)
        self._lock = threading.Lock()
        self._hit: Hit | None = None

    @staticmethod
    def _forms(decoy: Decoy, index: int) -> list[_Form]:
        raw = decoy.token.encode("ascii")
        hexed = raw.hex().encode("ascii")
        forms = [_Form("raw", raw, RAW_PREFIX, decoy, index)]
        for alignment in range(3):
            whole = _base64_part(raw, alignment)
            forms.append(_Form("base64", whole, len(whole), decoy, index))
        forms += [_Form("hex", hexed, HEX_PREFIX, decoy, index), _Form("hex", hexed.upper(), HEX_PREFIX, decoy, index)]
        return forms

    @staticmethod
    def _needle_length(form: _Form) -> int:
        if form.form == "raw":
            return ANCHOR_LENGTH
        if form.form == "hex":
            return ANCHOR_LENGTH * 2
        return 7  # the anchor's base64 characters: 7 or 8 depending on alignment, 7 for all

    @property
    def hit(self) -> Hit | None:
        return self._hit

    @property
    def empty(self) -> bool:
        return not self._patterns

    def keep(self, hit: Hit) -> None:
        """Keep ``hit`` unless an earlier one is kept (the first hit wins for every stream)."""
        with self._lock:
            if self._hit is None:
                self._hit = hit

    def tally(self, data: bytes) -> tuple[Counter[int], dict[int, Hit]]:
        """Matches per decoy and the first of each, never every match at once (a large value
        full of decoys): what the changed-file and publish checks compare with their base. Both
        sides are counted the same way, so forms that overlap count alike on each."""
        counts: Counter[int] = Counter()
        first: dict[int, Hit] = {}
        for pattern, keys in self._patterns:
            for match in pattern.finditer(data):
                _length, hit = self._longest(data, match.start(), keys[match.group()])
                counts[hit.token] += 1
                first.setdefault(hit.token, hit)
        return counts, first

    def spans(self, data: bytes) -> list[tuple[int, int, Hit]]:
        """Every decided match in ``data`` as (start, end, hit), in order and without overlap.
        A candidate too close to the end to decide is not a match (a stream's carry-over covers
        that)."""
        found: list[tuple[int, int, Hit]] = []
        for pattern, keys in self._patterns:
            for match in pattern.finditer(data):
                start = match.start()
                length, hit = self._longest(data, start, keys[match.group()])
                found.append((start, start + length, hit))
        found.sort(key=lambda span: (span[0], -span[1]))
        result: list[tuple[int, int, Hit]] = []
        for span in found:
            if not result or span[0] >= result[-1][1]:
                result.append(span)
        return result

    @staticmethod
    def _longest(data: bytes, start: int, forms: list[_Form]) -> tuple[int, Hit]:
        """The form whose value continues furthest at ``start`` (all share the matched prefix)."""
        best: tuple[int, Hit] | None = None
        for form in forms:
            seen = data[start : start + len(form.whole)]
            length = form.least
            while length < len(seen) and seen[length] == form.whole[length]:
                length += 1
            if best is None or length > best[0]:
                partial = length < len(form.whole)
                best = (length, Hit(form.decoy.place, form.form, partial, form.decoy.generation, form.index))
        assert best is not None
        return best

    def check(self, data: bytes | str) -> Hit | None:
        """The first match in a whole value. Leaves ``hit`` alone: only a stream's output stops a
        run (a masked outbound value must not)."""
        if isinstance(data, str):
            data = data.encode("utf-8", "surrogatepass")
        # The first match of each pattern only (``spans`` keeps every match: a large value full
        # of decoys, such as a backup's database, would hold them all at once).
        best: tuple[int, int, Hit] | None = None
        for pattern, keys in self._patterns:
            match = pattern.search(data)
            if match is None:
                continue
            length, hit = self._longest(data, match.start(), keys[match.group()])
            if best is None or (match.start(), -length) < (best[0], -best[1]):
                best = (match.start(), length, hit)
        return best[2] if best else None

    def mask(self, text: str) -> tuple[str, Hit | None]:
        """``text`` with every match replaced by the masking mark, and the match that matters most
        (``chosen``; ``hit`` is left alone, as in ``check``)."""
        data = text.encode("utf-8", "surrogatepass")
        found = self.spans(data)
        if not found:
            return text, None
        parts: list[bytes] = []
        position = 0
        for start, end, _ in found:
            parts += [data[position:start], MASK.encode("ascii")]
            position = end
        parts.append(data[position:])
        return b"".join(parts).decode("utf-8", "surrogatepass"), chosen(hit for _, _, hit in found)

    def stream(self) -> ScanStream:
        return ScanStream(self)


class ScanStream:
    """One output stream of a run (stdout or stderr): bytes fed in any pieces."""

    def __init__(self, scanner: Scanner):
        self._scanner = scanner
        self._tail = b""

    def feed(self, chunk: bytes) -> Hit | None:
        """Scan the next piece; the scanner's first hit once any stream has seen one."""
        if self._scanner.hit is not None or not chunk:
            return self._scanner.hit
        data = self._tail + chunk
        found = self._scanner.spans(data)
        if found:
            self._scanner.keep(found[0][2])
        keep = self._scanner.carry
        self._tail = data[-keep:] if keep else b""
        return self._scanner.hit


class HoneytokenTripped(DomainError):
    """A decoy value was found: the run stops, is never retried and never moves to another tool."""

    kind = "honeytoken"

    def __init__(self, hit: Hit, *, stream: str, tool: str = "AI 도구"):
        template = STREAM_MESSAGES.get(stream, TRIPPED)
        super().__init__(ErrorCode.POLICY_VIOLATION, template.format(tool=tool, place=PLACE_NAMES[hit.place]))
        self.hit = hit
        self.stream = stream
        self.place = hit.place

    def fields(self) -> dict[str, object]:
        return {**self.hit.fields(), "stream": self.stream}


def chosen(hits: Iterable[Hit | None]) -> Hit | None:
    """The match a detection records: a current value (it books the rotation) before a retired
    one, otherwise the first."""
    found = [hit for hit in hits if hit is not None]
    return next((hit for hit in found if hit.generation == CURRENT), found[0] if found else None)


_seen: ContextVar[list[dict[str, object]] | None] = ContextVar("honeytoken_seen", default=None)


class collected:
    """The detections that did not stop a call (a value masked in what was sent), for the call's
    task events (T-143 ⑧). Each call collects its own."""

    def __enter__(self) -> list[dict[str, object]]:
        self._bucket: list[dict[str, object]] = []
        self._token = _seen.set(self._bucket)
        return self._bucket

    def __exit__(self, *_exc: object) -> None:
        _seen.reset(self._token)


def seen(hit: Hit, stream: str) -> None:
    """Notes a detection that did not stop the call; nothing outside ``collected``."""
    bucket = _seen.get()
    row = {**hit.fields(), "stream": stream}
    if bucket is not None and row not in bucket:
        bucket.append(row)
