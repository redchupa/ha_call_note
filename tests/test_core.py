"""Unit tests for the pure modules. Synthetic data only, never real recordings."""

from __future__ import annotations

import asyncio
from datetime import datetime
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys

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
    assert plan == [(0.0, 30.0), (30.0, 60.4)]


def test_plan_three_hours_is_bounded():
    duration = 3 * 3600.0
    plan = audio.plan_segments(duration, [])
    assert len(plan) == 360
    assert plan[0][0] == 0.0 and plan[-1][1] == duration
    for (s1, e1), (s2, _) in zip(plan, plan[1:]):
        assert e1 == s2
        assert 0 < e1 - s1 <= audio.MAX_SEGMENT


def test_plan_empty():
    assert audio.plan_segments(0, []) == []
    assert audio.plan_segments(3.2, []) == [(0.0, 3.2)]


# ---- database -------------------------------------------------------------


@pytest.fixture
def store(tmp_path):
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
    # A job already in progress wins over newer pending ones (resume after restart).
    job = store.next_job()
    assert job["id"] == b
    assert json.loads(job["plan"]) == [[0.0, 30.0], [30.0, 60.0]]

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
    # With nothing in progress, the newest remaining one is next.
    assert store.next_job()["id"] == a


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
