"""Readers that take a chat's file apart themselves give a late-saved result with its row.

``test_late_results_exits`` compares whole chats. Here are the single readers whose rows and
results can come from different files, or that read only a part of a file.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from pipeline_conductor_fleet_probe_helpers import LOAD_NAME
from skill_script_helpers import load_skill_script
from test_app_host_exports import _PINNED_WALK, _members, _sdk, granted, homes, rows  # noqa: F401

from kiro_crew import history as history_module
from kiro_crew import history_archive_text
from kiro_crew import history_late_results as late
from kiro_crew.atomic_write import replace_with_retry
from kiro_crew.history import ConversationLog
from kiro_crew.history_files import _archive_lines
from kiro_crew.security.memory_audit import _transcript_tail_rows

KEY = "dashboard_c1"
OUT = {"done": True, "output": "outneedle"}
WORD = {"row_text": {"role": "assistant", "at": 6, "text": "complete"}}


def _row(role: str, text: str, mid: str, **carried: dict) -> dict:
    row = {"role": role, "content": text, "meta": {"mid": mid}}
    return late.carrying(row, carried) if carried else row


def _lines(saved: list[dict]) -> list[str]:
    return [json.dumps(row) + "\n" for row in saved]


def _chat(folder: Path, *segments: list[dict], live: list[dict]) -> tuple[ConversationLog, list]:
    """A chat whose file holds *live*, after the archived *segments*."""
    chat = ConversationLog(folder)
    chat.append(KEY, "user", "hello")
    paths = [_archive_lines(KEY, _lines(part), "rotate", folder) for part in segments]
    with chat._path(KEY).open("a") as saved:
        saved.writelines(_lines(live))
    return ConversationLog(folder), paths


@pytest.mark.skipif(sys.platform == "win32", reason="Windows does not replace an open file")
@pytest.mark.parametrize("reader", ["audit", "stream"])
def test_a_read_takes_rows_and_results_from_one_file(tmp_path, monkeypatch, reader) -> None:
    """A save can put another file at the path while it is read."""
    path, other = tmp_path / "k.jsonl", tmp_path / "other"
    command = {"done": True, "kind": "execute", "input": '{"command": "rm -rf /"}'}
    tool, carrier = _row("tool", "Tool: a", "m-1"), _row("user", "x", "m-2", **{"m-1": command})
    path.write_text("".join(_lines([tool, carrier])))
    other.write_text("".join(_lines([late.merged([tool, carrier])[0]])))
    real = open

    def opened(name, *args, **kwargs):
        handle = real(name, *args, **kwargs)
        if name == path and other.exists():
            replace_with_retry(other, path)
        return handle

    monkeypatch.setattr("builtins.open", opened)
    if reader == "audit":
        [(_at, warning, _said), _x] = _transcript_tail_rows(path, 9, 0.0)
        assert warning
    else:
        got = list(ConversationLog(tmp_path)._read_projection._stream_rows("k", ["k"]))
        assert len(got) == 2 and got[0]["meta"]["input"] == command["input"]
    assert not other.exists()


@pytest.mark.parametrize(
    "gained",
    [
        {"row_text": {"role": "tool", "at": "0", "text": "x"}},
        {"row_text": {"role": "tool", "at": -1, "text": "x"}},
        {"row_text": {"role": "tool", "at": 0, "text": 5}},
        {"row_text": {"role": "tool", "at": 0, "text": "x", "was": 5}},
        {"row_text": "x"},
        {"crew_tool": "x"},
    ],
)
def test_a_damaged_result_is_left_out_and_the_chat_still_opens(tmp_path, gained) -> None:
    """A home that was brought in is copied as it is."""
    good = {"row_text": {"role": "tool", "at": 0, "text": "Tool: b"}}
    saved = [
        _row("tool", "Tool: a", "m-1"),
        _row("user", "x", "m-2", **{"m-1": good}),
        _row("user", "y", "m-3", **{"m-1": gained}),
    ]
    chat, _ = _chat(tmp_path, live=saved)
    want = ["hello", "Tool: b", "x", "y"]
    assert [r["content"] for r in chat.read_messages(KEY)] == want
    assert [r["content"] for r in chat.read_newest_first(KEY, list)] == want[::-1]


def test_a_result_goes_to_one_row_and_never_over_a_finished_one(tmp_path) -> None:
    """Two rows of a file that was brought in can have one id."""
    ended = _row("tool", "Tool: a", "m-1")
    ended["meta"].update(done=True, output="its own")
    saved = [ended, _row("tool", "Tool: b", "m-1"), _row("user", "x", "m-2", **{"m-1": OUT})]
    path = tmp_path / "k.jsonl"
    path.write_text("".join(_lines(saved)))
    want = ["its own", "outneedle", None]
    assert [r["meta"].get("output") for r in late.merged(saved)] == want
    assert [r["meta"].get("output") for r in late.newest_first(reversed(saved))] == want[::-1]
    with open(path, "rb") as handle:
        got = [r["meta"].get("output") for r in late.oldest_first(iter(saved), handle, path)]
    assert got == want
    assert late.completed(saved[:1], [(path, 0)]) == saved[:1]


@pytest.mark.parametrize("carrier_in", ["the same file", "a later segment", "the live file"])
def test_search_reads_a_reply_and_its_last_word_as_one_text(carrier_in, tmp_path) -> None:
    reply, said = _row("assistant", "build ", "m-1"), _row("user", "x", "m-2", **{"m-1": WORD})
    if carrier_in == "the same file":
        chat, _ = _chat(tmp_path, live=[reply, said])
    elif carrier_in == "a later segment":
        chat, _ = _chat(tmp_path, [reply], [said], live=[])
    else:
        chat, _ = _chat(tmp_path, [reply], live=[said])
    [found] = chat.search_sessions('"build complete"', by_meaning=False)
    assert "build complete" in found["snippet"]
    assert sorted(chat._iter_message_texts(KEY)) == ["build complete", "hello", "x"]


def test_search_finds_only_the_title_a_call_has_now(tmp_path) -> None:
    title = {"row_text": {"role": "tool", "at": 0, "text": "Tool: newneedle", "was": "Tool: old"}}
    saved = [_row("tool", "Tool: oldneedle", "m-1"), _row("user", "x", "m-2", **{"m-1": title})]
    chat, _ = _chat(tmp_path, live=saved)
    assert chat.search_sessions("newneedle", by_meaning=False)
    assert not chat.search_sessions("oldneedle", by_meaning=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("carrier_in", ["past the read limit", "a later segment", "the live file"])
async def test_an_archive_page_has_a_result_saved_after_what_it_reads(
    carrier_in, tmp_path, monkeypatch
) -> None:
    from kiro_crew.dashboard.handlers import api_session_archive_read
    from kiro_crew.dashboard.handlers.sessions_parts import history_reads

    tool, said = _row("tool", "Tool: a", "m-1"), _row("user", "x", "m-3", **{"m-1": OUT})
    if carrier_in == "past the read limit":
        _, paths = _chat(tmp_path, [tool, _row("user", "z" * 600_000, "m-2"), said], live=[])
    elif carrier_in == "a later segment":
        _, paths = _chat(tmp_path, [tool], [said], live=[])
    else:
        _, paths = _chat(tmp_path, [tool], live=[said])
    monkeypatch.setattr(history_reads, "_archive_dir", lambda: paths[0].parent)
    server = web.Application()
    server.router.add_get("/a/{name}", api_session_archive_read)
    async with TestClient(TestServer(server)) as asked:
        reply = await asked.get(f"/a/{paths[0].name}")
        assert reply.status == 200
        [_head, shown] = map(json.loads, (await reply.text()).splitlines())
    assert shown["meta"]["output"] == "outneedle"


@_PINNED_WALK
@pytest.mark.parametrize("same_file", [True, False])
def test_an_apps_copy_has_each_result_on_its_row_and_no_piece_of_a_reply(
    same_file, granted, homes  # noqa: F811
) -> None:
    owners = [_row("assistant", "build ", "m-1"), _row("tool", "Tool: a", "m-2")]
    said = _row("user", "x", "m-3", **{"m-1": WORD, "m-2": OUT})
    folder = homes["data"] / "sessions"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{KEY}.jsonl").write_text("".join(_lines([*owners * same_file, said])))
    [body] = _members(_sdk(homes).sessions()["path"]).values()
    got = [json.loads(line) for line in body.decode().splitlines()]
    assert body.count(b"complete") == same_file
    assert b"outneedle" in body
    if same_file:
        assert got[0]["content"] == "build complete"
        assert got[1]["meta"]["output"] == "outneedle"


def test_a_merge_of_two_copies_keeps_a_result_saved_on_a_later_row(tmp_path) -> None:
    from kiro_crew.channel_transcript_migration import migrate_channel_transcripts

    stem = "slack_1785370133.085469"
    tool, said = _row("tool", "Tool: a", "m-1"), _row("user", "x", "m-2")
    for at, row in enumerate((tool, said)):
        row["ts"] = f"2026-08-01T10:00:0{at}"
    title = {"row_text": {"role": "tool", "at": 0, "text": "Tool: ls"}}
    copy = [tool, late.carrying(said, {"m-1": {**OUT, **title}})]
    chat = ConversationLog(tmp_path)
    for channel in ([tool, said], [{**r} for r in late.merged(copy)[:1]] + [said]):
        for name, saved in ((stem, channel), (f"dashboard_{stem}", copy)):
            lines = _lines([{"_type": "metadata"}, *saved])
            (tmp_path / f"{name}.jsonl").write_text("".join(lines))
        assert migrate_channel_transcripts(chat) == 1
        chat._invalidate_cache(stem)
        got = [r for r in chat.read_messages(stem) if r["content"] == "Tool: ls"]
        assert [r["meta"]["output"] for r in got] == ["outneedle"]


def _big_chat(folder: Path, monkeypatch, *saved: dict) -> tuple[ConversationLog, Path]:
    """A chat over its size, without its first row, whose rows memory has all read."""
    monkeypatch.setattr(history_module, "_SESSION_MAX_BYTES", 3_000)
    path = folder / f"{KEY}.jsonl"
    path.write_text("".join(_lines([{"_type": "metadata", "last_consolidated": 6}, *saved])))
    return ConversationLog(folder), path


def _rotate(chat: ConversationLog, path: Path, monkeypatch, keep: int, **save: int) -> int:
    monkeypatch.setattr(history_module, "_SESSION_KEEP_LINES", keep)
    with chat._locked(KEY):
        return chat._maybe_rotate(path, KEY, **save)


def _shown(chat: ConversationLog) -> list[tuple[str, str | None]]:
    chat._invalidate_cache(KEY)
    read = chat.read_messages_chained_full(KEY)
    return [(row["meta"]["mid"], row["meta"].get("output")) for row in read]


@pytest.mark.parametrize("again", ["by a save, further", "by an append, less far"])
def test_a_rotation_after_a_killed_one_moves_each_row_once(tmp_path, monkeypatch, again) -> None:
    """The killed one wrote the archive, but not the live file, which still has all rows."""
    saved = [
        _row("user", "z" * 4_000, "m-0"),
        _row("tool", "Tool: a", "m-1"),
        _row("user", "x", "m-2", **{"m-1": OUT}),
        *(_row("user", "y", f"m-{n}") for n in (3, 4, 5)),
    ]
    chat, path = _big_chat(tmp_path, monkeypatch, *saved)
    before, further = path.read_bytes(), again == "by a save, further"
    assert _rotate(chat, path, monkeypatch, 4 if further else 2) == (2 if further else 4)
    path.write_bytes(before)
    want = [(row["meta"]["mid"], "outneedle" if n == 1 else None) for n, row in enumerate(saved)]
    assert _shown(chat) == want
    if further:
        assert _rotate(chat, path, monkeypatch, 2, drop_at_most=3) == 3
    else:
        assert _rotate(chat, path, monkeypatch, 4) == 2
    assert _shown(chat) == want


def test_a_result_for_an_archived_row_stays_when_its_carrier_leaves(tmp_path, monkeypatch) -> None:
    """The archive has the carrier's row too, from before it carried the result."""
    tool, bare = _row("tool", "Tool: a", "m-1"), _row("user", "z" * 4_000, "m-2")
    _archive_lines(KEY, _lines([tool, bare]), "rotate", base=tmp_path)
    rest = [_row("user", "y", f"m-{n}") for n in (3, 4)]
    chat, path = _big_chat(tmp_path, monkeypatch, late.carrying(bare, {"m-1": OUT}), *rest)
    want = [("m-1", "outneedle"), ("m-2", None), ("m-3", None), ("m-4", None)]
    assert _shown(chat) == want
    assert _rotate(chat, path, monkeypatch, 2) == 1
    assert _shown(chat) == want


@pytest.mark.parametrize("keep", [2, 1])
@pytest.mark.parametrize(
    "bad",
    [
        '{"role": "user", "content": "torn',
        '{"role": "user", "content": "x", "meta": {"mid": "m-9", "crew_tool": "odd"}}',
    ],
)
def test_a_damaged_last_line_stays_and_the_result_goes_on_a_good_one(
    tmp_path, monkeypatch, bad, keep
) -> None:
    _archive_lines(KEY, _lines([_row("tool", "Tool: a", "m-1")]), "rotate", base=tmp_path)
    saved = [_row("user", "z" * 4_000, "m-2", **{"m-1": OUT}), _row("user", "y", "m-3")]
    chat, path = _big_chat(tmp_path, monkeypatch, *saved)
    with path.open("a") as file:
        file.write(bad + "\n")
    want = _shown(chat)
    assert want[0] == ("m-1", "outneedle")
    assert _rotate(chat, path, monkeypatch, keep) == 3 - keep
    assert path.read_text().splitlines()[-1] == bad
    assert _shown(chat) == want


def test_a_bad_field_of_a_rows_own_does_not_stop_the_read(tmp_path) -> None:
    reply = _row("assistant", "build ", "m-1")
    reply["meta"]["row_text"] = {"at": "x"}
    chat, _ = _chat(tmp_path, live=[reply, _row("user", "x", "m-2", **{"m-1": WORD})])
    read = chat.read_messages(KEY)
    assert [r["content"] for r in read] == ["hello", "build complete", "x"]
    assert read[1]["meta"]["row_text"] == {"at": "x"}


def test_a_half_done_rotation_counts_no_prompt_twice(tmp_path, monkeypatch) -> None:
    from kiro_crew.session_digest import _scan_transcript

    saved = [
        _row("tool", "Tool: a", "m-1"),
        _row("user", "z" * 4_000, "m-2", **{"m-1": OUT}),
        *(_row("user", "y", f"m-{n}") for n in (3, 4)),
    ]
    chat, path = _big_chat(tmp_path, monkeypatch, *saved)
    before = path.read_bytes()
    assert _rotate(chat, path, monkeypatch, 2) == 2
    path.write_bytes(before)
    segments = tuple(history_archive_text.rotated_segment_paths(tmp_path, KEY))
    assert _scan_transcript(path, segments=segments)[1] == 2


def test_a_footer_saved_on_a_later_row_names_its_model(tmp_path) -> None:
    from kiro_crew.eval import tasks

    footer = {"turn_stats": {"model": "m-a"}}
    saved = [_row("assistant", "ok ", "m-1"), _row("user", "x", "m-2", **{"m-1": footer})]
    (tmp_path / "transcript.jsonl").write_text("".join(_lines(saved)))
    assert tasks._served_models(tmp_path) == ["m-a"]


def test_the_fleet_probe_reads_a_report_with_its_last_word(tmp_path) -> None:
    """The script reads the file by itself: it cannot import the package."""
    scripts = Path(late.__file__).parent / "builtin_skills" / "pipeline-conductor" / "scripts"
    probe = load_skill_script(LOAD_NAME, scripts / "fleet_probe.py")
    word = {"row_text": {"role": "assistant", "at": 10, "text": "#12"}}
    saved = [
        _row("assistant", "GREEN: PR ", "m-1"),
        _row("tool", "Tool: a", "m-2"),
        _row("user", "x", "m-3", **{"m-1": word, "m-2": OUT}),
    ]
    path = tmp_path / "s.jsonl"
    path.write_text("".join(_lines(saved)))
    entries, index = probe._tail_entries(path, 200_000)
    assert [e["content"] for e in entries] == [r["content"] for r in late.merged(saved)]
    assert entries[0]["content"] == "GREEN: PR #12" and index == 1
