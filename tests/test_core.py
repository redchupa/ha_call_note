"""Unit tests for the pure modules. Synthetic data only, never real recordings."""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
import importlib.util
import json
import os
from pathlib import Path
import random
import shutil
import subprocess
import sys
import types
from urllib.parse import unquote

import pytest

ROOT = Path(__file__).resolve().parent.parent
COMP = ROOT / "custom_components" / "ha_call_note"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"hcn_{name}", COMP / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


fp = _load("filename_parser")
audio = _load("audio")
db_mod = _load("db")
scanner = _load("scanner")
# downloads.py uses audio.py next to it, so it is loaded as part of a package.
_package = types.ModuleType("hcn")
_package.__path__ = [str(COMP)]
sys.modules["hcn"] = _package
downloads = importlib.import_module("hcn.downloads")

MTIME = datetime(2026, 1, 2, 3, 4, 5)


# ---- filename parser -----------------------------------------------------


@pytest.mark.parametrize(
    ("name", "who", "started"),
    [
        ("통화 홍길동_260315_101500.m4a", "홍길동", datetime(2026, 3, 15, 10, 15, 0)),
        ("통화 녹음 홍길동_220105_090000.m4a", "홍길동", datetime(2022, 1, 5, 9, 0, 0)),
        ("통화 녹음 #가게 담당자 김씨_230601_140000.m4a", "#가게 담당자 김씨", datetime(2023, 6, 1, 14, 0, 0)),
        ("통화 녹음 0101 테스트 친구_190704_080910.m4a", "0101 테스트 친구", datetime(2019, 7, 4, 8, 9, 10)),
        ("통화 친구♡_190102_030405.m4a", "친구♡", datetime(2019, 1, 2, 3, 4, 5)),
        ("통화 01000000000_250101_000001.m4a", "01000000000", datetime(2025, 1, 1, 0, 0, 1)),
        ("통화 이름_with_underscore_240101_120000.m4a", "이름_with_underscore", datetime(2024, 1, 1, 12, 0, 0)),
    ],
)
def test_call_names(name, who, started):
    parsed = fp.parse_filename(name, MTIME)
    assert parsed.kind == fp.KIND_CALL
    assert parsed.who == who
    assert parsed.started_at == started
    assert parsed.from_name


def test_call_bad_date_falls_back_to_mtime():
    parsed = fp.parse_filename("통화 홍길동_261399_101500.m4a", MTIME)
    assert parsed.kind == fp.KIND_CALL
    assert parsed.started_at == MTIME
    assert not parsed.from_name


def test_voice_names():
    dated = fp.parse_filename("음성 261214_093000.m4a", MTIME)
    assert (dated.kind, dated.started_at, dated.who) == (
        fp.KIND_VOICE,
        datetime(2026, 12, 14, 9, 30, 0),
        None,
    )
    numbered = fp.parse_filename("음성 004.m4a", MTIME)
    assert (numbered.kind, numbered.started_at, numbered.from_name) == (fp.KIND_VOICE, MTIME, False)


def test_other_names():
    parsed = fp.parse_filename("meeting.mp3", MTIME)
    assert parsed.kind == fp.KIND_OTHER
    assert parsed.started_at == MTIME


# ---- segment planning -----------------------------------------------------


FFMPEG_STDERR = """
  Duration: 00:01:05.50, start: 0.000000, bitrate: 128 kb/s
[silencedetect @ 0x1] silence_start: 12.0
[silencedetect @ 0x1] silence_end: 13.0 | silence_duration: 1.0
[silencedetect @ 0x1] silence_start: 40.2
[silencedetect @ 0x1] silence_end: 41.0 | silence_duration: 0.8
[silencedetect @ 0x1] silence_start: 64.0
"""


def test_parse_ffmpeg_output():
    duration = audio.parse_duration(FFMPEG_STDERR)
    assert duration == pytest.approx(65.5)
    assert audio.parse_silences(FFMPEG_STDERR, duration) == [
        (12.0, 13.0),
        (40.2, 41.0),
        (64.0, 65.5),
    ]
    assert audio.parse_duration("garbage") is None


def test_plan_cuts_at_silences():
    plan = audio.plan_segments(65.5, [(12.0, 13.0), (40.2, 41.0), (64.0, 65.5)])
    assert plan == [(0.0, 12.5), (12.5, 40.6), (40.6, 65.5)]


def test_plan_forces_cut_without_silence():
    plan = audio.plan_segments(95.0, [])
    assert plan == [(0.0, 30.0), (30.0, 60.0), (60.0, 90.0), (90.0, 95.0)]


def test_plan_merges_tiny_tail():
    plan = audio.plan_segments(60.4, [])
    assert plan == [(0.0, 30.0), (30.0, 55.4), (55.4, 60.4)]  # joined, then divided again: 30.4 s is too long


def test_plan_three_hours_is_bounded():
    duration = 3 * 3600.0
    plan = audio.plan_segments(duration, [])
    assert len(plan) == 360
    assert plan[0][0] == 0.0 and plan[-1][1] == duration
    for (s1, e1), (s2, _) in zip(plan, plan[1:]):
        assert e1 == s2
        assert 0 < e1 - s1 <= audio.MAX_SEGMENT


def test_plan_prefers_clean_pause_then_longest_breath():
    # Window 0~30 s: only breaths (0.2 s at 10 s, 0.3 s at 20 s) -> cut at the longer one.
    # Next window: a clean 0.5 s pause at 40 s wins over a later breath at 45 s.
    silences = [(9.9, 10.1), (19.85, 20.15), (39.75, 40.25), (44.9, 45.1)]
    plan = audio.plan_segments(70.0, silences)
    assert plan[0] == (0.0, 20.0)
    assert plan[1] == (20.0, 40.0)


def test_plan_empty():
    assert audio.plan_segments(0, []) == []
    assert audio.plan_segments(3.2, []) == [(0.0, 3.2)]


# ---- database -------------------------------------------------------------


@pytest.fixture
def store(tmp_path, monkeypatch):
    # The tests use one-syllable transcripts; do not take them for silence.
    monkeypatch.setattr(db_mod, "EMPTY_CHARS", 0)
    store = db_mod.NoteDB(str(tmp_path / "sub" / "notes.db"))
    yield store
    store.close()


def test_squash():
    assert db_mod.squash(" 냉장 고\n수리 ") == "냉장고수리"


def test_queue_and_resume(store):
    a = store.add_recording("/m/a.m4a", "a.m4a", 10, "call", "가", datetime(2026, 1, 2))
    b = store.add_recording("/m/b.m4a", "b.m4a", 10, "voice", None, datetime(2026, 1, 1))
    assert store.add_recording("/m/a.m4a", "a.m4a", 10, "call", "가", datetime(2026, 1, 2)) == 0
    assert store.known_paths() == {"/m/a.m4a": 10, "/m/b.m4a": 10}

    # Newest pending first.
    assert store.next_job()["id"] == a
    store.set_plan(b, 60.0, [(0.0, 30.0), (30.0, 60.0)])
    # A half-done older job does not go before a newer one; its plan is kept for later.
    assert store.next_job()["id"] == a

    store.save_segment(b, 0, 0.0, 30.0, " 안녕하세요 냉장 고가 ", 50.0)
    assert store.done_segment_count(b) == 1
    stats = store.stats()
    assert stats["pending"] == 2
    assert stats["current"]["progress"] == 50.0

    store.save_segment(b, 1, 30.0, 60.0, "고장났어요", 100.0)
    store.finish(b)
    stats = store.stats()
    assert (stats["pending"], stats["done"]) == (1, 1)
    assert stats["last"]["id"] == b
    assert store.next_job()["id"] == a
    # Once the newer one is done, the half-done one comes back with its plan.
    c = store.add_recording("/m/c.m4a", "c.m4a", 10, "call", None, datetime(2025, 12, 1))
    store.set_plan(c, 60.0, [(0.0, 30.0), (30.0, 60.0)])
    store.set_plan(a, 30.0, [(0.0, 30.0)])
    store.save_segment(a, 0, 0.0, 30.0, "가", 100.0)
    store.finish(a)
    job = store.next_job()
    assert job["id"] == c
    assert json.loads(job["plan"]) == [[0.0, 30.0], [30.0, 60.0]]


def test_search_ignores_spaces_and_has_context(store):
    rid = store.add_recording("/m/a.m4a", "a.m4a", 1, "call", "가", datetime(2026, 1, 2))
    store.set_plan(rid, 90.0, [(0, 30), (30, 60), (60, 90)])
    store.save_segment(rid, 0, 0.0, 30.0, "여보세요", 33)
    store.save_segment(rid, 1, 30.0, 60.0, "냉장 고 가 안 돼요", 66)
    store.save_segment(rid, 2, 60.0, 90.0, "내일 갈게요", 100)
    store.finish(rid)

    hits = store.search("냉장고")
    assert len(hits) == 1
    hit = hits[0]
    assert (hit["recording_id"], hit["start_s"]) == (rid, 30.0)
    assert hit["prev_text"] == "여보세요"
    assert hit["next_text"] == "내일 갈게요"
    assert store.search("  ") == []
    assert store.search("100%") == []  # LIKE wildcards are escaped
    assert store.search("_") == []


def test_reset_and_errors(store):
    rid = store.add_recording("/m/a.m4a", "a.m4a", 1, "call", None, datetime(2026, 1, 2))
    store.set_plan(rid, 30.0, [(0, 30)])
    store.save_segment(rid, 0, 0, 30, "텍스트", 100)
    store.finish(rid)
    assert store.reset(rid)
    assert store.transcript(rid) == []
    assert store.get_recording(rid)["status"] == db_mod.STATUS_PENDING
    assert not store.reset(9999)

    store.fail(rid, "x" * 900)
    assert store.stats()["error"] == 1
    assert store.retry_errors() == 1
    assert store.stats()["error"] == 0


def test_list_filters_by_kind(store):
    store.add_recording("/m/a.m4a", "a.m4a", 1, "call", None, datetime(2026, 1, 2))
    store.add_recording("/m/b.m4a", "b.m4a", 1, "voice", None, datetime(2026, 1, 3))
    assert [r["name"] for r in store.list_recordings()] == ["b.m4a", "a.m4a"]
    assert [r["name"] for r in store.list_recordings("call")] == ["a.m4a"]


def _done(store, path, kind, who, started, texts):
    rid = store.add_recording(path, path.rsplit("/", 1)[-1], 1, kind, who, started)
    store.set_plan(rid, 30.0 * len(texts), [(i * 30.0, i * 30.0 + 30) for i in range(len(texts))])
    for i, text in enumerate(texts):
        store.save_segment(rid, i, i * 30.0, i * 30.0 + 30, text, 100 * (i + 1) / len(texts))
    store.finish(rid)
    return rid


def test_list_filters_by_date_and_name(store):
    a = _done(store, "/m/홍길동_010-0000-0000_260301_101500.m4a", "call", "홍길동", datetime(2026, 3, 1, 10, 15), ["가"])
    b = _done(store, "/m/메모_260310.m4a", "voice", None, datetime(2026, 3, 10, 23, 59), ["나"])
    _done(store, "/m/x.m4a", "call", "김철수", datetime(2026, 4, 1), ["다"])
    from datetime import date

    ids = lambda rows: [r["id"] for r in rows]  # noqa: E731
    # Inclusive range, whole days (23:59 on the last day still counts).
    assert ids(store.list_recordings(date_from=date(2026, 3, 1), date_to=date(2026, 3, 10))) == [b, a]
    assert ids(store.list_recordings(date_from=date(2026, 3, 2), date_to=date(2026, 3, 10))) == [b]
    # Name search covers file name, other party and title; LIKE wildcards are literal.
    assert ids(store.list_recordings(name="홍길")) == [a]
    assert ids(store.list_recordings(name="010-0000")) == [a]
    assert ids(store.list_recordings(name="%")) == []
    store.set_refined(b, "택배 받을 곳 메모", [])
    assert ids(store.list_recordings(name="택배")) == [b]
    # Search takes the same filters.
    assert [h["recording_id"] for h in store.search("가", date_to=date(2026, 3, 5))] == [a]
    assert store.search("가", kind="voice") == []


def test_refine_title_fixes_and_search(store):
    rid = _done(
        store, "/m/a.m4a", "call", "가", datetime(2026, 1, 2),
        ["계약근은 월요일에", "시청해 주셔서 감사합니다", "네 알겠습니다"],
    )
    assert store.refine_queue()["remaining"] == 1
    count = store.set_refined(
        rid,
        "  계약금   송금 —\n월요일 ",
        [(0, "계약금은 월요일에"), (1, None), (2, " 네 알겠습니다 "), (99, "없는 줄")],
        passes=3,
    )
    assert count == 2  # line 2 equals the raw text, line 99 does not exist
    rec = store.get_recording(rid)
    assert (rec["title"], rec["refine_passes"]) == ("계약금 송금 — 월요일", 3)
    assert rec["refined_at"]
    seg = {s["idx"]: s for s in store.transcript(rid)}
    assert seg[0]["text"] == "계약근은 월요일에"  # raw text is never changed
    assert seg[0]["text_fixed"] == "계약금은 월요일에"
    assert seg[1]["text_fixed"] == ""  # hidden line
    assert seg[2]["text_fixed"] is None

    # Search finds corrected and raw wording, and shows the corrected text.
    assert store.search("계약금")[0]["text"] == "계약금은 월요일에"
    assert store.search("계약근")[0]["text"] == "계약금은 월요일에"
    # A hidden line still matches its raw text but shows that text, not an empty line.
    assert store.search("시청해")[0]["text"] == "시청해 주셔서 감사합니다"
    assert store.refine_queue()["remaining"] == 0
    assert store.stats()["refined"] == 1

    assert store.clear_refined(rid)
    assert store.get_recording(rid)["title"] is None
    assert all(s["text_fixed"] is None for s in store.transcript(rid))
    assert store.refine_queue()["remaining"] == 1
    assert store.set_refined(9999, "x", []) is None
    assert not store.clear_refined(9999)


def test_refine_queue_skips_unfinished_and_is_newest_first(store):
    old = _done(store, "/m/a.m4a", "call", None, datetime(2026, 1, 1), ["하나", "둘"])
    new = _done(store, "/m/b.m4a", "call", None, datetime(2026, 1, 2), ["셋"])
    store.add_recording("/m/c.m4a", "c.m4a", 1, "call", None, datetime(2026, 1, 3))
    queue = store.refine_queue()
    assert [r["id"] for r in queue["recordings"]] == [new, old]
    assert (queue["recordings"][1]["segments"], queue["recordings"][1]["chars"]) == (2, 3)


def test_old_database_gets_new_columns(tmp_path):
    path = str(tmp_path / "notes.db")
    store = db_mod.NoteDB(path)
    store.close()
    import sqlite3

    conn = sqlite3.connect(path)
    for table, cols in db_mod._ADDED_COLUMNS.items():
        conn.execute("DROP TRIGGER IF EXISTS trg_archived_at")
        conn.execute("DROP INDEX IF EXISTS idx_segments_failed")
        for col in cols:
            conn.execute(f"ALTER TABLE {table} DROP COLUMN {col}")
    conn.commit()
    conn.close()

    store = db_mod.NoteDB(path)  # migrates
    rid = _done(store, "/m/a.m4a", "call", None, datetime(2026, 1, 1), ["가"])
    assert store.set_refined(rid, "제목", [(0, "나")]) == 1
    store.close()


def test_failed_piece_is_marked_and_retried(store):
    rid = store.add_recording("/m/a.m4a", "a.m4a", 1, "call", None, datetime(2026, 1, 1))
    store.set_plan(rid, 60.0, [(0.0, 30.0), (30.0, 60.0)])
    store.save_segment(rid, 0, 0.0, 30.0, "안녕하세요", 50)
    store.save_segment(rid, 1, 30.0, 60.0, None, 100)  # STT failed
    # Not retried while the recording is still being transcribed.
    assert store.next_failed_segment() is None
    store.finish(rid)
    assert store.stats()["failed_segments"] == 1
    assert [s["failed"] for s in store.transcript(rid)] == [0, 1]

    piece = store.next_failed_segment()
    assert (piece["recording_id"], piece["idx"], piece["path"]) == (rid, 1, "/m/a.m4a")
    store.save_segment(rid, 1, 30.0, 60.0, None, None)  # failed again
    store.save_segment(rid, 1, 30.0, 60.0, None, None)  # third time: given up
    assert store.next_failed_segment() is None
    assert store.stats()["failed_segments"] == 1
    assert store.stats()["current"] is None  # progress untouched, still done

    # The service gives given-up pieces new tries; a success clears the mark.
    assert store.retry_errors() == 1
    assert store.next_failed_segment()["idx"] == 1
    store.save_segment(rid, 1, 30.0, 60.0, "냉장고가 고장났어요", None)
    assert store.stats()["failed_segments"] == 0
    assert store.next_failed_segment() is None
    assert [r["recording_id"] for r in store.search("냉장고")] == [rid]


def test_failure_keeps_earlier_text_and_success_drops_old_fix(store):
    rid = _done(store, "/m/a.m4a", "call", None, datetime(2026, 1, 1), ["직비 연결"])
    store.set_refined(rid, "제목", [(0, "지그비 연결")])
    store.save_segment(rid, 0, 0.0, 30.0, None, None)
    seg = store.transcript(rid)[0]
    assert (seg["text"], seg["text_fixed"], seg["failed"]) == ("직비 연결", "지그비 연결", 1)
    store.save_segment(rid, 0, 0.0, 30.0, "지그비 연결", None)
    seg = store.transcript(rid)[0]
    assert (seg["text"], seg["text_fixed"], seg["failed"]) == ("지그비 연결", None, 0)


def test_upgrade_marks_old_empty_lines_for_one_retry(tmp_path):
    path = str(tmp_path / "notes.db")
    store = db_mod.NoteDB(path)
    rid = _done(store, "/m/a.m4a", "call", None, datetime(2026, 1, 1), ["말", ""])
    store.close()
    import sqlite3

    conn = sqlite3.connect(path)
    conn.execute("DROP INDEX IF EXISTS idx_segments_failed")
    conn.execute("ALTER TABLE segments DROP COLUMN failed")
    conn.commit()
    conn.close()

    store = db_mod.NoteDB(path)  # adds the column, marks the empty line
    assert store.next_failed_segment()["idx"] == 1
    store.save_segment(rid, 1, 30.0, 60.0, "", None)  # silence after all
    assert store.next_failed_segment() is None
    store.close()
    store = db_mod.NoteDB(path)  # opening again does not mark it a second time
    assert store.next_failed_segment() is None
    store.close()


def test_word_list_fixes_lines_and_leaves_refined_ones(store):
    a = _done(store, "/m/a.m4a", "call", None, datetime(2026, 1, 1), ["직비 허브를 샀어요", "안녕하세요"])
    b = _done(store, "/m/b.m4a", "call", None, datetime(2026, 1, 2), ["직비 센서"])
    store.set_refined(b, "제목", [(0, "지그비 센서요")])  # corrected by the refine step

    assert store.glossary_set("직", "지") is None  # one letter: refused
    assert store.glossary_set("직비", "직비") is None
    assert store.glossary_set(" 직비 ", "지그비") == 1  # only the unrefined line
    assert store.glossary_list() == [{"wrong": "직비", "right": "지그비"}]
    seg = store.transcript(a)[0]
    assert (seg["text"], seg["text_fixed"]) == ("직비 허브를 샀어요", "지그비 허브를 샀어요")
    assert store.transcript(b)[0]["text_fixed"] == "지그비 센서요"
    assert {h["recording_id"] for h in store.search("지그비")} == {a, b}

    # New lines get the word list right away.
    c = _done(store, "/m/c.m4a", "call", None, datetime(2026, 1, 3), ["직비가 끊겨요"])
    assert store.transcript(c)[0]["text_fixed"] == "지그비가 끊겨요"

    # Changing and deleting an entry redoes the lines; refine-step text stays.
    assert store.glossary_set("직비", "Zigbee") == 2
    assert store.transcript(a)[0]["text_fixed"] == "Zigbee 허브를 샀어요"
    assert store.glossary_delete("없는말") is None
    assert store.glossary_delete("직비") == 2
    assert store.transcript(a)[0]["text_fixed"] is None
    assert store.transcript(b)[0]["text_fixed"] == "지그비 센서요"


def test_word_list_comes_back_when_refine_is_cleared(store):
    rid = _done(store, "/m/a.m4a", "call", None, datetime(2026, 1, 1), ["직비 연결", "메터 기기"])
    store.glossary_set("직비", "지그비")
    store.set_refined(rid, "제목", [(0, "지그비 연결이요"), (1, "매터 기기")])
    store.set_refined(rid, "제목", [(0, "직비 연결")])  # withdrawn -> word list again
    assert store.transcript(rid)[0]["text_fixed"] == "지그비 연결"
    store.clear_refined(rid)
    assert [s["text_fixed"] for s in store.transcript(rid)] == ["지그비 연결", None]


def test_search_with_several_words(store):
    a = _done(store, "/m/a.m4a", "call", None, datetime(2026, 1, 1), ["보일러가 고장", "내일 수리 기사 방문"])
    _done(store, "/m/b.m4a", "call", None, datetime(2026, 1, 2), ["보일러 점검만 했어요"])
    c = _done(store, "/m/c.m4a", "call", None, datetime(2026, 1, 3), ["보일러 수 리 끝"])

    hits = store.search("보일러 수리")
    assert {h["recording_id"] for h in hits} == {a, c}  # b has no '수리'
    assert sorted(h["idx"] for h in hits if h["recording_id"] == a) == [0, 1]
    # A one-letter word is not searched alone: this is still the phrase '냉장고'.
    assert db_mod.search_terms("냉장 고") == []
    assert store.search("냉장 고") == []
    assert len(store.search("보일러")) == 3


def test_people_star_memo_and_filters(store):
    a = _done(store, "/m/a.m4a", "call", "홍길동", datetime(2026, 1, 1), ["가"])
    b = _done(store, "/m/b.m4a", "call", "홍길동", datetime(2026, 1, 5), ["나"])
    c = _done(store, "/m/c.m4a", "call", "김철수", datetime(2026, 1, 3), ["가"])
    _done(store, "/m/d.m4a", "voice", None, datetime(2026, 1, 4), ["가"])

    people = store.people()
    assert [(p["who"], p["count"]) for p in people] == [("홍길동", 2), ("김철수", 1)]
    assert people[0]["last_at"].startswith("2026-01-05") and people[0]["total_s"] == 60.0

    assert [r["id"] for r in store.list_recordings(who="홍길동")] == [b, a]
    assert {h["recording_id"] for h in store.search("가", who="홍길동")} == {a}

    assert store.set_mark(c, starred=True, note="  계약서 확인 ")
    assert not store.set_mark(9999, starred=True)
    assert [r["id"] for r in store.list_recordings(starred=True)] == [c]
    assert {h["recording_id"] for h in store.search("가", starred=True)} == {c}
    assert [r["id"] for r in store.list_recordings(name="계약서")] == [c]
    rec = store.get_recording(c)
    assert (rec["starred"], rec["note"]) == (1, "계약서 확인")
    store.set_mark(c, starred=False)  # the memo is left alone
    rec = store.get_recording(c)
    assert (rec["starred"], rec["note"]) == (None, "계약서 확인")


def test_summary_and_todos(store):
    rid = _done(store, "/m/a.m4a", "call", None, datetime(2026, 1, 1), ["가"])
    assert store.get_recording(rid)["todos"] == []
    store.set_refined(rid, "제목", [], 3, " 세탁기 AS를 접수했다. ", ["목요일 기사 방문", "  ", "x" * 500])
    rec = store.get_recording(rid)
    assert rec["summary"] == "세탁기 AS를 접수했다."
    assert rec["todos"] == ["목요일 기사 방문", "x" * db_mod.MAX_TODO]
    assert [r["id"] for r in store.list_recordings(name="세탁기")] == [rid]
    store.set_mark(rid, starred=True)
    store.clear_refined(rid)
    rec = store.get_recording(rid)
    assert (rec["summary"], rec["todos"], rec["starred"]) == (None, [], 1)


def test_newest_recording_goes_first_even_over_a_half_done_one(store):
    old = store.add_recording("/m/old.m4a", "old.m4a", 1, "call", None, datetime(2026, 1, 1))
    assert store.next_job()["id"] == old
    store.set_plan(old, 60.0, [(0.0, 30.0), (30.0, 60.0)])  # now 'processing'
    store.save_segment(old, 0, 0.0, 30.0, "가", 50.0)

    new = store.add_recording("/m/new.m4a", "new.m4a", 1, "call", None, datetime(2026, 2, 1))
    assert store.next_job()["id"] == new  # the worker leaves the old one for now
    store.set_plan(new, 30.0, [(0.0, 30.0)])
    store.save_segment(new, 0, 0.0, 30.0, "나", 100.0)
    store.finish(new)

    assert store.next_job()["id"] == old  # resumed from the piece it stopped at
    assert store.done_segment_count(old) == 1


def test_owner_edit_wins_over_everything_and_can_be_withdrawn(store):
    rid = _done(store, "/m/a.m4a", "call", None, datetime(2026, 1, 1), ["직비 허브 삿어요", "안녕하세요"])
    store.glossary_set("직비", "지그비")
    assert store.edit_segment(rid, 9, "x") is None

    line = store.edit_segment(rid, 0, "  지그비 허브를  샀어요 ")
    assert line == {"idx": 0, "text_fixed": "지그비 허브를 샀어요", "fixed_by": "user"}
    seg = store.transcript(rid)[0]
    assert (seg["text"], seg["fixed_by"]) == ("직비 허브 삿어요", "user")  # raw text kept
    assert {h["idx"] for h in store.search("샀어요")} == {0}

    # The refine step, the word list and a retried piece all leave it alone.
    store.set_refined(rid, "제목", [(0, "다른 문장"), (1, "안녕하세요.")])
    store.glossary_set("직비", "Zigbee")
    store.save_segment(rid, 0, 0.0, 30.0, "직비 허브 삿어요", None)
    segs = store.transcript(rid)
    assert segs[0]["text_fixed"] == "지그비 허브를 샀어요"
    assert segs[1]["text_fixed"] == "안녕하세요."
    store.clear_refined(rid)
    segs = store.transcript(rid)
    assert (segs[0]["text_fixed"], segs[1]["text_fixed"]) == ("지그비 허브를 샀어요", None)

    # Withdrawing: the word list applies again; typing the raw text also withdraws.
    assert store.edit_segment(rid, 0, None) == {"idx": 0, "text_fixed": "Zigbee 허브 삿어요", "fixed_by": "glossary"}
    store.edit_segment(rid, 1, "안녕하세요 반갑습니다")
    assert store.edit_segment(rid, 1, "안녕하세요") == {"idx": 1, "text_fixed": None, "fixed_by": None}


def test_word_list_candidates_come_from_repeated_corrections(store):
    a = _done(store, "/m/a.m4a", "call", None, datetime(2026, 1, 1), ["아카노 제품 좋아요", "일단 가요"])
    b = _done(store, "/m/b.m4a", "call", None, datetime(2026, 1, 2), ["저는 아카노 써요", "아카노 얘기", "호모턴트 써요"])
    store.edit_segment(a, 0, "아카라 제품 좋아요")
    store.set_refined(b, "제목", [(0, "저는 아카라 써요"), (2, "홈어시스턴트 써요")])
    store.edit_segment(a, 1, "일단 가 요")  # spacing only: not a candidate

    assert store.glossary_suggestions() == [
        {"wrong": "아카노", "right": "아카라", "count": 2, "other_lines": 1}
    ]  # '호모턴트' was corrected only once
    store.glossary_set("아카노", "아카라")
    assert store.glossary_suggestions() == []


def test_replace_in_one_recording(store):
    a = _done(store, "/m/a.m4a", "call", None, datetime(2026, 1, 1), ["월티 판매", "안녕", "월티 계약"])
    b = _done(store, "/m/b.m4a", "call", None, datetime(2026, 1, 2), ["월티 얘기"])
    assert store.replace_in_recording(a, "월티", "월패드") == 2
    assert store.replace_in_recording(a, " ", "x") == 0
    segs = store.transcript(a)
    assert [s["text_fixed"] for s in segs] == ["월패드 판매", None, "월패드 계약"]
    assert segs[0]["fixed_by"] == "user" and segs[0]["text"] == "월티 판매"
    assert store.transcript(b)[0]["text_fixed"] is None


def test_daily_backup_keeps_the_newest_few(store):
    import os
    from datetime import date

    rid = _done(store, "/m/a.m4a", "call", None, datetime(2026, 1, 1), ["가"])
    store.set_mark(rid, note="메모")
    assert store.last_backup() is None
    first = store.backup(date(2026, 1, 1))
    assert first and store.backup(date(2026, 1, 1)) is None  # once a day
    for day in range(2, 11):
        store.backup(date(2026, 1, day))
    names = sorted(os.listdir(store.backup_dir))
    assert len(names) == db_mod.BACKUPS_KEPT and names[-1] == "notes-20260110.db"
    assert store.last_backup() == "2026-01-10" and store.stats()["last_backup"] == "2026-01-10"
    copy = db_mod.NoteDB(os.path.join(store.backup_dir, names[-1]))
    assert copy.get_recording(rid)["note"] == "메모"


# ---- scanner --------------------------------------------------------------


def test_scanner_skips_synology_and_partial_files(tmp_path):
    (tmp_path / "Call").mkdir()
    (tmp_path / "@eaDir").mkdir()
    (tmp_path / "#recycle").mkdir()
    (tmp_path / "Call" / "통화 a_260101_000000.m4a").write_bytes(b"x")
    (tmp_path / "Call" / "empty.m4a").write_bytes(b"")
    (tmp_path / "Call" / "up.m4a.part").write_bytes(b"x")
    (tmp_path / "Call" / ".hidden.m4a").write_bytes(b"x")
    (tmp_path / "Call" / "notes.txt").write_bytes(b"x")
    (tmp_path / "@eaDir" / "thumb.m4a").write_bytes(b"x")
    (tmp_path / "#recycle" / "old.m4a").write_bytes(b"x")
    found = scanner.scan_folders([str(tmp_path)], (".m4a",))
    assert [f.name for f in found.values()] == ["통화 a_260101_000000.m4a"]


# ---- real ffmpeg on a synthetic tone ----------------------------------------


FFMPEG = shutil.which("ffmpeg")


@pytest.mark.skipif(FFMPEG is None, reason="ffmpeg not installed")
def test_ffmpeg_analyze_and_decode(tmp_path):
    # 4 s tone, 2 s silence, 4 s tone, encoded to AAC like a phone recording.
    path = tmp_path / "synthetic.m4a"
    subprocess.run(
        [
            FFMPEG, "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=4",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono:d=2",
            "-f", "lavfi", "-i", "sine=frequency=660:duration=4",
            "-filter_complex", "[0][1][2]concat=n=3:v=0:a=1,aresample=48000",
            "-ac", "1", "-c:a", "aac", str(path),
        ],
        check=True,
    )

    async def run():
        duration, silences = await audio.analyze(FFMPEG, str(path))
        pcm = await audio.decode_segment(FFMPEG, str(path), 1.0, 3.0)
        return duration, silences, pcm

    duration, silences, pcm = asyncio.run(run())
    assert duration == pytest.approx(10.0, abs=0.2)
    assert any(4.0 <= s <= 4.5 and 5.5 <= e <= 6.2 for s, e in silences)
    assert len(pcm) == pytest.approx(2.0 * audio.BYTES_PER_SECOND, rel=0.02)

    with pytest.raises(audio.AudioError):
        asyncio.run(audio.analyze(FFMPEG, str(tmp_path / "missing.m4a")))


def test_downloaded_recording_keeps_its_name():
    name = downloads.download_name("/media/rec/통화 홍길동_261213_180316.M4A")
    assert name == "통화 홍길동_261213_180316.m4a"
    assert downloads.download_name("/media/rec/통화 홍길동_261213_180316.M4A", mp3=True) == "통화 홍길동_261213_180316.mp3"
    header = downloads.attachment_header(name)
    assert header.isascii() and 'filename="recording.m4a"' in header
    assert unquote(header.split("filename*=UTF-8''")[1]) == name
    assert 'filename="Voice 001.m4a"' in downloads.attachment_header("Voice 001.m4a")
    # Nothing in a name may break the URL, end the quoted part or start a new header.
    for odd in ('a"; x="b.m4a', "a\r\nX-Evil: 1.m4a", "bad\udcff.m4a", "50% #1?.m4a", "   .m4a"):
        safe = downloads.download_name("/media/rec/" + odd)
        assert safe.endswith(".m4a") and safe.isprintable() and not set(safe) & set('"%#?/\\')
        header = downloads.attachment_header(safe)
        assert header.isascii() and header.isprintable() and header.count('"') == 2


@pytest.mark.skipif(FFMPEG is None, reason="ffmpeg not installed")
def test_mp3_copy_is_made_once_and_cleared(tmp_path):
    src = tmp_path / "통화 홍길동.m4a"
    subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "sine=duration=8", "-c:a", "aac", str(src)], check=True)
    before = src.read_bytes()
    maker = downloads.Mp3Maker(str(tmp_path / "mp3"))

    async def both():
        return await asyncio.gather(maker.get(FFMPEG, str(src)), maker.get(FFMPEG, str(src)))

    first, second = asyncio.run(both())
    assert first == second and os.listdir(tmp_path / "mp3") == [os.path.basename(first)]
    duration, _ = asyncio.run(audio.analyze(FFMPEG, first))
    assert abs(duration - 8) < 0.2
    assert src.read_bytes() == before
    maker.purge()
    assert os.path.isfile(first)  # still fresh
    os.utime(first, (1, 1))
    maker.purge()
    assert not os.path.exists(first)

    broken = tmp_path / "broken.m4a"
    broken.write_bytes(b"not audio")
    with pytest.raises(downloads.AudioError):
        asyncio.run(downloads.Mp3Maker(str(tmp_path / "mp3")).get(FFMPEG, str(broken)))
    assert os.listdir(tmp_path / "mp3") == []
    maker.clear()
    assert not (tmp_path / "mp3").exists()
    already = str(tmp_path / "a.MP3")
    assert asyncio.run(maker.get(FFMPEG, already)) == already  # nothing to convert


def test_playable_path_only_inside_watched_folders(tmp_path):
    watched = tmp_path / "recordings"
    (watched / "Call").mkdir(parents=True)
    inside = watched / "Call" / "통화 홍길동_260102_030405.m4a"
    inside.write_bytes(b"x")
    outside = tmp_path / "secret.txt"
    outside.write_text("nope")
    folders = [str(watched)]

    assert scanner.playable_path(str(inside), folders) == str(inside.resolve())
    assert scanner.playable_path(str(outside), folders) is None
    # '..' that climbs out of the watched folder is refused.
    assert scanner.playable_path(str(watched / "Call" / ".." / ".." / "secret.txt"), folders) is None
    # A sibling folder whose name merely starts with the watched one is not inside it.
    sibling = tmp_path / "recordings2"
    sibling.mkdir()
    (sibling / "a.m4a").write_bytes(b"x")
    assert scanner.playable_path(str(sibling / "a.m4a"), folders) is None
    assert scanner.playable_path(str(watched / "Call" / "gone.m4a"), folders) is None
    assert scanner.playable_path(str(watched), folders) is None
    assert scanner.playable_path(str(inside), []) is None


def test_playable_path_refuses_symlink_out(tmp_path):
    watched = tmp_path / "recordings"
    watched.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("nope")
    link = watched / "link.m4a"
    try:
        link.symlink_to(outside)
    except OSError:
        pytest.skip("no symlink permission on this machine")
    assert scanner.playable_path(str(link), [str(watched)]) is None


def test_importance_puts_worthless_recordings_away(store):
    ad = _done(store, "/m/a.m4a", "call", None, datetime(2026, 5, 1), ["대출 상담 안내 전화입니다"])
    work = _done(store, "/m/b.m4a", "call", "홍길동", datetime(2026, 5, 2), ["견적서 금요일까지 보내 드릴게요"])
    starred = _done(store, "/m/c.m4a", "call", None, datetime(2026, 5, 3), ["보험 광고 전화입니다"])
    store.set_mark(starred, starred=True)
    store.set_refined(ad, "대출 광고", [], importance=1, category="ad")
    store.set_refined(work, "견적 일정", [], importance=70, category="work")
    store.set_refined(starred, "보험 광고", [], importance=1, category="ad")
    ids = lambda rows: [r["id"] for r in rows]  # noqa: E731

    # The lowest importance leaves the list and the search; a starred one stays.
    assert ids(store.list_recordings()) == [starred, work]
    assert ids(store.list_recordings(archived=True)) == [ad]
    assert store.search("대출") == []
    assert [h["recording_id"] for h in store.search("대출", archived=True)] == [ad]
    assert ids(store.list_recordings(min_importance=60)) == [work]
    assert store.stats()["archived"] == 1

    # Taken back out by the owner: refining again does not put it away a second time.
    store.set_mark(ad, archived=False)
    store.set_refined(ad, "대출 광고", [], importance=1, category="ad")
    assert ad in ids(store.list_recordings())
    # The owner's own importance wins over the refine step's.
    store.set_mark(work, importance=90)
    store.set_refined(work, "견적 일정", [], importance=30)
    rec = store.get_recording(work)
    assert (rec["importance"], rec["importance_by"], rec["category"]) == (90, "user", "work")
    store.set_mark(work, archived=True)
    assert work not in ids(store.list_recordings())


def test_nothing_said_is_put_away_without_refining(store, monkeypatch):
    monkeypatch.setattr(db_mod, "EMPTY_CHARS", 8)
    silent = _done(store, "/m/a.m4a", "call", None, datetime(2026, 5, 1), ["", "네"])
    talk = _done(store, "/m/b.m4a", "call", None, datetime(2026, 5, 2), ["내일 오후 세 시에 뵙겠습니다"])
    rec = store.get_recording(silent)
    assert (rec["importance"], rec["category"], rec["archived"]) == (1, "empty", 1)
    assert [r["id"] for r in store.refine_queue()["recordings"]] == [talk]
    # Recordings finished before this existed are caught by the sweep.
    monkeypatch.setattr(db_mod, "EMPTY_CHARS", 0)
    old = _done(store, "/m/old.m4a", "call", None, datetime(2026, 4, 1), ["네"])
    monkeypatch.setattr(db_mod, "EMPTY_CHARS", 8)
    assert store.sweep_empty() == 1 and store.sweep_empty() == 0
    assert store.get_recording(old)["archived"] == 1 and store.get_recording(talk)["archived"] is None
    # A piece the engine could not understand is not silence.
    rid = store.add_recording("/m/c.m4a", "c.m4a", 1, "call", None, datetime(2026, 5, 3))
    store.set_plan(rid, 30.0, [(0.0, 30.0)])
    store.save_segment(rid, 0, 0.0, 30.0, None, 100)
    store.finish(rid)
    assert store.get_recording(rid)["importance"] is None


def test_unscored_queue_and_score(store):
    old = _done(store, "/m/a.m4a", "call", None, datetime(2026, 5, 1), ["택배 문 앞에 두고 갑니다"])
    store.set_refined(old, "택배 배송", [], summary="문 앞에 두고 갔다.")
    assert store.refine_queue()["remaining"] == 0
    queue = store.refine_queue(unscored=True)
    assert queue["remaining"] == 1 and queue["recordings"][0]["summary"] == "문 앞에 두고 갔다."
    assert store.set_importance(old, 30, "delivery")
    assert store.refine_queue(unscored=True)["remaining"] == 0
    assert store.get_recording(old)["category"] == "delivery"
    assert not store.set_importance(9999, 3)


def test_delete_audio_keeps_the_row(store, tmp_path):
    watched = tmp_path / "rec"
    watched.mkdir()
    file = watched / "a.m4a"
    file.write_bytes(b"12345")
    rid = _done(store, str(file), "call", None, datetime(2026, 5, 1), ["광고 전화입니다 감사합니다"])
    other = tmp_path / "keep.txt"
    other.write_text("x")

    assert scanner.delete_file(str(other), [str(watched)]) is None and other.exists()
    assert scanner.delete_file(str(file), [str(watched)]) == 5 and not file.exists()
    assert scanner.delete_file(str(file), [str(watched)]) == 0
    assert store.mark_audio_deleted(rid)
    assert store.get_recording(rid)["audio_deleted_at"]
    assert len(store.transcript(rid)) == 1  # the text stays
    assert store.deleted_paths() == {str(file)} and str(file) in store.known_paths()

    store.set_mark(rid, archived=True)
    assert store.archived_audio() == []  # nothing left to delete
    assert store.mark_audio_deleted(rid, purge=True)
    assert store.transcript(rid) == [] and store.stats()["audio_deleted"] == 1


def test_transcribe_again_keeps_owner_work(store, monkeypatch):
    old = _done(store, "/m/a.m4a", "call", "홍길동", datetime(2026, 5, 1), ["가나다", "라마바"])
    silent = _done(store, "/m/b.m4a", "call", None, datetime(2026, 5, 2), [""])
    store.set_refined(old, "제목", [], summary="요약", importance=3, category="work")
    store.edit_segment(old, 1, "직접 고친 줄")
    store.set_mark(old, True, "메모", None, None)
    monkeypatch.setattr(db_mod, "EMPTY_CHARS", 8)
    assert store.sweep_empty() == 1  # the silent one is put away

    assert store.mark_redo("stt.new", False) == 2 and store.stats()["redo"] == 0
    assert store.mark_redo("stt.new", True) == 2 and store.mark_redo("stt.new", True) == 0
    assert store.stats()["redo"] == 2

    job = store.next_redo()
    assert job["id"] == silent and job["redo"] == 0  # newest first
    store.save_segment(silent, 0, 0.0, 30.0, "이번에는 말소리가 제대로 들렸습니다", None)
    store.finish_redo(silent, "stt.new")
    rec = store.get_recording(silent)
    assert (rec["importance"], rec["archived"]) == (None, None)

    job = store.next_redo()
    assert job["id"] == old
    store.save_segment(old, 0, 0.0, 30.0, "새로 받아쓴 줄", None)
    store.set_redo(old, 1)
    assert store.next_redo()["redo"] == 1 and store.get_recording(old)["title"] == "제목"
    store.save_segment(old, 1, 30.0, 60.0, "새로 받아쓴 둘째 줄", None)
    store.finish_redo(old, "stt.new")
    rec = store.get_recording(old)
    assert rec["title"] is None and rec["starred"] == 1 and rec["note"] == "메모"
    lines = store.transcript(old)
    assert lines[0]["text"] == "새로 받아쓴 줄"
    assert lines[1]["text_fixed"] == "직접 고친 줄"  # what the owner typed stays
    assert store.next_redo() is None and store.mark_redo("stt.new", False) == 0
    assert [r["id"] for r in store.refine_queue()["recordings"]] == [silent, old]


def test_importance_is_a_sum_of_parts_and_categories_filter(store):
    a = _done(store, "/m/a.m4a", "call", "홍길동", datetime(2026, 5, 1), ["계약금은 월요일에 보내기로 했습니다"])
    b = _done(store, "/m/b.m4a", "call", None, datetime(2026, 5, 2), ["진료 예약 시간 확인 전화입니다"])
    c = _done(store, "/m/c.m4a", "call", None, datetime(2026, 5, 3), ["무료 상담 이벤트 안내입니다"])
    parts = {"money": 22, "promise": 15, "info": 12, "relation": 99, "unique": 5, "bogus": 50}
    store.set_refined(a, "계약금 일정", [], importance=3, category="client", parts=parts)
    store.set_refined(b, "진료 예약", [], importance=40, category="health")
    store.set_refined(c, "이벤트 광고", [], parts={"density": 4}, category="ad")
    ids = lambda rows: [r["id"] for r in rows]  # noqa: E731

    rec = store.get_recording(a)
    # The sum wins over the number sent along; a part cannot go over its ceiling.
    assert rec["importance"] == 22 + 15 + 12 + 15 + 5
    assert json.loads(rec["importance_parts"])["relation"] == 15
    assert store.get_recording(c)["archived"] == 1  # 4 points: put away
    assert ids(store.list_recordings(min_importance=41)) == [a]
    assert ids(store.list_recordings(category="health")) == [b]
    assert [h["recording_id"] for h in store.search("예약", category="health")] == [b]
    assert store.search("예약", category="client") == []
    assert store.category_counts() == [
        {"category": "client", "count": 1, "subs": []},
        {"category": "health", "count": 1, "subs": []},
    ]
    assert store.category_counts(archived=True) == [{"category": "ad", "count": 1, "subs": []}]

    # What the owner picks stays when the refine step runs again.
    store.set_mark(b, category="public", importance=55)
    store.set_refined(b, "진료 예약", [], importance=10, category="health", parts={"info": 3})
    rec = store.get_recording(b)
    assert (rec["category"], rec["category_by"], rec["importance"], rec["importance_parts"]) == ("public", "user", 55, None)
    store.set_mark(b, category="")
    assert store.get_recording(b)["category"] is None


def test_old_five_point_importance_is_converted(tmp_path):
    path = str(tmp_path / "notes.db")
    store = db_mod.NoteDB(path)
    rid = store.add_recording("/m/a.m4a", "a.m4a", 1, "call", None, datetime(2026, 5, 1))
    store._conn.execute("UPDATE recordings SET importance = 4 WHERE id = ?", (rid,))
    store._conn.execute("ALTER TABLE recordings DROP COLUMN importance_parts")
    store._conn.commit()
    store.close()
    store = db_mod.NoteDB(path)
    assert store.get_recording(rid)["importance"] == 70
    store.close()
    store = db_mod.NoteDB(path)  # converted once only
    assert store.get_recording(rid)["importance"] == 70
    store.close()


def test_engine_text_is_cut_and_loops_are_collapsed():
    assert db_mod.tidy_engine_text("  네 알겠습니다  ") == "네 알겠습니다"
    assert db_mod.tidy_engine_text("감사합니다. " * 40) == "감사합니다."
    assert db_mod.tidy_engine_text("네 네 네") == "네 네 네"  # a few repeats are speech
    assert len(db_mod.tidy_engine_text("가나다라마바사 아자차카 " * 5000)) <= db_mod.MAX_SEGMENT_CHARS
    assert db_mod.tidy_engine_text("앞\x00뒤") == "앞뒤"


def test_damaged_database_is_restored_from_backup(tmp_path):
    path = tmp_path / "notes.db"
    store = db_mod.NoteDB(str(path))
    assert store.restored_from is None
    rid = _done(store, "/m/a.m4a", "call", None, datetime(2026, 5, 1), ["계약금은 월요일에 보내기로 했습니다"])
    store.set_refined(rid, "계약금 일정", [])
    assert store.backup(date(2026, 5, 2))
    store.close()

    path.write_bytes(b"this is not a database any more" * 100)
    for extra in ("-wal", "-shm"):
        (tmp_path / f"notes.db{extra}").unlink(missing_ok=True)
    store = db_mod.NoteDB(str(path))
    assert store.restored_from == "notes-20260502.db"
    assert store.get_recording(rid)["title"] == "계약금 일정"
    assert [p.name for p in tmp_path.iterdir() if ".broken-" in p.name]  # kept, not deleted
    store.close()

    # No good backup: start empty instead of failing to load.
    path.write_bytes(b"broken again" * 100)
    (tmp_path / "backups" / "notes-20260502.db").write_bytes(b"also broken")
    store = db_mod.NoteDB(str(path))
    assert store.restored_from == "" and store.stats()["done"] == 0
    store.close()


def test_stand_in_engine_work_is_done_again(store):
    a = _done(store, "/m/a.m4a", "call", None, datetime(2026, 5, 1), ["가나다"])
    assert store.get_recording(a)["refined_at"] is None and store.stats()["redo"] == 0

    # Finished by the stand-in while the chosen engine was off.
    b = store.add_recording("/m/b.m4a", "b.m4a", 1, "call", None, datetime(2026, 5, 2))
    store.set_plan(b, 30.0, [(0.0, 30.0)])
    store.set_engine(b, "stt.small")
    store.save_segment(b, 0, 0.0, 30.0, "대충 받아쓴 줄", 100)
    store.finish(b, "stt.small", "stt.big")
    # Started by the stand-in, finished by the chosen engine after it came back.
    c = store.add_recording("/m/c.m4a", "c.m4a", 1, "call", None, datetime(2026, 5, 3))
    store.set_plan(c, 60.0, [(0.0, 30.0), (30.0, 60.0)])
    store.set_engine(c, "stt.small")
    store.save_segment(c, 0, 0.0, 30.0, "대충", 50)
    store.save_segment(c, 1, 30.0, 60.0, "제대로", 100)
    store.finish(c, "stt.big", "stt.big")
    # All of it by the chosen engine.
    d = store.add_recording("/m/d.m4a", "d.m4a", 1, "call", None, datetime(2026, 5, 4))
    store.set_plan(d, 30.0, [(0.0, 30.0)])
    store.save_segment(d, 0, 0.0, 30.0, "제대로 받아쓴 줄", 100)
    store.finish(d, "stt.big", "stt.big")

    assert store.stats()["redo"] == 2
    assert store.next_redo()["id"] == c
    # The refine step leaves text alone that is about to be replaced.
    assert [r["id"] for r in store.refine_queue()["recordings"]] == [d, a]
    assert store.refine_queue()["remaining"] == 2


def test_redo_never_wipes_words_with_an_empty_answer(store, monkeypatch):
    monkeypatch.setattr(db_mod, "EMPTY_CHARS", 8)
    rid = _done(store, "/m/a.m4a", "call", None, datetime(2026, 5, 1), ["내일 오후 세 시에 뵙겠습니다", "네"])
    assert not store.redo_segment(rid, 0, 0.0, 30.0, "  ")
    assert store.redo_segment(rid, 1, 30.0, 60.0, "")  # there was next to nothing anyway
    assert store.redo_segment(rid, 0, 0.0, 30.0, "내일 오후 3시에 뵙겠습니다")
    lines = store.transcript(rid)
    assert [line["text"] for line in lines] == ["내일 오후 3시에 뵙겠습니다", ""]


def test_storage_gone_is_not_the_recordings_fault(store, tmp_path):
    watched = tmp_path / "rec"
    watched.mkdir()
    file = watched / "a.m4a"
    file.write_bytes(b"1")
    gone = watched / "b.m4a"
    folders = [str(watched)]
    assert scanner.storage_problem(str(file), folders) is None
    assert scanner.storage_problem(str(gone), folders) == "missing"
    file.unlink()
    # An unmounted share looks like an empty folder (or none at all).
    assert scanner.storage_problem(str(gone), folders) == "storage"
    assert scanner.storage_problem(str(gone), [str(tmp_path / "nowhere")]) == "missing"
    assert scanner.storage_problem(str(tmp_path / "nowhere" / "x.m4a"), [str(tmp_path / "nowhere")]) == "storage"

    rid = store.add_recording(str(gone), "b.m4a", 1, "call", None, datetime(2026, 5, 1))
    other = store.add_recording("/m/c.m4a", "c.m4a", 1, "call", None, datetime(2026, 5, 2))
    store.fail(rid, db_mod.MISSING_ERROR)
    store.fail(other, "ffmpeg could not decode it")
    assert store.requeue_found([str(gone), "/m/c.m4a"]) == 1  # only the missing one
    assert store.next_job()["id"] == rid and store.stats()["error"] == 1


def test_no_piece_is_longer_than_one_whisper_window():
    # 0.02 s left over after 30 s used to be glued on: a piece of 30.02 s, which the engine fails on.
    assert audio.plan_segments(30.02, []) == [(0.0, 25.02), (25.02, 30.02)]
    assert audio.plan_segments(30.02, [(11.0, 12.0)]) == [(0.0, 11.5), (11.5, 30.02)]
    assert audio.plan_segments(20.5, []) == [(0.0, 20.5)]
    rng = random.Random(7)
    for _ in range(3000):
        duration = round(rng.uniform(0.5, 200), 2)
        starts = sorted(rng.uniform(0, duration) for _ in range(rng.randrange(12)))
        plan = audio.plan_segments(duration, [(s, s + rng.uniform(0.2, 1.5)) for s in starts])
        assert plan[0][0] == 0 and plan[-1][1] == duration
        assert all(a[1] == b[0] for a, b in zip(plan, plan[1:]))  # nothing left out or read twice
        assert all(0 < end - start <= audio.MAX_SEGMENT + 0.011 for start, end in plan)
        assert len(plan) == 1 or plan[-1][1] - plan[-1][0] >= 0.99


@pytest.mark.skipif(FFMPEG is None, reason="ffmpeg not installed")
def test_sliver_over_the_window_is_not_sent(tmp_path):
    src = tmp_path / "tone.wav"
    subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "sine=duration=40", str(src)], check=True)

    def seconds(start, end):
        return len(asyncio.run(audio.decode_segment(FFMPEG, str(src), start, end))) / audio.BYTES_PER_SECOND

    assert seconds(5.0, 35.02) == 30.0
    assert seconds(5.0, 35.0) == 30.0
    assert abs(seconds(5.0, 35.5) - 30.5) < 0.02  # real speech is never cut off
    assert abs(seconds(38.0, 40.0) - 2.0) < 0.02


def test_failed_recording_is_read_again_once_its_file_has_grown(store):
    when = datetime(2026, 5, 1)
    grown = store.add_recording("/m/long.m4a", "long.m4a", 100, "call", None, when)
    broken = store.add_recording("/m/broken.m4a", "broken.m4a", 100, "call", None, when)
    done = store.add_recording("/m/done.m4a", "done.m4a", 100, "call", None, when)
    store.set_plan(grown, 5.0, [(0.0, 5.0), (5.0, 9.0)])
    store.save_segment(grown, 0, 0.0, 5.0, "앞부분", 50.0)
    store.fail(grown, "Invalid data found when processing input")
    store.fail(broken, "Invalid data found when processing input")
    store.set_plan(done, 5.0, [(0.0, 5.0)])
    store.save_segment(done, 0, 0.0, 5.0, "끝난 녹음", 100.0)
    store.finish(done, "stt.x", "stt.x")
    assert store.failed_sizes() == {"/m/long.m4a": 100, "/m/broken.m4a": 100}
    now = {"/m/long.m4a": 300, "/m/broken.m4a": 100, "/m/done.m4a": 300}
    assert store.requeue_changed(now) == 1  # not the one whose file is the same, nor a finished one
    job = store.next_job()
    assert job["id"] == grown and job["size"] == 300 and job["plan"] is None
    assert store.done_segment_count(grown) == 0 and store.done_segment_count(done) == 1
    store.fail(grown, "Invalid data found when processing input")
    assert store.requeue_changed(now) == 0  # the same file is not tried for ever


def test_folders_that_may_never_be_watched(tmp_path):
    config = tmp_path / "config"
    (config / "www").mkdir(parents=True)
    media = tmp_path / "media" / "calls"
    media.mkdir(parents=True)
    assert not scanner.unsafe_folder(str(media), str(config))
    assert scanner.unsafe_folder(str(config), str(config))
    assert scanner.unsafe_folder(str(config / "www"), str(config))
    assert scanner.unsafe_folder(str(tmp_path), str(config))  # holds the config folder
    assert scanner.unsafe_folder(os.path.abspath(os.sep), str(config))
    # Only recordings are ever deleted, even inside a watched folder.
    text = media / "notes.txt"
    text.write_text("x")
    assert scanner.delete_file(str(text), [str(media)]) is None and text.exists()


def test_kept_backup_before_transcripts_are_replaced(store):
    _done(store, "/m/a.m4a", "call", None, datetime(2026, 5, 1), ["가나다"])
    assert not store.keep_backup_if_redo()  # nothing is being replaced
    assert store.backup(date(2026, 5, 1))
    assert store.mark_redo("stt.new", True) == 1
    assert store.keep_backup_if_redo() and not store.keep_backup_if_redo()
    for day in range(2, 12):
        store.backup(date(2026, 5, day))
    names = sorted(os.listdir(store.backup_dir))
    assert db_mod.KEEP_BEFORE_REDO in names and len(names) == db_mod.BACKUPS_KEPT + 1


# ---- speakers, rules, people, events, notice, emptying, meaning search ------


def test_speaker_marks_get_their_own_lines_and_stay_out_of_search(store):
    rid = _done(
        store, "/m/s.m4a", "call", "가", datetime(2026, 1, 2),
        ["[me] 여보세요 [them] 네 냉장고 수리 기사입니다", "표시 없는 줄"],
    )
    seg = {s["idx"]: s for s in store.transcript(rid)}
    assert seg[0]["text"] == "[me] 여보세요\n[them] 네 냉장고 수리 기사입니다"
    assert store.get_recording(rid)["speakers"] == 1
    assert store.stats()["speakers"] == 1
    assert len(store.search("여보세요네냉장고")) == 1  # a mark between two turns does not split the words
    assert store.search("them") == []
    store.set_refined(rid, "수리", [(0, "[me] 여보세요 [them] 네, 냉장고 수리 기사입니다.")])
    assert store.transcript(rid)[0]["text_fixed"] == "[me] 여보세요\n[them] 네, 냉장고 수리 기사입니다."
    plain = _done(store, "/m/p.m4a", "call", "가", datetime(2026, 1, 3), ["그냥 말"])
    assert store.get_recording(plain)["speakers"] is None


def test_redo_can_take_recordings_without_speakers(store):
    a = _done(store, "/m/a.m4a", "call", "가", datetime(2026, 1, 2), ["표시 없음"])
    b = _done(store, "/m/b.m4a", "call", "가", datetime(2026, 1, 3), ["[me] 표시 있음"])
    for rid in (a, b):
        store.set_engine(rid, "stt.big")
    assert store.mark_redo("stt.big", False) == 0
    assert store.mark_redo("stt.big", False, speakers=True) == 1
    assert store.mark_redo("stt.big", True, speakers=True) == 1
    assert store.next_redo()["id"] == a


def test_three_adverts_from_a_number_make_a_rule(store):
    number = "02-000-0000"
    ids = [
        _done(store, f"/m/ad{i}.m4a", "call", number, datetime(2026, 1, i + 1), ["광고입니다"])
        for i in range(3)
    ]
    for rid in ids[:2]:
        store.set_refined(rid, "광고", [], importance=40, category="ad")
    assert store.rules() == []
    store.set_refined(ids[2], "광고", [], importance=40, category="ad")
    assert [(r["who"], r["rule"], r["by"]) for r in store.rules()] == [(number, "archive", "auto")]
    # The next recording from that number is put away as it arrives and needs no title.
    new = _done(store, "/m/ad9.m4a", "call", number, datetime(2026, 2, 1), ["또 광고입니다"])
    rec = store.get_recording(new)
    assert (rec["archived"], rec["importance_by"], rec["rule"], rec["rule_by"]) == (1, "rule", "archive", "auto")
    assert new not in [r["id"] for r in store.refine_queue()["recordings"]]
    # A saved contact never gets an automatic rule.
    for i in range(3):
        rid = _done(store, f"/m/f{i}.m4a", "call", "홍길동", datetime(2026, 3, i + 1), ["보험 권유"])
        store.set_refined(rid, "권유", [], importance=40, category="ad")
    assert len(store.rules()) == 1
    # The owner removes the rule: it does not come back by itself.
    store.set_rule(number, None)
    assert store.rules() == []
    rec = store.get_recording(new)  # what the rule put away is back and waits for its title
    assert (rec["archived"], rec["importance"], rec["refined_at"]) == (None, None, None)
    assert new in [r["id"] for r in store.refine_queue()["recordings"]]
    store.set_refined(new, "광고", [], importance=40, category="other")
    again = _done(store, "/m/ad10.m4a", "call", number, datetime(2026, 2, 2), ["광고"])
    store.set_refined(again, "광고", [], importance=40, category="ad")
    assert store.rules() == []
    assert store.get_recording(again)["archived"] is None


def test_important_rule_lifts_and_keeps(store):
    rid = _done(store, "/m/a.m4a", "call", "홍길동", datetime(2026, 1, 2), ["짧은 안부"])
    store.set_refined(rid, "안부", [], importance=10, category="family")
    assert store.get_recording(rid)["archived"] == 1
    assert store.set_rule("홍길동", "important") == 1
    rec = store.get_recording(rid)
    assert (rec["importance"], rec["archived"], rec["rule"]) == (db_mod.IMPORTANT_FLOOR, None, "important")
    new = _done(store, "/m/b.m4a", "call", "홍길동", datetime(2026, 1, 3), ["또 안부"])
    store.set_refined(new, "안부", [], importance=12, category="family")
    rec = store.get_recording(new)
    assert (rec["importance"], rec["archived"]) == (db_mod.IMPORTANT_FLOOR, None)
    assert {p["who"]: p["rule"] for p in store.people()}["홍길동"] == "important"


def test_person_page_and_digest(store):
    assert store.person("없는 사람") is None
    a = _done(store, "/m/a.m4a", "call", "홍길동", datetime(2026, 1, 2), ["견적 이야기"])
    b = _done(store, "/m/b.m4a", "call", "홍길동", datetime(2026, 1, 5), ["계약 이야기"])
    assert store.people_queue() == []
    store.set_refined(a, "견적", [], summary="견적을 받았다", todos=["견적서 확인"], importance=50, category="home")
    store.set_refined(b, "계약", [], summary="계약하기로 했다", todos=["계약금 보내기"], importance=70, category="home")
    queue = store.people_queue()
    assert [p["who"] for p in queue] == ["홍길동"]
    assert [c["title"] for c in queue[0]["calls"]] == ["계약", "견적"]
    assert store.set_person_digest("홍길동", " 인테리어 업체. ")
    assert not store.set_person_digest("없는 사람", "x")
    assert store.people_queue() == []
    page = store.person("홍길동")
    assert (page["count"], page["digest"]) == (2, "인테리어 업체.")
    assert [t["todo"] for t in page["todos"]] == ["계약금 보내기", "견적서 확인"]
    assert [r["title"] for r in page["recent"]] == ["계약", "견적"]
    assert page["categories"] == [{"category": "home", "n": 2}]


def test_events_are_cleaned_and_claimed_once(store):
    now = datetime.now()
    soon = (now.date() + timedelta(days=3)).isoformat()
    past = (now.date() - timedelta(days=3)).isoformat()
    rid = _done(store, "/m/a.m4a", "call", "가", now, ["목요일에 방문"])
    store.set_refined(
        rid, "방문", [],
        events=[
            {"title": " 기사   방문 ", "start": soon + "T14:00:00+09:00", "end": soon + "T16:00"},
            {"title": "지난 일", "start": past},
            {"title": "날짜가 아님", "start": "다음 주"},
            {"title": "", "start": soon},
        ],
    )
    assert store.get_recording(rid)["events"] == [
        {"title": "기사 방문", "start": soon + "T14:00", "end": soon + "T16:00"},
        {"title": "지난 일", "start": past},
    ]
    assert [e["title"] for e in store.claim_events(rid)] == ["기사 방문"]
    assert store.claim_events(rid) == []
    old = _done(store, "/m/old.m4a", "call", "가", now - timedelta(days=400), ["옛 통화"])
    store.set_refined(old, "옛 통화", [], events=[{"title": "먼 훗날", "start": "2999-01-01"}])
    assert store.claim_events(old) == []  # refining an old call adds nothing to the calendar
    assert store.recent(rid, 30) and not store.recent(old, 30)


def test_notice_only_once_for_recent_important(store):
    now = datetime.now()
    hot = _done(store, "/m/a.m4a", "call", "가", now, ["계약 이야기"])
    low = _done(store, "/m/b.m4a", "call", "가", now, ["안부"])
    old = _done(store, "/m/c.m4a", "call", "가", now - timedelta(days=30), ["옛 계약"])
    store.set_refined(hot, "계약", [], todos=["계약금 보내기"], importance=80)
    store.set_refined(low, "안부", [], importance=40)
    store.set_refined(old, "옛 계약", [], importance=90)
    notice = store.claim_notice(hot, 76)
    assert (notice["title"], notice["todos"]) == ("계약", ["계약금 보내기"])
    assert store.claim_notice(hot, 76) is None
    assert store.claim_notice(low, 76) is None
    assert store.claim_notice(old, 76) is None


def test_put_away_audio_is_listed_only_after_its_days(store):
    a = _done(store, "/m/a.m4a", "call", "가", datetime(2026, 1, 2), ["광고"])
    star = _done(store, "/m/b.m4a", "call", "가", datetime(2026, 1, 3), ["광고"])
    memo = _done(store, "/m/c.m4a", "call", "가", datetime(2026, 1, 4), ["광고"])
    keep = _done(store, "/m/d.m4a", "call", "가", datetime(2026, 1, 5), ["보관"])
    for rid in (a, star, memo):
        store.set_mark(rid, archived=True)
    store.set_mark(star, starred=True)
    store.set_mark(memo, note="남겨 둘 것")
    assert store.get_recording(a)["archived_at"]  # set by the trigger
    assert store.purgeable_audio(0) == []
    assert store.purgeable_audio(7) == []  # put away just now
    long_ago = (datetime.now() - timedelta(days=40)).isoformat(timespec="seconds")
    store._conn.execute("UPDATE recordings SET archived_at = ?", (long_ago,))
    assert [r["id"] for r in store.purgeable_audio(30)] == [a]
    assert store.purgeable_audio(60) == []
    assert keep not in [r["id"] for r in store.purgeable_audio(1)]
    # Taken out and put away again: the count-down starts over.
    store.set_mark(a, archived=False)
    store.set_mark(a, archived=True)
    assert store.purgeable_audio(30) == []


def test_text_chunks_cover_a_long_recording():
    lines = [{"idx": i, "start_s": i * 30.0, "text": "[me] " + "가나다라마 " * 40} for i in range(100)]
    chunks = db_mod.text_chunks("제목", "요약", lines)
    assert chunks[0] == {"idx": None, "start_s": None, "text": "제목 요약"}
    assert len(chunks) <= db_mod.MAX_CHUNKS + 1
    assert chunks[1]["idx"] == 0 and "[me]" not in chunks[1]["text"]
    assert sum(len(c["text"]) for c in chunks[1:]) >= 100 * 230  # nothing left out
    assert db_mod.text_chunks(None, None, []) == []


def test_embed_queue_and_vector_search(store, tmp_path):
    np = pytest.importorskip("numpy")
    semantic = _load("semantic")
    a = _done(store, "/m/a.m4a", "call", "가", datetime(2026, 1, 2), ["이사 날짜를 정했다"])
    b = _done(store, "/m/b.m4a", "voice", None, datetime(2026, 1, 3), ["장 볼 것"])
    gone = _done(store, "/m/c.m4a", "call", "가", datetime(2026, 1, 4), ["광고"])
    store.set_mark(gone, archived=True)
    queue = store.embed_queue("m1")
    assert [r["id"] for r in queue] == [b, a]
    vectors = semantic.VectorStore(semantic.vectors_path(store.backup_dir))
    assert vectors.model() is None
    vectors.reset("m1")
    axis = {a: [1.0, 0.0, 0.0], b: [0.0, 1.0, 0.0]}
    for rec in queue:
        vectors.save(rec["id"], [(c["idx"], c["start_s"], semantic.pack(axis[rec["id"]])) for c in rec["chunks"]])
        store.mark_embedded(rec["id"], "m1")
    assert store.embed_queue("m1") == []
    assert (vectors.model(), vectors.count(), store.stats()["embedded"]) == ("m1", 2, 2)
    hits = vectors.search([0.9, 0.1, 0.0])
    assert [h["recording_id"] for h in hits] == [a, b]
    assert hits[0]["score"] > 0.9 and hits[0]["idx"] == 0
    rows = store.recordings_by_id([h["recording_id"] for h in hits], kind="call")
    assert list(rows) == [a]
    assert vectors.search([1.0, 0.0]) == []  # a vector of another size matches nothing
    near = vectors.nearest([0.9, 0.1, 0.0], 10)
    assert [(h["recording_id"], h["idx"]) for h in near] == [(a, 0), (b, 0)]
    assert vectors.nearest([1.0, 0.0], 10) == []
    chunks = [{"idx": None, "text": "이사 준비"}, {"idx": 0, "text": "이사 날 짜 정함"}, {"idx": 9, "text": "저녁"}]
    assert [c["idx"] for c in semantic.pick_chunks(chunks, ["이사", "날짜"])] == [0, None]
    assert semantic.pick_chunks(chunks, ["우주선"]) == []
    assert [semantic.strength(v) for v in (0.5, 0.1, 0.01)] == ["high", "mid", "low"]
    # A new title makes the vectors old; another model makes all of them old.
    store.set_refined(a, "이사", [])
    store._conn.execute("UPDATE recordings SET embedded_at = '2000-01-01T00:00:00' WHERE id = ?", (a,))
    assert [r["id"] for r in store.embed_queue("m1")] == [a]
    assert {r["id"] for r in store.embed_queue("m2")} == {a, b}
    store.reset_embedded()
    assert len(store.embed_queue("m1")) == 2
    vectors.close()


def test_finer_kinds_follow_their_category(store):
    """A finer kind decides the category, is filtered on its own, and what the
    owner picked is not changed by the refine step."""
    a = _done(store, "/m/a.m4a", "call", "도매처", datetime(2026, 12, 1, 10), ["재고 있는지 여쭤보려고요"])
    b = _done(store, "/m/b.m4a", "call", "손님", datetime(2026, 12, 2, 10), ["재고 있는지 여쭤보려고요"])
    store.set_refined(a, "원단 재고 문의", [], importance=50, subcategory="store.supplier")
    store.set_refined(b, "손님 재고 문의", [], importance=50, category="shopping", subcategory="store.cust_stock")
    assert (store.get_recording(a)["category"], store.get_recording(a)["subcategory"]) == ("store", "store.supplier")
    assert store.get_recording(b)["category"] == "store"  # the finer kind wins over a category that does not fit
    assert [r["id"] for r in store.list_recordings(category="store")] == [b, a]
    assert [r["id"] for r in store.list_recordings(category="store.supplier")] == [a]
    assert [h["recording_id"] for h in store.search("재고", category="store.cust_stock")] == [b]
    assert store.category_counts() == [{
        "category": "store", "count": 2,
        "subs": [{"subcategory": "store.supplier", "count": 1}, {"subcategory": "store.cust_stock", "count": 1}],
    }]
    # Scoring again with the category only keeps a finer kind that belongs to it ...
    store.set_importance(a, 60, "store")
    assert store.get_recording(a)["subcategory"] == "store.supplier"
    # ... and drops one that does not.
    store.set_importance(a, 60, "client")
    assert (store.get_recording(a)["category"], store.get_recording(a)["subcategory"]) == ("client", None)
    # The owner picks a finer kind in the panel: the refine step leaves it alone.
    store.set_mark(b, category="community.rep")
    store.set_refined(b, "손님 재고 문의", [], subcategory="store.cust_stock")
    rec = store.get_recording(b)
    assert (rec["category"], rec["subcategory"], rec["category_by"]) == ("community", "community.rep", "user")
    store.set_mark(b, category="home")
    assert (store.get_recording(b)["category"], store.get_recording(b)["subcategory"]) == ("home", None)
    assert all(sub.split(".")[0] in db_mod.CATEGORIES for sub in db_mod.SUBCATEGORIES)
    assert [c["category"] for c in db_mod.taxonomy()] == list(db_mod.CATEGORIES)


def test_who_called_is_guessed_then_decided(store):
    guess = db_mod.guess_direction
    # The one who answers speaks first; the caller says why they call.
    assert guess(["[them] 여보세요", "[me] 네 안녕하세요 지난번에 주문한 원단 때문에 전화드렸는데요"]) == "out"
    assert guess(["[me] 네 여보세요", "[them] 안녕하세요 택배 기사인데요 문 앞에 두고 갈게요"]) == "in"
    assert guess(["[them] 감사합니다 고객센터입니다", "[me] 네 수고하십니다"]) == "out"
    # A greeting too short to tell the voice: the first one with something to say called.
    assert guess(["여보세요", "[them] 안녕하세요 재고 있는지 여쭤보려고 전화드렸어요"]) == "in"
    assert guess(["여보세요\n[me] 어 나야 오늘 저녁에 시간 되는지 물어보려고"]) == "out"
    assert guess(["여보세요", "네 말씀하세요"]) is None  # no speaker marks
    assert guess([]) is None

    opening = ["[me] 네 여보세요", "[them] 안녕하세요 택배 기사인데요 문 앞에 두고 갈게요"]
    rec = _done(store, "/m/c.m4a", "call", "기사", datetime(2026, 12, 3, 10), opening)
    memo = _done(store, "/m/v.m4a", "voice", None, datetime(2026, 12, 3, 11), opening)
    got = store.get_recording(rec)
    assert (got["direction"], got["direction_by"]) == ("in", "guess")
    assert store.get_recording(memo)["direction"] is None  # only calls
    assert [r["id"] for r in store.list_recordings(direction="in")] == [rec]
    assert store.list_recordings(direction="out") == []
    # The refine step read the call and says otherwise.
    store.set_refined(rec, "택배 배송 안내", [], direction="out")
    got = store.get_recording(rec)
    assert (got["direction"], got["direction_by"]) == ("out", "claude")
    # The owner corrects it: nothing changes it after that.
    store.set_mark(rec, direction="in")
    store.set_refined(rec, "택배 배송 안내", [], direction="out")
    store.set_importance(rec, None, direction="out")
    got = store.get_recording(rec)
    assert (got["direction"], got["direction_by"]) == ("in", "user")
    store.set_mark(rec, direction="")
    got = store.get_recording(rec)
    assert (got["direction"], got["direction_by"]) == (None, "user")
    # A recording refined without a finer kind waits to be classified, with its first lines.
    other = _done(store, "/m/d.m4a", "call", "손님", datetime(2026, 12, 4, 10), ["재고 있나요"])
    store.set_refined(other, "재고 문의", [], importance=40, category="store")
    # So does a call whose direction is still only a guess.
    guessed = _done(store, "/m/e.m4a", "call", "기사", datetime(2026, 12, 5, 10), opening)
    store.set_refined(guessed, "택배 안내", [], importance=30, subcategory="delivery.courier")
    queue = store.classify_queue()
    assert [q["id"] for q in queue] == [guessed, other]  # the owner-decided one is left alone
    assert queue[1]["opening"] == "재고 있나요"
    store.set_importance(other, None, subcategory="store.cust_stock", direction="in")
    store.set_importance(guessed, None, direction="in")
    assert store.classify_queue() == []


def test_meaning_search_words_and_candidates(store):
    assert db_mod.meaning_words("택배가 안 와서 문의한 전화") == ["택배", "와서", "문의"]
    assert db_mod.meaning_words("이사 날짜를 정한 통화") == ["이사", "날짜", "정한"]
    assert db_mod.meaning_words("그 통화") == []
    assert db_mod.meaning_query("이사 날짜를 정한 통화") == "이사 날짜를 정한"
    assert db_mod.meaning_query("  보험료   얘기 ") == "보험료"
    assert db_mod.meaning_query("통화") == "통화"  # nothing would be left

    texts = {"a": "다음 달 이사 날짜는 십오일로 정했어요", "b": "이사님 보고서는 내일 드릴게요", "c": "저녁은 김치찌개 먹었어"}
    ids = {}
    for n, (key, text) in enumerate(texts.items()):
        ids[key] = _done(store, f"/m/{key}.m4a", "call", key, datetime(2026, 12, 1 + n, 10), ["[me] " + text])
    store.set_refined(ids["c"], "이사 준비 얘기", [], summary="짐 싸는 날짜를 의논했다")
    found = store.word_candidates(["이사", "날짜"])
    # 'a' says both words in a line; 'c' has them in its title and summary; 'b' has one.
    assert [f["recording_id"] for f in found][:2] == [ids["c"], ids["a"]] or [f["recording_id"] for f in found][:2] == [ids["a"], ids["c"]]
    assert found[-1]["recording_id"] == ids["b"] and found[-1]["words"] == ["이사"]
    assert store.word_candidates(["우주선"]) == []
    chunks = store.chunks_for([ids["a"], ids["c"], 999])
    assert set(chunks) == {ids["a"], ids["c"]}
    assert chunks[ids["c"]][0]["idx"] is None and "이사 준비" in chunks[ids["c"]][0]["text"]
    assert "[me]" not in chunks[ids["a"]][0]["text"]  # speaker marks are not searched


def test_notify_targets_and_push_window(store):
    outbox = _load("outbox")
    assert outbox.notify_targets(None) == []
    assert outbox.notify_targets(" notify.mobile_app_phone ") == ["notify.mobile_app_phone"]  # older versions stored text
    assert outbox.notify_targets(["notify.a", "notify.a", "", " notify.b"]) == ["notify.a", "notify.b"]
    assert not outbox.bad_notify_targets(["notify.a"]) and not outbox.bad_notify_targets("")
    assert outbox.bad_notify_targets(["light.kitchen"]) and outbox.bad_notify_targets(["notify."])
    assert [outbox.push_hours(v) for v in (None, "", 0, "x", 72, "168", -5, 10**9)] == [24, 24, 24, 24, 72, 168, 1, 8760]
    choices = outbox.notify_choices(
        [("notify.kitchen_display", "주방 화면")],
        ["mobile_app_phone", "send_message", "persistent_notification"],
        ["notify.mobile_app_old_phone"],
    )
    assert [c["value"] for c in choices] == [
        "notify.mobile_app_old_phone",  # still chosen, so it stays in the list
        "notify.mobile_app_phone",
        "notify.persistent_notification",
        "notify.kitchen_display",
    ]
    assert choices[0]["label"].endswith("(지금은 없음)") and choices[-1]["label"] == "주방 화면 (notify.kitchen_display)"

    # Only a recording made within the window gives to-dos, appointments and a notice.
    now = datetime.now()
    soon = (date.today() + timedelta(days=3)).isoformat()
    fresh = _done(store, "/m/f.m4a", "call", "가", now - timedelta(hours=2), ["오늘 통화"])
    older = _done(store, "/m/o.m4a", "call", "가", now - timedelta(hours=30), ["그제 통화"])
    for rid in (fresh, older):
        store.set_refined(rid, "약속", [], todos=["전화하기"], events=[{"title": "방문", "start": soon}], importance=90)
    assert store.recent(fresh, 24) and not store.recent(older, 24) and store.recent(older, 72)
    assert len(store.claim_events(fresh)) == 1 and store.claim_events(older) == []
    assert store.claim_notice(fresh, 76) is not None and store.claim_notice(older, 76) is None
    # A wider window lets the older one through, once.
    assert len(store.claim_events(older, 72)) == 1 and store.claim_events(older, 72) == []
    assert store.claim_notice(older, 76, 72) is not None and store.claim_notice(older, 76, 72) is None
