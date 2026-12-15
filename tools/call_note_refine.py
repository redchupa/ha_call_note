#!/usr/bin/env python3
"""Call Note refine helper: carries transcripts between Home Assistant and a Claude Code session.

No language model runs here and nothing is sent anywhere but your own Home Assistant.
The Claude Code session that follows claude/SKILL.md reads the transcript file this
script writes, corrects it, and writes a small JSON answer that `push` sends back.

Connection settings come from environment variables, or from a .env file (--env):
  CALL_NOTE_HA_URL   (or HA_LOCAL_URL / HA_URL)   e.g. http://homeassistant.local:8123
  CALL_NOTE_HA_TOKEN (or HA_TOKEN)                a long-lived token of an admin user
The token is never printed.

  python call_note_refine.py queue [--limit 10]
  python call_note_refine.py source 123            -> writes a transcript file, prints its path
  python call_note_refine.py push 123 answer.json  -> stores title, summary, to-dos and corrections,
                                                      deletes both files
  python call_note_refine.py clear 123             -> forget title + corrections (raw text stays)
  python call_note_refine.py people [--limit 5]    -> writes what the calls with each person were
                                                      about (people whose page needs writing)
  python call_note_refine.py person-push page.json -> stores {"who": ..., "digest": ...}, deletes the file
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import Any

import aiohttp

DOMAIN = "ha_call_note"
WORK_DIR = Path(tempfile.gettempdir()) / "call_note_refine"
MAX_TITLE = 120
MAX_SUMMARY = 600
MAX_TODOS = 10
MAX_TODO = 200
MAX_EVENTS = 10
MAX_DIGEST = 1500


def load_env(path: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def connection(env_file: str | None) -> tuple[str, str]:
    values = {**(load_env(env_file) if env_file else {}), **os.environ}
    url = values.get("CALL_NOTE_HA_URL") or values.get("HA_LOCAL_URL") or values.get("HA_URL")
    token = values.get("CALL_NOTE_HA_TOKEN") or values.get("HA_TOKEN")
    if not url or not token:
        sys.exit("Set CALL_NOTE_HA_URL and CALL_NOTE_HA_TOKEN (or pass --env with HA_URL / HA_TOKEN).")
    url = url.rstrip("/")
    if url.startswith("http"):
        url = "ws" + url[4:]
    return url + "/api/websocket", token


class HomeAssistant:
    def __init__(self, url: str, token: str) -> None:
        self._url = url
        self._token = token
        self._next = 0

    async def __aenter__(self) -> "HomeAssistant":
        self._session = aiohttp.ClientSession()
        try:
            self._ws = await self._session.ws_connect(self._url, max_msg_size=0, heartbeat=30)
            await self._ws.receive_json()  # auth_required
            await self._ws.send_json({"type": "auth", "access_token": self._token})
            reply = await self._ws.receive_json()
        except Exception:
            await self._session.close()
            raise
        if reply.get("type") != "auth_ok":
            await self._session.close()
            sys.exit("Home Assistant refused the token.")
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._ws.close()
        await self._session.close()

    async def call(self, kind: str, **payload: Any) -> Any:
        self._next += 1
        await self._ws.send_json({"id": self._next, "type": f"{DOMAIN}/{kind}", **payload})
        while True:
            msg = await self._ws.receive_json()
            if msg.get("id") != self._next:
                continue
            if not msg.get("success"):
                err = msg.get("error") or {}
                sys.exit(f"{kind} failed: {err.get('code')} {err.get('message')}")
            return msg.get("result")


def clock(seconds: float) -> str:
    s = int(seconds or 0)
    h, m = divmod(s // 60, 60)
    return f"{h}:{m:02d}:{s % 60:02d}" if h else f"{m}:{s % 60:02d}"


def source_path(rec_id: int) -> Path:
    return WORK_DIR / f"recording_{rec_id}.txt"


CATEGORIES = (
    "work", "client", "store", "finance", "public", "health", "family", "kids", "personal",
    "home", "community", "car", "booking", "shopping", "service", "delivery", "memo",
    "wrong", "ad", "spam", "empty", "other",
)
DIRECTIONS = ("out", "in")  # the owner called / the owner was called


def split_kind(value: Any) -> dict[str, str]:
    """'store.supplier' -> category + finer kind; 'store' -> category only.
    Call Note itself checks that the finer kind exists."""
    value = str(value or "").strip()
    top = value.split(".", 1)[0]
    if top not in CATEGORIES:
        return {}
    # A finer kind is only letters after one dot; anything else is left out, so a
    # slip in it cannot make Call Note refuse the title and corrections with it.
    fine = value.split(".", 1)[1] if "." in value else ""
    return {"category": top, "subcategory": value} if fine.replace("_", "").isalnum() else {"category": top}
IMPORTANCE_PARTS = {"money": 25, "promise": 20, "info": 20, "relation": 15, "unique": 10, "density": 10}


async def cmd_queue(ha: HomeAssistant, args: argparse.Namespace) -> None:
    if args.unscored:
        # Refined before importance existed: title and summary are enough to score them.
        res = await ha.call("refine_queue", limit=args.limit, unscored=True)
        print(f"without importance: {res['remaining']}")
        print("id\tstarted\tlength\tother party\ttitle\tsummary")
        for r in res["recordings"]:
            summary = " ".join((r.get("summary") or "").split())
            print(
                f"{r['id']}\t{r['started_at']}\t{clock(r['duration'] or 0)}\t{r.get('who') or '-'}"
                f"\t{r.get('title') or ''}\t{summary}"
            )
        return
    res = await ha.call("refine_queue", limit=args.limit)
    print(f"waiting: {res['remaining']}")
    print("id\tstarted\tlength\tsegments\tchars\tkind")
    for r in res["recordings"]:
        print(f"{r['id']}\t{r['started_at']}\t{clock(r['duration'] or 0)}\t{r['segments']}\t{r['chars']}\t{r['kind']}")


async def cmd_source(ha: HomeAssistant, args: argparse.Namespace) -> None:
    res = await ha.call("transcript", recording_id=args.id)
    rec, segments = res["recording"], res["segments"]
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    out = Path(args.out) if args.out else source_path(args.id)
    lines = [
        f"# recording {rec['id']} | kind {rec.get('kind')} | started {rec.get('started_at')}"
        f" | length {clock(rec.get('duration') or 0)} | other party {rec.get('who') or '-'}",
        "# idx<TAB>time<TAB>raw STT text",
    ]
    if rec.get("speakers"):
        lines.insert(1, "# [me] = the owner of the phone, [them] = the other party (guessed from the voice; can be wrong)")
    if rec.get("kind") == "call" and rec.get("direction") and rec.get("direction_by") == "guess":
        lines.insert(1, f"# who called, guessed from the first lines (check it): {rec['direction']}"
                        " (out = the owner called, in = the owner was called)")
    glossary = (await ha.call("glossary_list"))["entries"]
    if glossary:
        # Words the owner already told Call Note about: they are fixed without a "fixes" entry.
        pairs = ", ".join(f"{e['wrong']} -> {e['right']}" for e in glossary)
        lines.insert(1, f"# word list (already applied in the panel): {pairs}")
    chars = 0
    edited = [str(seg["idx"]) for seg in segments if seg.get("fixed_by") == "user"]
    if edited:
        # The owner typed these lines in the panel. They are shown as typed and
        # Call Note ignores any "fixes" entry for them.
        lines.insert(1, "# owner-edited lines (already correct, leave them out of fixes): " + ", ".join(edited))
    for seg in segments:
        text = seg.get("text_fixed") if seg.get("fixed_by") == "user" else seg.get("text")
        text = " ".join((text or "").split())
        chars += len(text)
        lines.append(f"{seg['idx']}\t{clock(seg['start_s'])}\t{text}")
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"file: {out}")
    print(f"segments: {len(segments)}  chars: {chars}  status: {rec.get('status')}")


def read_answer(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    title = " ".join(str(data.get("title", "")).split())
    if not title:
        sys.exit("answer has no title")
    fixes = []
    for fix in data.get("fixes", []):
        idx = int(fix["idx"])
        if fix.get("drop"):
            fixes.append({"idx": idx, "drop": True})
        else:
            fixes.append({"idx": idx, "text": str(fix["text"])})
    answer: dict[str, Any] = {"title": title[:MAX_TITLE], "fixes": fixes}
    if "passes" in data:
        answer["passes"] = int(data["passes"])
    summary = str(data.get("summary") or "").strip()
    if summary:
        answer["summary"] = summary[:MAX_SUMMARY]
    todos = [" ".join(str(t).split())[:MAX_TODO] for t in data.get("todos") or []]
    todos = [t for t in todos if t][:MAX_TODOS]
    if todos:
        answer["todos"] = todos
    parts = data.get("importance_parts")
    if isinstance(parts, dict):
        clean = {k: max(0, min(top, int(parts[k]))) for k, top in IMPORTANCE_PARTS.items() if k in parts}
        if clean:
            answer["importance_parts"] = clean
            answer["importance"] = max(1, sum(clean.values()))
    if "importance" not in answer and data.get("importance") is not None:
        answer["importance"] = max(1, min(100, int(data["importance"])))
    # "category" may be a finer kind ('store.supplier'); "subcategory" is accepted too.
    answer.update(split_kind(data.get("subcategory") or data.get("category")))
    if data.get("direction") in DIRECTIONS:
        answer["direction"] = data["direction"]
    events = []
    for event in data.get("events") or []:
        title = " ".join(str(event.get("title", "")).split())[:MAX_TITLE]
        start = str(event.get("start", "")).strip()
        if title and start:
            item = {"title": title, "start": start}
            if event.get("end"):
                item["end"] = str(event["end"]).strip()
            events.append(item)
    if events:
        answer["events"] = events[:MAX_EVENTS]
    return answer


async def cmd_push(ha: HomeAssistant, args: argparse.Namespace) -> None:
    path = Path(args.answer)
    answer = read_answer(path)
    res = await ha.call("set_refined", recording_id=args.id, **answer)
    print(
        f"stored: title + {res['corrected_segments']} corrected lines"
        f" + summary {'yes' if answer.get('summary') else 'no'}"
        f" + {len(answer.get('todos', []))} to-dos ({res.get('todos_added', 0)} sent to the to-do list)"
        f" + importance {answer.get('importance', '-')} ({answer.get('category', '-')})"
        f" + {len(answer.get('events', []))} dated ({res.get('events_added', 0)} sent to the calendar)"
        f"{' + notified' if res.get('notified') else ''}"
    )
    if not args.keep:
        # Transcripts are private: do not leave copies lying around on this PC.
        path.unlink(missing_ok=True)
        source_path(args.id).unlink(missing_ok=True)


async def cmd_score(ha: HomeAssistant, args: argparse.Namespace) -> None:
    msg: dict[str, Any] = {"recording_id": args.id, "importance": args.importance}
    msg.update(split_kind(args.category))
    await ha.call("set_importance", **msg)
    print(f"scored: {args.id} -> {args.importance} ({args.category or '-'})")


async def cmd_redo(ha: HomeAssistant, args: argparse.Namespace) -> None:
    res = await ha.call("retranscribe", confirm=args.go, speakers=args.speakers)
    print(f"{'queued' if res['queued'] else 'would queue'}: {res['count']} recordings")


async def cmd_people(ha: HomeAssistant, args: argparse.Namespace) -> None:
    res = await ha.call("people_queue", limit=args.limit)
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    out = WORK_DIR / "people.txt"
    lines = []
    for person in res["people"]:
        lines.append(f"## {person['who']}")
        for call in person["calls"]:
            summary = " ".join((call.get("summary") or "").split())
            lines.append(
                f"- {call['started_at'][:10]} | {clock(call.get('duration') or 0)} | {call.get('category') or '-'}"
                f" | importance {call.get('importance') or '-'} | {call.get('title') or ''} | {summary}"
            )
            lines.extend(f"    to-do: {todo}" for todo in call.get("todos") or [])
        lines.append("")
    out.write_text("\n".join(lines), encoding="utf-8")
    print(f"file: {out}")
    print(f"people: {len(res['people'])}")


async def cmd_person_push(ha: HomeAssistant, args: argparse.Namespace) -> None:
    path = Path(args.answer)
    data = json.loads(path.read_text(encoding="utf-8"))
    pages = data if isinstance(data, list) else [data]
    for page in pages:
        await ha.call("set_person_digest", who=str(page["who"]), digest=str(page.get("digest") or "")[:MAX_DIGEST])
    print(f"stored: {len(pages)} pages")
    if not args.keep:
        path.unlink(missing_ok=True)
        (WORK_DIR / "people.txt").unlink(missing_ok=True)


async def cmd_kinds(ha: HomeAssistant, args: argparse.Namespace) -> None:
    """Every category with its finer kinds, as Call Note itself knows them."""
    for cat in (await ha.call("taxonomy"))["taxonomy"]:
        print(f"{cat['category']} — {cat['label']}")
        for sub in cat["subs"]:
            print(f"    {sub['subcategory']} — {sub['label']}")


async def cmd_classify(ha: HomeAssistant, args: argparse.Namespace) -> None:
    """Refined recordings that lack a finer kind or a verdict on who called."""
    res = await ha.call("classify_queue", limit=args.limit)
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    out = WORK_DIR / "classify.txt"
    lines = []
    for rec in res["recordings"]:
        summary = " ".join((rec.get("summary") or "").split())
        lines.append(
            f"## id {rec['id']} | kind {rec.get('kind')} | {rec['started_at'][:10]} | category {rec.get('category')}"
            f" | finer kind {rec.get('subcategory') or '-'} | who called {rec.get('direction') or '-'}"
            f" ({rec.get('direction_by') or 'unknown'})"
        )
        lines.append(f"title: {rec.get('title') or ''}")
        lines.append(f"summary: {summary}")
        lines.append("first lines:")
        lines.extend("    " + " ".join(line.split()) for line in (rec.get("opening") or "").split("\n") if line.strip())
        lines.append("")
    out.write_text("\n".join(lines), encoding="utf-8")
    print(f"file: {out}")
    print(f"recordings: {len(res['recordings'])}")


async def cmd_classify_push(ha: HomeAssistant, args: argparse.Namespace) -> None:
    path = Path(args.answer)
    data = json.loads(path.read_text(encoding="utf-8"))
    count = 0
    for item in data if isinstance(data, list) else [data]:
        msg: dict[str, Any] = {"recording_id": int(item["id"])}
        msg.update(split_kind(item.get("subcategory") or item.get("category")))
        if item.get("direction") in DIRECTIONS:
            msg["direction"] = item["direction"]
        if len(msg) > 1:
            await ha.call("set_importance", **msg)
            count += 1
    print(f"stored: {count} recordings")
    if not args.keep:
        path.unlink(missing_ok=True)
        (WORK_DIR / "classify.txt").unlink(missing_ok=True)


async def cmd_clear(ha: HomeAssistant, args: argparse.Namespace) -> None:
    await ha.call("clear_refined", recording_id=args.id)
    print("cleared")


async def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--env", help=".env file with HA_URL / HA_TOKEN")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("queue")
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--unscored", action="store_true", help="recordings with a title but no importance")
    p = sub.add_parser("score", help="set only the importance of a recording that has its title")
    p.add_argument("id", type=int)
    p.add_argument("importance", type=int, choices=range(1, 101), metavar="1-100")
    p.add_argument("category", nargs="?", help="a category or a finer kind such as store.supplier")
    p = sub.add_parser("source")
    p.add_argument("id", type=int)
    p.add_argument("--out")
    p = sub.add_parser("push")
    p.add_argument("id", type=int)
    p.add_argument("answer")
    p.add_argument("--keep", action="store_true", help="keep the answer and transcript files")
    p = sub.add_parser("redo", help="transcribe again what an earlier STT engine wrote")
    p.add_argument("--go", action="store_true", help="queue them; without it only count")
    p.add_argument("--speakers", action="store_true", help="also the ones written before the engine could tell voices apart")
    p = sub.add_parser("people", help="people whose page needs writing, with what their calls were about")
    p.add_argument("--limit", type=int, default=5)
    p = sub.add_parser("person-push")
    p.add_argument("answer")
    p.add_argument("--keep", action="store_true")
    sub.add_parser("kinds", help="every category with its finer kinds")
    p = sub.add_parser("classify", help="refined recordings without a finer kind or a verdict on who called")
    p.add_argument("--limit", type=int, default=30)
    p = sub.add_parser("classify-push")
    p.add_argument("answer")
    p.add_argument("--keep", action="store_true")
    p = sub.add_parser("clear")
    p.add_argument("id", type=int)
    args = parser.parse_args()

    url, token = connection(args.env)
    async with HomeAssistant(url, token) as ha:
        await {"queue": cmd_queue, "source": cmd_source, "push": cmd_push, "clear": cmd_clear, "score": cmd_score, "redo": cmd_redo, "people": cmd_people, "person-push": cmd_person_push, "kinds": cmd_kinds, "classify": cmd_classify, "classify-push": cmd_classify_push}[args.cmd](ha, args)


if __name__ == "__main__":
    asyncio.run(main())
