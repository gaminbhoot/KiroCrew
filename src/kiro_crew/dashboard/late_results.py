"""How a save writes a slow tool's result without writing the chat's whole file again.

A tool row is saved while its call still runs. When the result comes, the row in memory has
more than its line in the file. The next save that has a new row to write puts the
difference on that row (``history_late_results``) and appends. With no new row to put it
on, the result waits for one, longer the bigger the file, and is then written with a whole
write. So does a change of an unfinished tool row that no other row may carry. Only the
periodic flush of a chat whose turn runs may wait: every other save (a close, a fork, a
stop, the end of the turn) writes what is owed.

A reply's last word, held back at a tool call until more text comes, is written the same way.

What the file holds for a row is known only as a digest, which cannot tell what changed. So
the slot keeps a copy of each unfinished row as it was last saved (``open``). A row that
still owes its result keeps its old digest in the append basis, and the slot stays dirty.

In memory a result is always on its own row. Which row of the file carries it is read off
the file by the one save that has to know, a whole write (:func:`carry_over`).
"""

from __future__ import annotations

import contextlib
import copy
import json
import logging
import mmap
import time
from collections.abc import Iterator
from contextvars import ContextVar
from pathlib import Path
from typing import TYPE_CHECKING, Any, NamedTuple

from kiro_crew import history_late_results as _late
from kiro_crew.dashboard.row_digests import row_digest
from kiro_crew.dashboard.state import row_mid
from kiro_crew.jsonl_util import RECORD_CAP

if TYPE_CHECKING:
    from kiro_crew.dashboard.slot_persistence.transcript_merge import PrefixSource
    from kiro_crew.dashboard.state import _ChatSlot

logger = logging.getLogger("kiro_crew.dashboard.chat_persistence")

#: The keys a result may always change on the saved row. Another changed or removed key can be
#: an edit or a redaction, and then the old value must leave the file: see :func:`_repeats`.
_MAY_CHANGE = frozenset({"done", _late.TOOL_KEY})

#: The longest a result waits for a new row, at this file size and above. Proposal: a whole
#: write of a file this size at most once a minute.
_LONGEST_WAIT_SECS = 60.0
_LONGEST_WAIT_BYTES = 50 * 1000 * 1000
#: Up to one flush passes before a save sees the result, and one more before it may write it.
_FLUSH_SLACK_SECS = 10.0

_MAY_WAIT: ContextVar[bool] = ContextVar("late_results_may_wait", default=False)


@contextlib.contextmanager
def may_wait() -> Iterator[None]:
    """Let the saves in this block leave a result of a running turn for a later save."""
    token = _MAY_WAIT.set(True)
    try:
        yield
    finally:
        _MAY_WAIT.reset(token)


class _Saved(NamedTuple):
    digest: bytes
    row: dict


class _Folded(NamedTuple):
    """A tool row that left the window with a result its line in the file does not have."""

    mid: str
    saved: dict
    row: dict


class Ride(NamedTuple):
    """What one append save does with the results it found."""

    results: dict[str, dict[str, Any]]
    #: Window positions whose rows still owe a change, with the digest of what is saved.
    left: dict[int, bytes]
    folded: list[_Folded]
    #: What is still on no row once this save is written.
    unplaced: dict[str, dict[str, Any]]
    #: What was left for a later save may not wait for ever.
    waits: bool


class SlotResults:
    """What a slot knows of its saved but unfinished tool rows. The save's thread writes it
    under the transcript lock; the event loop only adds to ``folded`` (one append)."""

    __slots__ = ("path", "open", "folded", "unplaced", "since", "ride")

    def __init__(self, path: str = "") -> None:
        self.path = path
        self.open: dict[str, _Saved] = {}
        self.folded: list[_Folded] = []
        #: Results a whole write found no row to put on.
        self.unplaced: dict[str, dict[str, Any]] = {}
        self.since: float | None = None
        self.ride: Ride | None = None


def _done(row: dict) -> bool:
    meta = row.get("meta")
    return isinstance(meta, dict) and bool(meta.get("done"))


def _finished(row: dict) -> bool:
    """Whether *row* is as it stays: a call that ended, or a reply with its last word."""
    return _done(row) if row.get("role") == "tool" else not _late.may_grow(row)


def _frozen(row: dict, digest: bytes) -> dict | None:
    """A copy of *row* as *digest* saw it, or ``None``: the event loop may have changed it."""
    try:
        held = copy.deepcopy(row)
    except (RuntimeError, RecursionError):  # changed size while it was copied
        return None
    return held if digest and row_digest(held) == digest else None


def _renamed(was: str, now: str) -> bool:
    """Whether the arguments *now* say all that *was* did, if under other names.

    A number or a flag may be left out, but not have another value under its name.
    """
    try:
        old, new = json.loads(was), json.loads(now)
    except (ValueError, RecursionError):
        return False
    if not isinstance(old, dict) or not isinstance(new, dict):
        return False
    for name, value in old.items():
        if isinstance(value, str):
            if json.dumps(value, ensure_ascii=False)[1:-1] not in now:
                return False
        elif new.get(name, None if isinstance(value, (dict, list)) else value) != value:
            return False
    return True


def _repeats(key: str, old: dict, new: dict) -> bool:
    """Whether the new line still says all that *key* of the old one said.

    An engine sends a call bit by bit: a title and empty arguments, then the arguments as
    they are written, a description in the place of the output, then the output so far.
    """
    was, now = old.get(key), new.get(key)
    if not was or now == was:
        return True
    if not isinstance(was, str) or not isinstance(now, str):
        return False
    if key == "input":
        return now.startswith(was.rstrip('\n}"')) or _renamed(was, now)
    told = new.get("input")
    said = isinstance(told, str) and json.dumps(was, ensure_ascii=False)[1:-1] in told
    return key == "output" and (now.startswith(was) or said)


def _gained(
    saved: dict, row: dict, attachments: tuple[Path, str], *, folded: bool = False
) -> dict[str, Any] | None:
    """What the line of *row* has over the line of *saved*, or ``None`` if it may not ride.

    Compared as they are written, so the saved line with the answer over it is exactly the
    line a whole write would give. A *folded* row gives all it can, since no save writes its
    line again.
    """
    from kiro_crew.dashboard import chat_persistence as cp  # circular import: facade imports owners

    before = cp._build_message_entry(saved, attachments=attachments)
    after = cp._build_message_entry(row, attachments=attachments)
    if before is None or after is None or _done(saved):
        return None
    tool = row.get("role") == "tool"
    was, now = str(before.get("content") or ""), str(after.get("content") or "")
    if not tool and not (_late.may_grow(before) and now.startswith(was)):
        return None
    old, new = before.get("meta"), after.get("meta")
    if not isinstance(old, dict) or not isinstance(new, dict):
        return None
    if old.get("file_changes") or new.get("file_changes"):
        return None
    gained = {key: value for key, value in new.items() if key not in old or old[key] != value}
    if was != now:
        # A title is carried whole: the guard for sensitive sessions may find only the carrier.
        at = 0 if tool else len(was)
        gained[_late.TEXT_KEY] = {"role": row.get("role"), "at": at, "text": now[at:]}
        if not now.startswith(was):
            gained[_late.TEXT_KEY]["was"] = was
    if folded:
        return gained
    same = {"meta": None, "content": None}
    if {**before, **same} != {**after, **same} or old.keys() - new.keys():
        return None
    # A title is made from the arguments, so new ones that repeat the old repeat it too.
    if tool and was != now and "input" not in gained:
        return None
    changed = gained.keys() & old.keys() - _MAY_CHANGE
    return gained if all(_repeats(key, old, new) for key in changed) else None


def _still_said(saved: dict, row: dict, attachments: tuple[Path, str]) -> bool:
    """Whether a change of an unfinished tool row may wait: nothing it said was taken back.

    Its output does not count. An engine sends other text there while the call runs.
    """
    from kiro_crew.dashboard import chat_persistence as cp  # circular import: facade imports owners

    before = cp._build_message_entry(saved, attachments=attachments) or {}
    after = cp._build_message_entry(row, attachments=attachments) or {}
    old, new = before.get("meta") or {}, after.get("meta") or {}
    if new.get("file_changes"):
        return False
    return all(key == "output" or _repeats(key, old, new) for key in old.keys() - _MAY_CHANGE)


def _of_file(slot: _ChatSlot, path: Path) -> SlotResults:
    """What *slot* knows of the file *path*: nothing yet, when it was bound to another one."""
    if slot._late_results.path != str(path):
        slot._late_results = SlotResults(str(path))
    return slot._late_results


def _has_waited(late: SlotResults, size: int) -> bool:
    now = time.monotonic()
    if late.since is None:
        late.since = now
    share = min(1.0, size / _LONGEST_WAIT_BYTES)
    return now - late.since >= _LONGEST_WAIT_SECS * share - _FLUSH_SLACK_SECS


def ride(
    slot: _ChatSlot,
    path: Path,
    size: int,
    window: list[dict],
    digests: list[bytes],
    changed: dict[int, bytes],
    *,
    has_new_row: bool,
) -> Ride | None:
    """How an append save writes the rows of *changed*, or ``None`` for a whole write.

    *changed* maps a window position to the digest of what the file holds for it.
    """
    late = _of_file(slot, path)
    running = _MAY_WAIT.get() and slot.running
    attachments = (path.parent, path.stem)
    results: dict[str, dict[str, Any]] = {}
    left: dict[int, bytes] = {}
    owed: dict[int, bytes] = {}
    so_far: dict[str, dict[str, Any] | None] = {}
    for at, held in changed.items():
        mid = row_mid(window[at])
        saved = late.open.get(mid) if mid else None
        row = _frozen(window[at], digests[at])
        if mid is None or saved is None or saved.digest != held or row is None:
            return None
        gained = _gained(saved.row, row, attachments)
        may_stay = running and row.get("role") == "tool"
        if gained is None and not (may_stay and _still_said(saved.row, row, attachments)):
            return None
        if gained is None or (gained and may_stay and not _done(row)):
            left[at] = held  # Output so far waits for its end, but not past its time.
            so_far[mid] = gained
        elif gained:
            results[mid] = gained
            owed[at] = held
    if left and _has_waited(late, size):
        if not has_new_row or None in so_far.values():
            return None
        results.update((mid, gained) for mid, gained in so_far.items() if gained)
        left = {}
    folded = _folded_out_of(late, window)
    for item in folded:
        if gained := _gained(item.saved, item.row, attachments, folded=True):
            results.setdefault(item.mid, gained)
    for mid, kept in late.unplaced.items():
        results.setdefault(mid, kept)
    no_row = bool(results) and not has_new_row
    if no_row:
        if not running or _has_waited(late, size):
            return None
        return Ride({}, {**left, **owed}, [], late.unplaced, True)
    return Ride(results, left, folded, {}, bool(left))


def settle(
    slot: _ChatSlot, ride: Ride, entries: list[dict], digests: list[bytes]
) -> list[dict] | None:
    """*entries*, the new rows of an append save, with the results of *ride* on one of them.

    Sets *digests* back for the rows that still owe a change, so the append basis says what
    the file holds. ``None`` when there is a result and no row for it, or it makes the row
    too long to be read again.
    """
    if ride.results:
        if not entries:
            return None
        # Not on a tool row if there is another: a release before this one can take the
        # tool data of a call back, and would drop the results with it.
        at = max(range(len(entries)), key=lambda i: (entries[i].get("role") != "tool", i))
        entries[at] = _late.carrying(entries[at], ride.results)
        if len(json.dumps(entries[at])) >= RECORD_CAP:
            return None
    for at, held in ride.left.items():
        digests[at] = held
    slot._late_results.ride = ride
    return entries


def _folded_out_of(late: SlotResults, window: list[dict]) -> list[_Folded]:
    """The folded rows *window* does not hold. One it holds left it after the save's copy was
    taken, and may have changed since the save read it: the next save writes it."""
    if not late.folded:
        return []
    here = {row_mid(row) for row in window}
    return [item for item in list(late.folded) if item.mid not in here]


def carry_over(
    slot: _ChatSlot,
    path: Path,
    prefix: str | PrefixSource,
    entries: list[dict],
    lines: list[str],
    foreign: list[str],
    *,
    rewrite: bool,
) -> None:
    """Keep, in a whole write, the results of tool rows it does not write itself.

    A window row is written with its own result. A tool row in the frozen prefix or in the
    archive is copied as it is, so its result has to stay on some row: the last one of
    *entries* with room for it, changed in place with its line. A tool row that a *rewrite*
    removes takes its result with it.
    """
    late = _of_file(slot, path)
    late.ride = None
    results: dict[str, dict[str, Any]] = {}
    if isinstance(prefix, str):
        start, passed = 0, _late.count_carriers(prefix)
    else:
        start, passed = prefix.offset + prefix.size, 0
    kept_lines = {line.strip() for line in foreign}
    for _at, row in _late.carriers(path, start):
        if passed > 0:
            passed -= 1  # A row of the prefix: it is copied with what it carries.
        elif not kept_lines or json.dumps(row) not in kept_lines:
            for mid, gained in _late.carried(row).items():
                results[mid] = _late.joined(results.get(mid), gained)
    attachments = (path.parent, path.stem)
    folded = _folded_out_of(late, entries)
    for item in folded:
        if left := _gained(item.saved, item.row, attachments, folded=True):
            results[item.mid] = _late.joined(results.get(item.mid), left)
    for mid, kept in late.unplaced.items():
        results[mid] = _late.joined(results.get(mid), kept)
    for entry in entries if results else ():
        mid = row_mid(entry) or ""
        # A row without the end its result has was read without it: the result stays.
        if mid in results and (_done(entry) or not results[mid].get("done")):
            del results[mid]
    if results and rewrite and path.exists():
        for mid in _removed(path, prefix, results):
            del results[mid]
    unplaced = _late.spread(results, entries, lines)
    late.ride = Ride({}, {}, folded, unplaced, False)
    if unplaced:
        logger.warning("Slot %s: no row to keep %d tool result(s) on", slot.key, len(unplaced))


def with_unsaved(slot: _ChatSlot, rows: list[dict]) -> list[dict]:
    """*rows*, read from *slot*'s file, with what it still owes that file for them.

    For a copy made while the turn runs. Nothing is saved here. Only a row that is not
    finished in *rows* is taken from memory.
    """
    late = slot._late_results
    held = [item.row for item in list(late.folded)] + list(slot.messages)
    now = {mid: row for row in held if (mid := row_mid(row))}
    newest = [now.get(_late.open_mid(row) or "", row) for row in rows]
    return _late.put_on(newest, late.unplaced)


def _removed(path: Path, prefix: str | PrefixSource, results: dict[str, Any]) -> list[str]:
    """The ids of *results* whose own row is in the file, but not in the part that stays."""
    with open(path, "rb") as handle:
        with mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as view:
            if isinstance(prefix, str):
                text = prefix.encode("utf-8", "surrogatepass")
                stays = [mid for mid in results if _late.holds_row(text, mid)]
            else:
                end = prefix.offset + prefix.size
                stays = [m for m in results if _late.holds_row(view, m, prefix.offset, end)]
            return [mid for mid in results if mid not in stays and _late.holds_row(view, mid)]


def committed(slot: _ChatSlot, window: list[dict], digests: list[bytes]) -> None:
    """Note what the save that just wrote *window* left in the file.

    *digests* is the append basis: the digest of what the file holds for each row.
    """
    late = slot._late_results
    ride, late.ride = late.ride, None
    known: dict[str, _Saved] = {}
    for row, digest in zip(window, digests, strict=True):
        mid = row_mid(row)
        if not mid or (_finished(row) and mid not in late.open):
            continue
        saved = late.open.get(mid)
        if saved is not None and saved.digest == digest:
            known[mid] = saved
        elif not _finished(row) and (held := _frozen(row, digest)) is not None:
            known[mid] = _Saved(digest, held)
    late.open = known
    if ride is not None:
        late.unplaced = ride.unplaced
        for item in ride.folded:
            late.folded.remove(item)
    if ride is None or not ride.waits:
        late.since = None
    if (ride is not None and ride.left) or late.folded or late.unplaced:
        slot._dirty = True


def note_folded(slot: _ChatSlot, rows: list[dict]) -> None:
    """Keep what *rows*, about to leave the window, have that the file does not. Of a call that
    still runs that is its output so far: nothing changes the row after this."""
    late = slot._late_results
    if not late.open:
        return
    for row in rows:
        mid = row_mid(row)
        saved = late.open.get(mid) if mid else None
        if mid and saved is not None and row_digest(row) != saved.digest:
            late.folded.append(_Folded(mid, saved.row, row))
