"""SQLite store for recordings and their timed transcript segments.

All methods are blocking; call them through hass.async_add_executor_job.
Pure module: no Home Assistant imports.
"""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime, timedelta
import difflib
import json
import math
import os
import re
import shutil
import sqlite3
import threading
from typing import Any

STATUS_PENDING = "pending"
STATUS_PROCESSING = "processing"
STATUS_DONE = "done"
STATUS_ERROR = "error"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS recordings (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    path        TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL,
    size        INTEGER NOT NULL,
    kind        TEXT NOT NULL,
    who         TEXT,
    started_at  TEXT NOT NULL,
    duration    REAL,
    plan        TEXT,
    status      TEXT NOT NULL,
    progress    REAL NOT NULL DEFAULT 0,
    error       TEXT,
    added_at    TEXT NOT NULL,
    done_at     TEXT
);
CREATE TABLE IF NOT EXISTS segments (
    recording_id INTEGER NOT NULL REFERENCES recordings(id) ON DELETE CASCADE,
    idx          INTEGER NOT NULL,
    start_s      REAL NOT NULL,
    end_s        REAL NOT NULL,
    text         TEXT NOT NULL,
    text_nospace TEXT NOT NULL,
    PRIMARY KEY (recording_id, idx)
);
CREATE TABLE IF NOT EXISTS glossary (
    wrong TEXT PRIMARY KEY,
    right TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rules (
    who  TEXT PRIMARY KEY,
    rule TEXT NOT NULL,   -- 'archive', 'important' or 'none' (the owner wants no rule)
    by   TEXT NOT NULL,   -- 'auto' or 'user'
    at   TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS people (
    who        TEXT PRIMARY KEY,
    digest     TEXT,      -- what the calls with this person were about, by the refine step
    updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_recordings_status ON recordings(status);
CREATE INDEX IF NOT EXISTS idx_recordings_who ON recordings(who);
CREATE INDEX IF NOT EXISTS idx_recordings_started ON recordings(started_at);
"""

# Columns added after v0.2.0. Existing databases get them with ALTER TABLE.
_ADDED_COLUMNS = {
    "recordings": {
        "title": "TEXT",  # one-line summary written by the refine step
        "refined_at": "TEXT",
        "refine_passes": "INTEGER",
        "summary": "TEXT",  # a few lines written by the refine step
        "todos": "TEXT",  # JSON list of things to do that came up in the recording
        "starred": "INTEGER",
        "note": "TEXT",  # the owner's own memo
        # 1 (never needed again: adverts, spam, wrong numbers, nothing said) .. 5 (must keep).
        "importance": "INTEGER",
        "importance_by": "TEXT",  # 'auto' (nothing was said), 'claude' (refine step) or 'user'
        "category": "TEXT",  # one of CATEGORIES
        # 1 = put away: out of the list and the search. 0 = the owner took it back out,
        # so nothing puts it away again. NULL = never decided.
        "archived": "INTEGER",
        "audio_deleted_at": "TEXT",  # the owner deleted the audio file; the row stays
        # JSON {part: points} behind an importance the refine step gave (v0.9.0).
        "importance_parts": "TEXT",
        "category_by": "TEXT",  # 'user' when the owner picked the category
        "engine": "TEXT",  # the STT entity that wrote the transcript; NULL before v0.8.0
        # Transcribe again with the current engine: the next piece to redo. The old
        # transcript stays readable and is replaced piece by piece. NULL = not asked.
        "redo": "INTEGER",
        "speakers": "INTEGER",  # 1 when the transcript says who spoke ([me] / [them] lines)
        "archived_at": "TEXT",  # when it was put away (set by a trigger)
        "events": "TEXT",  # JSON list of dated appointments found by the refine step
        "events_sent": "INTEGER",  # before v0.14.0: 1 once they were offered to the calendar
        # JSON {"todos": [...], "events": [...]}: what was already handed to the to-do
        # list and the calendar. Kept when the recording is refined or transcribed
        # again, so nothing is sent twice.
        "sent": "TEXT",
        "notified_at": "TEXT",  # the owner was told about this important recording
        "embedded_at": "TEXT",  # meaning-search vectors were made then ...
        "embedded_model": "TEXT",  # ... with this model
        "subcategory": "TEXT",  # one of SUBCATEGORIES ('category.kind'), or NULL
        # Who called: 'out' (the owner did) or 'in'. direction_by says who decided:
        # 'guess' (from the first lines), 'claude' (refine step) or 'user'.
        "direction": "TEXT",
        "direction_by": "TEXT",
    },
    "segments": {
        "text_fixed": "TEXT",  # corrected text; NULL when the raw text was kept
        "fixed_nospace": "TEXT",
        # How many times the STT engine failed on this piece; 0 or NULL once it worked.
        "failed": "INTEGER",
        # Who wrote text_fixed: 'glossary' (word list, redone when the list changes),
        # 'claude' (refine step, never touched by the word list) or 'user' (typed in
        # the panel; nothing else may overwrite it).
        "fixed_by": "TEXT",
    },
}

MAX_TITLE = 120
MAX_EVENTS = 10
MAX_DIGEST = 1500
AUTO_RULE_AFTER = 3  # so many adverts or spam calls from one number: put the rest away
IMPORTANT_FLOOR = 76  # the least importance of a recording under an 'important' rule
RULES = ("archive", "important")
CHUNK_CHARS = 600  # one meaning-search vector covers about this much text
MAX_CHUNKS = 12
# Categories and their finer kinds: {category: (label, {kind: label})}. A finer
# kind is stored as 'category.kind'. The labels are what the panel and the
# refine step show; the codes are what is stored.
TAXONOMY: dict[str, tuple[str, dict[str, str]]] = {
    "work": ("업무", {
        "meeting": "회의·일정 조율", "report": "보고·지시", "coworker": "동료 협의", "partner": "협력사·외주",
        "hr": "인사·채용·근태", "job": "구직·면접",
    }),
    "client": ("거래처·영업", {
        "order": "주문·발주", "quote": "견적·단가", "payment": "대금·정산·세금계산서", "claim": "불량·클레임",
        "sales": "영업·제안",
    }),
    "store": ("내 가게·쇼핑몰", {
        "supplier": "도매처·공급처에 문의", "restock": "사입·입고·발주", "cust_stock": "고객의 재고·상품 문의",
        "cust_order": "고객의 주문·결제 문의", "cust_delivery": "고객의 배송 문의", "cust_return": "고객의 교환·환불·반품",
        "cust_claim": "고객 불만·항의", "platform": "오픈마켓·플랫폼·광고 대행", "logistics": "택배사·물류",
        "tax": "세무·정산",
    }),
    "finance": ("금융·보험", {
        "bank": "은행·계좌·이체", "card": "카드", "loan": "대출", "insurance": "보험 가입·청구", "invest": "투자·증권",
        "tax": "세금·연말정산", "collect": "미납·독촉",
    }),
    "public": ("관공서·행정", {
        "office": "주민센터·구청·민원", "tax": "세무서·국세", "legal": "경찰·법원·법률", "welfare": "복지·지원금",
        "utility": "전기·수도·가스",
    }),
    "health": ("병원·건강", {
        "appointment": "진료 예약·변경", "result": "검사·진료 결과", "pharmacy": "약·처방", "checkup": "건강검진",
        "bill": "병원비·서류",
    }),
    "family": ("가족", {
        "spouse": "배우자", "parents": "부모님", "sibling": "형제자매", "relatives": "친척", "event": "경조사·명절",
    }),
    "kids": ("육아·학교", {
        "daycare": "어린이집·유치원", "school": "학교·선생님", "academy": "학원·방과후", "care": "돌봄·시터",
        "health": "아이 건강", "parents": "학부모 모임",
    }),
    "personal": ("지인", {
        "friend": "친구·안부", "meet": "약속·모임", "favor": "부탁·도움", "money": "돈 거래", "event": "경조사",
    }),
    "home": ("집·부동산·수리", {
        "realtor": "부동산 중개", "contract": "매매·전월세 계약", "move": "이사", "repair": "수리·시공",
        "interior": "인테리어", "landlord": "집주인·세입자",
    }),
    "community": ("아파트·단체", {
        "rep": "동대표·입주자대표회의", "office": "관리사무소", "resident": "입주민 민원·문의", "vendor": "공사·용역 업체",
        "meeting": "회의·안건·투표", "club": "동호회·모임·종교",
    }),
    "car": ("차량", {
        "repair": "정비·수리", "accident": "사고·보험 처리", "trade": "구매·판매", "parking": "주차·견인",
        "rental": "렌트·대리운전",
    }),
    "booking": ("예약·방문", {
        "restaurant": "식당", "beauty": "미용·뷰티", "travel": "여행·숙박", "visit": "방문 일정", "lesson": "수업·레슨",
    }),
    "shopping": ("쇼핑·구매", {
        "inquiry": "상품·재고 문의 (내가 구매자)", "order": "주문·결제", "return": "교환·환불", "used": "중고 거래",
        "price": "가격·견적",
    }),
    "service": ("고객센터·AS", {
        "telecom": "통신사", "internet": "인터넷·TV", "appliance": "가전·AS", "app": "온라인 서비스",
        "complaint": "불만 접수",
    }),
    "delivery": ("택배·배달", {
        "courier": "택배 기사", "food": "배달 음식", "quick": "퀵·화물", "missing": "분실·지연",
    }),
    "memo": ("메모·아이디어", {
        "idea": "아이디어", "todo": "할 일 메모", "lecture": "강의·회의 녹음", "diary": "일기·생각",
    }),
    "wrong": ("잘못 걸린 전화", {}),
    "ad": ("광고", {
        "loan": "대출 권유", "telecom": "통신·인터넷 권유", "insurance": "보험 권유", "invest": "투자·부동산 권유",
        "survey": "설문·여론조사",
    }),
    "spam": ("스팸", {"phishing": "보이스피싱 의심", "robo": "자동 음성"}),
    "empty": ("내용 없음", {}),
    "other": ("기타", {}),
}
CATEGORIES = tuple(TAXONOMY)
SUBCATEGORIES = tuple(f"{cat}.{kind}" for cat, (_label, kinds) in TAXONOMY.items() for kind in kinds)
CATEGORY_FILTERS = CATEGORIES + SUBCATEGORIES  # what the panel may filter on
# Who made the call: 'out' = the owner called, 'in' = the owner was called.
DIRECTIONS = ("out", "in")
# Importance is 1-100: the sum of these parts, each scored from 0 to its ceiling.
IMPORTANCE_PARTS = {"money": 25, "promise": 20, "info": 20, "relation": 15, "unique": 10, "density": 10}
MAX_IMPORTANCE = 100
# A finished recording with fewer characters than this had nothing said in it.
EMPTY_CHARS = 8
AUTO_ARCHIVE_AT = 15  # this importance or lower puts a recording away without asking
MAX_SUMMARY = 600
MAX_TODOS = 10
MAX_TODO = 200
MAX_NOTE = 2000
MAX_EDIT = 4000
BACKUPS_KEPT = 7
MIN_SUGGESTION_WORD = 3  # shorter words are too often real words
_BACKUP_NAME = re.compile(r"notes-\d{8}\.db")
MIN_GLOSSARY_WORD = 2  # a one-letter entry would rewrite half of every transcript
# A failed piece is tried again this many times in all before it is left alone.
MAX_SEGMENT_TRIES = 3

_SPACES = re.compile(r"\s+")
# What the STT engine sends is not trusted: one piece is half a minute of speech.
MAX_SEGMENT_CHARS = 2000
# Whisper sometimes loops on one phrase; five or more in a row is never speech.
_REPEAT = re.compile(r"(.{2,40}?)(?:\s*\1){4,}", re.S)
MISSING_ERROR = "File is missing"
KEEP_BEFORE_REDO = "notes-keep-before-redo.db"
STAND_IN_DAYS = 7  # how recent a stand-in transcript must be to be refined before it is redone


# An engine that can tell voices apart starts each turn with one of these marks.
_SPEAKER = re.compile(r"(?:^|\s+)\[(me|them)\][ \t]*")
_NUMBER_LIKE = re.compile(r"^[\d\s()+\-]{7,}$")


# How a call is usually answered: the one who picks up speaks first.
_ANSWERING = re.compile(r"^(네|예|어|응)?(여보세요|감사합니다|안녕하십니까|전화받았습니다)")
_TURN = re.compile(r"^\[(me|them)\]\s*(.*)$")


def guess_direction(texts: list[str]) -> str | None:
    """Who called, from the first lines of a call with speaker marks. A guess:
    the one who answers speaks first and briefly; the caller is the first to
    say more than a greeting. None when the opening does not tell."""
    turns: list[tuple[str | None, str]] = []
    for text in texts:
        for line in (text or "").split("\n"):
            match = _TURN.match(line.strip())
            label, body = (match.group(1), match.group(2)) if match else (None, line.strip())
            body = squash(body)
            if not body:
                continue
            if turns and (label is None or label == turns[-1][0]):
                turns[-1] = (turns[-1][0], turns[-1][1] + body)
            else:
                turns.append((label, body))
        if len(turns) >= 8:
            break
    if not any(label for label, _ in turns):
        return None
    for label, body in turns[:2]:  # the one who answered
        if label and _ANSWERING.match(body) and len(body) <= 30:
            return "in" if label == "me" else "out"
    first_label, first_body = turns[0]
    if first_label and len(first_body) <= 6 and len(turns) > 1 and turns[1][0] not in (None, first_label):
        return "in" if first_label == "me" else "out"
    for label, body in turns[:6]:  # the first one with something to say called
        if label and len(body) >= 10:
            return "out" if label == "me" else "in"
    return None


def taxonomy() -> list[dict[str, Any]]:
    """The categories with their finer kinds, for the panel and the refine step."""
    return [
        {
            "category": cat, "label": label,
            "subs": [{"subcategory": f"{cat}.{kind}", "label": name} for kind, name in kinds.items()],
        }
        for cat, (label, kinds) in TAXONOMY.items()
    ]


def _split_category(value: str | None) -> tuple[str | None, str | None]:
    """'store.supplier' -> ('store', 'store.supplier'); 'store' -> ('store', None)."""
    if value in SUBCATEGORIES:
        return value.split(".", 1)[0], value
    if value in CATEGORIES:
        return value, None
    return None, None


def speaker_lines(text: str) -> str:
    """Put every '[me]' / '[them]' mark at the start of a line of its own."""
    if "[me]" not in text and "[them]" not in text:
        return text
    return _SPEAKER.sub(lambda m: f"\n[{m.group(1)}] ", text).strip()


def strip_speakers(text: str) -> str:
    return _SPEAKER.sub(" ", text).strip() if "[" in text else text


def tidy_engine_text(text: str) -> str:
    """Cut an engine's answer to a sane size and collapse a phrase it repeated."""
    text = text.replace("\x00", "")[: MAX_SEGMENT_CHARS * 5]
    return speaker_lines(_REPEAT.sub(r"\1", text)[:MAX_SEGMENT_CHARS].strip())


def _event_key(event: dict[str, str]) -> str:
    return f"{event.get('start', '')}|{event.get('title', '')}"


def clean_events(events: list[dict[str, Any]] | None) -> list[dict[str, str]]:
    """Keep appointments that have a title and a real date or date-time."""
    out: list[dict[str, str]] = []
    for event in events or []:
        if not isinstance(event, dict):
            continue
        title = " ".join(str(event.get("title") or "").split())[:MAX_TITLE]
        item = {"title": title}
        for key in ("start", "end"):
            value = str(event.get(key) or "").strip()
            if not value:
                continue
            try:
                if len(value) <= 10:
                    date.fromisoformat(value)
                else:
                    value = datetime.fromisoformat(value).replace(tzinfo=None).isoformat(timespec="minutes")
            except ValueError:
                value = ""
            if value:
                item[key] = value
        if title and "start" in item:
            out.append(item)
    return out[:MAX_EVENTS]


def _healthy(path: str) -> bool:
    """Can SQLite read this file from end to end?"""
    try:
        conn = sqlite3.connect(path)
        try:
            return conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        finally:
            conn.close()
    except sqlite3.Error:
        return False


def restore_if_broken(path: str, backup_dir: str) -> str | None:
    """Before opening: a database damaged by a power cut is set aside and the
    newest good backup takes its place.

    Returns None when nothing had to be done, the backup's file name when one
    was restored, or '' when the file was damaged and no good backup existed
    (a new, empty database is then created).
    """
    if not os.path.exists(path) or _healthy(path):
        return None
    stamp = datetime.now().strftime("%Y%m%d%H%M%S")
    for suffix in ("", "-wal", "-shm"):
        if os.path.exists(path + suffix):
            os.replace(path + suffix, f"{path}.broken-{stamp}{suffix}")
    names = []
    if os.path.isdir(backup_dir):
        names = sorted((f for f in os.listdir(backup_dir) if _BACKUP_NAME.fullmatch(f)), reverse=True)
    for name in names:
        candidate = os.path.join(backup_dir, name)
        if _healthy(candidate):
            shutil.copy2(candidate, path)
            return name
    return ""


def squash(text: str) -> str:
    """Drop all whitespace so '냉장 고' and '냉장고' match each other. Speaker
    marks are not part of what was said."""
    return _SPACES.sub("", _SPEAKER.sub("", text) if "[" in text else text)


def search_terms(keyword: str) -> list[str]:
    """'보일러  수리' -> ['보일러', '수리'] (no duplicates).

    One-letter words are not searched on their own: '냉장 고' stays the phrase
    '냉장고', otherwise '고' would match nearly every line.
    """
    terms: list[str] = []
    for word in keyword.split():
        if len(word) >= 2 and word not in terms:
            terms.append(word)
    return terms if len(terms) >= 2 else []


# Words in a question that say "a call about ..." and nothing about the subject.
_MEANING_FILLER = frozenset(
    "통화 전화 녹음 얘기 이야기 대화 내용 관련 관련된 대한 대해 것 건 때 말 말한 한 했던 하는 있는 있었던"
    " 어떤 무슨 그 그때 찾아줘 찾아 알려줘".split()
)
# Endings taken off a word before it is looked up, longest first.
_MEANING_ENDINGS = tuple(sorted(
    "으로부터 에게서 한테서 에서 에게 한테 으로 까지 부터 처럼 이랑 하고 했던 하는 하기 해서 했다 했어"
    " 을 를 이 가 은 는 에 의 로 와 과 도 만 랑 한 함 된".split(),
    key=len, reverse=True,
))
MAX_MEANING_WORDS = 6


def meaning_words(query: str) -> list[str]:
    """The words of a question worth looking up as they are:
    '택배가 안 와서 문의한 전화' -> ['택배', '와서', '문의']."""
    words: list[str] = []
    for token in re.findall(r"[0-9A-Za-z가-힣]+", query):
        if token in _MEANING_FILLER:
            continue
        for ending in _MEANING_ENDINGS:
            if token.endswith(ending) and len(token) - len(ending) >= 2:
                token = token[: -len(ending)]
                break
        if len(token) >= 2 and token not in _MEANING_FILLER and token not in words:
            words.append(token)
    return words[:MAX_MEANING_WORDS]


def meaning_query(query: str) -> str:
    """The question without a closing '... 통화' / '... 얘기': those words pull
    the score of every recording down, since none of them says it is a call."""
    text = " ".join(query.split())
    cut = re.sub(r"\s*(통화|전화|녹음|얘기|이야기|대화|내용|건|것)(들)?\s*$", "", text)
    return cut or text


def _like_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class NoteDB:
    """Thin wrapper around one SQLite file."""

    def __init__(self, path: str) -> None:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self._lock = threading.Lock()
        self.backup_dir = os.path.join(os.path.dirname(path), "backups")
        # None: opened as it was. A name: restored from that backup. '': lost.
        self.restored_from = restore_if_broken(path, self.backup_dir)
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.executescript(_SCHEMA)
        self._migrate()
        # After the columns exist. Counting failed pieces no longer reads every line.
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_segments_failed ON segments(recording_id, idx) WHERE failed > 0"
        )
        self._conn.commit()
        self._glossary: list[tuple[str, str]] = []
        self._load_glossary()

    def _migrate(self) -> None:
        for table, columns in _ADDED_COLUMNS.items():
            have = {row["name"] for row in self._conn.execute(f"PRAGMA table_info({table})")}
            for name, sql_type in columns.items():
                if name not in have:
                    self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {sql_type}")
                    if (table, name) == ("recordings", "importance_parts"):
                        # Before v0.9.0 importance was 1-5.
                        self._conn.execute(
                            "UPDATE recordings SET importance = importance * 20 - 10"
                            " WHERE importance BETWEEN 1 AND 5"
                        )
                    if (table, name) == ("recordings", "speakers"):
                        # An engine with speaker marks may have been connected before
                        # this version: take the marks out of the search text.
                        for row in self._conn.execute(
                            "SELECT rowid AS r, text FROM segments"
                            " WHERE text LIKE '%[me]%' OR text LIKE '%[them]%'"
                        ).fetchall():
                            text = speaker_lines(row["text"])
                            self._conn.execute(
                                "UPDATE segments SET text = ?, text_nospace = ? WHERE rowid = ?",
                                (text, squash(text), row["r"]),
                            )
                        self._conn.execute(
                            "UPDATE recordings SET speakers = 1 WHERE id IN (SELECT recording_id"
                            " FROM segments WHERE text LIKE '[me]%' OR text LIKE '[them]%')"
                        )
                    if (table, name) == ("recordings", "direction_by"):
                        for row in self._conn.execute(
                            "SELECT id FROM recordings WHERE kind = 'call' AND speakers = 1"
                        ).fetchall():
                            self._guess_direction(row["id"])
                    if (table, name) == ("recordings", "sent"):
                        # Everything a recording has today counts as sent already.
                        for row in self._conn.execute(
                            "SELECT id, todos, events, events_sent FROM recordings"
                            " WHERE todos IS NOT NULL OR events_sent = 1"
                        ).fetchall():
                            sent = {
                                "todos": json.loads(row["todos"]) if row["todos"] else [],
                                "events": [_event_key(e) for e in json.loads(row["events"] or "[]")]
                                if row["events_sent"] == 1 else [],
                            }
                            self._conn.execute(
                                "UPDATE recordings SET sent = ? WHERE id = ?",
                                (json.dumps(sent, ensure_ascii=False), row["id"]),
                            )
                    if (table, name) == ("recordings", "archived_at"):
                        # The count-down for emptying the put-away box starts now.
                        self._conn.execute(
                            "UPDATE recordings SET archived_at = ? WHERE archived = 1",
                            (datetime.now().isoformat(timespec="seconds"),),
                        )
                    if (table, name) == ("segments", "failed"):
                        # Before v0.3.1 a failed piece was stored as an empty line, the
                        # same as real silence. Try every empty line once more: silence
                        # comes back empty again and is then marked as fine.
                        self._conn.execute("UPDATE segments SET failed = 1 WHERE text = ''")
                    if (table, name) == ("segments", "fixed_by"):
                        # Every correction made before the word list existed came
                        # from the refine step.
                        self._conn.execute(
                            "UPDATE segments SET fixed_by = 'claude' WHERE text_fixed IS NOT NULL"
                        )

        self._conn.executescript(
            "CREATE TRIGGER IF NOT EXISTS trg_archived_at AFTER UPDATE OF archived ON recordings"
            " WHEN NEW.archived = 1 AND OLD.archived IS NOT 1 BEGIN"
            "  UPDATE recordings SET archived_at = strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime')"
            "  WHERE id = NEW.id; END;"
        )

    # ---- word list (glossary) ------------------------------------------

    def _load_glossary(self) -> None:
        rows = self._conn.execute("SELECT wrong, right FROM glossary").fetchall()
        # Longest first, so '호모 선수' wins over a shorter entry inside it.
        self._glossary = sorted(
            ((r["wrong"], r["right"]) for r in rows), key=lambda e: -len(e[0])
        )

    def _gloss(self, text: str) -> str | None:
        """Text with the word list applied, or None when nothing changed."""
        fixed = text
        for wrong, right in self._glossary:
            if wrong in fixed:
                fixed = fixed.replace(wrong, right)
        return fixed if fixed != text else None

    def _regloss(self, rec_id: int | None = None) -> int:
        """Redo word-list corrections on lines the refine step has not corrected."""
        sql = (
            "SELECT recording_id, idx, text, text_fixed FROM segments"
            " WHERE (fixed_by IS NULL OR fixed_by = 'glossary')"
        )
        args: list[Any] = []
        if rec_id is not None:
            sql += " AND recording_id = ?"
            args.append(rec_id)
        changed = 0
        for row in self._conn.execute(sql, args).fetchall():
            fixed = self._gloss(row["text"])
            if fixed == row["text_fixed"]:
                continue
            self._conn.execute(
                "UPDATE segments SET text_fixed = ?, fixed_nospace = ?, fixed_by = ?"
                " WHERE recording_id = ? AND idx = ?",
                (
                    fixed,
                    squash(fixed) if fixed else None,
                    "glossary" if fixed else None,
                    row["recording_id"],
                    row["idx"],
                ),
            )
            changed += 1
        return changed

    def glossary_list(self) -> list[dict[str, str]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT wrong, right FROM glossary ORDER BY wrong"
            ).fetchall()
        return [dict(r) for r in rows]

    def glossary_set(self, wrong: str, right: str) -> int | None:
        """Add or change an entry and apply it. Returns changed lines, None if refused."""
        wrong, right = " ".join(wrong.split()), " ".join(right.split())
        if len(squash(wrong)) < MIN_GLOSSARY_WORD or not right or wrong == right:
            return None
        with self._lock:
            self._conn.execute(
                "INSERT INTO glossary (wrong, right) VALUES (?, ?)"
                " ON CONFLICT(wrong) DO UPDATE SET right = excluded.right",
                (wrong, right),
            )
            self._load_glossary()
            changed = self._regloss()
            self._conn.commit()
        return changed

    def glossary_delete(self, wrong: str) -> int | None:
        with self._lock:
            cur = self._conn.execute("DELETE FROM glossary WHERE wrong = ?", (wrong,))
            if not cur.rowcount:
                return None
            self._load_glossary()
            changed = self._regloss()
            self._conn.commit()
        return changed

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ---- recordings -------------------------------------------------

    def known_paths(self) -> dict[str, int]:
        """path -> size for every recording already registered."""
        with self._lock:
            rows = self._conn.execute("SELECT path, size FROM recordings").fetchall()
        return {row["path"]: row["size"] for row in rows}

    def add_recording(
        self, path: str, name: str, size: int, kind: str, who: str | None, started_at: datetime
    ) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO recordings"
                " (path, name, size, kind, who, started_at, status, added_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    path,
                    name,
                    size,
                    kind,
                    who,
                    started_at.isoformat(timespec="seconds"),
                    STATUS_PENDING,
                    datetime.now().isoformat(timespec="seconds"),
                ),
            )
            self._conn.commit()
            return cur.lastrowid if cur.rowcount else 0

    def next_job(self) -> dict[str, Any] | None:
        """Unfinished recording to work on: always the newest one.

        Newest first so a call from today is searchable within minutes even while
        years of old recordings are still waiting. A half-done older recording
        ('processing') does not go first: the worker leaves it when something
        newer arrives and resumes it later from the piece it stopped at.
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM recordings WHERE status IN (?, ?)"
                " ORDER BY started_at DESC, id DESC LIMIT 1",
                (STATUS_PROCESSING, STATUS_PENDING),
            ).fetchone()
        return dict(row) if row else None

    def set_plan(self, rec_id: int, duration: float, plan: list[tuple[float, float]]) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE recordings SET duration = ?, plan = ?, status = ?, error = NULL"
                " WHERE id = ?",
                (duration, json.dumps(plan), STATUS_PROCESSING, rec_id),
            )
            self._conn.commit()

    def done_segment_count(self, rec_id: int) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) FROM segments WHERE recording_id = ?", (rec_id,)
            ).fetchone()
        return int(row[0])

    def save_segment(
        self,
        rec_id: int,
        idx: int,
        start: float,
        end: float,
        text: str | None,
        progress: float | None,
    ) -> None:
        """Store one piece. text None means the STT engine failed on it.

        A failure keeps any earlier text and counts one more failed try; a success
        replaces the text, clears the count and drops a correction made for old text.
        """
        failed = text is None
        text = "" if text is None else tidy_engine_text(text)
        with self._lock:
            # The audio was deleted while this piece was at the STT engine: a
            # transcript the owner threw away must not come back.
            gone = self._conn.execute(
                "SELECT 1 FROM recordings WHERE id = ? AND audio_deleted_at IS NOT NULL", (rec_id,)
            ).fetchone()
            if gone:
                return
            fixed = self._gloss(text) if text else None
            self._conn.execute(
                "INSERT INTO segments"
                " (recording_id, idx, start_s, end_s, text, text_nospace, failed,"
                "  text_fixed, fixed_nospace, fixed_by)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
                " ON CONFLICT(recording_id, idx) DO UPDATE SET"
                "  start_s = excluded.start_s, end_s = excluded.end_s,"
                "  text = CASE WHEN excluded.failed THEN segments.text ELSE excluded.text END,"
                "  text_nospace = CASE WHEN excluded.failed THEN segments.text_nospace"
                "   ELSE excluded.text_nospace END,"
                "  text_fixed = CASE WHEN excluded.failed OR segments.fixed_by = 'user'"
                "   THEN segments.text_fixed ELSE excluded.text_fixed END,"
                "  fixed_nospace = CASE WHEN excluded.failed OR segments.fixed_by = 'user'"
                "   THEN segments.fixed_nospace ELSE excluded.fixed_nospace END,"
                "  fixed_by = CASE WHEN excluded.failed OR segments.fixed_by = 'user'"
                "   THEN segments.fixed_by ELSE excluded.fixed_by END,"
                "  failed = CASE WHEN excluded.failed THEN COALESCE(segments.failed, 0) + 1"
                "   ELSE 0 END",
                (
                    rec_id, idx, start, end, text, squash(text), int(failed),
                    fixed, squash(fixed) if fixed else None, "glossary" if fixed else None,
                ),
            )
            if progress is not None:
                self._conn.execute(
                    "UPDATE recordings SET progress = ? WHERE id = ?", (progress, rec_id)
                )
            self._conn.commit()

    def next_failed_segment(self, max_tries: int = MAX_SEGMENT_TRIES) -> dict[str, Any] | None:
        """A piece of a finished recording that the STT engine failed on, newest first."""
        with self._lock:
            row = self._conn.execute(
                "SELECT s.recording_id, s.idx, s.start_s, s.end_s, s.failed, r.path"
                " FROM segments s JOIN recordings r ON r.id = s.recording_id"
                " WHERE s.failed > 0 AND s.failed < ? AND r.status = ?"
                " ORDER BY r.started_at DESC, s.idx ASC LIMIT 1",
                (max_tries, STATUS_DONE),
            ).fetchone()
        return dict(row) if row else None

    def set_engine(self, rec_id: int, engine: str) -> None:
        """Remember that a stand-in engine wrote part of an unfinished recording."""
        with self._lock:
            self._conn.execute("UPDATE recordings SET engine = ? WHERE id = ?", (engine, rec_id))
            self._conn.commit()

    def finish(self, rec_id: int, engine: str | None = None, primary: str | None = None) -> None:
        """Mark as transcribed. A recording in which nothing was said is put away
        at once: it needs no title, and nobody wants to see it again.

        primary is the engine the owner chose. When another one (the stand-in used
        while the chosen engine was off) wrote any piece, the recording is queued
        to be transcribed again once the chosen engine is back.
        """
        now = datetime.now().isoformat(timespec="seconds")
        with self._lock:
            row = self._conn.execute("SELECT engine FROM recordings WHERE id = ?", (rec_id,)).fetchone()
            earlier = row["engine"] if row else None
            stand_in = primary is not None and (
                engine != primary or (earlier is not None and earlier != primary)
            )
            if stand_in and earlier is not None and earlier != primary:
                engine = earlier
            self._conn.execute(
                "UPDATE recordings SET status = ?, progress = 100, done_at = ?, engine = ?,"
                " redo = ? WHERE id = ?",
                (STATUS_DONE, now, engine, 0 if stand_in else None, rec_id),
            )
            self._after_transcript(rec_id, now)
            self._conn.commit()

    def _after_transcript(self, rec_id: int, now: str) -> None:
        """A transcript is complete (first time or again). Caller holds the lock."""
        marked = self._conn.execute(
            "SELECT 1 FROM segments WHERE recording_id = ? AND (text LIKE '[me]%'"
            " OR text LIKE '[them]%' OR text LIKE '%' || char(10) || '[%') LIMIT 1",
            (rec_id,),
        ).fetchone()
        self._conn.execute(
            "UPDATE recordings SET speakers = ?, embedded_at = NULL WHERE id = ?",
            (1 if marked else None, rec_id),
        )
        if marked:
            self._guess_direction(rec_id)
        if not self._put_away_if_empty(rec_id, now):
            self._apply_rule(rec_id, now)

    def _guess_direction(self, rec_id: int) -> None:
        """Caller holds the lock and commits. Never touches what the owner or the
        refine step decided."""
        rows = self._conn.execute(
            "SELECT text FROM segments WHERE recording_id = ? AND text != '' ORDER BY idx LIMIT 8", (rec_id,)
        ).fetchall()
        guess = guess_direction([row["text"] for row in rows])
        if guess:
            self._conn.execute(
                "UPDATE recordings SET direction = ?, direction_by = 'guess' WHERE id = ? AND kind = 'call'"
                " AND (direction_by IS NULL OR direction_by = 'guess')",
                (guess, rec_id),
            )

    def _put_away_if_empty(self, rec_id: int, now: str) -> bool:
        """Caller holds the lock and commits."""
        chars, failed = self._conn.execute(
            "SELECT COALESCE(SUM(LENGTH(text_nospace)), 0), COALESCE(SUM(failed > 0), 0)"
            " FROM segments WHERE recording_id = ?",
            (rec_id,),
        ).fetchone()
        if chars >= EMPTY_CHARS or failed:
            return False
        cur = self._conn.execute(
            "UPDATE recordings SET importance = 1, importance_by = 'auto', importance_parts = NULL,"
            " category = CASE WHEN category_by = 'user' THEN category ELSE 'empty' END,"
            " subcategory = CASE WHEN category_by = 'user' THEN subcategory ELSE NULL END,"
            " refined_at = COALESCE(refined_at, ?),"
            " archived = CASE WHEN starred = 1 OR archived = 0 THEN archived ELSE 1 END"
            " WHERE id = ? AND importance_by IS NOT 'user'",
            (now, rec_id),
        )
        return cur.rowcount > 0

    def sweep_empty(self) -> int:
        """Put away the recordings that were transcribed before v0.7.0 and had
        nothing said in them. Only ones nobody refined or scored yet."""
        now = datetime.now().isoformat(timespec="seconds")
        with self._lock:
            ids = [
                row["id"]
                for row in self._conn.execute(
                    "SELECT id FROM recordings WHERE status = ? AND refined_at IS NULL"
                    " AND importance IS NULL",
                    (STATUS_DONE,),
                )
            ]
            count = sum(self._put_away_if_empty(rec_id, now) for rec_id in ids)
            self._conn.commit()
        return count

    def fail(self, rec_id: int, error: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE recordings SET status = ?, error = ? WHERE id = ?",
                (STATUS_ERROR, error[:500], rec_id),
            )
            self._conn.commit()

    # ---- transcribing again with a better engine ---------------------

    def mark_redo(self, engine: str, go: bool, speakers: bool = False) -> int:
        """Finished recordings whose transcript another engine wrote. With go they
        are queued to be transcribed again; otherwise only counted.

        speakers also takes the ones this engine wrote before it could tell the
        voices apart (recordings in which nothing was said are left out).
        """
        where = (
            " WHERE status = ? AND redo IS NULL AND (engine IS NOT ?"
            "  OR (? AND speakers IS NOT 1 AND importance_by IS NOT 'auto'))"
            " AND audio_deleted_at IS NULL AND plan IS NOT NULL"
        )
        args = (STATUS_DONE, engine, 1 if speakers else 0)
        with self._lock:
            if not go:
                return int(
                    self._conn.execute("SELECT COUNT(*) FROM recordings" + where, args).fetchone()[0]
                )
            cur = self._conn.execute("UPDATE recordings SET redo = 0" + where, args)
            self._conn.commit()
            return cur.rowcount

    def redo_segment(self, rec_id: int, idx: int, start: float, end: float, text: str) -> bool:
        """Replace one piece with what the new engine heard. An empty answer never
        wipes out words the old engine did hear: that piece keeps its old text."""
        if not squash(text):
            with self._lock:
                row = self._conn.execute(
                    "SELECT text_nospace FROM segments WHERE recording_id = ? AND idx = ?",
                    (rec_id, idx),
                ).fetchone()
            if row is not None and len(row["text_nospace"] or "") >= EMPTY_CHARS:
                return False
        self.save_segment(rec_id, idx, start, end, text, None)
        return True

    def requeue_found(self, paths: list[str]) -> int:
        """Recordings that failed because their file was missing and whose file is
        there again (the storage was off for a while) are queued again."""
        found = set(paths)
        with self._lock:
            ids = [
                row["id"]
                for row in self._conn.execute(
                    "SELECT id, path FROM recordings WHERE status = ? AND error = ?",
                    (STATUS_ERROR, MISSING_ERROR),
                )
                if row["path"] in found
            ]
            for rec_id in ids:
                self._conn.execute(
                    "UPDATE recordings SET status = ?, error = NULL WHERE id = ?",
                    (STATUS_PENDING, rec_id),
                )
            self._conn.commit()
        return len(ids)

    def failed_sizes(self) -> dict[str, int]:
        """path -> size at registration, for every recording that failed."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT path, size FROM recordings WHERE status = ? AND audio_deleted_at IS NULL",
                (STATUS_ERROR,),
            ).fetchall()
        return {row["path"]: row["size"] for row in rows}

    def requeue_changed(self, now_sizes: dict[str, int]) -> int:
        """Failed recordings whose file is no longer the one that failed are read
        again from the start. Phones upload a call while it is still being
        recorded, and that first part cannot be decoded."""
        count = 0
        with self._lock:
            for path, size in now_sizes.items():
                row = self._conn.execute(
                    "SELECT id FROM recordings WHERE path = ? AND status = ? AND size != ?"
                    " AND audio_deleted_at IS NULL",
                    (path, STATUS_ERROR, size),
                ).fetchone()
                if row is None:
                    continue
                self._conn.execute("DELETE FROM segments WHERE recording_id = ?", (row["id"],))
                self._conn.execute(
                    "UPDATE recordings SET status = ?, size = ?, error = NULL, plan = NULL,"
                    " duration = NULL, progress = 0 WHERE id = ?",
                    (STATUS_PENDING, size, row["id"]),
                )
                count += 1
            self._conn.commit()
        return count

    def next_redo(self) -> dict[str, Any] | None:
        """The newest recording waiting to be transcribed again."""
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM recordings WHERE status = ? AND redo IS NOT NULL"
                " AND audio_deleted_at IS NULL AND plan IS NOT NULL"
                " ORDER BY started_at DESC, id DESC LIMIT 1",
                (STATUS_DONE,),
            ).fetchone()
        return dict(row) if row else None

    def set_redo(self, rec_id: int, idx: int | None) -> None:
        with self._lock:
            self._conn.execute("UPDATE recordings SET redo = ? WHERE id = ?", (idx, rec_id))
            self._conn.commit()

    def finish_redo(self, rec_id: int, engine: str) -> None:
        """Every piece was transcribed again. The title, summary and to-dos were
        written for the old text, so the refine step gets the recording back.
        What the owner set (star, memo, importance, edited lines) stays."""
        now = datetime.now().isoformat(timespec="seconds")
        with self._lock:
            self._conn.execute(
                "UPDATE recordings SET redo = NULL, engine = ?, title = NULL, summary = NULL,"
                " todos = NULL, refined_at = NULL, refine_passes = NULL WHERE id = ?",
                (engine, rec_id),
            )
            # What was sent for the old text is not sent again in other words.
            row = self._conn.execute("SELECT sent FROM recordings WHERE id = ?", (rec_id,)).fetchone()
            sent = json.loads(row["sent"]) if row and row["sent"] else {}
            if sent.get("todos") or sent.get("events"):
                sent["closed"] = True
                self._conn.execute(
                    "UPDATE recordings SET sent = ? WHERE id = ?",
                    (json.dumps(sent, ensure_ascii=False), rec_id),
                )
            # 'Nothing was said' was judged from the old text: judge again.
            self._conn.execute(
                "UPDATE recordings SET importance = NULL, importance_by = NULL, category = NULL,"
                " subcategory = NULL, archived = CASE WHEN archived = 1 THEN NULL ELSE archived END"
                " WHERE id = ? AND importance_by = 'auto'",
                (rec_id,),
            )
            self._after_transcript(rec_id, now)
            self._conn.commit()

    def reset(self, rec_id: int) -> bool:
        """Throw away the transcript and queue the recording again. Not when the
        audio file was deleted: nothing could be transcribed and the text would be lost."""
        with self._lock:
            keep = self._conn.execute(
                "SELECT 1 FROM recordings WHERE id = ? AND audio_deleted_at IS NOT NULL", (rec_id,)
            ).fetchone()
            if keep:
                return False
            self._conn.execute("DELETE FROM segments WHERE recording_id = ?", (rec_id,))
            cur = self._conn.execute(
                "UPDATE recordings SET status = ?, progress = 0, plan = NULL,"
                " error = NULL, done_at = NULL, title = NULL, refined_at = NULL,"
                " refine_passes = NULL, summary = NULL, todos = NULL, engine = NULL, redo = NULL"
                " WHERE id = ?",
                (STATUS_PENDING, rec_id),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def retry_errors(self) -> int:
        """Queue failed recordings again and give failed pieces new tries.

        Returns how many recordings and pieces were put back.
        """
        with self._lock:
            cur = self._conn.execute(
                "UPDATE recordings SET status = ?, error = NULL WHERE status = ?",
                (STATUS_PENDING, STATUS_ERROR),
            )
            pieces = self._conn.execute(
                "UPDATE segments SET failed = 1 WHERE failed >= ?", (MAX_SEGMENT_TRIES,)
            )
            self._conn.commit()
            return cur.rowcount + pieces.rowcount

    # ---- read side (sensors, panel) ----------------------------------

    def stats(self) -> dict[str, Any]:
        with self._lock:
            counts = {
                row["status"]: row["n"]
                for row in self._conn.execute(
                    "SELECT status, COUNT(*) AS n FROM recordings GROUP BY status"
                )
            }
            current = self._conn.execute(
                "SELECT id, name, kind, who, started_at, duration, progress"
                " FROM recordings WHERE status = ? ORDER BY started_at DESC, id DESC LIMIT 1",
                (STATUS_PROCESSING,),
            ).fetchone()
            refined = self._conn.execute(
                "SELECT COUNT(*) FROM recordings WHERE refined_at IS NOT NULL"
            ).fetchone()[0]
            failed = self._conn.execute(
                "SELECT COUNT(*) FROM segments WHERE failed > 0"
            ).fetchone()[0]
            archived, deleted = self._conn.execute(
                "SELECT COALESCE(SUM(archived = 1), 0), COALESCE(SUM(audio_deleted_at IS NOT NULL), 0)"
                " FROM recordings"
            ).fetchone()
            redo = self._conn.execute(
                "SELECT COUNT(*) FROM recordings WHERE status = ? AND redo IS NOT NULL",
                (STATUS_DONE,),
            ).fetchone()[0]
            speakers, embedded = self._conn.execute(
                "SELECT COALESCE(SUM(speakers = 1), 0), COALESCE(SUM(embedded_at IS NOT NULL), 0)"
                " FROM recordings WHERE status = ?",
                (STATUS_DONE,),
            ).fetchone()
            last = self._conn.execute(
                "SELECT id, name, kind, who, started_at, duration, done_at"
                " FROM recordings WHERE status = ? ORDER BY done_at DESC LIMIT 1",
                (STATUS_DONE,),
            ).fetchone()
        return {
            "pending": counts.get(STATUS_PENDING, 0) + counts.get(STATUS_PROCESSING, 0),
            "done": counts.get(STATUS_DONE, 0),
            "error": counts.get(STATUS_ERROR, 0),
            "refined": int(refined),
            "failed_segments": int(failed),
            "archived": int(archived),
            "audio_deleted": int(deleted),
            "redo": int(redo),
            "speakers": int(speakers),
            "embedded": int(embedded),
            "last_backup": self.last_backup(),
            "current": dict(current) if current else None,
            "last": dict(last) if last else None,
        }

    def list_recordings(
        self,
        kind: str | None = None,
        limit: int = 200,
        offset: int = 0,
        date_from: date | None = None,
        date_to: date | None = None,
        name: str | None = None,
        who: str | None = None,
        starred: bool = False,
        archived: bool = False,
        min_importance: int | None = None,
        category: str | None = None,
        direction: str | None = None,
    ) -> list[dict[str, Any]]:
        """Newest first. Filters: kind, date range, one person, starred, and a word in
        the file name / person / title / summary / memo. Recordings that were put
        away are left out unless archived is set; then only those are listed."""
        where, args = _filters(kind, date_from, date_to, "", who, starred, archived, min_importance, category, direction)
        if name and name.strip():
            like = f"%{_like_escape(name.strip())}%"
            columns = ("name", "who", "title", "summary", "note")
            where.append("(" + " OR ".join(f"{c} LIKE ? ESCAPE '\\'" for c in columns) + ")")
            args += [like] * len(columns)
        sql = (
            "SELECT id, name, kind, who, started_at, duration, status, progress, error,"
            " title, refined_at, starred, note, importance, importance_by, category, archived,"
            " audio_deleted_at, subcategory, direction, direction_by FROM recordings"
        )
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY started_at DESC, id DESC LIMIT ? OFFSET ?"
        args += [limit, offset]
        with self._lock:
            return [dict(r) for r in self._conn.execute(sql, args)]

    def get_recording(self, rec_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT id, path, name, kind, who, started_at, duration, status, progress,"
                " title, refined_at, refine_passes, summary, todos, starred, note,"
                " importance, importance_by, importance_parts, category, category_by, archived,"
                " audio_deleted_at, size, speakers, events, archived_at, subcategory, direction, direction_by"
                " FROM recordings WHERE id = ?",
                (rec_id,),
            ).fetchone()
            if row is None:
                return None
            rule = self._rule(row["who"])
        rec = dict(row)
        rec["todos"] = json.loads(rec["todos"]) if rec["todos"] else []
        rec["events"] = json.loads(rec["events"]) if rec["events"] else []
        rec["rule"] = rule["rule"] if rule and rule["rule"] in RULES else None
        rec["rule_by"] = rule["by"] if rec["rule"] else None
        return rec

    def set_mark(
        self,
        rec_id: int,
        starred: bool | None = None,
        note: str | None = None,
        importance: int | None = None,
        archived: bool | None = None,
        category: str | None = None,
        direction: str | None = None,
    ) -> bool:
        """Star a recording, store the owner's memo, set how much it matters (1-100, 0
        clears), pick its category or a finer kind of it ('' clears), say who called
        ('' = unknown) and/or put it away or take it back out. None leaves a value
        as it is.

        What the owner decides here is never changed by the refine step.
        """
        sets, args = [], []
        if starred is not None:
            sets.append("starred = ?")
            args.append(1 if starred else None)
        if importance is not None:
            sets.append("importance = ?, importance_by = ?, importance_parts = NULL")
            args += [max(1, min(MAX_IMPORTANCE, importance)), "user"] if importance else [None, None]
        if category is not None and (not category or category in CATEGORY_FILTERS):
            top, sub = _split_category(category)
            sets.append("category = ?, subcategory = ?, category_by = ?")
            args += [top, sub, "user"] if category else [None, None, None]
        if direction is not None and (not direction or direction in DIRECTIONS):
            sets.append("direction = ?, direction_by = 'user'")
            args.append(direction or None)
        if archived is not None:
            sets.append("archived = ?")
            args.append(1 if archived else 0)
        if note is not None:
            sets.append("note = ?")
            args.append(note.strip()[:MAX_NOTE] or None)
        with self._lock:
            if not sets:
                return bool(
                    self._conn.execute("SELECT 1 FROM recordings WHERE id = ?", (rec_id,)).fetchone()
                )
            cur = self._conn.execute(
                f"UPDATE recordings SET {', '.join(sets)} WHERE id = ?", (*args, rec_id)
            )
            self._conn.commit()
            return cur.rowcount > 0

    def people(self) -> list[dict[str, Any]]:
        """Everyone with a name in a file name: how often, how long, when last."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT r.who, COUNT(*) AS count, MAX(r.started_at) AS last_at,"
                " COALESCE(SUM(r.duration), 0) AS total_s,"
                " (SELECT rule FROM rules x WHERE x.who = r.who AND x.rule != 'none') AS rule"
                " FROM recordings r WHERE r.who IS NOT NULL AND r.who != ''"
                " GROUP BY r.who ORDER BY count DESC, last_at DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    def person(self, who: str) -> dict[str, Any] | None:
        """One page about one person: how often and when, what the calls were
        about, what is still to do, and the rule for their recordings."""
        with self._lock:
            head = self._conn.execute(
                "SELECT COUNT(*) AS count, MIN(started_at) AS first_at, MAX(started_at) AS last_at,"
                " COALESCE(SUM(duration), 0) AS total_s, MAX(importance) AS top_importance,"
                " COALESCE(SUM(archived = 1), 0) AS archived"
                " FROM recordings WHERE who = ?",
                (who,),
            ).fetchone()
            if not head["count"]:
                return None
            recent = self._conn.execute(
                "SELECT id, started_at, duration, title, summary, importance, category, todos"
                " FROM recordings WHERE who = ? AND archived IS NOT 1 AND title IS NOT NULL"
                " ORDER BY started_at DESC LIMIT 10",
                (who,),
            ).fetchall()
            cats = self._conn.execute(
                "SELECT category, COUNT(*) AS n FROM recordings WHERE who = ? AND category IS NOT NULL"
                " GROUP BY category ORDER BY n DESC LIMIT 4",
                (who,),
            ).fetchall()
            digest = self._conn.execute(
                "SELECT digest, updated_at FROM people WHERE who = ?", (who,)
            ).fetchone()
            rule = self._rule(who)
        todos = [
            {"recording_id": r["id"], "started_at": r["started_at"], "todo": item}
            for r in recent
            for item in (json.loads(r["todos"]) if r["todos"] else [])
        ][:12]
        return {
            "who": who,
            **dict(head),
            "categories": [dict(c) for c in cats],
            "recent": [
                {k: r[k] for k in ("id", "started_at", "duration", "title", "summary", "importance", "category")}
                for r in recent[:5]
            ],
            "todos": todos,
            "digest": digest["digest"] if digest else None,
            "digest_at": digest["updated_at"] if digest else None,
            "rule": rule["rule"] if rule and rule["rule"] in RULES else None,
            "rule_by": rule["by"] if rule and rule["rule"] in RULES else None,
        }

    def people_queue(self, limit: int = 5, min_calls: int = 2) -> list[dict[str, Any]]:
        """People whose page needs writing: several refined calls and nothing
        written yet, or a call refined since. With what the calls were about."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT r.who, COUNT(*) AS n FROM recordings r LEFT JOIN people p ON p.who = r.who"
                " WHERE r.who IS NOT NULL AND r.who != '' AND r.title IS NOT NULL"
                " AND r.archived IS NOT 1 GROUP BY r.who"
                " HAVING n >= ? AND (MAX(p.updated_at) IS NULL OR MAX(r.refined_at) > MAX(p.updated_at))"
                " ORDER BY MAX(r.started_at) DESC LIMIT ?",
                (min_calls, limit),
            ).fetchall()
            out = []
            for row in rows:
                calls = self._conn.execute(
                    "SELECT started_at, duration, title, summary, todos, importance, category"
                    " FROM recordings WHERE who = ? AND title IS NOT NULL AND archived IS NOT 1"
                    " ORDER BY started_at DESC LIMIT 15",
                    (row["who"],),
                ).fetchall()
                out.append(
                    {
                        "who": row["who"],
                        "calls": [
                            {**dict(c), "todos": json.loads(c["todos"]) if c["todos"] else []}
                            for c in calls
                        ],
                    }
                )
        return out

    def set_person_digest(self, who: str, digest: str) -> bool:
        digest = digest.strip()[:MAX_DIGEST]
        with self._lock:
            if not self._conn.execute("SELECT 1 FROM recordings WHERE who = ? LIMIT 1", (who,)).fetchone():
                return False
            self._conn.execute(
                "INSERT INTO people (who, digest, updated_at) VALUES (?, ?, ?)"
                " ON CONFLICT(who) DO UPDATE SET digest = excluded.digest, updated_at = excluded.updated_at",
                (who, digest or None, datetime.now().isoformat(timespec="seconds")),
            )
            self._conn.commit()
        return True

    # ---- rules per person or number ----------------------------------------

    def _rule(self, who: str | None) -> sqlite3.Row | None:
        """Caller holds the lock."""
        if not who:
            return None
        return self._conn.execute("SELECT rule, by FROM rules WHERE who = ?", (who,)).fetchone()

    def rules(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                dict(r)
                for r in self._conn.execute(
                    "SELECT x.who, x.rule, x.by, x.at,"
                    " (SELECT COUNT(*) FROM recordings r WHERE r.who = x.who) AS count"
                    " FROM rules x WHERE x.rule != 'none' ORDER BY x.at DESC"
                )
            ]

    def set_rule(self, who: str, rule: str | None) -> int:
        """The owner's rule for everything from one person or number: 'archive'
        (put away at once), 'important' (never put away, at least IMPORTANT_FLOOR)
        or None (no rule, and none is made automatically again).
        Returns how many existing recordings changed."""
        now = datetime.now().isoformat(timespec="seconds")
        with self._lock:
            self._conn.execute(
                "INSERT INTO rules (who, rule, by, at) VALUES (?, ?, 'user', ?)"
                " ON CONFLICT(who) DO UPDATE SET rule = excluded.rule, by = 'user', at = excluded.at",
                (who, rule if rule in RULES else "none", now),
            )
            if rule != "archive":
                # What an 'archive' rule put away comes back and gets its title after all.
                self._conn.execute(
                    "UPDATE recordings SET importance = NULL, importance_by = NULL, archived = NULL,"
                    " category = CASE WHEN title IS NULL THEN NULL ELSE category END,"
                    " refined_at = CASE WHEN title IS NULL THEN NULL ELSE refined_at END"
                    " WHERE who = ? AND importance_by = 'rule'",
                    (who,),
                )
            changed = self._apply_rule_to_all(who, now)
            self._conn.commit()
        return changed

    def _apply_rule_to_all(self, who: str, now: str) -> int:
        """Caller holds the lock and commits."""
        rule = self._rule(who)
        if rule is None or rule["rule"] not in RULES:
            return 0
        if rule["rule"] == "archive":
            ids = [
                r["id"]
                for r in self._conn.execute(
                    "SELECT id FROM recordings WHERE who = ? AND status = ? AND archived IS NULL"
                    " AND starred IS NOT 1 AND importance_by IS NOT 'user'",
                    (who, STATUS_DONE),
                )
            ]
            for rec_id in ids:
                self._apply_rule(rec_id, now)
            return len(ids)
        cur = self._conn.execute(
            "UPDATE recordings SET importance = MAX(COALESCE(importance, 0), ?),"
            " archived = CASE WHEN archived = 1 THEN NULL ELSE archived END"
            " WHERE who = ? AND importance_by IN ('claude', 'rule')"
            " AND (importance < ? OR archived = 1)",
            (IMPORTANT_FLOOR, who, IMPORTANT_FLOOR),
        )
        return cur.rowcount

    def _apply_rule(self, rec_id: int, now: str) -> bool:
        """Put a finished recording away when its number has an 'archive' rule.
        It needs no title then. Caller holds the lock and commits."""
        row = self._conn.execute("SELECT who FROM recordings WHERE id = ?", (rec_id,)).fetchone()
        rule = self._rule(row["who"]) if row else None
        if rule is None or rule["rule"] != "archive":
            return False
        cur = self._conn.execute(
            "UPDATE recordings SET importance = 5, importance_by = 'rule', importance_parts = NULL,"
            " category = CASE WHEN category IS NOT NULL OR ? = 'user' THEN category ELSE 'spam' END,"
            " refined_at = COALESCE(refined_at, ?),"
            " archived = CASE WHEN starred = 1 OR archived = 0 THEN archived ELSE 1 END"
            " WHERE id = ? AND importance_by IS NOT 'user'",
            (rule["by"], now, rec_id),
        )
        return cur.rowcount > 0

    def _auto_rule(self, rec_id: int) -> None:
        """A number judged advert or spam AUTO_RULE_AFTER times gets an 'archive'
        rule. Only numbers: a saved contact is never ruled out automatically.
        Caller holds the lock and commits."""
        row = self._conn.execute(
            "SELECT who, category FROM recordings WHERE id = ?", (rec_id,)
        ).fetchone()
        if not row or row["category"] not in ("ad", "spam") or not row["who"]:
            return
        if not _NUMBER_LIKE.fullmatch(row["who"]) or self._rule(row["who"]) is not None:
            return
        count = self._conn.execute(
            "SELECT COUNT(*) FROM recordings WHERE who = ? AND category IN ('ad', 'spam')",
            (row["who"],),
        ).fetchone()[0]
        if count >= AUTO_RULE_AFTER:
            now = datetime.now().isoformat(timespec="seconds")
            self._conn.execute(
                "INSERT INTO rules (who, rule, by, at) VALUES (?, 'archive', 'auto', ?)",
                (row["who"], now),
            )
            self._apply_rule_to_all(row["who"], now)

    def transcript(self, rec_id: int) -> list[dict[str, Any]]:
        with self._lock:
            return [
                dict(r)
                for r in self._conn.execute(
                    "SELECT idx, start_s, end_s, text, text_fixed, failed, fixed_by FROM segments"
                    " WHERE recording_id = ? ORDER BY idx",
                    (rec_id,),
                )
            ]

    def search(
        self,
        keyword: str,
        limit: int = 100,
        kind: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        who: str | None = None,
        starred: bool = False,
        archived: bool = False,
        min_importance: int | None = None,
        category: str | None = None,
        direction: str | None = None,
    ) -> list[dict[str, Any]]:
        """Segments whose raw or corrected text contains keyword, ignoring spaces. Newest first.

        Several words: the recording must contain every word (anywhere in it), and
        the lines that contain any of them are returned.
        """
        needle = squash(keyword)
        if not needle:
            return []
        match = "({0}text_nospace LIKE ? ESCAPE '\\' OR {0}fixed_nospace LIKE ? ESCAPE '\\')"
        terms = search_terms(keyword)
        where, args = _filters(kind, date_from, date_to, "r.", who, starred, archived, min_importance, category, direction)
        if len(terms) <= 1:
            like = f"%{_like_escape(needle)}%"
            where.insert(0, match.format("s."))
            args = [like, like] + args
        else:
            likes = [f"%{_like_escape(t)}%" for t in terms]
            phrase = f"%{_like_escape(needle)}%"
            first = "(" + " OR ".join(match.format("s.") for _ in [phrase, *likes]) + ")"
            first_args = [v for like in [phrase, *likes] for v in (like, like)]
            for like in likes:
                where.append(
                    "EXISTS (SELECT 1 FROM segments x WHERE x.recording_id = s.recording_id"
                    " AND " + match.format("x.") + ")"
                )
                args += [like, like]
            where.insert(0, first)
            args = first_args + args
        with self._lock:
            rows = self._conn.execute(
                "SELECT s.recording_id, s.idx, s.start_s, s.end_s,"
                " COALESCE(NULLIF(s.text_fixed, ''), s.text) AS text, s.text AS raw_text,"
                " r.name, r.kind, r.who, r.started_at, r.duration, r.title, r.starred,"
                " r.importance, r.category, r.subcategory, r.direction,"
                " (SELECT COALESCE(NULLIF(p.text_fixed, ''), p.text) FROM segments p"
                "   WHERE p.recording_id = s.recording_id AND p.idx = s.idx - 1) AS prev_text,"
                " (SELECT COALESCE(NULLIF(n.text_fixed, ''), n.text) FROM segments n"
                "   WHERE n.recording_id = s.recording_id AND n.idx = s.idx + 1) AS next_text"
                " FROM segments s JOIN recordings r ON r.id = s.recording_id"
                " WHERE " + " AND ".join(where) +
                " ORDER BY r.started_at DESC, s.idx ASC LIMIT ?",
                [*args, limit],
            ).fetchall()
        return [dict(r) for r in rows]

    # ---- refine step (title + corrected text, written by an outside helper) ----

    def refine_queue(self, limit: int = 20, unscored: bool = False) -> dict[str, Any]:
        """Transcribed recordings without a title yet, newest first, with their size
        in characters. unscored lists instead the ones that have a title but no
        importance (refined before importance existed), with title and summary:
        enough to score them without reading the transcript again."""
        if unscored:
            cond = "status = ? AND refined_at IS NOT NULL AND importance IS NULL"
            with self._lock:
                rows = self._conn.execute(
                    "SELECT id, kind, who, started_at, duration, title, summary FROM recordings"
                    f" WHERE {cond} ORDER BY started_at DESC, id DESC LIMIT ?",
                    (STATUS_DONE, limit),
                ).fetchall()
                left = self._conn.execute(
                    f"SELECT COUNT(*) FROM recordings WHERE {cond}", (STATUS_DONE,)
                ).fetchone()[0]
            return {"recordings": [dict(r) for r in rows], "remaining": int(left)}
        # A recent recording that the stand-in engine transcribed while the chosen
        # engine was off is refined too: its title, to-dos and notice must not wait
        # for days. It is refined once more after it was transcribed again.
        recent = (datetime.now() - timedelta(days=STAND_IN_DAYS)).isoformat(timespec="seconds")
        with self._lock:
            rows = self._conn.execute(
                "SELECT r.id, r.name, r.kind, r.who, r.started_at, r.duration,"
                " (SELECT COUNT(*) FROM segments s WHERE s.recording_id = r.id) AS segments,"
                " (SELECT COALESCE(SUM(LENGTH(s.text)), 0) FROM segments s"
                "   WHERE s.recording_id = r.id) AS chars"
                " FROM recordings r WHERE r.status = ? AND r.refined_at IS NULL"
                " AND (r.redo IS NULL OR (r.redo = 0 AND r.started_at >= ?))"
                " ORDER BY r.started_at DESC, r.id DESC LIMIT ?",
                (STATUS_DONE, recent, limit),
            ).fetchall()
            left = self._conn.execute(
                "SELECT COUNT(*) FROM recordings WHERE status = ? AND refined_at IS NULL"
                " AND (redo IS NULL OR (redo = 0 AND started_at >= ?))",
                (STATUS_DONE, recent),
            ).fetchone()[0]
        return {"recordings": [dict(r) for r in rows], "remaining": int(left)}

    def set_refined(
        self,
        rec_id: int,
        title: str,
        fixes: list[tuple[int, str | None]],
        passes: int | None = None,
        summary: str | None = None,
        todos: list[str] | None = None,
        importance: int | None = None,
        category: str | None = None,
        parts: dict[str, int] | None = None,
        events: list[dict[str, Any]] | None = None,
        subcategory: str | None = None,
        direction: str | None = None,
    ) -> int | None:
        """Store the title and corrected segment texts. Raw text is never changed.

        importance (1-100) says how much the recording is worth keeping; with parts
        it is their sum. AUTO_ARCHIVE_AT or lower puts the recording away, unless the owner starred it, set the importance
        himself or took it back out before.

        A fix equal to the raw text (or empty) clears the correction. A fix of None hides
        the line (Whisper sometimes invents a sentence during silence); it is stored as ''.
        Returns how many segments now carry a correction, or None for an unknown recording.
        """
        title = " ".join(title.split())[:MAX_TITLE]
        with self._lock:
            if not self._conn.execute("SELECT 1 FROM recordings WHERE id = ?", (rec_id,)).fetchone():
                return None
            raw = {
                row["idx"]: row["text"]
                for row in self._conn.execute(
                    "SELECT idx, text FROM segments WHERE recording_id = ?"
                    " AND (fixed_by IS NULL OR fixed_by != 'user')",  # the owner's edits stay
                    (rec_id,),
                )
            }
            for idx, text in fixes:
                if idx not in raw:
                    continue
                by: str | None = "claude"
                if text is None:
                    fixed: str | None = ""  # hidden line
                else:
                    text = speaker_lines(text.strip())
                    fixed = None if not text or text == raw[idx].strip() else text
                    if fixed is None:  # correction withdrawn: the word list applies again
                        fixed = self._gloss(raw[idx])
                        by = "glossary" if fixed else None
                self._conn.execute(
                    "UPDATE segments SET text_fixed = ?, fixed_nospace = ?, fixed_by = ?"
                    " WHERE recording_id = ? AND idx = ?",
                    (fixed, squash(fixed) if fixed else None, by, rec_id, idx),
                )
            summary = (summary or "").strip()[:MAX_SUMMARY] or None
            items = [" ".join(t.split())[:MAX_TODO] for t in (todos or [])]
            items = list(dict.fromkeys(t for t in items if t))[:MAX_TODOS]
            dated = clean_events(events)
            self._conn.execute(
                "UPDATE recordings SET title = ?, refined_at = ?, refine_passes = ?,"
                " summary = ?, todos = ?, events = ? WHERE id = ?",
                (
                    title or None,
                    datetime.now().isoformat(timespec="seconds"),
                    passes,
                    summary,
                    json.dumps(items, ensure_ascii=False) if items else None,
                    json.dumps(dated, ensure_ascii=False) if dated else None,
                    rec_id,
                ),
            )
            self._score(rec_id, importance, category, parts, subcategory)
            self._direct(rec_id, direction)
            count = self._conn.execute(
                "SELECT COUNT(*) FROM segments WHERE recording_id = ? AND text_fixed IS NOT NULL",
                (rec_id,),
            ).fetchone()[0]
            self._conn.commit()
        return int(count)

    def _score(
        self,
        rec_id: int,
        importance: int | None,
        category: str | None,
        parts: dict[str, int] | None = None,
        subcategory: str | None = None,
    ) -> None:
        """Caller holds the lock and commits."""
        if subcategory in SUBCATEGORIES:  # the finer kind decides the category
            category = subcategory.split(".", 1)[0]
        if category in CATEGORIES:
            # Without a finer kind, one that belongs to this category is kept.
            self._conn.execute(
                "UPDATE recordings SET category = ?, category_by = 'claude', subcategory = CASE"
                " WHEN ? IS NOT NULL THEN ? WHEN subcategory LIKE ? THEN subcategory ELSE NULL END"
                " WHERE id = ? AND category_by IS NOT 'user'",
                (category, subcategory, subcategory, category + ".%", rec_id),
            )
        clean = {
            key: max(0, min(top, int(parts[key])))
            for key, top in IMPORTANCE_PARTS.items()
            if parts and key in parts
        }
        if clean:
            importance = sum(clean.values())
        self._auto_rule(rec_id)
        if importance is None:
            return
        importance = max(1, min(MAX_IMPORTANCE, int(importance)))
        who = self._conn.execute("SELECT who FROM recordings WHERE id = ?", (rec_id,)).fetchone()
        rule = self._rule(who["who"]) if who else None
        if rule is not None and rule["rule"] == "important":
            importance = max(importance, IMPORTANT_FLOOR)
        self._conn.execute(
            "UPDATE recordings SET importance = ?, importance_by = 'claude', importance_parts = ?"
            " WHERE id = ? AND importance_by IS NOT 'user'",
            (importance, json.dumps(clean) if clean else None, rec_id),
        )
        self._conn.execute(
            "UPDATE recordings SET archived = 1 WHERE id = ? AND importance <= ?"
            " AND importance_by = 'claude' AND archived IS NULL AND starred IS NOT 1",
            (rec_id, AUTO_ARCHIVE_AT),
        )

    # ---- calendar, notification, emptying the put-away box ------------------

    def _claim(self, rec_id: int, column: str, recent_hours: int, key: Any) -> list[Any]:
        """Items of a recent recording that were not handed out before. They are
        remembered as handed out, also across refining or transcribing again."""
        since = (datetime.now() - timedelta(hours=recent_hours)).isoformat(timespec="seconds")
        with self._lock:
            row = self._conn.execute(
                f"SELECT {column} AS items, sent FROM recordings"
                f" WHERE id = ? AND {column} IS NOT NULL AND started_at >= ?",
                (rec_id, since),
            ).fetchone()
            if row is None:
                return []
            sent = json.loads(row["sent"]) if row["sent"] else {}
            if sent.get("closed"):
                return []
            known = list(sent.get(column) or [])
            fresh = [item for item in json.loads(row["items"]) if key(item) not in known]
            if not fresh:
                return []
            sent[column] = (known + [key(item) for item in fresh])[-200:]
            self._conn.execute(
                "UPDATE recordings SET sent = ? WHERE id = ?",
                (json.dumps(sent, ensure_ascii=False), rec_id),
            )
            self._conn.commit()
        return fresh

    def unclaim(self, rec_id: int, column: str, keys: list[Any]) -> None:
        """These could not be delivered after all: hand them out again next time."""
        if not keys:
            return
        with self._lock:
            row = self._conn.execute("SELECT sent FROM recordings WHERE id = ?", (rec_id,)).fetchone()
            if row is None or not row["sent"]:
                return
            sent = json.loads(row["sent"])
            sent[column] = [k for k in sent.get(column) or [] if k not in keys]
            self._conn.execute(
                "UPDATE recordings SET sent = ? WHERE id = ?",
                (json.dumps(sent, ensure_ascii=False), rec_id),
            )
            self._conn.commit()

    def unclaim_todos(self, rec_id: int, todos: list[str]) -> None:
        self.unclaim(rec_id, "todos", list(todos))

    def unclaim_events(self, rec_id: int, events: list[dict[str, str]]) -> None:
        self.unclaim(rec_id, "events", [_event_key(e) for e in events])

    def unclaim_notice(self, rec_id: int) -> None:
        """No target could be reached: the notice may be tried again."""
        with self._lock:
            self._conn.execute("UPDATE recordings SET notified_at = NULL WHERE id = ?", (rec_id,))
            self._conn.commit()

    def claim_todos(self, rec_id: int, recent_hours: int = 24) -> list[str]:
        """The to-dos of a recent recording that were not put on the list yet."""
        return self._claim(rec_id, "todos", recent_hours, lambda item: item)

    def claim_events(self, rec_id: int, recent_hours: int = 24) -> list[dict[str, str]]:
        """The appointments of a recent recording that were not offered to the
        calendar yet. Dates that are over are left out, so refining old calls
        does not fill the calendar."""
        today = date.today().isoformat()
        fresh = self._claim(rec_id, "events", recent_hours, _event_key)
        return [e for e in fresh if e.get("end", e["start"])[:10] >= today]

    def claim_notice(self, rec_id: int, min_importance: int, recent_hours: int = 24) -> dict[str, Any] | None:
        """A recent recording that matters this much and was not announced yet.
        It is marked as announced."""
        since = (datetime.now() - timedelta(hours=recent_hours)).isoformat(timespec="seconds")
        now = datetime.now().isoformat(timespec="seconds")
        with self._lock:
            row = self._conn.execute(
                "SELECT id, who, kind, started_at, title, todos, importance FROM recordings"
                " WHERE id = ? AND importance >= ? AND notified_at IS NULL AND started_at >= ?"
                " AND archived IS NOT 1 AND title IS NOT NULL",
                (rec_id, min_importance, since),
            ).fetchone()
            if row is None:
                return None
            self._conn.execute("UPDATE recordings SET notified_at = ? WHERE id = ?", (now, rec_id))
            self._conn.commit()
        rec = dict(row)
        rec["todos"] = json.loads(rec["todos"]) if rec["todos"] else []
        return rec

    def recent(self, rec_id: int, hours: int) -> bool:
        """Whether the recording was made within this many hours."""
        since = (datetime.now() - timedelta(hours=hours)).isoformat(timespec="seconds")
        with self._lock:
            return bool(
                self._conn.execute(
                    "SELECT 1 FROM recordings WHERE id = ? AND started_at >= ?", (rec_id, since)
                ).fetchone()
            )

    def purgeable_audio(self, days: int) -> list[dict[str, Any]]:
        """Audio files of recordings put away at least this many days ago.
        Starred ones, ones with the owner's memo and ones the owner scored stay."""
        if days < 1:
            return []
        before = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, path, size FROM recordings WHERE archived = 1"
                " AND audio_deleted_at IS NULL AND starred IS NOT 1 AND note IS NULL"
                " AND importance_by IS NOT 'user'"
                " AND archived_at IS NOT NULL AND archived_at <= ?",
                (before,),
            ).fetchall()
        return [dict(r) for r in rows]

    # ---- meaning search: text chunks and their vectors ----------------------

    def embed_queue(self, model: str, limit: int = 8) -> list[dict[str, Any]]:
        """Finished recordings whose vectors are missing, were made with another
        model, or are older than the title. Newest first, with their text in chunks."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, title, summary FROM recordings WHERE status = ? AND redo IS NULL"
                " AND archived IS NOT 1 AND (embedded_at IS NULL OR embedded_model IS NOT ?"
                "  OR (refined_at IS NOT NULL AND refined_at > embedded_at))"
                " ORDER BY started_at DESC, id DESC LIMIT ?",
                (STATUS_DONE, model, limit),
            ).fetchall()
            out = []
            for row in rows:
                lines = self._conn.execute(
                    "SELECT idx, start_s, COALESCE(NULLIF(text_fixed, ''), text) AS text FROM segments"
                    " WHERE recording_id = ? AND (text_fixed IS NULL OR text_fixed != '') ORDER BY idx",
                    (row["id"],),
                ).fetchall()
                out.append({"id": row["id"], "chunks": text_chunks(row["title"], row["summary"], lines)})
        return out

    def word_candidates(self, words: list[str], limit: int = 40) -> list[dict[str, Any]]:
        """Recordings that contain words of the question, in a line, the title or
        the summary. A rare word counts for more than a common one."""
        found: dict[int, dict[str, float]] = {}
        with self._lock:
            total = self._conn.execute(
                "SELECT COUNT(*) FROM recordings WHERE status = ?", (STATUS_DONE,)
            ).fetchone()[0]
            for word in words[:MAX_MEANING_WORDS]:
                needle = squash(word)
                if len(needle) < 2:
                    continue
                like = f"%{_like_escape(needle)}%"
                ids = {
                    row[0] for row in self._conn.execute(
                        "SELECT DISTINCT recording_id FROM segments WHERE text_nospace LIKE ? ESCAPE '\\'"
                        " OR fixed_nospace LIKE ? ESCAPE '\\' LIMIT 3000",
                        (like, like),
                    )
                }
                ids.update(
                    row[0] for row in self._conn.execute(
                        "SELECT id FROM recordings WHERE REPLACE(COALESCE(title, '') || COALESCE(summary, ''), ' ', '')"
                        " LIKE ? ESCAPE '\\' LIMIT 3000",
                        (like,),
                    )
                )
                weight = math.log((total + 1) / (len(ids) + 1)) + 0.1
                for rec_id in ids:
                    found.setdefault(rec_id, {})[word] = weight
        ranked = sorted(found.items(), key=lambda item: (-sum(item[1].values()), -item[0]))[:limit]
        return [{"recording_id": rec_id, "words": list(hit)} for rec_id, hit in ranked]

    def chunks_for(self, ids: list[int]) -> dict[int, list[dict[str, Any]]]:
        """The text of these recordings in the same chunks the vectors were made from."""
        out: dict[int, list[dict[str, Any]]] = {}
        with self._lock:
            for rec_id in ids:
                row = self._conn.execute(
                    "SELECT title, summary FROM recordings WHERE id = ?", (rec_id,)
                ).fetchone()
                if row is None:
                    continue
                lines = self._conn.execute(
                    "SELECT idx, start_s, COALESCE(NULLIF(text_fixed, ''), text) AS text FROM segments"
                    " WHERE recording_id = ? AND (text_fixed IS NULL OR text_fixed != '') ORDER BY idx",
                    (rec_id,),
                ).fetchall()
                out[rec_id] = text_chunks(row["title"], row["summary"], lines)
        return out

    def mark_embedded(self, rec_id: int, model: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE recordings SET embedded_at = ?, embedded_model = ? WHERE id = ?",
                (datetime.now().isoformat(timespec="seconds"), model, rec_id),
            )
            self._conn.commit()

    def reset_embedded(self) -> None:
        """The vector file is gone or was made with another model: make them again."""
        with self._lock:
            self._conn.execute("UPDATE recordings SET embedded_at = NULL, embedded_model = NULL")
            self._conn.commit()

    def recordings_by_id(
        self,
        ids: list[int],
        kind: str | None = None,
        date_from: date | None = None,
        date_to: date | None = None,
        who: str | None = None,
        starred: bool = False,
        archived: bool = False,
        min_importance: int | None = None,
        category: str | None = None,
        direction: str | None = None,
    ) -> dict[int, dict[str, Any]]:
        """The list rows of these recordings that also pass the panel's filters."""
        if not ids:
            return {}
        where, args = _filters(kind, date_from, date_to, "", who, starred, archived, min_importance, category, direction)
        where.append(f"id IN ({','.join('?' * len(ids))})")
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, name, kind, who, started_at, duration, status, progress, error,"
                " title, summary, refined_at, starred, note, importance, importance_by, category,"
                " archived, audio_deleted_at, subcategory, direction, direction_by"
                " FROM recordings WHERE " + " AND ".join(where),
                [*args, *ids],
            ).fetchall()
        return {r["id"]: dict(r) for r in rows}

    def category_counts(self, archived: bool = False) -> list[dict[str, Any]]:
        """How many recordings each category holds, for the panel's filter."""
        cond = "archived = 1" if archived else "archived IS NOT 1"
        with self._lock:
            rows = self._conn.execute(
                f"SELECT category, COUNT(*) AS n FROM recordings WHERE category IS NOT NULL AND {cond}"
                " GROUP BY category"
            ).fetchall()
            subs = self._conn.execute(
                f"SELECT subcategory, COUNT(*) AS n FROM recordings WHERE subcategory IS NOT NULL AND {cond}"
                " GROUP BY subcategory"
            ).fetchall()
        counts = {row["category"]: row["n"] for row in rows}
        finer = {row["subcategory"]: row["n"] for row in subs}
        return [
            {
                "category": c, "count": counts[c],
                "subs": [{"subcategory": s, "count": finer[s]} for s in SUBCATEGORIES if s in finer and s.startswith(c + ".")],
            }
            for c in CATEGORIES if c in counts
        ]

    def set_importance(
        self,
        rec_id: int,
        importance: int | None,
        category: str | None = None,
        parts: dict[str, int] | None = None,
        subcategory: str | None = None,
        direction: str | None = None,
    ) -> bool:
        """The refine step's verdict on a recording that already has its title."""
        with self._lock:
            if not self._conn.execute("SELECT 1 FROM recordings WHERE id = ?", (rec_id,)).fetchone():
                return False
            self._score(rec_id, importance, category, parts, subcategory)
            self._direct(rec_id, direction)
            self._conn.commit()
        return True

    def _direct(self, rec_id: int, direction: str | None) -> None:
        """The refine step says who called. Caller holds the lock and commits."""
        if direction in DIRECTIONS:
            self._conn.execute(
                "UPDATE recordings SET direction = ?, direction_by = 'claude'"
                " WHERE id = ? AND kind = 'call' AND direction_by IS NOT 'user'",
                (direction, rec_id),
            )

    def classify_queue(self, limit: int = 30) -> list[dict[str, Any]]:
        """Recordings with a title that still lack a finer kind, or calls where the
        refine step has not said who called. Newest first, each with its first lines."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, kind, who, started_at, title, summary, category, subcategory, direction, direction_by"
                " FROM recordings WHERE title IS NOT NULL AND archived IS NOT 1 AND status = ?"
                " AND category IS NOT NULL AND category NOT IN ('empty', 'wrong', 'other')"
                " AND ((subcategory IS NULL AND category_by IS NOT 'user')"
                "  OR (kind = 'call' AND (direction_by IS NULL OR direction_by = 'guess')))"
                " ORDER BY started_at DESC, id DESC LIMIT ?",
                (STATUS_DONE, limit),
            ).fetchall()
            out = []
            for row in rows:
                lines = self._conn.execute(
                    "SELECT COALESCE(NULLIF(text_fixed, ''), text) AS text FROM segments"
                    " WHERE recording_id = ? AND (text_fixed IS NULL OR text_fixed != '') ORDER BY idx LIMIT 6",
                    (row["id"],),
                ).fetchall()
                out.append({**dict(row), "opening": "\n".join(line["text"] for line in lines)[:600]})
        return out

    # ---- audio files the owner does not want to keep ----------------------

    def mark_audio_deleted(self, rec_id: int, purge: bool = False) -> bool:
        """Remember that the audio file is gone. The row stays, so a file that
        shows up again under the same path is not taken for a new recording.

        purge also throws the transcript, summary, to-dos, appointments and memo
        away (the one-line title stays, so the row can still be told apart).
        A recording that waited to be transcribed again no longer waits: its
        audio is gone, and the refine step may have it.
        """
        with self._lock:
            cur = self._conn.execute(
                "UPDATE recordings SET audio_deleted_at = ?, redo = NULL,"
                " archived = CASE WHEN ? THEN 1 ELSE archived END"
                " WHERE id = ?",
                (datetime.now().isoformat(timespec="seconds"), 1 if purge else 0, rec_id),
            )
            if cur.rowcount and purge:
                self._conn.execute("DELETE FROM segments WHERE recording_id = ?", (rec_id,))
                self._conn.execute(
                    "UPDATE recordings SET summary = NULL, todos = NULL, events = NULL, sent = NULL,"
                    " note = NULL, starred = NULL, status = ?, progress = 100, refined_at = COALESCE(refined_at, audio_deleted_at)"
                    " WHERE id = ?",
                    (STATUS_DONE, rec_id),
                )
            self._conn.commit()
            return cur.rowcount > 0

    def archived_audio(self) -> list[dict[str, Any]]:
        """Recordings that were put away and still have their audio file."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, path, size FROM recordings WHERE archived = 1"
                " AND audio_deleted_at IS NULL AND starred IS NOT 1"
            ).fetchall()
        return [dict(r) for r in rows]

    def deleted_paths(self) -> set[str]:
        with self._lock:
            return {
                row["path"]
                for row in self._conn.execute(
                    "SELECT path FROM recordings WHERE audio_deleted_at IS NOT NULL"
                )
            }

    def edit_segment(self, rec_id: int, idx: int, text: str | None) -> dict[str, Any] | None:
        """Store what the owner typed for one line. Raw text is never changed.

        None, an empty text or the raw text itself withdraws the edit (the word
        list applies again). Returns the line's new state, None for an unknown line.
        """
        with self._lock:
            row = self._conn.execute(
                "SELECT text FROM segments WHERE recording_id = ? AND idx = ?", (rec_id, idx)
            ).fetchone()
            if row is None:
                return None
            text = speaker_lines(" ".join((text or "").split())[:MAX_EDIT])
            if text and " ".join(text.split()) != " ".join(row["text"].split()):
                fixed: str | None = text
                by: str | None = "user"
            else:
                fixed = self._gloss(row["text"])
                by = "glossary" if fixed else None
            self._conn.execute(
                "UPDATE segments SET text_fixed = ?, fixed_nospace = ?, fixed_by = ?"
                " WHERE recording_id = ? AND idx = ?",
                (fixed, squash(fixed) if fixed else None, by, rec_id, idx),
            )
            self._conn.commit()
        return {"idx": idx, "text_fixed": fixed, "fixed_by": by}

    def replace_in_recording(self, rec_id: int, find: str, replace: str) -> int:
        """Replace a word in every shown line of one recording, as the owner's edits."""
        find = find.strip()
        replace = " ".join(replace.split())
        if not find or find == replace:
            return 0
        with self._lock:
            rows = self._conn.execute(
                "SELECT idx, text, text_fixed FROM segments WHERE recording_id = ?", (rec_id,)
            ).fetchall()
            changed = 0
            for row in rows:
                if row["text_fixed"] == "":
                    continue  # a hidden line stays hidden
                shown = row["text_fixed"] if row["text_fixed"] is not None else row["text"]
                if find not in shown:
                    continue
                fixed = " ".join(shown.replace(find, replace).split())[:MAX_EDIT]
                if not fixed:
                    continue
                self._conn.execute(
                    "UPDATE segments SET text_fixed = ?, fixed_nospace = ?, fixed_by = 'user'"
                    " WHERE recording_id = ? AND idx = ?",
                    (fixed, squash(fixed), rec_id, row["idx"]),
                )
                changed += 1
            self._conn.commit()
        return changed

    def glossary_suggestions(self, limit: int = 20) -> list[dict[str, Any]]:
        """Word pairs that corrections keep making, as candidates for the word list.

        Looks at lines the owner or the refine step corrected, counts single
        words that were replaced the same way at least twice, and says how many
        uncorrected lines elsewhere still hold the wrong word.
        """
        with self._lock:
            rows = self._conn.execute(
                "SELECT text, text_fixed FROM segments"
                " WHERE fixed_by IN ('user', 'claude') AND text_fixed != ''"
            ).fetchall()
            known = {wrong for wrong, _ in self._glossary}
        pairs: Counter[tuple[str, str]] = Counter()
        for row in rows:
            raw, fixed = row["text"].split(), row["text_fixed"].split()
            matcher = difflib.SequenceMatcher(None, raw, fixed, autojunk=False)
            for tag, i1, i2, j1, j2 in matcher.get_opcodes():
                if tag != "replace" or i2 - i1 != 1 or not 1 <= j2 - j1 <= 2:
                    continue
                wrong, right = raw[i1], " ".join(fixed[j1:j2])
                if len(wrong) < MIN_SUGGESTION_WORD or squash(wrong) == squash(right):
                    continue  # too short, or only the spacing changed
                pairs[(wrong, right)] += 1
        best: dict[str, tuple[str, int]] = {}
        for (wrong, right), count in pairs.most_common():
            if count >= 2 and wrong not in known and wrong not in best:
                best[wrong] = (right, count)
        out: list[dict[str, Any]] = []
        with self._lock:
            for wrong, (right, count) in list(best.items())[:limit]:
                other = self._conn.execute(
                    "SELECT COUNT(*) FROM segments WHERE instr(text, ?) > 0"
                    " AND (fixed_by IS NULL OR fixed_by = 'glossary')",
                    (wrong,),
                ).fetchone()[0]
                out.append({"wrong": wrong, "right": right, "count": count, "other_lines": int(other)})
        return out

    # ---- backup -------------------------------------------------------------

    def last_backup(self) -> str | None:
        """Date (YYYY-MM-DD) of the newest backup copy, if there is one."""
        try:
            names = sorted(f for f in os.listdir(self.backup_dir) if _BACKUP_NAME.fullmatch(f))
        except OSError:
            return None
        if not names:
            return None
        day = names[-1][6:14]
        return f"{day[:4]}-{day[4:6]}-{day[6:]}"

    def backup(self, today: date | None = None) -> str | None:
        """Write today's copy of the database next to it; keep the newest few.

        Titles, corrections, memos and the word list live only in this file.
        Returns the new file's path, or None when today's copy already exists.
        """
        today = today or date.today()
        os.makedirs(self.backup_dir, exist_ok=True)
        path = os.path.join(self.backup_dir, f"notes-{today:%Y%m%d}.db")
        if os.path.exists(path):
            return None
        tmp = path + ".tmp"
        dest = sqlite3.connect(tmp)
        try:
            with self._lock:
                self._conn.backup(dest)
        finally:
            dest.close()
        if not _healthy(tmp):
            os.remove(tmp)
            raise OSError("the backup copy did not pass its check")
        os.replace(tmp, path)
        names = sorted(f for f in os.listdir(self.backup_dir) if _BACKUP_NAME.fullmatch(f))
        for name in names[:-BACKUPS_KEPT]:
            os.remove(os.path.join(self.backup_dir, name))
        return path

    def keep_backup(self, name: str = KEEP_BEFORE_REDO, fresh: bool = True) -> bool:
        """A copy the daily clean-up never removes. Made before transcripts are
        replaced on a large scale. fresh=False copies the oldest daily backup
        instead (for a replacement that is already under way). False when the
        kept copy exists already or there is nothing to copy."""
        os.makedirs(self.backup_dir, exist_ok=True)
        path = os.path.join(self.backup_dir, name)
        if os.path.exists(path):
            return False
        tmp = path + ".tmp"
        if fresh:
            dest = sqlite3.connect(tmp)
            try:
                with self._lock:
                    self._conn.backup(dest)
            finally:
                dest.close()
        else:
            names = sorted(f for f in os.listdir(self.backup_dir) if _BACKUP_NAME.fullmatch(f))
            if not names:
                return False
            shutil.copy2(os.path.join(self.backup_dir, names[0]), tmp)
        if not _healthy(tmp):
            os.remove(tmp)
            return False
        os.replace(tmp, path)
        return True

    def keep_backup_if_redo(self) -> bool:
        """Transcripts are being replaced and no kept copy exists yet."""
        with self._lock:
            busy = self._conn.execute(
                "SELECT 1 FROM recordings WHERE redo IS NOT NULL LIMIT 1"
            ).fetchone()
        return bool(busy) and self.keep_backup(fresh=False)

    def clear_refined(self, rec_id: int) -> bool:
        """Drop title and corrections so the recording is refined again. The owner's edits stay."""
        with self._lock:
            self._conn.execute(
                "UPDATE segments SET text_fixed = NULL, fixed_nospace = NULL, fixed_by = NULL"
                " WHERE recording_id = ? AND (fixed_by IS NULL OR fixed_by != 'user')",
                (rec_id,),
            )
            self._regloss(rec_id)
            cur = self._conn.execute(
                "UPDATE recordings SET title = NULL, refined_at = NULL, refine_passes = NULL,"
                " summary = NULL, todos = NULL WHERE id = ?",
                (rec_id,),
            )
            self._conn.commit()
            return cur.rowcount > 0


def text_chunks(title: str | None, summary: str | None, lines: list[Any]) -> list[dict[str, Any]]:
    """What meaning search reads of one recording: the title with the summary,
    then the transcript in pieces of about CHUNK_CHARS (longer for a very long
    recording, so that MAX_CHUNKS pieces cover all of it)."""
    chunks: list[dict[str, Any]] = []
    head = " ".join(part for part in (title, summary) if part)
    if head:
        chunks.append({"idx": None, "start_s": None, "text": head})
    texts = [(row["idx"], row["start_s"], " ".join(strip_speakers(row["text"] or "").split())) for row in lines]
    texts = [t for t in texts if t[2]]
    total = sum(len(t[2]) for t in texts)
    size = max(CHUNK_CHARS, -(-total // MAX_CHUNKS))
    body = 0
    current: dict[str, Any] | None = None
    for idx, start, text in texts:
        if current is None or (len(current["text"]) + len(text) > size and body < MAX_CHUNKS):
            current = {"idx": idx, "start_s": start, "text": text}
            chunks.append(current)
            body += 1
        else:
            current["text"] += " " + text
    return chunks


def _filters(
    kind: str | None,
    date_from: date | None,
    date_to: date | None,
    prefix: str,
    who: str | None = None,
    starred: bool = False,
    archived: bool = False,
    min_importance: int | None = None,
    category: str | None = None,
    direction: str | None = None,
) -> tuple[list[str], list[Any]]:
    """WHERE parts: kind, inclusive local date range on started_at, one person, starred,
    put away or not, a lowest importance (recordings without one do not match), a
    category or one finer kind of it ('category.kind'), and who called."""
    where: list[str] = []
    args: list[Any] = []
    where.append(f"{prefix}archived = 1" if archived else f"{prefix}archived IS NOT 1")
    if min_importance:
        where.append(f"{prefix}importance >= ?")
        args.append(min_importance)
    if category:
        where.append(f"{prefix}subcategory = ?" if "." in category else f"{prefix}category = ?")
        args.append(category)
    if direction in DIRECTIONS:
        where.append(f"{prefix}direction = ?")
        args.append(direction)
    if kind:
        where.append(f"{prefix}kind = ?")
        args.append(kind)
    if date_from:
        where.append(f"{prefix}started_at >= ?")
        args.append(date_from.isoformat())
    if date_to:
        where.append(f"{prefix}started_at < ?")
        args.append((date_to + timedelta(days=1)).isoformat())
    if who:
        where.append(f"{prefix}who = ?")
        args.append(who)
    if starred:
        where.append(f"{prefix}starred = 1")
    return where, args
