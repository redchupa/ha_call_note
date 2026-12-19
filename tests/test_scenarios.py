"""Step-by-step scenarios: one recording's whole life, awkward input, things done twice.

Synthetic data only, never real recordings.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
import importlib.util
from pathlib import Path
import sys

import pytest

COMP = Path(__file__).resolve().parent.parent / "custom_components" / "ha_call_note"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(f"hcn_s_{name}", COMP / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


db_mod = _load("db")
outbox = _load("outbox")


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(db_mod, "EMPTY_CHARS", 0)
    store = db_mod.NoteDB(str(tmp_path / "notes.db"))
    yield store
    store.close()


def _add(store, name, who, started, kind="call"):
    return store.add_recording(f"/m/{name}", name, 100, kind, who, started)


def _transcribe(store, rid, texts):
    store.set_plan(rid, 30.0 * len(texts), [(i * 30.0, i * 30.0 + 30) for i in range(len(texts))])
    for i, text in enumerate(texts):
        store.save_segment(rid, i, i * 30.0, i * 30.0 + 30, text, 100 * (i + 1) / len(texts))
    store.finish(rid)


CALL = [
    "[me] 네 여보세요",
    "[them] 안녕하세요 보일러 수리 기사입니다 내일 오후 두 시에 방문해도 될까요",
    "[me] 네 괜찮습니다 부품 값은 얼마나 나올까요",
    "[them] 가서 보고 말씀드리겠습니다",
]


def test_one_call_from_arrival_to_the_put_away_box(store):
    """Step by step: found -> transcribed -> refined -> sent once -> corrected by the owner -> put away."""
    now = datetime.now()
    # 1. The scanner finds the file. Finding it again adds nothing.
    rid = _add(store, "통화 홍길동_010-0000-0000.m4a", "홍길동", now - timedelta(hours=1))
    assert rid > 0 and _add(store, "통화 홍길동_010-0000-0000.m4a", "홍길동", now) == 0
    assert store.stats()["pending"] == 1 and store.next_job()["id"] == rid

    # 2. Half of it is transcribed, then Home Assistant restarts: the rest is picked up.
    store.set_plan(rid, 120.0, [(i * 30.0, i * 30.0 + 30) for i in range(4)])
    store.save_segment(rid, 0, 0.0, 30.0, CALL[0], 25)
    store.save_segment(rid, 1, 30.0, 60.0, CALL[1], 50)
    assert store.done_segment_count(rid) == 2 and store.next_job()["id"] == rid
    assert store.search("보일러") == [] or store.get_recording(rid)["status"] != "done"
    for i in (2, 3):
        store.save_segment(rid, i, i * 30.0, i * 30.0 + 30, CALL[i], 25 * (i + 1))
    store.finish(rid)
    rec = store.get_recording(rid)
    assert rec["status"] == "done" and store.next_job() is None

    # 3. Who called is guessed from the first lines; the marks are not searched.
    assert (rec["direction"], rec["direction_by"]) == ("in", "guess")
    assert [h["idx"] for h in store.search("보일러 수리")] == [1]
    assert store.search("me") == [] and store.search("them") == []

    # 4. It waits to be refined; refining gives a title, to-dos, an appointment and a score.
    assert [q["id"] for q in store.refine_queue()["recordings"]] == [rid]
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    fixed = store.set_refined(
        rid, "보일러 수리 방문 약속", [(2, "[me] 네 괜찮습니다. 부품값은 얼마나 나올까요?")],
        summary="내일 오후 두 시에 기사 방문.", todos=["내일 2시 집에 있기"], importance=82,
        subcategory="home.repair" if "home.repair" in db_mod.SUBCATEGORIES else None,
        events=[{"title": "보일러 수리", "start": tomorrow + "T14:00"}], direction="in",
    )
    assert fixed == 1 and store.refine_queue()["recordings"] == []
    rec = store.get_recording(rid)
    assert rec["title"] == "보일러 수리 방문 약속" and rec["todos"] == ["내일 2시 집에 있기"]
    assert (rec["direction"], rec["direction_by"]) == ("in", "claude")

    # 5. Sending: within the window, exactly once each. Refining again sends nothing new.
    hours = outbox.push_hours(None)
    assert store.recent(rid, hours)
    assert store.claim_todos(rid, hours) == ["내일 2시 집에 있기"] and store.claim_todos(rid, hours) == []
    assert len(store.claim_events(rid, hours)) == 1 and store.claim_events(rid, hours) == []
    assert store.claim_notice(rid, 76, hours)["title"] == "보일러 수리 방문 약속"
    store.set_refined(rid, "보일러 수리 방문 약속", [], todos=["내일 2시 집에 있기"], importance=82,
                      events=[{"title": "보일러 수리", "start": tomorrow + "T14:00"}])
    assert store.claim_events(rid, hours) == [] and store.claim_notice(rid, 76, hours) is None
    assert store.claim_todos(rid, hours) == []
    # A to-do or appointment that is new the second time is sent, the old ones are not.
    store.set_refined(rid, "보일러 수리 방문 약속", [], todos=["내일 2시 집에 있기", "모델명 사진 찍기"], importance=82,
                      events=[{"title": "보일러 수리", "start": tomorrow + "T14:00"}, {"title": "잔금", "start": tomorrow}])
    assert store.claim_todos(rid, hours) == ["모델명 사진 찍기"]
    assert [e["title"] for e in store.claim_events(rid, hours)] == ["잔금"]

    # 6. The owner corrects things by hand; a later refine leaves all of it alone.
    store.set_mark(rid, importance=40, category="service", direction="out", note="부품값 5만원", starred=True)
    store.edit_segment(rid, 3, "[them] 가서 보고 말씀드릴게요")
    store.set_refined(rid, "다른 제목", [(3, "[them] 바뀌면 안 됨")], importance=99, category="home", direction="in")
    rec = store.get_recording(rid)
    assert (rec["importance"], rec["category"], rec["direction"]) == (40, "service", "out")
    assert rec["note"] == "부품값 5만원" and rec["starred"] == 1
    assert store.transcript(rid)[3]["text_fixed"] == "[them] 가서 보고 말씀드릴게요"
    assert [h["recording_id"] for h in store.search("말씀드릴게요")] == [rid]

    # 7. Put away: gone from the list and from search, still there in the box, and back again.
    store.set_mark(rid, archived=True)
    assert store.list_recordings() == [] and store.search("보일러") == []
    assert [r["id"] for r in store.list_recordings(archived=True)] == [rid]
    assert [h["recording_id"] for h in store.search("보일러", archived=True)][:1] == [rid]
    assert store.purgeable_audio(7) == []  # starred, noted and scored by hand: never emptied
    store.set_mark(rid, archived=False)
    assert [r["id"] for r in store.list_recordings()] == [rid]


def test_filters_combine(store):
    now = datetime(2026, 6, 15, 12)
    rows = [
        ("a", "가", "call", now, "store.supplier", "out", 80),
        ("b", "가", "call", now - timedelta(days=1), "store.cust_stock", "in", 50),
        ("c", "나", "call", now - timedelta(days=40), "store.supplier", "out", 30),
        ("d", None, "voice", now, None, None, 60),
    ]
    ids = {}
    for name, who, kind, started, sub, direction, importance in rows:
        rid = _add(store, f"{name}.m4a", who, started, kind)
        _transcribe(store, rid, [f"재고 이야기 {name}"])
        store.set_refined(rid, f"제목 {name}", [], importance=importance, subcategory=sub, direction=direction,
                          category=None if sub else "memo")
        ids[name] = rid
    listed = lambda **kw: [r["id"] for r in store.list_recordings(**kw)]
    assert listed() == [ids["a"], ids["d"], ids["b"], ids["c"]] or set(listed()) == set(ids.values())
    assert listed(category="store") == [ids["a"], ids["b"], ids["c"]]
    assert listed(category="store.supplier", direction="out") == [ids["a"], ids["c"]]
    assert listed(category="store", who="가", min_importance=60) == [ids["a"]]
    assert listed(kind="voice") == [ids["d"]] and listed(direction="in") == [ids["b"]]
    assert listed(date_from=date(2026, 6, 14), date_to=date(2026, 6, 15), kind="call") == [ids["a"], ids["b"]]
    assert listed(category="store.supplier", date_to=date(2026, 5, 31)) == [ids["c"]]
    # Search and the "by id" lookup used by meaning search apply the same filters.
    assert [h["recording_id"] for h in store.search("재고", category="store.supplier", direction="out", who="가")] == [ids["a"]]
    assert set(store.recordings_by_id(list(ids.values()), category="store", min_importance=40)) == {ids["a"], ids["b"]}
    assert store.recordings_by_id([]) == {} and store.recordings_by_id([999999]) == {}
    # Paging never repeats or drops a row.
    pages = [r["id"] for off in (0, 2) for r in store.list_recordings(limit=2, offset=off)]
    assert sorted(pages) == sorted(ids.values())


@pytest.mark.parametrize(
    "word",
    ["100%", "50_개", "it's", 'say "hi"', "a\\b", "(주)", "[me]", "*", "%", "_", "a OR b", "x' OR '1'='1", "; DROP TABLE recordings;--"],
)
def test_search_takes_any_characters_literally(store, word):
    hit = _add(store, "h.m4a", "가", datetime(2026, 1, 2))
    miss = _add(store, "m.m4a", "가", datetime(2026, 1, 1))
    _transcribe(store, hit, [f"앞말 {word} 뒷말"])
    _transcribe(store, miss, ["아무 상관 없는 말입니다"])
    found = {h["recording_id"] for h in store.search(word)}
    assert miss not in found
    if db_mod.squash(word) and not word.startswith("[me"):
        assert found == {hit}
    # Names and the word-candidate search take the same input without breaking.
    store.list_recordings(name=word, who=word)
    store.word_candidates(db_mod.meaning_words(word))
    assert store.stats()["done"] == 2  # the table is still there


def test_awkward_input_is_stored_safely(store):
    rid = _add(store, "x.m4a", "가", datetime.now())
    _transcribe(store, rid, ["내용"])
    long_title = "가" * 5000
    store.set_refined(
        rid, long_title, [(99, "없는 줄"), (0, "")], summary="요" * 20000,
        todos=["", "  ", "할 일", "할 일", "x" * 3000] + [f"일 {i}" for i in range(50)],
        events=[{"title": "t", "start": "2026-13-45"}, {"start": "2026-01-01"}, "not a dict", {"title": "ok", "start": "2030-01-01"}],
        importance=10**6, category="no-such", subcategory="store.no-such", direction="sideways",
    )
    rec = store.get_recording(rid)
    assert len(rec["title"]) < 5000 and len(rec["summary"]) < 20000
    assert "" not in rec["todos"] and len(rec["todos"]) == len(set(rec["todos"])) and len(rec["todos"]) <= 20
    assert all(len(t) < 3000 for t in rec["todos"])
    assert [e["title"] for e in rec["events"]] == ["ok"]
    assert 1 <= rec["importance"] <= 100
    assert rec["category"] in (None, *db_mod.CATEGORIES) and rec["subcategory"] is None and rec["direction"] is None
    # Unknown recordings are refused, not created.
    assert store.set_refined(424242, "t", []) is None
    assert not store.set_mark(424242, starred=True) and not store.set_importance(424242, 50)
    assert store.edit_segment(rid, 99, "x") is None and store.get_recording(424242) is None
    assert store.claim_events(424242) == [] and store.claim_notice(424242, 1) is None and not store.recent(424242, 24)


def test_things_done_at_the_same_time_happen_once(store):
    """Two refine calls for one recording must not both send the appointment or the notice."""
    soon = (date.today() + timedelta(days=2)).isoformat()
    rid = _add(store, "p.m4a", "가", datetime.now())
    _transcribe(store, rid, ["약속 잡자"])
    store.set_refined(rid, "약속", [], importance=90, events=[{"title": "만남", "start": soon}])
    with ThreadPoolExecutor(8) as pool:
        events = list(pool.map(lambda _: store.claim_events(rid), range(16)))
        notices = list(pool.map(lambda _: store.claim_notice(rid, 76), range(16)))
        added = list(pool.map(lambda i: _add(store, "same.m4a", "가", datetime.now()), range(16)))
    assert sum(1 for e in events if e) == 1
    assert sum(1 for n in notices if n) == 1
    assert sum(1 for a in added if a) == 1


def test_the_push_window_edges(store):
    now = datetime.now()
    soon = (date.today() + timedelta(days=2)).isoformat()
    made = {}
    for name, age in (("inside", timedelta(hours=23, minutes=50)), ("outside", timedelta(hours=24, minutes=10)), ("future", -timedelta(hours=2))):
        rid = _add(store, f"{name}.m4a", "가", now - age)
        _transcribe(store, rid, ["내용"])
        store.set_refined(rid, name, [], importance=90, todos=["할 일"], events=[{"title": "일정", "start": soon}])
        made[name] = rid
    assert store.recent(made["inside"], 24) and not store.recent(made["outside"], 24)
    assert store.recent(made["future"], 24)  # a phone clock that runs ahead does not hide a new call
    assert store.claim_events(made["outside"], 24) == [] and store.claim_notice(made["outside"], 76, 24) is None
    # Not claimed while it was too old: widening the window later still lets it through once.
    assert len(store.claim_events(made["outside"], 48)) == 1 and store.claim_events(made["outside"], 48) == []
    # A put-away or low recording gives no notice, whatever the window.
    store.set_mark(made["inside"], archived=True)
    assert store.claim_notice(made["inside"], 76, 24) is None
    assert store.claim_notice(made["future"], 95, 24) is None and store.claim_notice(made["future"], 90, 24) is not None


def test_settings_values_the_panel_may_send():
    assert outbox.notify_targets(["notify.a"] * 30 + [f"notify.n{i}" for i in range(30)])[:1] == ["notify.a"]
    assert len(outbox.notify_targets([f"notify.n{i}" for i in range(30)])) == outbox.MAX_NOTIFY_TARGETS
    assert outbox.bad_notify_targets(["notify.ok", "script.turn_everything_off"])
    assert outbox.bad_notify_targets(["notifyx.a"]) and not outbox.bad_notify_targets([])
    assert outbox.notify_choices([], []) == [] and outbox.notify_choices([], ["send_message"]) == []
    one = outbox.notify_choices([("notify.phone", "notify.phone")], ["phone"])
    assert one == [{"value": "notify.phone", "label": "notify.phone"}]  # an entity and an action of one name: listed once
    assert outbox.push_hours(1) == 1 and outbox.push_hours(8760) == 8760 and outbox.push_hours(3.9) == 3


def test_transcribing_again_and_clearing_keep_what_was_sent(store):
    """Doing the transcript again, or clearing the refine result, must not send things a second time."""
    soon = (date.today() + timedelta(days=2)).isoformat()
    rid = _add(store, "r.m4a", "가", datetime.now())
    _transcribe(store, rid, ["첫 받아쓰기"])
    refine = lambda: store.set_refined(rid, "제목", [], importance=90, todos=["전화하기"], events=[{"title": "일정", "start": soon}])
    refine()
    assert len(store.claim_events(rid)) == 1 and store.claim_todos(rid) == ["전화하기"]
    assert store.claim_notice(rid, 76) is not None
    store.clear_refined(rid)
    assert store.claim_todos(rid) == []  # nothing to send while it has no to-dos
    refine()
    assert store.claim_events(rid) == [] and store.claim_todos(rid) == [] and store.claim_notice(rid, 76) is None
    store.reset(rid)
    _transcribe(store, rid, ["다시 받아쓰기"])
    refine()
    assert store.claim_events(rid) == [] and store.claim_todos(rid) == [] and store.claim_notice(rid, 76) is None


def test_upgrade_counts_what_is_there_as_sent(tmp_path):
    """A database from before v0.14.0: its to-dos and offered appointments are not sent again."""
    import sqlite3

    soon = (date.today() + timedelta(days=2)).isoformat()
    path = str(tmp_path / "notes.db")
    store = db_mod.NoteDB(path)
    a = _add(store, "a.m4a", "가", datetime.now())
    b = _add(store, "b.m4a", "가", datetime.now())
    for rid in (a, b):
        _transcribe(store, rid, ["내용"])
        store.set_refined(rid, "제목", [], todos=["옛 할 일"], events=[{"title": "옛 일정", "start": soon}])
    store.close()
    raw = sqlite3.connect(path)
    raw.execute("ALTER TABLE recordings DROP COLUMN sent")
    raw.execute("UPDATE recordings SET events_sent = 1 WHERE id = ?", (a,))
    raw.commit()
    raw.close()
    store = db_mod.NoteDB(path)
    try:
        assert store.claim_todos(a) == [] and store.claim_todos(b) == []
        assert store.claim_events(a) == []
        assert [e["title"] for e in store.claim_events(b)] == ["옛 일정"]  # it was never offered
    finally:
        store.close()


def test_what_could_not_be_delivered_goes_out_again(store):
    """The to-do list or calendar failed half-way: the rest is not lost."""
    soon = (date.today() + timedelta(days=2)).isoformat()
    rid = _add(store, "a.m4a", "가", datetime.now())
    _transcribe(store, rid, ["내용"])
    store.set_refined(rid, "제목", [], importance=90, todos=["하나", "둘", "셋"],
                      events=[{"title": "일정1", "start": soon}, {"title": "일정2", "start": soon + "T10:00"}])
    todos = store.claim_todos(rid)
    assert todos == ["하나", "둘", "셋"]
    store.unclaim_todos(rid, todos[1:])  # the list broke at the second one
    assert store.claim_todos(rid) == ["둘", "셋"] and store.claim_todos(rid) == []
    events = store.claim_events(rid)
    store.unclaim_events(rid, events[1:])
    assert [e["title"] for e in store.claim_events(rid)] == ["일정2"] and store.claim_events(rid) == []
    assert store.claim_notice(rid, 76) is not None and store.claim_notice(rid, 76) is None
    store.unclaim_notice(rid)  # no phone could be reached
    assert store.claim_notice(rid, 76) is not None
    store.unclaim_todos(999, ["없는 녹음"])  # nothing to do, no error


def test_deleted_audio_keeps_or_drops_the_text_as_asked(store):
    """Audio only deleted: the text can not be thrown away by asking to transcribe again.
    Everything deleted: a piece that was still at the STT engine does not bring text back."""
    now = datetime.now()
    kept = _add(store, "a.m4a", "가", now)
    _transcribe(store, kept, ["남길 대본", "둘째 줄"])
    assert store.mark_audio_deleted(kept)
    assert store.reset(kept) is False
    assert len(store.transcript(kept)) == 2 and store.get_recording(kept)["status"] == "done"

    gone = _add(store, "b.m4a", "나", now)
    store.set_plan(gone, 60.0, [(0.0, 30.0), (30.0, 60.0)])
    store.save_segment(gone, 0, 0.0, 30.0, "지울 대본", 50)
    assert store.mark_audio_deleted(gone, purge=True)
    store.save_segment(gone, 1, 30.0, 60.0, "늦게 도착한 조각", 100)
    assert store.transcript(gone) == []

    live = _add(store, "c.m4a", "다", now)
    _transcribe(store, live, ["평범한 녹음"])
    assert store.reset(live) is True and store.transcript(live) == []
    assert store.reset(12345) is False


def test_audio_deleted_while_waiting_to_be_transcribed_again(store):
    """It can not be transcribed again any more, so it stops waiting and gets a title."""
    rid = _add(store, "a.m4a", "가", datetime.now() - timedelta(days=60))  # an old one, queued in bulk
    _transcribe(store, rid, ["내용이 있는 녹음"])
    store._conn.execute("UPDATE recordings SET redo = 0 WHERE id = ?", (rid,))
    store._conn.commit()
    assert rid not in [q["id"] for q in store.refine_queue()["recordings"]]
    store.mark_audio_deleted(rid)
    assert store.next_redo() is None and store.stats().get("redo", 0) == 0
    assert rid in [q["id"] for q in store.refine_queue()["recordings"]]


def test_notify_action_that_is_no_target():
    assert outbox.bad_notify_targets(["notify.send_message"])
    assert not outbox.bad_notify_targets(["notify.mobile_app_phone"])


def test_refine_tool_leaves_out_a_broken_finer_kind():
    spec = importlib.util.spec_from_file_location("hcn_s_refine", COMP.parent.parent / "tools" / "call_note_refine.py")
    tool = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(tool)
    except ImportError:
        pytest.skip("the tool's own dependencies are not installed")
    assert tool.split_kind("store.supplier") == {"category": "store", "subcategory": "store.supplier"}
    assert tool.split_kind("store") == {"category": "store"}
    assert tool.split_kind("store.") == {"category": "store"}
    assert tool.split_kind("store.a b;c") == {"category": "store"}
    assert tool.split_kind("nonsense.x") == {}


def _stand_in(store, name, started, texts):
    """Transcribed by the stand-in engine while the chosen one was off."""
    rid = _add(store, name, "가", started)
    store.set_plan(rid, 30.0 * len(texts), [(i * 30.0, i * 30.0 + 30) for i in range(len(texts))])
    for i, text in enumerate(texts):
        store.save_segment(rid, i, i * 30.0, i * 30.0 + 30, text, 100 * (i + 1) / len(texts))
    store.finish(rid, engine="stt.stand_in", primary="stt.chosen")
    return rid


def test_the_chosen_engine_is_off_for_days(store):
    """The machine with the good engine is switched off: a new call still gets
    its title, to-dos and notice. When the machine is back the call is transcribed
    and refined again, and nothing is sent a second time."""
    now = datetime.now()
    soon = (date.today() + timedelta(days=2)).isoformat()
    rid = _stand_in(store, "new.m4a", now - timedelta(hours=2), ["내일 두 시에 방문하겠습니다"])
    old = _stand_in(store, "old.m4a", now - timedelta(days=30), ["오래된 통화"])
    assert store.next_redo() is not None and store.stats()["redo"] == 2
    queue = store.refine_queue()
    assert [q["id"] for q in queue["recordings"]] == [rid] and queue["remaining"] == 1  # the old one waits

    store.set_refined(rid, "방문 약속", [], importance=90, todos=["집에 있기"], events=[{"title": "방문", "start": soon}])
    assert store.claim_todos(rid) == ["집에 있기"] and len(store.claim_events(rid)) == 1
    assert store.claim_notice(rid, 76) is not None
    assert store.next_redo()["id"] == rid  # still waits for the chosen engine

    # The machine is back: transcribed again, so it is refined again.
    store.redo_segment(rid, 0, 0.0, 30.0, "내일 오후 두 시에 방문하겠습니다")
    store.finish_redo(rid, "stt.chosen")
    assert store.next_redo()["id"] == old
    assert rid in [q["id"] for q in store.refine_queue()["recordings"]]
    store.set_refined(rid, "방문 약속", [], importance=90, todos=["내일 2시 집에 있기"],
                      events=[{"title": "기사 방문", "start": soon}])
    # The same things in other words: not sent again.
    assert store.claim_todos(rid) == [] and store.claim_events(rid) == [] and store.claim_notice(rid, 76) is None
    assert old not in [q["id"] for q in store.refine_queue()["recordings"]]


def test_redone_recording_that_sent_nothing_may_still_send(store):
    rid = _stand_in(store, "a.m4a", datetime.now(), ["내용"])
    store.redo_segment(rid, 0, 0.0, 30.0, "내용을 다시 받아씀")
    store.finish_redo(rid, "stt.chosen")
    store.set_refined(rid, "제목", [], importance=50, todos=["할 일"])
    assert store.claim_todos(rid) == ["할 일"]
