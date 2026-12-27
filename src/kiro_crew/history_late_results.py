"""A tool call's result saved on a later row of the same chat, and put back when it is read.

A slow tool's row reaches the file while the call still runs. Changing that row later means
writing the whole file, so a save adds what the row gained to the next new row instead, as
``meta.crew_tool.late``: ``[{"mid": <the tool row's id>, "meta": {<the keys it gained>}}]``.
Every reader of whole rows puts it back on the tool row through this module. A reply saved
at a tool call without its last word gets that word the same way. Checks that look at one
archive file alone take its rows as they are there (``history_archive_text``).

The key sits inside ``crew_tool`` because each way out of the gateway, in this release and
in the ones before it, already leaves that key off (``dashboard/crew_tool_data.py``). A row
that carries results keeps them when it is read, so they are still there when it is saved.

``dashboard/late_results.py`` decides what a save may write this way.
"""

from __future__ import annotations

import hashlib
import json
import mmap
import os
from collections.abc import Callable, Generator, Iterable, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any, BinaryIO, NamedTuple

from kiro_crew import history_patience
from kiro_crew.history_cache import _LRUCache
from kiro_crew.jsonl_util import RECORD_CAP, bounded_records

#: ``crew_tool_data.META_KEY``, which this module cannot import (the dashboard imports it).
TOOL_KEY = "crew_tool"
LATE_KEY = "late"
#: Among the keys a row gained: ``{"role", "at", "text"}``, its new text from character *at*
#: on. A call's title can come after its row, and a reply's last word after the tool call.
#: ``"was"`` is the saved title that a new one replaced.
TEXT_KEY = "row_text"
#: Every line that carries a result holds this, however its JSON is spaced or ordered. Inside
#: a string value its quotes would be escaped. A line that holds it is parsed to be sure.
MARK = b'"late"'


def _meta(row: Any) -> dict[str, Any]:
    meta = row.get("meta") if isinstance(row, dict) else None
    return meta if isinstance(meta, dict) else {}


def _sound(gained: Any) -> bool:
    """Whether *gained* can be put on a row. A file that was brought in can hold anything."""
    if not isinstance(gained, dict) or not isinstance(gained.get(TOOL_KEY, {}), dict):
        return False
    if TEXT_KEY not in gained:
        return True
    text = gained[TEXT_KEY]
    if not isinstance(text, dict) or not isinstance(text.get("text"), str):
        return False
    at = text.get("at")
    return type(at) is int and at >= 0 and isinstance(text.get("was", ""), str)


def carried(row: Any) -> dict[str, dict[str, Any]]:
    """The results *row* carries for other rows: what each tool row gained, by its id."""
    tool = _meta(row).get(TOOL_KEY)
    late = tool.get(LATE_KEY) if isinstance(tool, dict) else None
    found: dict[str, dict[str, Any]] = {}
    for item in late if isinstance(late, list) else ():
        mid = item.get("mid") if isinstance(item, dict) else None
        gained = item.get("meta") if isinstance(item, dict) else None
        if isinstance(mid, str) and mid and isinstance(gained, dict) and _sound(gained):
            found[mid] = joined(found.get(mid), gained)
    return found


def without_carried(meta: dict[str, Any]) -> dict[str, Any]:
    """*meta* without the results it carries; the same object when it carries none."""
    tool = meta.get(TOOL_KEY)
    if not isinstance(tool, dict) or LATE_KEY not in tool:
        return meta
    own = {key: value for key, value in tool.items() if key != LATE_KEY}
    rest = {key: value for key, value in meta.items() if key != TOOL_KEY}
    return {**rest, TOOL_KEY: own} if own else rest


def carrying(row: dict[str, Any], results: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """A copy of *row* that carries *results* and nothing it carried before."""
    meta = without_carried(_meta(row))
    late = [{"mid": mid, "meta": gained} for mid, gained in results.items()]
    return {**row, "meta": {**meta, TOOL_KEY: {**(meta.get(TOOL_KEY) or {}), LATE_KEY: late}}}


def joined(older: dict[str, Any] | None, newer: dict[str, Any]) -> dict[str, Any]:
    """*older* with the keys of *newer* over it. What a row carries itself is kept."""
    both = {**(older or {}), **newer}
    held = (older or {}).get(TOOL_KEY)
    if TOOL_KEY in newer and isinstance(held, dict) and LATE_KEY in held:
        both[TOOL_KEY] = {**newer[TOOL_KEY], LATE_KEY: held[LATE_KEY]}
    was, now = (older or {}).get(TEXT_KEY), newer.get(TEXT_KEY)
    if isinstance(was, dict) and isinstance(now, dict):
        # The newer text starts where the row's text ended with the older one.
        kept = max(0, (now.get("at") or 0) - (was.get("at") or 0))
        if kept:
            text = str(was.get("text") or "")[:kept] + str(now.get("text") or "")
            both[TEXT_KEY] = {**now, "at": was.get("at") or 0, "text": text}
    return both


def _filled(row: dict, gained: dict[str, Any]) -> dict:
    own = _meta(row)
    # No save writes this key on a row itself. A file that was brought in can have it there.
    odd = {key: value for key, value in own.items() if key == TEXT_KEY}
    meta = joined({key: value for key, value in own.items() if key != TEXT_KEY}, gained)
    new, text = meta.pop(TEXT_KEY, None), row.get("content")
    if isinstance(new, dict) and isinstance(text, str):
        text = text[: new.get("at") or 0] + str(new.get("text") or "")
    return {**row, "content": text, "meta": {**meta, **odd}}


def row_texts(row: dict) -> Iterator[tuple[str, str]]:
    """``(role, text)`` of a saved line: its own, and what it carries of other rows' texts."""
    said = [(row.get("role", ""), row.get("content"))]
    for gained in carried(row).values():
        if isinstance(new := gained.get(TEXT_KEY), dict):
            said += [(new.get("role", ""), new.get(key)) for key in ("was", "text")]
    for role, text in said:
        if isinstance(text, str) and text:
            yield str(role).lower(), text


def may_grow(row: dict) -> bool:
    """Whether *row* is a reply that ends where a word may still be held back for a check
    (``segment_flush._hold_segment_tail``): it is empty or ends in white space."""
    text = row.get("content")
    return row.get("role") == "assistant" and isinstance(text, str) and not text[-1:].strip()


def open_mid(row: Any) -> str | None:
    """The id of *row* when a later row may carry something for it: a call that has not
    ended, or a reply without its last word. Nothing is ever carried for another row."""
    if not isinstance(row, dict):
        return None
    meta = _meta(row)
    if meta.get("done") if row.get("role") == "tool" else not may_grow(row):
        return None
    mid = meta.get("mid")
    return mid if isinstance(mid, str) and mid else None


def merged(rows: list[dict]) -> list[dict]:
    """*rows*, oldest first, with each result one of them carries on its own tool row.

    The rows given are not changed (a transcript read is shared), and the list itself
    comes back when none carries a result.
    """
    if not any(map(carried, rows)):
        return rows
    return list(newest_first(reversed(rows)))[::-1]


def put_on(rows: list[dict], results: dict[str, dict[str, Any]]) -> list[dict]:
    """*rows* with *results*, which rows after them carried: each on the newest row it fits."""
    if not results:
        return rows
    left, out = dict(results), []
    for row in reversed(rows):
        mid = open_mid(row)
        out.append(_filled(row, left.pop(mid)) if mid in left else row)
    return out[::-1]


def whole_row(row: dict, results: dict[str, dict[str, Any]]) -> dict:
    """*row* with its own result of *results* and without what it carries for other rows.

    So two files compare equal row by row wherever each keeps its results.
    """
    if (mid := open_mid(row)) and mid in results:
        row = _filled(row, results[mid])
    meta = _meta(row)
    own = without_carried(meta)
    return row if own is meta else {**row, "meta": own}


def results_in(lines: Iterable[str]) -> dict[str, dict[str, Any]]:
    """The results that transcript *lines*, oldest first, carry, by the id of their row."""
    results: dict[str, dict[str, Any]] = {}
    mark = MARK.decode()
    for line in lines:
        if mark not in line:
            continue
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            continue
        for mid, gained in carried(row).items():
            results[mid] = joined(results.get(mid), gained)
    return results


def _can_carry(row: dict) -> bool:
    """Whether *row* is a message whose ``meta.crew_tool`` can be added to."""
    meta = row.get("meta", {})
    return "role" in row and isinstance(meta, dict) and isinstance(meta.get(TOOL_KEY, {}), dict)


def spread(
    results: dict[str, dict[str, Any]], rows: list[dict], lines: list[str]
) -> dict[str, dict[str, Any]]:
    """Put *results* on the last of *rows*, and on earlier ones when a line gets too long
    to be read again. A damaged row gets none and stays as it is. Changes *rows* and their
    *lines*; returns those that fit on none."""
    left, at = results, len(rows) - 1
    while left and at >= 0:
        used, taken = len(lines[at]), {}
        for mid, gained in left.items() if _can_carry(rows[at]) else ():
            size = len(json.dumps({"mid": mid, "meta": gained})) + 2
            if used + size < RECORD_CAP - 200:  # what the keys around the list can take
                taken[mid] = gained
                used += size
        if taken:
            rows[at] = carrying(rows[at], taken)
            lines[at] = json.dumps(rows[at]) + "\n"
            left = {mid: gained for mid, gained in left.items() if mid not in taken}
        at -= 1
    return left


def settled(lines: list[str]) -> list[str]:
    """Transcript *lines*, oldest first, with each result on its own row and on no other.

    So they are as a save writes them whole. A result whose row is not among them goes on
    the last line that is not damaged. The list itself comes back when none carries a
    result, or when one fits on no line.
    """
    mark = MARK.decode()
    if not any(mark in line for line in lines):
        return lines
    rows = [_parsed(line) or {} for line in lines]
    out = list(lines)
    results: dict[str, dict[str, Any]] = {}
    for at in range(len(rows) - 1, -1, -1):
        row = rows[at]
        if own := carried(row):
            for mid, gained in own.items():
                results[mid] = joined(gained, results.get(mid) or {})
            row = {**row, "meta": without_carried(_meta(row))}
        if (its := open_mid(row)) and its in results:
            row = _filled(row, results.pop(its))
        if row is not rows[at]:
            rows[at], out[at] = row, json.dumps(row) + "\n"
    # With no room for one, nothing is moved: a reader finds each where it is.
    return lines if spread(results, rows, out) else out


def count_carriers(text: str) -> int:
    """How many lines of the transcript *text* :func:`carriers` yields."""
    mark = MARK.decode()
    if mark not in text:
        return 0
    return sum(mark in line and bool(carried(_parsed(line))) for line in text.split("\n"))


def placed(lines: list[str], after: Iterable[tuple[Path, int]] = ()) -> list[str]:
    """Transcript *lines* with each result carried for one of them on its own line too.

    *after* is :func:`completed`'s: where to look for what the lines do not hold themselves.
    """
    rows = [_parsed(line) or {} for line in lines]
    out = list(lines)
    for i, (row, full) in enumerate(zip(rows, completed(rows, after))):
        if full is not row:
            out[i] = json.dumps(full) + "\n"
    return out


def file_copy(raw: bytes) -> bytes:
    """The transcript *raw* for a reader outside Kiro Crew: each result is on its own row.

    A row still carries what is for a row of another file, but not a piece of a reply: it says
    nothing without the rest. Bytes that are not UTF-8 are given back as they are.
    """
    if MARK not in raw:
        return raw
    try:
        lines = settled(raw.decode("utf-8").splitlines(keepends=True))
    except UnicodeDecodeError:
        return raw
    for i, line in enumerate(lines):
        row = _parsed(line) or {}
        if not (results := carried(row)):
            continue
        for mid, gained in results.items():
            if (gained.get(TEXT_KEY) or {}).get("role") != "tool":
                results[mid] = {key: value for key, value in gained.items() if key != TEXT_KEY}
        lines[i] = json.dumps(carrying(row, results)) + "\n"
    return "".join(lines).encode("utf-8")


def comparable(lines: list[str]) -> Iterator[tuple[str, str | None]]:
    """Each transcript line that is not blank, as its :func:`whole_row` and that as sorted
    JSON. ``None`` stands for a line that does not parse."""
    results = results_in(lines)
    for line in lines:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            yield line, None
            continue
        whole = whole_row(row, results) if isinstance(row, dict) else row
        yield line if whole is row else json.dumps(whole) + "\n", json.dumps(whole, sort_keys=True)


def _complete(gained: dict[str, Any]) -> bool:
    """Whether no later row carries more: the call ended, or the reply got its last word."""
    text = gained.get(TEXT_KEY)
    said = text.get("text") if isinstance(text, dict) and text.get("role") == "assistant" else None
    return bool(gained.get("done")) or (isinstance(said, str) and bool(said[-1:].strip()))


def completed(rows: list[dict], after: Iterable[tuple[Path, int]]) -> list[dict]:
    """:func:`merged`, looking past *rows* for what the rows still open in them are to get.

    *after* names the files that follow, in order, each with the byte to start at. They are
    only read when a tool row of *rows* is not done, or a reply may still grow. BLOCKING; may
    raise ``OSError``.
    """
    rows = merged(rows)
    open_rows = {mid for row in rows if (mid := open_mid(row)) and not _meta(row).get("done")}
    results: dict[str, dict[str, Any]] = {}
    for path, start in after if open_rows else ():
        for _at, row in carriers(path, start, RECORD_CAP, wanted=open_rows):
            for mid, gained in carried(row).items():
                if mid in open_rows:
                    results[mid] = joined(results.get(mid), gained)
                    if _complete(results[mid]):
                        open_rows.discard(mid)
            if not open_rows:
                return put_on(rows, results)
    return put_on(rows, results)


def newest_first(
    rows: Iterable[dict], results: dict[str, dict[str, Any]] | None = None
) -> Iterator[dict]:
    """*rows*, newest first, each tool row with the results the rows before it carried.

    *results* takes what was found over to a read that goes on in an older file.
    """
    results = {} if results is None else results
    for row in rows:
        for mid, gained in carried(row).items():
            results[mid] = joined(gained, results.get(mid) or {})
        own = open_mid(row) if results else None
        # Given away with its row: only what no row has taken yet is held.
        yield _filled(row, results.pop(own)) if own in results else row


def oldest_first(rows: Iterable[dict], handle: BinaryIO, path: Path) -> Iterator[dict]:
    """*rows*, read from *handle* (*path*, open) as they are asked for, with their results.

    Of the results only their places are held: each is read when its tool row is reached.
    It is read from *handle* too, whose place is put back: a save that replaces the file
    meanwhile moves results to other rows, and a mix of two files would lack them.
    """
    begin = handle.tell()
    where: dict[str, list[int]] = {}
    for (at, mids), _row in _places(handle, path, 0):
        for mid in mids or ():
            where.setdefault(mid, []).append(at)
    handle.seek(begin)
    held: tuple[int, dict[str, dict[str, Any]]] = (-1, {})  # one row can carry many
    for row in rows:
        own = open_mid(row) if where else None
        gained: dict[str, Any] = {}
        for at in where.pop(own, ()) if own else ():
            if held[0] != at:
                here = handle.tell()
                held = (at, carried(_row_at(handle, at, RECORD_CAP)))
                handle.seek(here)
            gained = joined(gained, held[1].get(own or "") or {})
        yield _filled(row, gained) if gained else row


def saved_rows(handle: BinaryIO, path: Path, *, label: str) -> Iterator[dict]:
    """The message rows of the open transcript *handle*, oldest first, with their results.

    A line that is over the record limit, or is not JSON, is left out. One past the parser's
    limits raises (``ValueError``, ``RecursionError``): what it holds is not known.
    """

    def rows() -> Iterator[dict]:
        for line in bounded_records(handle, path, label=label):
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict) and row.get("_type") != "metadata":
                yield row

    return oldest_first(rows(), handle, path)


def own_text(row: dict) -> tuple[str, str, str] | None:
    """``(text, role, id)`` of a saved *row* for a reader of texts, or ``None`` without one.

    The id is there when a later row may carry more of the text: see :class:`LateTexts`.
    """
    text, mid = row.get("content"), open_mid(row) or ""
    if not isinstance(text, str) or not (text or mid):
        return None
    return text, str(row.get("role", "")).lower(), mid


class LateTexts:
    """The texts that rows of *paths*, in file order, carry for other rows.

    For a reader that takes only texts, row by row. The files are searched when the first
    row that may lack some is met, and only texts are held, not outputs.
    """

    def __init__(self, paths: Callable[[], Iterable[Path]]) -> None:
        self._paths = paths
        self._texts: dict[str, dict[str, Any]] | None = None

    def whole(self, text: str, mid: str) -> str:
        """*text* of the row :func:`own_text` gave *mid* for, as the chat shows it.

        BLOCKING; may raise ``OSError``.
        """
        if not mid:
            return text
        if self._texts is None:
            self._texts = {}
            for path in self._paths():
                for _at, row in carriers(path, 0, RECORD_CAP):
                    for owner, gained in carried(row).items():
                        if TEXT_KEY in gained:
                            new = {TEXT_KEY: gained[TEXT_KEY]}
                            self._texts[owner] = joined(self._texts.get(owner), new)
        found = self._texts.get(mid)
        return _filled({"content": text}, found)["content"] if found else text


def carriers(
    path: Path, start: int = 0, cap: int | None = None, wanted: set[str] | None = None
) -> Iterator[tuple[int, dict]]:
    """``(offset, row)`` of the rows of *path* from byte *start* on that carry a result.

    *start* is where a line begins or ends. Finds the rows by their bytes and parses no
    other. With *wanted*, only those that carry one for a row it names when they are
    reached. A row over *cap* bytes is left out. A missing file has none.
    """
    handle = _opened(path)
    if handle is None:
        return
    with handle, closing(_places(handle, path, start)) as places:
        for (at, mids), row in places:
            if mids is None:
                row = _row_at(handle, at, cap)
            elif not mids or (wanted is not None and wanted.isdisjoint(mids)):
                continue
            elif row is None:
                row = _row_at(handle, at, cap)
            if row is not None and carried(row):
                yield at, row


def _opened(path: Path) -> BinaryIO | None:
    try:
        with history_patience.asked(path) as ask:
            handle = open(path, "rb")
            ask.heard_from(handle)
    except FileNotFoundError:
        return None
    return handle


def _row_at(handle: BinaryIO, at: int, cap: int | None) -> dict | None:
    """The row whose line begins at byte *at*, unless it is over *cap* or does not parse."""
    handle.seek(at)
    raw = handle.readline(-1 if cap is None else cap + 1)
    return None if cap is not None and len(raw) > cap else _parsed(raw)


def _parsed(raw: bytes | str) -> dict | None:
    try:
        row = json.loads(raw)
    except (ValueError, RecursionError):
        return None
    return row if isinstance(row, dict) else None


#: Where a carrying line begins, and the ids of the rows it carries results for. ``None``
#: for a line over :data:`RECORD_CAP`, which was not read.
_Place = tuple[int, "tuple[str, ...] | None"]


class _Scanned(NamedTuple):
    """Where the carrying lines are in bytes ``[start, end)`` of one file."""

    file: tuple[int, int]
    #: Its size and time of change: with the same size and another time, it was written over.
    stamp: tuple[int, int]
    start: int
    end: int
    #: Digest of the bytes before *end*: a file that only grew still has them there.
    tail: bytes
    places: tuple[_Place, ...]


#: One read of the scan. A search is one call that holds the GIL, so it gets no more.
_CHUNK = 1 << 20
_TAIL_BYTES = 4096
#: Per path. Without it every page of a chat with a call that never ended would search the
#: rest of the file again.
_scanned: _LRUCache[_Scanned] = _LRUCache(
    maxsize=0,
    max_weight=8 << 20,
    weigh=lambda entry: 1024
    + sum(120 + sum(80 + 4 * len(mid) for mid in mids or ()) for _at, mids in entry.places),
)


def _tail(handle: BinaryIO, end: int) -> bytes:
    first = max(0, end - _TAIL_BYTES)
    handle.seek(first)
    return hashlib.sha256(handle.read(end - first)).digest()


def _place(handle: BinaryIO, at: int) -> tuple[_Place, dict | None]:
    handle.seek(at)
    raw = handle.readline(RECORD_CAP + 1)
    if len(raw) > RECORD_CAP:
        return (at, None), None
    row = _parsed(raw)
    return (at, tuple(carried(row))), row


def _places(
    handle: BinaryIO, path: Path, start: int
) -> Generator[tuple[_Place, dict | None], None, None]:
    """Each line of *handle* from *start* on that holds :data:`MARK`, with its row if this
    call was the one to read it."""
    st = os.fstat(handle.fileno())
    file, size = (st.st_ino, st.st_dev), st.st_size
    stamp = (size, st.st_mtime_ns)
    if start >= size:
        return
    known = _scanned.get(str(path))
    if known and (
        known.file != file
        or known.end > size
        or (known.stamp[0] == size and known.stamp != stamp)
        or known.tail != _tail(handle, known.end)
    ):
        known = None
    first = start
    places: list[_Place] = []
    if known and known.start <= start <= known.end:
        first, places = known.start, list(known.places)
        yield from ((place, None) for place in known.places if place[0] >= start)
        start = known.end
    elif known and start < known.start:
        for at, _line in _marked(handle, start, known.start):
            if at is not None:
                found = _place(handle, at)
                places.append(found[0])
                yield found
        places += known.places
        yield from ((place, None) for place in known.places)
        start = known.end
    end = start
    try:
        for at, line in _marked(handle, start, size):
            if at is None:
                end = line
            else:
                found = _place(handle, at)
                places.append(found[0])
                yield found
    finally:  # also when the reader has what it wants and stops
        if end > first and (known is None or first < known.start or end > known.end):
            kept = tuple(place for place in places if place[0] < end and place[1] != ())
            _scanned[str(path)] = _Scanned(file, stamp, first, end, _tail(handle, end), kept)


def _marked(handle: BinaryIO, start: int, stop: int) -> Iterator[tuple[int | None, int]]:
    """``(place, 0)`` of each line of ``[start, stop)`` that holds :data:`MARK`, and after
    each read ``(None, end)``: every line before byte *end* has been searched."""
    line, last, pos, held = start, -1, start, b""
    while pos < stop:
        handle.seek(pos)
        chunk = handle.read(min(_CHUNK, stop - pos))
        if not chunk:
            return
        text, base = held + chunk, pos - len(held)
        at = text.find(MARK)
        while at >= 0:
            newline = text.rfind(b"\n", 0, at)
            place = line if newline < 0 else base + newline + 1
            if place != last:
                last = place
                yield place, 0
            at = text.find(MARK, at + len(MARK))
        if (newline := text.rfind(b"\n")) >= 0:
            line = base + newline + 1
        pos += len(chunk)
        held = text[1 - len(MARK) :]
        yield None, line


def holds_row(text: bytes | mmap.mmap, mid: str, start: int = 0, end: int | None = None) -> bool:
    """Whether transcript bytes *text* hold the row *mid* itself, not only a result for it."""
    name = b'"mid": ' + json.dumps(mid).encode()
    end = len(text) if end is None else end
    at = text.find(name, start, end)
    while at >= 0:
        # A carried result is an item of a list: ``[{"mid": ...`` or ``}, {"mid": ...``.
        if text[max(at - 3, 0) : at][-2:] != b"[{" and text[max(at - 3, 0) : at] != b", {":
            return True
        at = text.find(name, at + 1, end)
    return False
