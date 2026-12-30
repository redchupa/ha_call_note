// 통화 노트 사이드바 패널 — 내용·이름·날짜로 찾고, 그 시점부터 재생.
// No build step and no external CDN: plain custom element.
// Every value from the database (names, titles, transcript text) goes through
// esc() before it reaches innerHTML.

const DOMAIN = "ha_call_note";
const KIND_LABEL = { call: "통화", voice: "음성 메모", other: "기타" };
const CATEGORY_LABEL = {
  work: "업무", client: "거래처·영업", finance: "금융·보험", public: "관공서·행정", health: "병원·건강",
  family: "가족", kids: "육아·학교", personal: "지인", home: "집·부동산·수리", car: "차량",
  booking: "예약·방문", shopping: "쇼핑·구매", service: "고객센터·AS", delivery: "택배·배달",
  memo: "메모·아이디어", wrong: "잘못 걸린 전화", ad: "광고", spam: "스팸", empty: "내용 없음", other: "기타",
  store: "내 가게·쇼핑몰", community: "아파트·단체",
};
// The finer kinds of each category ('category.kind' -> label) and the order of
// both, read from the server once so the panel and the integration agree.
const SUB_LABEL = {};
let TAXONOMY = Object.keys(CATEGORY_LABEL).map((category) => ({ category, label: CATEGORY_LABEL[category], subs: [] }));
const DIRECTION_LABEL = { out: "내가 건 전화", in: "받은 전화" };
const STRENGTH_LABEL = { high: "관련 높음", mid: "관련 있음" };
const MEAN_EXAMPLES = "이사 날짜 정하기 · 치과 예약 변경 · 택배가 안 와서 문의 · 보험료 인상 안내 · 재고 있는지 물어봄";
// What an importance (1-100) is made of: label and the most points a part can get.
const PART_LABEL = {
  money: ["돈·계약", 25], promise: ["약속·기한", 20], info: ["다시 찾을 정보", 20],
  relation: ["상대의 중요도", 15], unique: ["다시 구하기 어려움", 10], density: ["내용의 양", 10],
};
const IMPORTANCE_STEPS = [90, 80, 70, 60, 50, 40, 30, 20, 10];
const PAGE = 100;
const SEARCH_LIMIT = 500;
const SIGN_SECONDS = 6 * 3600; // long enough to listen to a three-hour call
const LEAD_IN = 2; // start playback a little before the matching sentence
const MAX_TRIES = 3; // same as MAX_SEGMENT_TRIES in db.py
const STORE = "ha_call_note.prefs";

// Panel colours. "ha" follows the Home Assistant theme; the others are fixed.
const THEMES = {
  ha: { label: "HA 테마" },
  light: {
    label: "라이트",
    bg: "#f6f7f9", card: "#ffffff", text: "#1f2328", text2: "#5f6b7a", primary: "#2563eb", rgb: "37,99,235",
    divider: "#e3e6ea", head: "#ffffff", headText: "#1f2328", mark: "rgba(255,193,7,.45)", onPrimary: "#ffffff",
  },
  dark: {
    label: "다크",
    bg: "#111318", card: "#1b1e25", text: "#e8eaed", text2: "#9aa3ad", primary: "#6aa8ff", rgb: "106,168,255",
    divider: "#2c313a", head: "#1b1e25", headText: "#e8eaed", mark: "rgba(255,193,7,.35)", onPrimary: "#0b1220",
  },
  paper: {
    label: "종이",
    bg: "#f4ecd8", card: "#fbf6e9", text: "#3b3024", text2: "#7a6a55", primary: "#a0522d", rgb: "160,82,45",
    divider: "#e2d6bb", head: "#efe3c6", headText: "#3b3024", mark: "rgba(214,158,46,.45)", onPrimary: "#fff8ec",
  },
  forest: {
    label: "숲",
    bg: "#eef3ee", card: "#ffffff", text: "#1d2b22", text2: "#5b6e61", primary: "#2e7d4f", rgb: "46,125,79",
    divider: "#d5e0d7", head: "#2e7d4f", headText: "#ffffff", mark: "rgba(255,213,79,.55)", onPrimary: "#ffffff",
  },
  night: {
    label: "밤하늘",
    bg: "#0f1226", card: "#181c38", text: "#e6e8ff", text2: "#9aa0c8", primary: "#a78bfa", rgb: "167,139,250",
    divider: "#2a2f55", head: "#181c38", headText: "#e6e8ff", mark: "rgba(250,204,21,.35)", onPrimary: "#140f2e",
  },
  contrast: {
    label: "고대비",
    bg: "#000000", card: "#000000", text: "#ffffff", text2: "#ffd400", primary: "#ffd400", rgb: "255,212,0",
    divider: "#ffffff", head: "#000000", headText: "#ffffff", mark: "#ffd400", markText: "#000000", onPrimary: "#000000",
  },
};
const FONT_SCALES = { "작게": 0.9, "보통": 1, "크게": 1.15, "아주 크게": 1.3 };

const esc = (value) =>
  String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

const squash = (text) => String(text ?? "").replace(/\s+/g, "");

// An engine that tells voices apart starts each turn with "[me] " or "[them] ".
const SPEAKER_LABEL = { me: "나", them: "상대" };
const SPEAKER_MARK = /(?:^|\s+)\[(me|them)\][ \t]*/g;
const noSpeakers = (text) => String(text ?? "").replace(SPEAKER_MARK, " ").trim();
const namedSpeakers = (text) =>
  String(text ?? "")
    .replace(SPEAKER_MARK, (_m, who) => `\n${SPEAKER_LABEL[who]}: `)
    .trim();

function speakerHtml(text, keyword) {
  if (!/\[(me|them)\]/.test(text)) return highlight(text, keyword);
  return String(text)
    .split("\n")
    .filter((line) => line.trim())
    .map((line) => {
      const m = /^\[(me|them)\]\s*/.exec(line);
      if (!m) return `<div class="turn">${highlight(line, keyword)}</div>`;
      return `<div class="turn ${m[1]}"><span class="sp">${SPEAKER_LABEL[m[1]]}</span>${highlight(line.slice(m[0].length), keyword)}</div>`;
    })
    .join("");
}

const RULE_LABEL = { archive: "항상 정리함으로", important: "항상 중요" };

function ruleSelect(id, rule, by) {
  const auto = rule && by === "auto" ? " (광고·스팸 3번이라 자동)" : "";
  return `<select class="sel" id="${id}" title="이 상대(번호)의 녹음을 앞으로 어떻게 다룰지 정해요">
    <option value="">상대 규칙 없음</option>
    ${Object.entries(RULE_LABEL)
      .map(([key, label]) => `<option value="${key}"${rule === key ? " selected" : ""}>${label}${rule === key ? auto : ""}</option>`)
      .join("")}</select>`;
}

function fmtEvent(e) {
  const day = (v) => `${Number(v.slice(5, 7))}/${Number(v.slice(8, 10))}${v.length > 10 ? ` ${v.slice(11, 16)}` : ""}`;
  return `${day(e.start)}${e.end && e.end !== e.start ? ` ~ ${day(e.end)}` : ""}  ${e.title}`;
}

// One pattern for the whole phrase and for each word of it, spaces ignored.
function keywordRegex(keyword) {
  const pattern = (word) => [...squash(word)].map((c) => c.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("\\s*");
  let words = String(keyword ?? "").split(/\s+/).filter((w) => [...w].length >= 2); // same rule as search_terms in db.py
  if (words.length < 2) words = [];
  const parts = [...new Set([pattern(keyword), ...words.map(pattern)])].filter(Boolean);
  parts.sort((a, b) => b.length - a.length);
  return parts.length ? new RegExp(parts.join("|"), "gi") : null;
}

function highlight(text, keyword) {
  const re = keyword ? keywordRegex(keyword) : null;
  if (!re) return esc(text);
  let out = "";
  let last = 0;
  let m;
  while ((m = re.exec(text))) {
    if (!m[0].length) {
      re.lastIndex += 1;
      continue;
    }
    out += esc(text.slice(last, m.index)) + "<mark>" + esc(m[0]) + "</mark>";
    last = m.index + m[0].length;
  }
  return out + esc(text.slice(last));
}

// A short window around the match: segments run up to 30 seconds, so showing
// the whole segment plus its neighbours makes every result a wall of text.
function snippet(hit, keyword, before = 50, after = 90) {
  hit = { text: noSpeakers(hit.text), prev_text: noSpeakers(hit.prev_text), next_text: noSpeakers(hit.next_text) };
  const prev = hit.prev_text ? hit.prev_text + " " : "";
  const full = prev + hit.text + (hit.next_text ? " " + hit.next_text : "");
  const re = keywordRegex(keyword);
  let at = prev.length;
  let len = 0;
  if (re) {
    const m = re.exec(hit.text);
    if (m) {
      at = prev.length + m.index;
      len = m[0].length;
    }
  }
  let start = Math.max(0, at - before);
  let end = Math.min(full.length, at + len + after);
  const sp = full.indexOf(" ", start);
  if (start > 0 && sp !== -1 && sp < at) start = sp + 1;
  const ep = full.lastIndexOf(" ", end);
  if (end < full.length && ep > at + len) end = ep;
  return (start > 0 ? "… " : "") + highlight(full.slice(start, end), keyword) + (end < full.length ? " …" : "");
}

function fmtTime(seconds) {
  const s = Math.max(0, Math.floor(seconds || 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const ss = String(s % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${ss}` : `${m}:${ss}`;
}

function fmtDuration(seconds) {
  if (!seconds) return "";
  const s = Math.round(seconds);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (h) return `${h}시간 ${m}분`;
  if (m) return `${m}분 ${s % 60}초`;
  return `${s}초`;
}

function fmtDate(iso) {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return esc(iso);
  return d.toLocaleString("ko-KR", {
    year: "numeric", month: "short", day: "numeric", weekday: "short", hour: "numeric", minute: "2-digit",
  });
}

const ymd = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;

function datePreset(name) {
  const today = new Date();
  const from = new Date(today);
  if (name === "today") return [ymd(today), ymd(today)];
  if (name === "week") {
    from.setDate(today.getDate() - 6);
    return [ymd(from), ymd(today)];
  }
  if (name === "month") return [ymd(new Date(today.getFullYear(), today.getMonth(), 1)), ymd(today)];
  if (name === "year") return [ymd(new Date(today.getFullYear(), 0, 1)), ymd(today)];
  return ["", ""];
}

function who(rec) {
  if (rec.who) return rec.who;
  return String(rec.name || "").replace(/\.[^.]+$/, "") || "이름 없는 녹음";
}

// How much a recording is worth keeping (1-100) and what kind of call it was.
function catName(rec) {
  const top = CATEGORY_LABEL[rec.category];
  const sub = SUB_LABEL[rec.subcategory];
  return top && sub ? `${top} › ${sub}` : top || "";
}

// Who called. A guess from the first lines is shown with a question mark.
function dirBadge(rec) {
  if (rec.kind !== "call" || !DIRECTION_LABEL[rec.direction]) return "";
  const guess = rec.direction_by === "guess";
  const why = { guess: "첫 마디로 추정한 것", claude: "다듬기에서 내용으로 판단", user: "직접 정함" }[rec.direction_by] || "";
  return `<span class="badge dir ${rec.direction}" title="${DIRECTION_LABEL[rec.direction]} · ${why}">${rec.direction === "out" ? "↗ 발신" : "↙ 수신"}${guess ? "?" : ""}</span>`;
}

function categoryOptions(selected, counts) {
  return TAXONOMY.map((c) => {
    const n = counts ? counts[c.category] : null;
    if (counts && n === undefined && selected !== c.category && !c.subs.some((s) => s.subcategory === selected)) return "";
    const tail = (count) => (counts ? ` (${(count || 0).toLocaleString()})` : "");
    const subs = c.subs
      .filter((s) => !counts || counts[s.subcategory] !== undefined || s.subcategory === selected)
      .map((s) => `<option value="${s.subcategory}"${selected === s.subcategory ? " selected" : ""}>\u00a0\u00a0└ ${esc(s.label)}${tail(counts && counts[s.subcategory])}</option>`)
      .join("");
    return `<option value="${c.category}"${selected === c.category ? " selected" : ""}>${esc(c.label)}${tail(n)}</option>${subs}`;
  }).join("");
}

function impBadge(rec) {
  const n = rec.importance;
  const cat = (catName(rec) ? `<span class="badge">${esc(catName(rec))}</span>` : "") + dirBadge(rec);
  const gone = rec.audio_deleted_at ? `<span class="badge" title="음성 파일을 지운 녹음">음성 없음</span>` : "";
  if (!n) return cat + gone;
  const band = n >= 76 ? 5 : n >= 56 ? 4 : n >= 36 ? 3 : n >= 16 ? 2 : 1;
  return `<span class="imp i${band}" title="중요도 ${n}/100">${n}</span>${cat}${gone}`;
}

function megabytes(bytes) {
  const mb = (bytes || 0) / 1048576;
  return mb >= 1024 ? `${(mb / 1024).toFixed(1)} GB` : `${mb.toFixed(mb >= 100 ? 0 : 1)} MB`;
}

function statusBadge(rec) {
  if (rec.status === "processing") return `<span class="badge busy">변환 중 ${Math.floor(rec.progress || 0)}%</span>`;
  if (rec.status === "pending") return `<span class="badge">대기</span>`;
  if (rec.status === "error") return `<span class="badge bad">오류</span>`;
  return "";
}

function loadPrefs() {
  try {
    return { theme: "ha", font: "보통", raw: false, ...JSON.parse(localStorage.getItem(STORE) || "{}") };
  } catch (_err) {
    return { theme: "ha", font: "보통", raw: false };
  }
}

function themeVars(name, font) {
  const t = THEMES[name] || THEMES.ha;
  const scale = FONT_SCALES[font] || 1;
  if (!t.bg) {
    return `--cn-bg: var(--primary-background-color); --cn-card: var(--card-background-color);
      --cn-text: var(--primary-text-color); --cn-text2: var(--secondary-text-color);
      --cn-primary: var(--primary-color); --cn-rgb: var(--rgb-primary-color, 3,169,244);
      --cn-divider: var(--divider-color); --cn-head: var(--app-header-background-color, var(--primary-color));
      --cn-head-text: var(--app-header-text-color, #fff); --cn-mark: rgba(255,193,7,.45); --cn-mark-text: inherit;
      --cn-on-primary: var(--text-primary-color, #fff); --cn-scale: ${scale};`;
  }
  return `--cn-bg: ${t.bg}; --cn-card: ${t.card}; --cn-text: ${t.text}; --cn-text2: ${t.text2};
    --cn-primary: ${t.primary}; --cn-rgb: ${t.rgb}; --cn-divider: ${t.divider}; --cn-head: ${t.head};
    --cn-head-text: ${t.headText}; --cn-mark: ${t.mark}; --cn-mark-text: ${t.markText || "inherit"};
    --cn-on-primary: ${t.onPrimary}; --cn-scale: ${scale};`;
}

const FOLLOW_PAUSE_MS = 6000; // "따라가기" waits this long after the owner scrolled by hand
const MIN_LINES_HEIGHT = 260; // px; a shorter transcript box is not worth scrolling in

const STYLE = `
:host { display: block; height: 100%; }
* { box-sizing: border-box; }
.app { display: flex; flex-direction: column; height: 100vh; height: 100dvh; background: var(--cn-bg); color: var(--cn-text);
  font-family: var(--paper-font-body1_-_font-family, Roboto, "Noto Sans KR", sans-serif); font-size: calc(14px * var(--cn-scale)); }
header { display: flex; align-items: center; gap: 4px; height: var(--header-height, 56px); padding: 0 8px 0 4px; flex: none;
  background: var(--cn-head); color: var(--cn-head-text); border-bottom: 1px solid var(--cn-divider); position: relative; }
header h1 { font-size: 20px; font-weight: 400; margin: 0 0 0 12px; flex: 1; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
header .stats { font-size: 13px; opacity: .85; white-space: nowrap; min-width: 0; flex: 0 1 auto; overflow: hidden;
  text-overflow: ellipsis; cursor: pointer; }
header .stats.open { position: absolute; top: 100%; left: 0; right: 0; z-index: 8; white-space: normal; opacity: 1;
  background: var(--cn-card); color: var(--cn-text); padding: 10px 14px; line-height: 1.7; border-bottom: 1px solid var(--cn-divider);
  box-shadow: 0 6px 16px rgba(0,0,0,.18); }
.scrim { position: fixed; inset: 0; z-index: 9; background: rgba(0,0,0,.25); }
.toast { position: fixed; left: 50%; bottom: 28px; transform: translateX(-50%); z-index: 30; max-width: calc(100vw - 32px);
  background: var(--cn-text); color: var(--cn-bg); padding: 9px 16px; border-radius: 20px; font-size: 14px;
  box-shadow: 0 6px 18px rgba(0,0,0,.3); text-align: center; }
.toast.err { background: var(--error-color, #db4437); color: #fff; }
#moreChip { display: none; }
input[type="search"]::-webkit-search-cancel-button { display: none; }
/* ---- phone ---- */
.app.narrow header h1 { margin-left: 4px; font-size: 18px; flex: 0 0 auto; }
.app.narrow header .stats { flex: 1 1 0; font-size: 12px; }
.app.narrow .toolbar { padding: 8px 8px 6px; gap: 8px; }
.app.narrow .search { flex-wrap: wrap; height: auto; border-radius: 18px; padding: 4px 6px; }
.app.narrow .search input { order: 1; min-height: 40px; padding-left: 8px; }
.app.narrow .search #clear { order: 2; }
.app.narrow .search #go { order: 3; }
.app.narrow .search .mode { order: 4; flex: 0 0 100%; margin: 2px 0 2px; }
.app.narrow .search .mode button { flex: 1; min-height: 34px; }
.app.narrow #moreChip { display: inline-flex; align-items: center; }
.app.narrow #kinds:not(.open) > .xtra { display: none; }
.app.narrow #kinds .note { flex-basis: 100%; text-align: right; }
.app.narrow .menu { right: 4px; }
@media (pointer: coarse) {
  .chip, .sel, .dates input, .num { min-height: 38px; }
  .mode button { min-height: 34px; }
  .line button.ed, .gl-row button.icon { width: 40px; height: 40px; }
  .controls label { min-height: 36px; padding: 0 4px; }
  /* iOS zooms the page when a field with smaller text gets the focus */
  input, textarea, select { font-size: 16px !important; }
  .editor .hint { display: none; }
}
.toolbar { padding: 12px 16px 8px; display: flex; flex-direction: column; gap: 10px; flex: none; }
.search { display: flex; align-items: center; gap: 6px; background: var(--cn-card); border-radius: 24px;
  padding: 0 6px 0 6px; height: 48px; border: 1px solid var(--cn-divider); }
.search:focus-within { border-color: var(--cn-primary); box-shadow: 0 0 0 1px var(--cn-primary); }
.search input { flex: 1; border: 0; outline: 0; background: transparent; color: inherit; font: inherit; font-size: calc(16px * var(--cn-scale)); min-width: 0; }
.mode { display: inline-flex; background: rgba(127,127,127,.12); border-radius: 18px; padding: 3px; flex: none; }
.mode button { border: 0; background: transparent; color: var(--cn-text2); font: inherit; font-size: 13px; padding: 5px 12px; border-radius: 15px; cursor: pointer; }
.mode button.on { background: var(--cn-primary); color: var(--cn-on-primary); }
.row { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.chip { border: 1px solid var(--cn-divider); background: var(--cn-card); color: inherit; border-radius: 16px;
  padding: 5px 12px; font: inherit; font-size: 13px; cursor: pointer; white-space: nowrap; }
.chip.on { background: var(--cn-primary); border-color: var(--cn-primary); color: var(--cn-on-primary); }
.sep { width: 1px; height: 22px; background: var(--cn-divider); margin: 0 2px; }
.dates { display: inline-flex; align-items: center; gap: 4px; font-size: 13px; color: var(--cn-text2); }
.dates input { font: inherit; font-size: 13px; color: var(--cn-text); background: var(--cn-card); border: 1px solid var(--cn-divider);
  border-radius: 8px; padding: 4px 6px; color-scheme: light dark; }
.row .note { font-size: 13px; color: var(--cn-text2); margin-left: auto; }
button.icon { border: 0; background: transparent; color: inherit; cursor: pointer; width: 40px; height: 40px; border-radius: 50%;
  display: inline-flex; align-items: center; justify-content: center; flex: none; }
button.icon:hover { background: rgba(127,127,127,.15); }
.menu { position: absolute; right: 8px; top: calc(var(--header-height, 56px) - 4px); z-index: 10; background: var(--cn-card);
  color: var(--cn-text); border: 1px solid var(--cn-divider); border-radius: 12px; padding: 12px; width: 280px;
  box-shadow: 0 8px 24px rgba(0,0,0,.25); }
.menu h3 { margin: 0 0 8px; font-size: 13px; font-weight: 500; color: var(--cn-text2); }
.menu .grid { display: grid; grid-template-columns: repeat(2, 1fr); gap: 6px; margin-bottom: 12px; }
.swatch { display: flex; align-items: center; gap: 8px; border: 1px solid var(--cn-divider); background: transparent; color: inherit;
  border-radius: 10px; padding: 6px 8px; font: inherit; font-size: 13px; cursor: pointer; text-align: left; }
.swatch.on { border-color: var(--cn-primary); box-shadow: 0 0 0 1px var(--cn-primary); }
.swatch i { width: 22px; height: 22px; border-radius: 50%; flex: none; border: 1px solid rgba(127,127,127,.4); }
.body { flex: 1; display: grid; grid-template-columns: minmax(320px, 440px) 1fr; grid-template-rows: minmax(0, 1fr);
  gap: 12px; padding: 0 16px 16px; min-height: 0; }
.body.narrow { grid-template-columns: 1fr; padding: 0 8px 8px; }
/* Phone: an open recording takes the whole screen. */
.toolbar:has(+ .body.narrow.has-detail) { display: none; }
.body.narrow.has-detail { padding-top: 8px; }
/* "flow": the open recording scrolls as one page. Used on a phone, and on any
   screen where the head, summary and player leave no room for a transcript
   box that scrolls on its own. The player stays in view. */
.detail.flow .card { height: auto; min-height: 100%; overflow: visible; }
.detail.flow .lines { flex: none; overflow: visible; padding-bottom: 56px; }
.detail.flow .controls { flex-wrap: nowrap; overflow-x: auto; scrollbar-width: none; }
.detail.flow .controls > * { flex: none; }
.detail.flow .controls .grow { display: none; }
.manage > summary { display: none; }
.body.narrow .manage > summary { display: flex; align-items: center; gap: 6px; padding: 10px 14px 2px; font-size: 13px;
  color: var(--cn-text2); cursor: pointer; list-style: none; }
.body.narrow .manage > summary::-webkit-details-marker { display: none; }
.body.narrow .manage > summary::before { content: "▸"; }
.body.narrow .manage[open] > summary::before { content: "▾"; }
.body.narrow .manage > summary b { font-weight: 500; color: var(--cn-text); }
.detail.flow .player { position: sticky; top: 0; z-index: 2; background: var(--cn-card, var(--card-background-color, #fff)); }
.body.narrow .dhead { flex-wrap: wrap; }
.body.narrow .dhead .t { order: 9; flex: 0 0 100%; }
.body.narrow .dhead #back { margin-right: auto; }
.body.narrow .dhead h2 { white-space: normal; overflow-wrap: anywhere; }
.body.narrow .line { padding-left: 10px; padding-right: 10px; }
.body.narrow.has-detail .list { display: none; }
.body.narrow:not(.has-detail) .detail { display: none; }
.list, .detail { overflow-y: auto; min-height: 0; }
.card { background: var(--cn-card); border-radius: var(--ha-card-border-radius, 12px); border: 1px solid var(--cn-divider); }
.list .card { margin-bottom: 10px; overflow: hidden; }
.list .card.sel { border-color: var(--cn-primary); }
.rec { display: block; width: 100%; text-align: left; border: 0; background: transparent; color: inherit; font: inherit;
  padding: 12px 14px; cursor: pointer; border-bottom: 1px solid var(--cn-divider); }
.rec:last-child { border-bottom: 0; }
.rec:hover, .hit:hover { background: rgba(127,127,127,.08); }
.rec.sel { background: rgba(var(--cn-rgb), .12); }
.top { display: flex; align-items: center; gap: 8px; }
.name { font-weight: 500; flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.title { margin-top: 2px; line-height: 1.45; }
.meta { font-size: calc(13px * var(--cn-scale)); color: var(--cn-text2); margin-top: 2px; }
.badge { font-size: 12px; padding: 2px 8px; border-radius: 10px; background: rgba(127,127,127,.18); white-space: nowrap; }
.badge.busy { background: rgba(var(--cn-rgb), .2); color: var(--cn-primary); }
.badge.bad { background: rgba(219,68,55,.18); color: var(--error-color, #db4437); }
.badge.ok { background: rgba(var(--cn-rgb), .14); color: var(--cn-primary); }
.badge.dir.out { background: rgba(var(--cn-rgb), .14); color: var(--cn-primary); }
.badge.dir.in { background: rgba(76,175,80,.18); color: #2e7d32; }
.badge.rel.high { background: rgba(var(--cn-rgb), .22); color: var(--cn-primary); font-weight: 600; }
.group-head { padding: 12px 14px 0; cursor: pointer; }
.hit { display: flex; gap: 10px; width: 100%; text-align: left; border: 0; background: transparent; color: inherit; font: inherit;
  padding: 8px 14px; cursor: pointer; border-top: 1px solid var(--cn-divider); line-height: 1.5; }
.time { font-variant-numeric: tabular-nums; color: var(--cn-primary); font-size: calc(13px * var(--cn-scale)); flex: none; min-width: 48px; padding-top: 1px; }
.ctx { min-width: 0; }
mark { background: var(--cn-mark); color: var(--cn-mark-text); border-radius: 3px; padding: 0 1px; }
.more { display: block; width: 100%; padding: 12px; border: 0; background: transparent; color: var(--cn-primary); font: inherit; cursor: pointer; }
.empty { padding: 32px 16px; text-align: center; color: var(--cn-text2); line-height: 1.6; }
.detail .card { display: flex; flex-direction: column; height: 100%; min-height: 360px; overflow: hidden; }
.dhead { padding: 12px 14px 0; display: flex; align-items: flex-start; gap: 6px; }
.dhead .t { flex: 1; min-width: 0; }
.dhead h2 { font-size: calc(18px * var(--cn-scale)); font-weight: 500; margin: 6px 0 2px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.dhead .title { font-size: calc(15px * var(--cn-scale)); }
.player { padding: 10px 14px; border-bottom: 1px solid var(--cn-divider); display: flex; flex-direction: column; gap: 8px; }
audio { width: 100%; }
.controls { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; font-size: 13px; }
.dlrow { display: flex; gap: 6px; margin: 6px 0; font-size: 13px; }
.dlrow .chip:disabled { opacity: .6; }
.controls .chip { padding: 3px 10px; }
.controls label { display: inline-flex; align-items: center; gap: 4px; color: var(--cn-text2); cursor: pointer; }
.controls .grow { flex: 1; }
.finder { display: flex; align-items: center; gap: 2px; color: var(--cn-text2); }
.warn { font-size: 13px; color: var(--cn-text2); padding: 8px 14px 0; }
.err { color: var(--error-color, #db4437); }
.lines { overflow-y: auto; flex: 1; padding: 6px 0 24px; }
.line { display: flex; gap: 10px; padding: 6px 14px; cursor: pointer; line-height: 1.6; border-left: 3px solid transparent;
  content-visibility: auto; contain-intrinsic-size: auto 44px; }
.line.editing { content-visibility: visible; }
.line:hover { background: rgba(127,127,127,.08); }
.line.now { background: rgba(var(--cn-rgb), .12); border-left-color: var(--cn-primary); }
.line.focus { outline: 2px solid var(--cn-mark); outline-offset: -2px; }
.line.failed .txt { opacity: .6; font-style: italic; }
.line .txt { flex: 1; min-width: 0; }
.turn + .turn { margin-top: 2px; }
.turn .sp { display: inline-block; font-size: 11px; line-height: 1.5; padding: 0 7px; margin-right: 6px; border-radius: 9px;
  background: rgba(127,127,127,.18); color: var(--cn-text2); vertical-align: 1px; }
.turn.me .sp { background: var(--cn-primary); color: var(--cn-on-primary); }
.person { padding: 12px 14px; margin-bottom: 10px; line-height: 1.6; }
.person .pname { font-size: 16px; font-weight: 600; }
.person .label { font-size: 12px; color: var(--cn-text2); margin-top: 8px; }
.person ul { margin: 2px 0 0; padding-left: 20px; }
.person .plink { background: none; border: 0; padding: 0; color: inherit; font: inherit; text-align: left; cursor: pointer; }
.person .plink:hover { text-decoration: underline; }
.person .prow { display: flex; gap: 8px; align-items: center; flex-wrap: wrap; margin-top: 6px; }
.line button.ed { width: 28px; height: 28px; opacity: 0; flex: none; color: var(--cn-text2); }
.line:hover button.ed, .line button.ed:focus { opacity: 1; }
@media (hover: none) { .line button.ed { opacity: .55; } }
.line.user .txt { text-decoration: underline solid rgba(var(--cn-rgb), .7); text-underline-offset: 4px; }
.line.editing { cursor: default; background: rgba(var(--cn-rgb), .06); }
.editor { flex: 1; min-width: 0; display: flex; flex-direction: column; gap: 6px; }
.editor textarea { width: 100%; min-height: 72px; resize: vertical; font: inherit; line-height: 1.6; color: var(--cn-text);
  background: var(--cn-card); border: 1px solid var(--cn-primary); border-radius: 8px; padding: 6px 8px; }
.editor .raw { font-size: calc(12px * var(--cn-scale)); color: var(--cn-text2); }
.editor .btns { display: flex; gap: 6px; flex-wrap: wrap; align-items: center; }
.editor .hint { font-size: 12px; color: var(--cn-text2); margin-left: auto; }
.line.fixed .txt { text-decoration: underline dotted rgba(var(--cn-rgb), .55); text-underline-offset: 4px; }
.star { color: #f5b301; flex: none; }
[hidden] { display: none !important; }
.imp { font-size: 11px; font-weight: 600; line-height: 16px; min-width: 16px; text-align: center; padding: 0 5px;
  border: 1px solid var(--cn-divider); border-radius: 9px; color: var(--cn-text2); flex: none; white-space: nowrap; }
.imp.i4 { color: var(--cn-primary); border-color: var(--cn-primary); }
.imp.i5 { color: #fff; background: var(--cn-primary); border-color: var(--cn-primary); }
.imp.i1 { opacity: .55; }
.sel { border: 1px solid var(--cn-divider); background: var(--cn-card); color: inherit; border-radius: 16px;
  padding: 3px 8px; font: inherit; font-size: 13px; cursor: pointer; max-width: 180px; }
.sel.on { border-color: var(--cn-primary); color: var(--cn-primary); }
.num { width: 56px; border: 1px solid var(--cn-divider); background: var(--cn-card); color: inherit; border-radius: 8px;
  padding: 3px 6px; font: inherit; font-size: 13px; text-align: right; }
.improw .parts { flex-basis: 100%; font-size: 12px; }
.improw { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; padding: 8px 14px 0; font-size: 13px; color: var(--cn-text2); }
.improw .gap { flex: 1; }
.chip.danger { border-color: var(--error-color, #db4437); color: var(--error-color, #db4437); background: none; }
.archbar { font-size: 13px; color: var(--cn-text2); align-items: center; }
button.icon.on { color: #f5b301; }
.chip.who { display: inline-flex; align-items: center; gap: 4px; }
.sum { padding: 10px 14px 0; line-height: 1.6; }
.sum .label { font-size: 12px; color: var(--cn-text2); margin-bottom: 2px; }
.sum ul { margin: 2px 0 0; padding-left: 20px; }
.memo { padding: 8px 14px 0; }
.memo textarea { width: 100%; min-height: 34px; resize: vertical; font: inherit; color: var(--cn-text); background: transparent;
  border: 1px solid var(--cn-divider); border-radius: 8px; padding: 6px 8px; }
.memo textarea:focus { outline: 0; border-color: var(--cn-primary); }
.menu.wide { width: 360px; max-width: calc(100vw - 16px); max-height: 70vh; overflow-y: auto; }
.gl-form { display: flex; gap: 6px; align-items: center; margin-bottom: 8px; }
.gl-form input { flex: 1; min-width: 0; font: inherit; color: var(--cn-text); background: transparent; border: 1px solid var(--cn-divider);
  border-radius: 8px; padding: 6px 8px; }
.gl-row { display: flex; align-items: center; gap: 6px; padding: 4px 0; border-top: 1px solid var(--cn-divider); }
.gl-row span { flex: 1; min-width: 0; overflow-wrap: anywhere; }
.gl-row button.icon { width: 30px; height: 30px; }
.gl-msg { font-size: 12px; color: var(--cn-text2); min-height: 16px; margin-bottom: 4px; }
.gl-row small { color: var(--cn-text2); }
.menu h3.sub { margin-top: 12px; }
.set-field { display: flex; flex-direction: column; gap: 4px; margin-bottom: 12px; }
.set-field > span { font-size: 13px; font-weight: 500; }
.set-field small { font-size: 12px; color: var(--cn-text2); line-height: 1.5; }
.set-field select, .set-field input[type="number"] { font: inherit; color: var(--cn-text); background: var(--cn-card);
  border: 1px solid var(--cn-divider); border-radius: 8px; padding: 7px 8px; width: 100%; color-scheme: light dark; }
.set-targets { display: flex; flex-direction: column; max-height: 190px; overflow-y: auto; border: 1px solid var(--cn-divider);
  border-radius: 8px; padding: 4px 8px; }
.set-targets label { display: flex; align-items: center; gap: 8px; padding: 5px 0; cursor: pointer; overflow-wrap: anywhere; }
.set-inline { display: flex; gap: 6px; align-items: center; flex-wrap: wrap; }
.set-inline input[type="number"] { width: 96px; }
.set-foot { display: flex; align-items: center; gap: 8px; }
.set-foot .gl-msg { flex: 1; margin: 0; }
.rep { display: flex; gap: 6px; align-items: center; flex-wrap: wrap; padding: 8px 14px 0; }
.rep input { flex: 1; min-width: 90px; font: inherit; color: var(--cn-text); background: transparent; border: 1px solid var(--cn-divider);
  border-radius: 8px; padding: 6px 8px; }
.rep .gl-msg { flex-basis: 100%; margin: 0; }
.placeholder { display: flex; align-items: center; justify-content: center; height: 100%; color: var(--cn-text2); text-align: center; padding: 24px; line-height: 1.6; }
`;

class HaCallNotePanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._started = false;
    this._narrow = false;
    this._prefs = loadPrefs();
    this._mode = "text"; // "text": transcript search, "name": file name / person / title
    this._query = "";
    this._kind = "";
    this._from = "";
    this._to = "";
    this._who = ""; // only this person's recordings
    this._starred = false;
    this._minImp = 0; // only this importance and above; 0 = all
    this._category = ""; // only this category, or one finer kind of it
    this._direction = ""; // only calls the owner made ('out') or got ('in')
    this._meanInfo = null; // how the last meaning search was answered
    this._archived = false; // looking at the recordings that were put away
    this._people = null; // list of people while the "상대별" view is open
    this._recordings = [];
    this._hasMore = false;
    this._hits = null;
    this._detail = null; // { rec, segments, keyword, focusIdx, matches, matchPos }
    this._loadToken = 0;
    this._detailToken = 0;
  }

  set hass(hass) {
    this._hass = hass;
    if (this._menu) this._menu.hass = hass;
    if (!this._started) {
      this._started = true;
      this._build();
      this._refreshStats();
      this._run();
    }
  }

  get hass() {
    return this._hass;
  }

  set narrow(value) {
    this._narrow = !!value;
    if (this._menu) this._menu.narrow = this._narrow;
    this._applyLayout();
  }

  set panel(_value) {}

  connectedCallback() {
    this._statsTimer = setInterval(() => this._refreshStats(), 60000);
    this._onResize = () => this._applyLayout();
    window.addEventListener("resize", this._onResize);
    if (window.ResizeObserver) {
      this._sizeWatch = new ResizeObserver(() => this._applyLayout());
      this._sizeWatch.observe(this);
    }
    // Phone: the system back button closes the open recording instead of leaving the panel.
    this._onPop = () => {
      if (this._detail) this._closeDetail(true);
    };
    window.addEventListener("popstate", this._onPop);
  }

  disconnectedCallback() {
    clearInterval(this._statsTimer);
    window.removeEventListener("resize", this._onResize);
    window.removeEventListener("popstate", this._onPop);
    this._sizeWatch?.disconnect();
  }

  _ws(msg) {
    return this._hass.callWS(msg);
  }

  _savePrefs() {
    try {
      localStorage.setItem(STORE, JSON.stringify(this._prefs));
    } catch (_err) {
      /* private mode: keep the choice for this visit only */
    }
  }

  _$(id) {
    return this.shadowRoot.getElementById(id);
  }

  _build() {
    const root = this.shadowRoot;
    root.innerHTML = `
      <style>${STYLE}</style>
      <div class="app" id="app">
        <header><span id="menu"></span><h1>통화 노트</h1><span class="stats" id="stats"></span>
          <button class="icon" id="glossBtn" title="자주 틀리는 단어 사전"><ha-icon icon="mdi:book-edit-outline"></ha-icon></button>
          <button class="icon" id="themeBtn" title="테마"><ha-icon icon="mdi:palette-outline"></ha-icon></button>
          <button class="icon" id="setBtn" title="할 일·일정·알림 설정"><ha-icon icon="mdi:cog-outline"></ha-icon></button>
          <button class="icon" id="refresh" title="새로 고침"><ha-icon icon="mdi:refresh"></ha-icon></button>
          <div class="menu" id="themeMenu" hidden></div>
          <div class="menu wide" id="glossMenu" hidden></div>
          <div class="menu wide" id="setMenu" hidden></div>
          <div class="scrim" id="scrim" hidden></div>
        </header>
        <div class="toolbar">
          <div class="search">
            <div class="mode" id="mode">
              <button data-mode="text" class="on" title="대본 내용에서 찾기">내용</button>
              <button data-mode="name" title="파일 이름·상대·제목에서 찾기">이름</button>
              <button data-mode="mean" id="meanMode" title="낱말이 달라도 그 얘기를 한 녹음 찾기. 무슨 얘기였는지 짧게 적어요 (예: ${MEAN_EXAMPLES})" hidden>뜻</button>
            </div>
            <input id="q" type="search" autocomplete="off" enterkeyhint="search">
            <button class="icon" id="clear" title="지우기" hidden><ha-icon icon="mdi:close"></ha-icon></button>
            <button class="icon" id="go" title="찾기"><ha-icon icon="mdi:magnify"></ha-icon></button>
          </div>
          <div class="row" id="kinds">
            <button class="chip on" data-kind="">전체</button>
            <button class="chip" data-kind="call">통화</button>
            <button class="chip" data-kind="voice">음성 메모</button>
            <button class="chip" data-kind="other">기타</button>
            <button class="chip" id="starChip" data-star="1" title="별표한 녹음만">★ 별표</button>
            <button class="chip" id="moreChip" data-more="1" aria-expanded="false" title="중요도·종류·발신수신·정리함·상대별·날짜 조건">조건 ▾</button>
            <select class="sel xtra" id="impSel" title="고른 점수 이상인 녹음만 보기"><option value="">중요도 전체</option>${IMPORTANCE_STEPS.map((n) => `<option value="${n}">${n}점 이상</option>`).join("")}</select>
            <select class="sel xtra" id="catSel" title="통화 종류로 골라 보기"><option value="">종류 전체</option></select>
            <select class="sel xtra" id="dirSel" title="내가 건 전화인지 받은 전화인지로 골라 보기 (첫 마디로 추정한 것 포함)"><option value="">발신·수신 전체</option><option value="out">↗ 내가 건 전화</option><option value="in">↙ 받은 전화</option></select>
            <button class="chip xtra" id="archChip" data-arch="1" title="다시 볼 필요 없다고 정리된 녹음 (광고·스팸·내용 없음 등)">정리함</button>
            <button class="chip xtra" id="peopleChip" data-people="1" title="상대별로 모아 보기">상대별</button>
            <button class="chip who on" id="whoChip" data-clearwho="1" title="이 상대만 보는 중. 누르면 해제" hidden></button>
            <span class="sep xtra"></span>
            <button class="chip xtra on" data-preset="all">모든 날짜</button>
            <button class="chip xtra" data-preset="today">오늘</button>
            <button class="chip xtra" data-preset="week">최근 7일</button>
            <button class="chip xtra" data-preset="month">이번 달</button>
            <button class="chip xtra" data-preset="year">올해</button>
            <span class="dates xtra"><input type="date" id="from" title="시작 날짜"> ~ <input type="date" id="to" title="끝 날짜"></span>
            <span class="note" id="note"></span>
          </div>
          <div class="row archbar" id="archBar" hidden></div>
        </div>
        <div class="body" id="body">
          <div class="list" id="list"></div>
          <div class="detail" id="detail">${this._placeholder()}</div>
        </div>
        <div class="toast" id="toast" role="status" hidden></div>
      </div>`;
    this._applyTheme();
    this._setPlaceholder();
    this._labelButtons(root);

    this._menu = document.createElement("ha-menu-button");
    this._menu.hass = this._hass;
    this._menu.narrow = this._narrow;
    this._$("menu").appendChild(this._menu);

    const input = this._$("q");
    const clear = this._$("clear");
    input.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") this._submit();
      if (ev.key === "Escape") {
        input.value = "";
        this._submit();
      }
    });
    input.addEventListener("input", () => {
      clear.hidden = !input.value;
      if (!input.value && this._query) this._submit();
    });
    clear.addEventListener("click", () => {
      input.value = "";
      clear.hidden = true;
      this._submit();
      input.focus();
    });
    this._$("go").addEventListener("click", () => this._submit());
    this._$("mode").addEventListener("click", (ev) => {
      const b = ev.target.closest("button");
      if (!b || b.dataset.mode === this._mode) return;
      this._mode = b.dataset.mode;
      this._$("mode").querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b));
      this._setPlaceholder();
      if (this._query) this._run();
    });
    this._$("refresh").addEventListener("click", () => {
      this._refreshStats();
      this._run();
    });
    this._$("archBar").addEventListener("click", (ev) => {
      const b = ev.target.closest("[data-purge]");
      if (b) this._renderArchBar(b.dataset.purge);
    });
    this._$("kinds").addEventListener("change", (ev) => {
      const sel = ev.target.closest(".sel");
      if (!sel) return;
      if (sel.id === "impSel") this._minImp = Number(sel.value) || 0;
      else if (sel.id === "dirSel") this._direction = sel.value;
      else this._category = sel.value;
      sel.classList.toggle("on", !!sel.value);
      this._run();
    });
    this._$("stats").addEventListener("click", (ev) => {
      ev.stopPropagation();
      this._$("stats").classList.toggle("open");
    });
    this._$("scrim").addEventListener("click", (ev) => {
      ev.stopPropagation();
      this._closeMenus();
    });
    this._$("detail").addEventListener("click", (ev) => {
      if (ev.target.closest("[data-back]")) this._goBack();
    });
    for (const name of ["wheel", "touchmove"]) {
      this._$("detail").addEventListener(name, () => { this._userScrollAt = Date.now(); }, { passive: true });
    }
    this._$("kinds").addEventListener("click", (ev) => {
      const chip = ev.target.closest(".chip");
      if (!chip) return;
      if (chip.dataset.more) {
        const open = this._$("kinds").classList.toggle("open");
        chip.setAttribute("aria-expanded", String(open));
        this._syncMoreChip();
        return;
      }
      if (chip.dataset.arch) {
        this._archived = !this._archived;
        chip.classList.toggle("on", this._archived);
        this._renderArchBar();
        this._refreshCategories();
      }
      if (chip.dataset.kind !== undefined) {
        this._kind = chip.dataset.kind;
        this._$("kinds").querySelectorAll("[data-kind]").forEach((c) => c.classList.toggle("on", c === chip));
      } else if (chip.dataset.star) {
        this._starred = !this._starred;
        chip.classList.toggle("on", this._starred);
      } else if (chip.dataset.people) {
        this._setPeopleView(!this._people);
        return;
      } else if (chip.dataset.clearwho) {
        this._setWho("");
        return;
      } else if (chip.dataset.preset) {
        [this._from, this._to] = datePreset(chip.dataset.preset);
        this._$("from").value = this._from;
        this._$("to").value = this._to;
        this._markPreset(chip.dataset.preset);
      }
      this._run();
    });
    for (const id of ["from", "to"]) {
      this._$(id).addEventListener("change", () => {
        this._from = this._$("from").value;
        this._to = this._$("to").value;
        if (this._from && this._to && this._from > this._to) {
          [this._from, this._to] = [this._to, this._from];
          this._$("from").value = this._from;
          this._$("to").value = this._to;
        }
        this._markPreset(this._from || this._to ? "" : "all");
        this._run();
      });
    }
    this._$("themeBtn").addEventListener("click", (ev) => {
      ev.stopPropagation();
      this._toggleThemeMenu();
    });
    this._$("themeMenu").addEventListener("click", (ev) => {
      ev.stopPropagation();
      const b = ev.target.closest("button");
      if (!b) return;
      if (b.dataset.theme) this._prefs.theme = b.dataset.theme;
      if (b.dataset.font) this._prefs.font = b.dataset.font;
      this._savePrefs();
      this._applyTheme();
      this._renderThemeMenu();
    });
    this._$("setBtn").addEventListener("click", (ev) => {
      ev.stopPropagation();
      if (this._toggleMenu("setMenu")) {
        this._$("setMenu").innerHTML = `<div class="gl-msg">불러오는 중…</div>`;
        this._renderSettings();
      }
    });
    this._$("setMenu").addEventListener("click", (ev) => {
      ev.stopPropagation();
      const b = ev.target.closest("button");
      if (b?.id === "setSave") this._saveSettings();
      else if (b?.dataset.hours) this._$("setHours").value = b.dataset.hours;
    });
    this._$("glossBtn").addEventListener("click", (ev) => {
      ev.stopPropagation();
      if (this._toggleMenu("glossMenu")) {
        this._$("glossMenu").innerHTML = `<div class="gl-msg">불러오는 중…</div>`;
        this._renderGlossary();
      }
    });
    this._$("glossMenu").addEventListener("click", (ev) => {
      ev.stopPropagation();
      const b = ev.target.closest("button");
      if (b?.id === "glAdd") this._glossarySave();
      else if (b?.dataset.sug !== undefined) {
        const sug = this._suggestions?.[Number(b.dataset.sug)];
        if (sug) this._glossaryAdd(sug.wrong, sug.right);
      }
      else if (b?.dataset.del !== undefined) this._glossaryDelete(this._glossary[Number(b.dataset.del)]?.wrong);
    });
    this._$("glossMenu").addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" && ev.target.tagName === "INPUT") this._glossarySave();
    });
    this.shadowRoot.addEventListener("click", () => this._$("stats").classList.remove("open"));
    this.shadowRoot.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape" && !this._$("scrim").hidden) this._closeMenus();
    });
    this._$("themeMenu").addEventListener("click", (ev) => ev.stopPropagation());
    this._$("list").addEventListener("click", (ev) => this._onListClick(ev));
    this._$("list").addEventListener("change", (ev) => {
      if (ev.target.id === "personRule" && this._who) this._setRule(this._who, ev.target.value);
    });
    this._applyLayout();
  }

  _placeholder() {
    return `<div class="card"><div class="placeholder">왼쪽에서 녹음이나 검색 결과를 고르면<br>여기서 대본을 보고 바로 들을 수 있어요.</div></div>`;
  }

  _setPlaceholder() {
    this._$("q").placeholder =
      { text: "대본에서 찾을 말 (예: 냉장고, 보일러 수리)", mean: "무슨 얘기였는지 짧게 (예: 치과 예약 변경, 택배가 안 와서 문의)" }[this._mode] ||
      "파일 이름·상대 이름·제목·요약·메모로 찾기";
  }

  _markPreset(name) {
    this._$("kinds").querySelectorAll("[data-preset]").forEach((c) => c.classList.toggle("on", c.dataset.preset === name));
  }

  _applyTheme() {
    this._$("app").setAttribute("style", themeVars(this._prefs.theme, this._prefs.font));
  }

  _toggleThemeMenu() {
    if (this._toggleMenu("themeMenu")) this._renderThemeMenu();
  }

  // One header menu at a time. A tap outside only closes it: the dimmed layer
  // takes the tap, so nothing underneath is pressed by accident.
  _toggleMenu(id) {
    const open = this._$(id).hidden;
    this._closeMenus();
    this._$(id).hidden = !open;
    this._$("scrim").hidden = !open;
    return open;
  }

  _closeMenus() {
    for (const id of ["themeMenu", "glossMenu", "setMenu"]) this._$(id).hidden = true;
    this._$("scrim").hidden = true;
  }

  _toast(text, bad = false) {
    const el = this._$("toast");
    if (!el) return;
    el.textContent = text;
    el.className = `toast${bad ? " err" : ""}`;
    el.hidden = false;
    clearTimeout(this._toastTimer);
    this._toastTimer = setTimeout(() => { el.hidden = true; }, bad ? 4000 : 2200);
  }

  // Phone: the extra conditions are folded away; the chip says how many are on.
  _syncMoreChip() {
    const chip = this._$("moreChip");
    if (!chip) return;
    const on = [this._minImp, this._category, this._direction, this._archived, this._people, this._from || this._to].filter(Boolean).length;
    const open = this._$("kinds").classList.contains("open");
    chip.textContent = `조건${on ? ` ${on}` : ""} ${open ? "▴" : "▾"}`;
    chip.classList.toggle("on", on > 0 && !open);
  }

  // Screen readers and long-press help read aria-label; the buttons only had a hover title.
  _labelButtons(root) {
    root.querySelectorAll("button[title]:not([aria-label])").forEach((b) => b.setAttribute("aria-label", b.title));
  }

  _renderThemeMenu() {
    const swatches = Object.entries(THEMES)
      .map(([key, t]) => {
        const colour = t.bg
          ? `background: linear-gradient(135deg, ${t.bg} 0 50%, ${t.primary} 50% 100%)`
          : "background: conic-gradient(var(--primary-color) 0 25%, var(--card-background-color) 0 50%, var(--primary-background-color) 0 75%, var(--accent-color, #ff9800) 0)";
        return `<button class="swatch${this._prefs.theme === key ? " on" : ""}" data-theme="${key}"><i style="${colour}"></i>${esc(t.label)}</button>`;
      })
      .join("");
    const fonts = Object.keys(FONT_SCALES)
      .map((f) => `<button class="chip${this._prefs.font === f ? " on" : ""}" data-font="${esc(f)}">${esc(f)}</button>`)
      .join("");
    this._$("themeMenu").innerHTML = `<h3>테마</h3><div class="grid">${swatches}</div><h3>글자 크기</h3><div class="row">${fonts}</div>`;
  }

  _applyLayout() {
    const body = this._$("body");
    if (!body) return;
    // The panel's own width: with Home Assistant's sidebar open it is much narrower than the window.
    const width = this.getBoundingClientRect().width || window.innerWidth;
    const narrow = width < 800;
    body.classList.toggle("narrow", narrow);
    this._$("app").classList.toggle("narrow", narrow);
    body.classList.toggle("has-detail", !!this._detail);
    const manage = this._$("manage");
    if (manage && !narrow) manage.open = true;
    this._fitDetail();
  }

  // Let the open recording scroll as one page when its transcript box would be too short to read.
  _fitDetail() {
    const detail = this._$("detail");
    const lines = this._$("lines");
    if (!detail) return;
    detail.classList.remove("flow");
    if (!lines) return;
    const narrow = this._$("body").classList.contains("narrow");
    if (narrow || lines.clientHeight < MIN_LINES_HEIGHT) detail.classList.add("flow");
  }

  async _refreshStats() {
    try {
      const s = await this._ws({ type: `${DOMAIN}/stats` });
      const parts = [`완료 ${s.done.toLocaleString()}`];
      if (s.refined) parts.push(`제목 ${s.refined.toLocaleString()}`);
      if (s.pending) parts.push(`대기 ${s.pending.toLocaleString()}`);
      if (s.error) parts.push(`오류 ${s.error.toLocaleString()}`);
      if (s.failed_segments) parts.push(`못 알아들은 곳 ${s.failed_segments.toLocaleString()}`);
      if (s.archived) parts.push(`정리함 ${s.archived.toLocaleString()}`);
      if (s.redo) parts.push(`다시 받아쓰기 대기 ${s.redo.toLocaleString()}`);
      if (s.last_backup) parts.push(`백업 ${s.last_backup.slice(5).replace("-", "/")}`);
      const eng = { down: "⚠ 음성 인식 엔진이 꺼져 있어 기다리는 중", fallback: "⚠ 주 엔진이 꺼져 있어 최근 녹음은 예비 엔진으로 받아쓰는 중 (주 엔진이 켜지면 다시 받아써요)", storage: "⚠ 녹음 폴더를 읽을 수 없어 기다리는 중", waking: "엔진 PC를 켜는 중 · 켜지면 바로 받아써요", asleep: "엔진 PC는 꺼 둠 · 새 녹음이 오면 자동으로 켜요" }[s.engine?.state];
      if (eng) parts.unshift(eng); // first, so a narrow header does not cut it off
      if (s.engine?.purge_days) parts.push(`정리함 음성은 ${s.engine.purge_days}일 뒤 자동 삭제`);
      const mean = this._$("meanMode");
      if (mean) mean.hidden = !s.engine?.semantic;
      this._$("stats").textContent = parts.join(" · ");
      this._$("stats").title = "누르면 전부 보여요";
    } catch (_err) {
      /* stats are decoration; the list shows the real error */
    }
    this._refreshCategories();
  }

  // The category filter lists only categories that hold recordings, with how many.
  async _refreshCategories() {
    const sel = this._$("catSel");
    if (!sel) return;
    try {
      if (!this._taxonomyLoaded) {
        const tax = await this._ws({ type: `${DOMAIN}/taxonomy` });
        TAXONOMY = tax.taxonomy;
        for (const c of TAXONOMY) {
          CATEGORY_LABEL[c.category] = c.label;
          for (const s of c.subs) SUB_LABEL[s.subcategory] = s.label;
        }
        this._taxonomyLoaded = true;
        if (!this._people && (this._recordings.length || this._hits)) this._renderList();
        if (!this._$("impRow")?.querySelector("[data-del='audio'], [data-del='all']")) this._renderImpRow();
      }
      const res = await this._ws({ type: `${DOMAIN}/categories`, archived: this._archived });
      const counts = {};
      for (const c of res.categories) {
        counts[c.category] = c.count;
        for (const s of c.subs || []) counts[s.subcategory] = s.count;
      }
      const html = `<option value="">종류 전체</option>` + categoryOptions(this._category, counts);
      // Every minute: leave the box alone when nothing changed or while it is being used.
      if (html === this._catHtml || this.shadowRoot.activeElement === sel) return;
      this._catHtml = html;
      sel.innerHTML = html;
      sel.value = this._category;
    } catch (_err) {
      /* the filter keeps its old options */
    }
  }

  _filters() {
    const f = {};
    if (this._kind) f.kind = this._kind;
    if (this._from) f.date_from = this._from;
    if (this._to) f.date_to = this._to;
    if (this._who) f.who = this._who;
    if (this._starred) f.starred = true;
    if (this._minImp) f.min_importance = this._minImp;
    if (this._category) f.category = this._category;
    if (this._direction) f.direction = this._direction;
    if (this._archived) f.archived = true;
    return f;
  }

  // ---- put away / importance / deleting audio --------------------------

  async _renderArchBar(step = "") {
    const bar = this._$("archBar");
    bar.hidden = !this._archived;
    if (!this._archived) return;
    const type = `${DOMAIN}/delete_archived_audio`;
    try {
      if (step === "ask") {
        const r = await this._ws({ type });
        bar.innerHTML = r.count
          ? `<span>정리함의 음성 파일 ${r.count.toLocaleString()}개 (${megabytes(r.bytes)})를 지울까요? 대본은 남아요. 지운 파일은 되돌릴 수 없어요. 별표한 녹음은 빼요.</span>
             <button class="chip danger" data-purge="go">지우기</button><button class="chip" data-purge="">취소</button>`
          : `<span>정리함에 지울 음성 파일이 없어요.</span>`;
        return;
      }
      if (step === "go") {
        bar.innerHTML = `<span>지우는 중…</span>`;
        const r = await this._ws({ type, confirm: true });
        bar.innerHTML = `<span>음성 파일 ${r.count.toLocaleString()}개 (${megabytes(r.bytes)})를 지웠어요.</span>`;
        this._refreshStats();
        this._run();
        return;
      }
    } catch (err) {
      bar.innerHTML = `<span class="err">지우지 못했어요: ${esc(err.message || err)}</span>`;
      return;
    }
    bar.innerHTML = `<span>다시 볼 필요 없다고 정리된 녹음이에요. 목록과 검색에는 나오지 않아요.</span>
      <button class="chip" data-purge="ask">정리함의 음성 파일 모두 삭제</button>`;
  }

  _renderImpRow(confirm = false) {
    const row = this._$("impRow");
    const rec = this._detail?.rec;
    if (!row || !rec) return;
    const sum = this._$("manageSum");
    if (sum) {
      const kind = SUB_LABEL[rec.subcategory] || CATEGORY_LABEL[rec.category] || "종류 없음";
      sum.innerHTML = `<b>중요도 ${rec.importance || "–"}</b> · ${esc(kind)}${rec.archived === 1 ? " · 정리함" : ""} · 눌러서 바꾸기·정리·삭제`;
    }
    if (confirm) {
      row.innerHTML = `<span>음성 파일을 지우면 되돌릴 수 없어요.</span>
        <button class="chip danger" data-del="audio" title="대본·요약은 남아서 계속 검색돼요">음성만 삭제 (대본 유지)</button>
        <button class="chip danger" data-del="all" title="대본·요약·메모까지 모두 지워요">대본까지 모두 삭제</button>
        <button class="chip" data-del="no">취소</button>`;
      return;
    }
    const by = { user: "직접 정함", claude: "자동 판정", auto: "내용 없음", rule: "상대 규칙" }[rec.importance_by] || "아직 판정 전";
    const cats = categoryOptions(rec.subcategory || rec.category || "", null);
    const dirBy = { guess: "첫 마디로 추정한 값이에요. 틀렸으면 바꿔 주세요", claude: "다듬기에서 내용으로 판단한 값이에요", user: "직접 정한 값이에요" }[rec.direction_by] || "아직 모름";
    const dirSel = rec.kind === "call"
      ? `<select class="sel" id="dirSet" title="누가 건 전화인지 · ${dirBy}">
          <option value="">발신·수신 모름</option>
          ${Object.entries(DIRECTION_LABEL).map(([key, label]) => `<option value="${key}"${rec.direction === key ? " selected" : ""}>${key === "out" ? "↗" : "↙"} ${label}${rec.direction === key && rec.direction_by === "guess" ? " (추정)" : ""}</option>`).join("")}
        </select>`
      : "";
    let parts = "";
    try {
      const p = rec.importance_parts ? JSON.parse(rec.importance_parts) : null;
      if (p) {
        parts = `<div class="parts">${Object.entries(PART_LABEL)
          .filter(([key]) => key in p)
          .map(([key, [label, top]]) => `${label} ${Number(p[key])}/${top}`)
          .join(" · ")}</div>`;
      }
    } catch (_err) {
      parts = "";
    }
    row.innerHTML = `<span title="15 이하: 정리함 · 36~55: 보통 · 56 이상: 중요 · 76 이상: 꼭 보관">중요도</span>
      <input class="num" id="impNum" type="number" min="1" max="100" inputmode="numeric" value="${rec.importance || ""}" placeholder="–" title="1~100 사이로 직접 정해요. 비우면 지워요">
      <span>/100 · ${by}</span>
      <select class="sel" id="catSet" title="통화 종류 (└ 는 더 자세한 종류)"><option value="">종류 없음</option>${cats}</select>${dirSel}<span class="gap"></span>
      <button class="chip${rec.archived === 1 ? " on" : ""}" id="archBtn" title="목록과 검색에서 빼요. 정리함에서 다시 꺼낼 수 있어요">${rec.archived === 1 ? "정리함에서 꺼내기" : "정리함으로"}</button>
      ${rec.who ? ruleSelect("ruleSet", rec.rule, rec.rule_by) : ""}
      ${rec.audio_deleted_at ? "" : `<button class="chip danger" data-del="ask">음성 파일 삭제</button>`}${parts}`;
  }

  async _onImpChange(ev) {
    const rec = this._detail?.rec;
    const t = ev.target;
    if (!rec || !t) return;
    try {
      if (t.id === "ruleSet") {
        if (!(await this._setRule(rec.who, t.value))) throw new Error("규칙을 저장하지 못했어요");
        // The rule can change the score and put the recording away: read those again, keep the player.
        const data = await this._ws({ type: `${DOMAIN}/transcript`, recording_id: rec.id });
        if (this._detail?.rec.id === rec.id) {
          this._detail.rec = data.recording;
          this._renderImpRow();
        }
        return;
      }
      if (t.id === "impNum") {
        const n = Math.round(Number(t.value));
        const importance = t.value.trim() === "" || !n ? 0 : Math.max(1, Math.min(100, n));
        await this._ws({ type: `${DOMAIN}/set_mark`, recording_id: rec.id, importance });
        Object.assign(rec, { importance: importance || null, importance_by: importance ? "user" : null, importance_parts: null });
      } else if (t.id === "catSet") {
        await this._ws({ type: `${DOMAIN}/set_mark`, recording_id: rec.id, category: t.value });
        Object.assign(rec, {
          category: t.value.split(".")[0] || null,
          subcategory: t.value.includes(".") ? t.value : null,
          category_by: t.value ? "user" : null,
        });
        this._refreshCategories();
      } else if (t.id === "dirSet") {
        await this._ws({ type: `${DOMAIN}/set_mark`, recording_id: rec.id, direction: t.value });
        Object.assign(rec, { direction: t.value || null, direction_by: "user" });
      } else {
        return;
      }
      for (const r of this._recordings) {
        if (r.id === rec.id) {
          Object.assign(r, {
            importance: rec.importance, importance_by: rec.importance_by, category: rec.category,
            subcategory: rec.subcategory, direction: rec.direction, direction_by: rec.direction_by,
          });
        }
      }
      this._renderImpRow();
      if (!this._people && !this._hits) this._renderList();
    } catch (err) {
      const row = this._$("impRow");
      if (row) row.innerHTML = `<span class="err">하지 못했어요: ${esc(err.message || err)}</span> <button class="chip" data-del="no">확인</button>`;
    }
  }

  async _onImpRow(ev) {
    const b = ev.target.closest("button");
    const rec = this._detail?.rec;
    if (!b || !rec) return;
    try {
      if (b.id === "archBtn") {
        const archived = rec.archived !== 1;
        await this._ws({ type: `${DOMAIN}/set_mark`, recording_id: rec.id, archived });
        rec.archived = archived ? 1 : 0;
        this._renderImpRow();
        this._refreshStats();
        this._refreshKeep();
      } else if (b.dataset.del === "ask") {
        this._renderImpRow(true);
      } else if (b.dataset.del === "no") {
        this._renderImpRow();
      } else if (b.dataset.del) {
        const purge = b.dataset.del === "all";
        await this._ws({ type: `${DOMAIN}/delete_audio`, recording_id: rec.id, purge });
        this._refreshStats();
        if (purge) {
          this._closeDetail();
        } else {
          this._detail.segments = null;
          this._openDetail(rec.id, null, undefined, "");
        }
        this._refreshKeep();
      }
    } catch (err) {
      const row = this._$("impRow");
      if (row) row.innerHTML = `<span class="err">하지 못했어요: ${esc(err.message || err)}</span> <button class="chip" data-del="no">확인</button>`;
    }
  }

  // ---- people ---------------------------------------------------------

  async _setRule(who, rule) {
    try {
      await this._ws({ type: `${DOMAIN}/set_rule`, who, rule });
    } catch (err) {
      this._toast(`규칙을 저장하지 못했어요: ${err.message || err}`, true);
      return false;
    }
    this._refreshStats();
    if (this._who === who) this._loadPerson();
    this._refreshKeep();
    return true;
  }

  async _loadPerson() {
    const who = this._who;
    this._person = null;
    if (!who) return;
    try {
      const person = await this._ws({ type: `${DOMAIN}/person`, who });
      if (this._who !== who) return;
      this._person = person;
      this._showPerson();
    } catch (_err) {
      /* the list below still works without the card */
    }
  }

  // One card about the chosen person, above their recordings.
  _showPerson() {
    const listEl = this._$("list");
    listEl.querySelector(".person")?.remove();
    const p = this._person;
    if (!p || !this._who || p.who !== this._who || this._people) return;
    const cats = (p.categories || []).map((c) => `${CATEGORY_LABEL[c.category] || c.category} ${c.n}`).join(" · ");
    const link = (id, text) => `<button class="plink" data-rec="${id}">${esc(text)}</button>`;
    const todos = (p.todos || []).length
      ? `<div class="label">최근 통화에서 나온 할 일·약속</div><ul>${p.todos.map((t) => `<li>${link(t.recording_id, t.todo)} <span class="meta">${fmtDate(t.started_at)}</span></li>`).join("")}</ul>`
      : "";
    const recent = (p.recent || []).length
      ? `<div class="label">최근 통화</div><ul>${p.recent.map((r) => `<li>${link(r.id, r.title)} <span class="meta">${fmtDate(r.started_at)}</span></li>`).join("")}</ul>`
      : "";
    const html = `<div class="card person">
      <div class="pname">${esc(p.who)}</div>
      <div class="meta">${p.count.toLocaleString()}번${p.total_s ? ` · 모두 ${fmtDuration(p.total_s)}` : ""} · ${fmtDate(p.first_at)} ~ ${fmtDate(p.last_at)}${p.archived ? ` · 정리함 ${p.archived}` : ""}</div>
      ${cats ? `<div class="meta">${esc(cats)}</div>` : ""}
      <div class="prow">${ruleSelect("personRule", p.rule, p.rule_by)}</div>
      ${p.digest ? `<div class="label">이 상대와의 통화 요약</div><div>${esc(p.digest).replace(/\n/g, "<br>")}</div>` : ""}
      ${todos}${recent}
    </div>`;
    listEl.insertAdjacentHTML("afterbegin", html);
  }

  _setWho(name) {
    this._who = name;
    this._loadPerson();
    const chip = this._$("whoChip");
    chip.hidden = !name;
    chip.textContent = name ? `${name} ✕` : "";
    this._setPeopleView(false);
  }

  _setPeopleView(on) {
    this._people = on ? [] : null;
    this._$("peopleChip").classList.toggle("on", on);
    this._run();
  }

  async _loadPeople() {
    const token = ++this._loadToken;
    this._hits = null;
    this._$("list").innerHTML = `<div class="empty">불러오는 중…</div>`;
    try {
      const res = await this._ws({ type: `${DOMAIN}/people` });
      if (token !== this._loadToken || !this._people) return;
      this._people = res.people;
      this._renderPeople();
    } catch (err) {
      if (token === this._loadToken) this._$("list").innerHTML = `<div class="empty err">목록을 불러오지 못했어요: ${esc(err.message || err)}</div>`;
    }
  }

  _renderPeople() {
    const all = this._people || [];
    const q = squash(this._query).toLowerCase();
    // The search box narrows the people list by name.
    const people = all.map((p, i) => ({ p, i })).filter(({ p }) => !q || squash(p.who).toLowerCase().includes(q));
    this._$("note").textContent = all.length ? `상대 ${people.length.toLocaleString()}명${q ? ` / 전체 ${all.length.toLocaleString()}명` : ""}` : "";
    if (!all.length) {
      this._$("list").innerHTML = `<div class="empty">파일 이름에서 상대를 알 수 있는 녹음이 아직 없어요.</div>`;
      return;
    }
    if (!people.length) {
      this._$("list").innerHTML = `<div class="empty">“${esc(this._query)}”이(가) 들어간 상대가 없어요.</div>`;
      return;
    }
    const rows = people
      .map(
        ({ p, i }) => `<button class="rec" data-person="${i}">
          <div class="top"><span class="name">${esc(p.who)}</span>${p.rule ? `<span class="badge">${RULE_LABEL[p.rule] || ""}</span>` : ""}<span class="badge">${p.count.toLocaleString()}번</span></div>
          <div class="meta">최근 ${fmtDate(p.last_at)}${p.total_s ? ` · 모두 ${fmtDuration(p.total_s)}` : ""}</div>
        </button>`,
      )
      .join("");
    this._$("list").innerHTML = `<div class="card">${rows}</div>`;
  }

  // ---- where to-dos, appointments and notices go ----------------------

  async _renderSettings(message = "") {
    const menu = this._$("setMenu");
    let s;
    try {
      s = await this._ws({ type: `${DOMAIN}/settings` });
    } catch (err) {
      menu.innerHTML = `<div class="err">설정을 불러오지 못했어요: ${esc(err.message || err)}</div>`;
      return;
    }
    const pick = (id, list, value, none) =>
      `<select id="${id}"><option value="">${none}</option>${list
        .map((o) => `<option value="${esc(o.value)}"${o.value === value ? " selected" : ""}>${esc(o.label)}</option>`)
        .join("")}${value && !list.some((o) => o.value === value) ? `<option value="${esc(value)}" selected>${esc(value)} (지금은 없음)</option>` : ""}</select>`;
    const targets = s.choices.notify
      .map(
        (o) =>
          `<label><input type="checkbox" value="${esc(o.value)}"${s.notify_targets.includes(o.value) ? " checked" : ""}> ${esc(o.label)}</label>`,
      )
      .join("");
    menu.innerHTML = `<h3>할 일 · 일정 · 알림</h3>
      <div class="gl-msg">Claude로 다듬은 녹음에서 찾은 할 일·약속과 중요 통화 알림을 어디로 보낼지 정해요.</div>
      <label class="set-field"><span>최근 몇 시간 안의 녹음만 보낼까요</span>
        <div class="set-inline"><input type="number" id="setHours" min="1" max="8760" step="1" value="${s.push_hours}"> 시간
          <button class="chip" data-hours="24">하루</button><button class="chip" data-hours="72">3일</button><button class="chip" data-hours="168">일주일</button></div>
        <small>녹음한 지 이 시간이 지난 통화는 다듬어도 할 일·일정·알림으로 보내지 않아요. 패널에는 그대로 보여요.</small></label>
      <label class="set-field"><span>할 일을 넣을 목록</span>${pick("setTodo", s.choices.todo, s.todo_entity, "넣지 않음")}</label>
      <label class="set-field"><span>일정을 넣을 캘린더</span>${pick("setCal", s.choices.calendar, s.calendar_entity, "넣지 않음")}
        <small>아직 지나지 않은 날짜의 약속만 넣어요.</small></label>
      <div class="set-field"><span>중요 통화 알림 받을 곳</span>
        <div class="set-targets" id="setTargets">${targets || `<small>알림을 받을 수 있는 곳이 없어요. 휴대폰에 Home Assistant 앱을 설치하면 여기에 나와요.</small>`}</div>
        <small>여러 곳을 고를 수 있어요. 아무것도 고르지 않으면 알림을 보내지 않아요. 휴대폰 알림은 제조사의 알림 서버를 거쳐요.</small></div>
      <label class="set-field"><span>알림을 보낼 최소 중요도 (1~100)</span>
        <input type="number" id="setMin" min="1" max="100" step="1" value="${s.notify_min_importance}">
        <small>기본 76 (꼭 보관). 이 점수 이상으로 판정된 녹음만 알려요.</small></label>
      <div class="set-foot"><div class="gl-msg" id="setMsg">${esc(message)}</div><button class="chip on" id="setSave">저장</button></div>`;
  }

  async _saveSettings() {
    const msg = this._$("setMsg");
    const hours = Math.round(Number(this._$("setHours").value));
    const least = Math.round(Number(this._$("setMin").value));
    if (!(hours >= 1 && hours <= 8760)) {
      msg.textContent = "시간은 1~8760 사이로 넣어 주세요.";
      return;
    }
    if (!(least >= 1 && least <= 100)) {
      msg.textContent = "중요도는 1~100 사이로 넣어 주세요.";
      return;
    }
    try {
      await this._ws({
        type: `${DOMAIN}/set_settings`,
        push_hours: hours,
        notify_min_importance: least,
        todo_entity: this._$("setTodo").value,
        calendar_entity: this._$("setCal").value,
        notify_targets: [...this._$("setTargets").querySelectorAll("input:checked")].map((c) => c.value),
      });
      await this._renderSettings("저장했어요. 다음에 다듬는 녹음부터 적용돼요.");
    } catch (err) {
      msg.textContent = `저장하지 못했어요: ${err.message || err}`;
    }
  }

  // ---- word list ------------------------------------------------------

  async _renderGlossary(message = "") {
    const menu = this._$("glossMenu");
    try {
      this._glossary = (await this._ws({ type: `${DOMAIN}/glossary_list` })).entries;
    } catch (err) {
      menu.innerHTML = `<div class="err">사전을 불러오지 못했어요: ${esc(err.message || err)}</div>`;
      return;
    }
    try {
      this._suggestions = (await this._ws({ type: `${DOMAIN}/glossary_suggestions` })).suggestions;
    } catch (_err) {
      this._suggestions = [];
    }
    const sugRows = this._suggestions
      .map(
        (e, i) => `<div class="gl-row"><span>${esc(e.wrong)} → <b>${esc(e.right)}</b><br>
          <small>${e.count}번 고침${e.other_lines ? ` · 아직 안 고친 ${e.other_lines.toLocaleString()}줄에 더 있어요` : ""}</small></span>
          <button class="chip" data-sug="${i}">추가</button></div>`,
      )
      .join("");
    const rows = this._glossary
      .map(
        (e, i) => `<div class="gl-row"><span>${esc(e.wrong)} → <b>${esc(e.right)}</b></span>
          <button class="icon" data-del="${i}" title="지우기"><ha-icon icon="mdi:close"></ha-icon></button></div>`,
      )
      .join("");
    menu.innerHTML = `<h3>자주 틀리는 단어 사전</h3>
      <div class="gl-form"><input id="glWrong" placeholder="잘못 적힌 말" maxlength="100"><span>→</span><input id="glRight" placeholder="바른 말" maxlength="100">
        <button class="chip" id="glAdd">추가</button></div>
      <div class="gl-msg" id="glMsg">${esc(message)}</div>
      ${rows || `<div class="gl-msg">아직 등록한 단어가 없어요. 받아쓰기가 늘 똑같이 틀리는 말을 넣어 두면 대본에서 바로 고쳐 보여 줘요. 원문은 그대로 남아요.</div>`}
      ${sugRows ? `<h3 class="sub">추천 — 고친 내용에서 찾았어요</h3><div class="gl-msg">같은 식으로 두 번 넘게 고친 말이에요. 평소에도 쓰는 말이면 넣지 마세요.</div>${sugRows}` : ""}`;
  }

  async _glossarySave() {
    const wrong = this._$("glWrong").value.trim();
    const right = this._$("glRight").value.trim();
    if (!wrong || !right) return;
    try {
      const res = await this._ws({ type: `${DOMAIN}/glossary_set`, wrong, right });
      await this._renderGlossary(`${res.changed_lines.toLocaleString()}줄에 적용했어요.`);
      this._afterGlossary();
    } catch (_err) {
      this._$("glMsg").textContent = "잘못 적힌 말은 두 글자 이상이고, 바른 말과 달라야 해요.";
    }
  }

  async _glossaryAdd(wrong, right) {
    try {
      const res = await this._ws({ type: `${DOMAIN}/glossary_set`, wrong, right });
      await this._renderGlossary(`${res.changed_lines.toLocaleString()}줄에 적용했어요.`);
      this._afterGlossary();
    } catch (_err) {
      const m = this._$("glMsg");
      if (m) m.textContent = "사전에 넣지 못했어요.";
    }
  }

  async _glossaryDelete(wrong) {
    if (!wrong) return;
    try {
      const res = await this._ws({ type: `${DOMAIN}/glossary_delete`, wrong });
      await this._renderGlossary(`지웠어요. ${res.changed_lines.toLocaleString()}줄을 되돌렸어요.`);
      this._afterGlossary();
    } catch (err) {
      this._$("glMsg").textContent = `지우지 못했어요: ${err.message || err}`;
    }
  }

  _afterGlossary() {
    if (this._hits) this._search();
    if (this._detail?.segments) {
      const d = this._detail;
      this._ws({ type: `${DOMAIN}/transcript`, recording_id: d.rec.id })
        .then((data) => {
          if (this._detail !== d) return;
          d.segments = data.segments.filter((s) => s.text || s.text_fixed || s.failed);
          this._renderLines();
          this._onTime(this._$("audio")?.currentTime || 0);
        })
        .catch(() => {});
    }
  }

  // ---- star and memo --------------------------------------------------

  async _toggleStar() {
    const rec = this._detail?.rec;
    if (!rec) return;
    const starred = !rec.starred;
    try {
      await this._ws({ type: `${DOMAIN}/set_mark`, recording_id: rec.id, starred });
    } catch (err) {
      this._toast(`별표를 바꾸지 못했어요: ${err.message || err}`, true);
      return;
    }
    rec.starred = starred ? 1 : null;
    for (const r of this._recordings) if (r.id === rec.id) r.starred = rec.starred;
    for (const h of this._hits || []) if (h.recording_id === rec.id) h.starred = rec.starred;
    const btn = this._$("starBtn");
    if (btn) {
      btn.classList.toggle("on", starred);
      btn.innerHTML = `<ha-icon icon="mdi:${starred ? "star" : "star-outline"}"></ha-icon>`;
    }
    if (!this._people) this._renderList();
  }

  async _saveMemo(text, rec = this._detail?.rec) {
    if (!rec || rec.note === undefined || (rec.note || "") === text.trim()) return;
    if (this._memoBusy === `${rec.id}:${text}`) return; // the same text is already on its way
    this._memoBusy = `${rec.id}:${text}`;
    try {
      await this._ws({ type: `${DOMAIN}/set_mark`, recording_id: rec.id, note: text });
      rec.note = text.trim() || null;
      for (const r of this._recordings) if (r.id === rec.id) r.note = rec.note;
      this._toast("메모를 저장했어요");
    } catch (err) {
      this._toast(`메모를 저장하지 못했어요: ${err.message || err}`, true);
    } finally {
      this._memoBusy = null;
    }
  }

  // A memo that was typed but not left yet (a tap on a button does not always
  // take the focus away on a phone) is saved before the recording is closed.
  _flushMemo() {
    const memo = this._$("memo");
    if (memo && this._detail?.rec) this._saveMemo(memo.value, this._detail.rec);
  }

  _submit() {
    this._query = this._$("q").value.trim();
    this._$("clear").hidden = !this._$("q").value;
    this._run();
  }

  _run() {
    this._syncMoreChip();
    if (this._people) this._loadPeople();
    else if (this._mode === "text" && squash(this._query)) this._search();
    else if (this._mode === "mean" && squash(this._query)) this._searchMeaning();
    else this._loadList(true);
  }

  async _searchMeaning() {
    const token = ++this._loadToken;
    this._hits = null;
    this._$("list").innerHTML = `<div class="empty">그 얘기를 한 녹음을 찾는 중…<br>후보를 하나씩 질문과 맞춰 보느라 10~30초쯤 걸려요.</div>`;
    try {
      const res = await this._ws({ type: `${DOMAIN}/semantic_search`, query: this._query, ...this._filters() });
      if (token !== this._loadToken) return;
      this._recordings = res.recordings;
      this._meanInfo = { reranked: !!res.reranked, offline: res.offline || null };
      this._hasMore = false;
      this._renderList();
    } catch (err) {
      const why = err.code === "server_down" ? "임베딩 서버가 응답하지 않아요. 서버가 켜져 있는지 확인해 주세요." : esc(err.message || err);
      if (token === this._loadToken) this._$("list").innerHTML = `<div class="empty err">뜻으로 찾지 못했어요: ${why}</div>`;
    }
  }

  async _loadList(reset) {
    const token = ++this._loadToken;
    const listEl = this._$("list");
    this._hits = null;
    if (reset) {
      this._recordings = [];
      listEl.innerHTML = `<div class="empty">불러오는 중…</div>`;
    }
    try {
      const msg = { type: `${DOMAIN}/list`, limit: PAGE, offset: this._recordings.length, ...this._filters() };
      if (this._mode === "name" && this._query) msg.name = this._query;
      const res = await this._ws(msg);
      if (token !== this._loadToken) return;
      this._recordings = this._recordings.concat(res.recordings);
      this._hasMore = res.recordings.length === PAGE;
      this._renderList();
    } catch (err) {
      if (token === this._loadToken) listEl.innerHTML = `<div class="empty err">목록을 불러오지 못했어요: ${esc(err.message || err)}</div>`;
    }
  }

  // One recording changed (put away, deleted, rule): read the list again but
  // stay where the owner was, instead of jumping back to the first page.
  async _refreshKeep() {
    if (this._people || this._hits || (this._mode !== "name" && squash(this._query))) {
      this._run();
      return;
    }
    const token = ++this._loadToken;
    const listEl = this._$("list");
    const top = listEl.scrollTop;
    try {
      const limit = Math.min(500, Math.max(PAGE, this._recordings.length));
      const msg = { type: `${DOMAIN}/list`, limit, offset: 0, ...this._filters() };
      if (this._mode === "name" && this._query) msg.name = this._query;
      const res = await this._ws(msg);
      if (token !== this._loadToken) return;
      this._recordings = res.recordings;
      this._hasMore = res.recordings.length === limit;
      this._renderList();
      listEl.scrollTop = top;
    } catch (_err) {
      this._run();
    }
  }

  async _search() {
    const token = ++this._loadToken;
    this._$("list").innerHTML = `<div class="empty">검색 중…</div>`;
    try {
      const res = await this._ws({ type: `${DOMAIN}/search`, keyword: this._query, limit: SEARCH_LIMIT, ...this._filters() });
      if (token !== this._loadToken) return;
      this._hits = res.hits;
      this._renderList();
    } catch (err) {
      if (token === this._loadToken) this._$("list").innerHTML = `<div class="empty err">검색하지 못했어요: ${esc(err.message || err)}</div>`;
    }
  }

  _recHead(rec, extra = "") {
    const title = rec.title ? `<div class="title">${esc(rec.title)}</div>` : "";
    const star = rec.starred ? `<span class="star" title="별표">★</span>` : "";
    return `<div class="top">${star}<span class="name">${esc(who(rec))}</span>${impBadge(rec)}${extra}</div>${title}`;
  }

  _renderList() {
    this._renderListBody();
    this._showPerson();
  }

  _renderListBody() {
    if (this._people) return; // the people view owns the list pane
    const listEl = this._$("list");
    const note = this._$("note");
    const selId = this._detail?.rec.id;
    const filtered = Object.keys(this._filters()).length > 0;

    if (this._hits) {
      const groups = new Map();
      for (const h of this._hits) {
        if (!groups.has(h.recording_id)) groups.set(h.recording_id, { rec: h, hits: [] });
        groups.get(h.recording_id).hits.push(h);
      }
      const capped = this._hits.length >= SEARCH_LIMIT ? " (최근 것부터 일부만)" : "";
      note.textContent = `${groups.size.toLocaleString()}개 녹음 · ${this._hits.length.toLocaleString()}곳${capped}`;
      if (!this._hits.length) {
        listEl.innerHTML = `<div class="empty">“${esc(this._query)}”이(가) 나온 곳이 없어요.<br>띄어쓰기는 무시하고 찾아요. 여러 단어를 띄어 쓰면 모두 나온 녹음만 찾아요.<br>아직 변환되지 않은 녹음은 검색되지 않아요.${filtered ? "<br>종류·날짜·상대·별표 조건도 확인해 보세요." : ""}</div>`;
        return;
      }
      listEl.innerHTML = [...groups.values()]
        .map(({ rec, hits }) => {
          const rows = hits
            .map(
              (h) => `<button class="hit" data-rec="${h.recording_id}" data-idx="${h.idx}" data-start="${h.start_s}">
                <span class="time">${fmtTime(h.start_s)}</span><span class="ctx">${snippet(h, this._query)}</span></button>`,
            )
            .join("");
          return `<div class="card${rec.recording_id === selId ? " sel" : ""}">
              <div class="group-head" data-rec="${rec.recording_id}" data-start="${hits[0].start_s}" data-idx="${hits[0].idx}">
                ${this._recHead(rec, `<span class="badge">${esc(KIND_LABEL[rec.kind] || "")}</span>`)}
                <div class="meta" style="padding-bottom:8px">${fmtDate(rec.started_at)}${rec.duration ? ` · ${fmtDuration(rec.duration)}` : ""} · ${hits.length}곳</div>
              </div>
              ${rows}
            </div>`;
        })
        .join("");
      return;
    }

    const meaning = this._mode === "mean" && !!this._query;
    const count = `${this._recordings.length.toLocaleString()}${this._hasMore ? "+" : ""}개`;
    note.textContent = !this._recordings.length
      ? ""
      : meaning
        ? this._meanInfo?.reranked
          ? `질문과 관련 있는 녹음 ${count} · 관련 높은 순`
          : this._meanInfo?.offline === "embed"
            ? `낱말이 들어간 녹음 ${count} · 뜻 검색 서버가 꺼져 있어 낱말로만 찾았어요`
            : `뜻이 가까운 녹음 ${count} · 대략적인 순서 (다시 채점 서버가 ${this._meanInfo?.offline ? "꺼져 있어요" : "없어요"})`
        : `${this._mode === "name" && this._query ? "찾은" : "최근"} 녹음 ${count}`;
    if (!this._recordings.length) {
      listEl.innerHTML = meaning
        ? `<div class="empty">그 얘기를 한 녹음을 찾지 못했어요.<br>‘~한 통화’ 같은 말은 빼고, 무슨 얘기였는지만 짧게 적어 보세요.<br>예: ${MEAN_EXAMPLES}<br>이름·번호·정확한 낱말은 ‘내용’이나 ‘이름’으로 찾는 편이 정확해요.<br>아직 변환되지 않은 녹음은 찾지 못해요.${filtered ? "<br>종류·날짜·상대·별표 조건도 확인해 보세요." : ""}</div>`
        : this._query || filtered
          ? `<div class="empty">${this._archived && !this._query && Object.keys(this._filters()).length === 1 ? "정리함이 비어 있어요." : "조건에 맞는 녹음이 없어요.<br>위의 종류·중요도·날짜·상대 조건을 확인해 보세요."}</div>`
          : `<div class="empty">아직 등록된 녹음이 없어요.<br>녹음 폴더에 파일이 들어오면 자동으로 나타나요.</div>`;
      return;
    }
    const rows = this._recordings
      .map(
        (r) => `<button class="rec${r.id === selId ? " sel" : ""}" data-rec="${r.id}"${r.score !== undefined && r.idx != null ? ` data-idx="${r.idx}" data-start="${r.start_s}"` : ""}>
          ${this._recHead(r, statusBadge(r) + (STRENGTH_LABEL[r.strength] ? `<span class="badge rel ${r.strength}" title="질문과 맞는 정도 ${Math.round((r.score || 0) * 100)}점">${STRENGTH_LABEL[r.strength]}</span>` : ""))}
          <div class="meta">${esc(KIND_LABEL[r.kind] || "")} · ${fmtDate(r.started_at)}${r.duration ? ` · ${fmtDuration(r.duration)}` : ""}</div>
          ${r.note ? `<div class="meta">메모: ${esc(r.note.length > 60 ? r.note.slice(0, 60) + "…" : r.note)}</div>` : ""}
        </button>`,
      )
      .join("");
    listEl.innerHTML = `<div class="card">${rows}${this._hasMore ? `<button class="more" id="more">더 보기</button>` : ""}</div>`;
  }

  _onListClick(ev) {
    if (ev.target.closest("#more")) {
      this._loadList(false);
      return;
    }
    const person = ev.target.closest("[data-person]");
    if (person && this._people) {
      this._setWho(this._people[Number(person.dataset.person)]?.who || "");
      return;
    }
    const el = ev.target.closest("[data-rec]");
    if (!el) return;
    const recId = Number(el.dataset.rec);
    const start = el.dataset.start !== undefined ? Number(el.dataset.start) : null;
    const idx = el.dataset.idx !== undefined ? Number(el.dataset.idx) : null;
    this._openDetail(recId, start, idx, this._hits ? this._query : "");
  }

  async _openDetail(recId, start, focusIdx, keyword) {
    const detailEl = this._$("detail");
    const same = this._detail && this._detail.rec.id === recId && this._detail.segments;
    if (same) {
      // Same recording already open: just jump, keep the player running.
      if (start === null) return;
      if (!(await this._settleEditor())) return;
      this._detail.focusIdx = focusIdx;
      this._detail.keyword = keyword;
      this._renderLines();
      this._seek(start - LEAD_IN, true);
      this._scrollTo(focusIdx);
      return;
    }
    if (!(await this._settleEditor())) return;
    this._flushMemo();
    const token = ++this._detailToken;
    const shell = (text, cls = "") => `<div class="card"><div class="dhead"><button class="icon" data-back title="목록으로"><ha-icon icon="mdi:arrow-left"></ha-icon></button></div><div class="placeholder${cls}">${text}</div></div>`;
    detailEl.innerHTML = shell("대본을 불러오는 중…");
    this._detail = { rec: { id: recId }, segments: null, keyword, focusIdx };
    this._prefs.raw = false; // "원문 보기" is for the recording it was switched on for
    this._userScrollAt = 0;
    // Phone: one history step, so that the system back button returns to the list.
    if (this._$("body").classList.contains("narrow") && !history.state?.cnDetail) {
      history.pushState({ cnDetail: 1 }, "");
    }
    this._applyLayout();
    this._markSel();
    try {
      const [data, signed] = await Promise.all([
        this._ws({ type: `${DOMAIN}/transcript`, recording_id: recId }),
        this._ws({ type: "auth/sign_path", path: `/api/${DOMAIN}/audio/${recId}`, expires: SIGN_SECONDS }),
      ]);
      if (token !== this._detailToken) return;
      const segments = data.segments.filter((s) => s.text || s.text_fixed || s.failed);
      this._detail = { rec: data.recording, segments, keyword, focusIdx };
      this._renderDetail(signed.path, start);
      this._markSel();
    } catch (err) {
      if (token === this._detailToken) detailEl.innerHTML = shell(`녹음을 열지 못했어요: ${esc(err.message || err)}`, " err");
    }
  }

  // The back arrow: on a phone it takes the history step that opening the recording added.
  _goBack() {
    this._closeDetail();
  }

  _closeDetail(fromHistory = false) {
    // Closed some other way (deleted, Esc): take back the history step that opening it added.
    if (!fromHistory && history.state?.cnDetail) {
      history.back();
      return;
    }
    this._flushMemo();
    const audio = this._$("audio");
    if (audio) audio.pause();
    this._detail = null;
    this._$("detail").innerHTML = this._placeholder();
    this._applyLayout();
    this._markSel();
  }

  // Move the "open" mark in the list without drawing the whole list again.
  _markSel() {
    const list = this._$("list");
    list.querySelectorAll(".sel").forEach((el) => el.classList.remove("sel"));
    const id = this._detail?.rec.id;
    if (id == null) return;
    list.querySelectorAll(`.rec[data-rec="${id}"]`).forEach((el) => el.classList.add("sel"));
  }

  // A line that is being fixed: what was typed, when it differs from what is stored.
  _dirtyEditor() {
    const line = this.shadowRoot.querySelector("#lines .line.editing");
    const seg = line && this._detail?.segments?.find((s) => s.idx === Number(line.dataset.idx));
    if (!seg) return null;
    const value = line.querySelector("textarea").value;
    return value.trim() !== (seg.text_fixed || seg.text || "").trim() ? { idx: seg.idx, value } : null;
  }

  // Before the lines are drawn again: save a line that is being fixed, so the typing is not lost.
  // False when it could not be saved (the editor stays open and says why).
  async _settleEditor() {
    const dirty = this._dirtyEditor();
    if (!dirty) return true;
    return this._saveLine(dirty.idx, dirty.value, false, true);
  }

  _lineText(seg) {
    return this._prefs.raw || seg.text_fixed == null ? seg.text : seg.text_fixed;
  }

  _renderDetail(audioUrl, start) {
    const { rec, segments } = this._detail;
    const detailEl = this._$("detail");
    const fixedCount = segments.filter((s) => s.text_fixed != null).length;
    const unfinished =
      rec.status === "done"
        ? ""
        : rec.status === "error"
          ? `<div class="warn err">변환 중 오류가 난 녹음이에요. 들을 수는 있어요.</div>`
          : `<div class="warn">아직 변환 중이에요 (${Math.floor(rec.progress || 0)}%). 지금까지 된 부분만 보여요.</div>`;
    const waiting =
      rec.status === "done" && !rec.refined_at
        ? `<div class="warn">제목·요약·교정을 기다리는 중이에요. 자동 다듬기가 최신 녹음부터 차례로 처리해요.</div>`
        : "";
    const noAudio = rec.audio_deleted_at
      ? `<div class="warn">음성 파일을 지운 녹음이에요 (${esc(rec.audio_deleted_at.slice(0, 10))}). 남아 있는 대본만 볼 수 있어요.</div>`
      : "";
    const refined = rec.refined_at
      ? `<span class="badge ok" title="다듬은 날짜 ${esc(rec.refined_at)}">다듬음 · 교정 ${fixedCount}곳</span>`
      : "";
    const rawToggle = fixedCount
      ? `<label title="받아쓰기 원문과 다듬은 대본을 바꿔 봅니다"><input type="checkbox" id="raw"${this._prefs.raw ? " checked" : ""}> 원문 보기</label>`
      : "";
    detailEl.innerHTML = `<div class="card">
        <div class="dhead">
          <button class="icon" id="back" data-back title="목록으로"><ha-icon icon="mdi:arrow-left"></ha-icon></button>
          <div class="t"><h2>${esc(who(rec))}</h2>
            ${rec.title ? `<div class="title">${esc(rec.title)}</div>` : ""}
            <div class="meta">${esc(KIND_LABEL[rec.kind] || "")} · ${fmtDate(rec.started_at)}${rec.duration ? ` · ${fmtDuration(rec.duration)}` : ""} ${refined}</div>
            <div class="meta" title="파일 이름">${esc(rec.name || "")}</div></div>
          <button class="icon" id="repBtn" title="이 녹음에서 찾아 바꾸기"><ha-icon icon="mdi:find-replace"></ha-icon></button>
          <button class="icon" id="copyBtn" title="요약과 대본을 글로 복사"><ha-icon icon="mdi:content-copy"></ha-icon></button>
          <button class="icon" id="dlBtn" title="요약과 대본을 글 파일로 받기"><ha-icon icon="mdi:download"></ha-icon></button>
          <button class="icon${rec.starred ? " on" : ""}" id="starBtn" title="별표"><ha-icon icon="mdi:${rec.starred ? "star" : "star-outline"}"></ha-icon></button>
        </div>
        ${unfinished}
        ${waiting}
        ${noAudio}
        <details class="manage" id="manage"${this._$("body").classList.contains("narrow") ? "" : " open"}>
          <summary id="manageSum"></summary>
          <div class="improw" id="impRow"></div>
        </details>
        <div class="rep" id="repRow" hidden><input id="repFind" placeholder="찾을 말" maxlength="100"><span>→</span><input id="repTo" placeholder="바꿀 말" maxlength="100">
          <button class="chip" id="repGo">이 녹음에서 모두 바꾸기</button><div class="gl-msg" id="repMsg">보이는 대본에서 찾아 직접 고친 것으로 저장해요. 원문은 남아요.</div></div>
        ${rec.summary ? `<div class="sum"><div class="label">요약</div>${esc(rec.summary).replace(/\n/g, "<br>")}</div>` : ""}
        ${(rec.todos || []).length ? `<div class="sum"><div class="label">할 일</div><ul>${rec.todos.map((t) => `<li>${esc(t)}</li>`).join("")}</ul></div>` : ""}
        ${(rec.events || []).length ? `<div class="sum"><div class="label">일정</div><ul>${rec.events.map((e) => `<li>${esc(fmtEvent(e))}</li>`).join("")}</ul></div>` : ""}
        <div class="memo"><textarea id="memo" rows="1" maxlength="2000" placeholder="내 메모 (칸을 벗어나면 저장돼요)">${esc(rec.note || "")}</textarea></div>
        ${rec.audio_deleted_at ? "" : `<div class="dlrow">
          ${/\.mp3$/i.test(rec.name || "") ? "" : `<button class="chip" data-dl="mp3" title="MP3로 바꿔 이 기기에 저장">MP3 받기</button>`}
          <button class="chip" data-dl="original" title="녹음 원본 파일을 이 기기에 저장">원본 받기</button>
        </div>`}
        <div class="player">
          <audio id="audio" controls preload="metadata"></audio>
          <div class="controls">
            <button class="chip" data-skip="-10">−10초</button>
            <button class="chip" data-skip="10">+10초</button>
            <button class="chip" data-rate="1">1×</button>
            <button class="chip" data-rate="1.25">1.25×</button>
            <button class="chip" data-rate="1.5">1.5×</button>
            <button class="chip" data-rate="2">2×</button>
            <span class="finder" id="finder"></span>
            <span class="grow"></span>
            ${rawToggle}
            <label><input type="checkbox" id="follow" checked> 따라가기</label>
          </div>
        </div>
        <div class="lines" id="lines"></div>
      </div>`;

    const audio = detailEl.querySelector("#audio");
    this._nowIdx = -1;
    audio.addEventListener("timeupdate", () => {
      // "반복 듣기" in the line editor: stay inside that line.
      if (this._loop && audio.currentTime >= this._loop.end) audio.currentTime = this._loop.start;
      this._onTime(audio.currentTime);
    });
    audio.addEventListener(
      "error",
      () => {
        const warn = document.createElement("div");
        warn.className = "warn err";
        warn.textContent = "녹음 파일을 재생할 수 없어요. 파일이 옮겨졌거나 브라우저가 지원하지 않는 형식일 수 있어요.";
        detailEl.querySelector(".player").prepend(warn);
      },
      { once: true },
    );
    if (start !== null && start !== undefined) {
      audio.addEventListener("loadedmetadata", () => this._seek(start - LEAD_IN, true), { once: true });
    }
    audio.src = audioUrl;

    detailEl.querySelector("#starBtn").addEventListener("click", () => this._toggleStar());
    detailEl.querySelector("#copyBtn").addEventListener("click", (ev) => this._copyExport(ev.currentTarget));
    detailEl.querySelector("#dlBtn").addEventListener("click", () => this._downloadExport());
    detailEl.querySelector("#repBtn").addEventListener("click", () => {
      const row = this._$("repRow");
      row.hidden = !row.hidden;
      if (!row.hidden) this._$("repFind").focus();
    });
    detailEl.querySelector("#repGo").addEventListener("click", () => this._replaceAll());
    detailEl.querySelector("#memo").addEventListener("change", (ev) => this._saveMemo(ev.target.value));
    detailEl.querySelector("#impRow").addEventListener("click", (ev) => this._onImpRow(ev));
    detailEl.querySelector("#impRow").addEventListener("change", (ev) => this._onImpChange(ev));
    this._renderImpRow();
    if (rec.audio_deleted_at) detailEl.querySelector(".player").hidden = true;
    detailEl.querySelector(".dlrow")?.addEventListener("click", (ev) => {
      const b = ev.target.closest("button");
      if (b) this._downloadAudio(b, b.dataset.dl);
    });
    detailEl.querySelector(".controls").addEventListener("click", (ev) => {
      const b = ev.target.closest("button");
      if (!b) return;
      if (b.dataset.skip) this._seek(audio.currentTime + Number(b.dataset.skip), false);
      if (b.dataset.rate) {
        audio.playbackRate = Number(b.dataset.rate);
        detailEl.querySelectorAll("[data-rate]").forEach((x) => x.classList.toggle("on", x === b));
      }
      if (b.dataset.find) this._jumpMatch(Number(b.dataset.find));
    });
    detailEl.querySelector("#raw")?.addEventListener("change", async (ev) => {
      await this._settleEditor();
      this._prefs.raw = ev.target.checked;
      this._renderLines();
      this._onTime(audio.currentTime);
    });
    detailEl.querySelector('[data-rate="1"]').classList.add("on");
    const linesEl = detailEl.querySelector("#lines");
    linesEl.addEventListener("click", (ev) => {
      const pencil = ev.target.closest("[data-edit]");
      if (pencil) {
        // Another line was being fixed: keep what was typed there.
        this._settleEditor().then((ok) => ok && this._editLine(Number(pencil.dataset.edit)));
        return;
      }
      const line = ev.target.closest(".line");
      if (!line) return;
      if (line.classList.contains("editing")) {
        const act = ev.target.closest("[data-act]")?.dataset.act;
        const idx = Number(line.dataset.idx);
        if (act === "save") this._saveLine(idx, line.querySelector("textarea").value);
        else if (act === "next") this._saveLine(idx, line.querySelector("textarea").value, true);
        else if (act === "loop") this._toggleLoop(line, ev.target.closest("[data-act]"));
        else if (act === "revert") this._saveLine(idx, null);
        else if (act === "cancel") this._renderLines();
        else if (act === "listen") this._seek(Number(line.dataset.start), true);
        return; // clicks inside the editor never move the player
      }
      this._seek(Number(line.dataset.start), true);
    });
    linesEl.addEventListener("keydown", (ev) => {
      const line = ev.target.closest(".line.editing");
      if (!line) return;
      if (ev.key === "Escape") this._renderLines();
      if (ev.key === "Tab" && !ev.shiftKey && ev.target.tagName === "TEXTAREA") {
        ev.preventDefault();
        this._saveLine(Number(line.dataset.idx), ev.target.value, true);
      }
      if (ev.key === "Enter" && (ev.ctrlKey || ev.metaKey)) this._saveLine(Number(line.dataset.idx), ev.target.value);
    });
    this._renderLines();
    this._labelButtons(detailEl);
    this._fitDetail();
    if (this._detail.focusIdx !== null && this._detail.focusIdx !== undefined) this._scrollTo(this._detail.focusIdx);
  }

  _renderLines() {
    this._loop = null; // an open line editor (and its loop) is closed by redrawing
    const { segments, keyword, focusIdx } = this._detail;
    const linesEl = this._$("lines");
    if (!linesEl) return;
    if (!segments.length) {
      linesEl.innerHTML = `<div class="empty">아직 변환된 문장이 없어요. 재생은 할 수 있어요.</div>`;
    } else {
      linesEl.innerHTML = segments
        .filter((s) => this._prefs.raw || s.text_fixed !== "")
        .map((s) => {
          const fixed = !this._prefs.raw && s.text_fixed != null;
          const byUser = fixed && s.fixed_by === "user";
          const text = this._lineText(s);
          const failedOnly = !!s.failed && !text;
          const tip = fixed ? ` title="${byUser ? "직접 고친 줄 · " : ""}원문: ${esc(s.text)}"` : "";
          const pencil = this._prefs.raw
            ? ""
            : `<button class="icon ed" data-edit="${s.idx}" title="이 줄 직접 고치기" aria-label="이 줄 직접 고치기"><ha-icon icon="mdi:pencil-outline"></ha-icon></button>`;
          const body = failedOnly
            ? `<span class="txt">${s.failed >= MAX_TRIES ? "이 부분은 알아듣지 못했어요" : "이 부분은 알아듣지 못해서 다시 시도할 예정이에요"}</span>`
            : `<span class="txt">${speakerHtml(text, keyword)}</span>`;
          return `<div class="line${s.idx === focusIdx ? " focus" : ""}${fixed ? " fixed" : ""}${byUser ? " user" : ""}${failedOnly ? " failed" : ""}" data-idx="${s.idx}" data-start="${s.start_s}"${tip}>
            <span class="time">${fmtTime(s.start_s)}</span>${body}${pencil}</div>`;
        })
        .join("");
    }
    // Matches of the search word inside this recording (raw or corrected), for ▲▼ jumping.
    const re = keyword ? keywordRegex(keyword) : null;
    const hit = (text) => {
      if (!re || !text) return false;
      re.lastIndex = 0;
      return re.test(text);
    };
    this._detail.matches = re ? segments.filter((s) => hit(s.text) || hit(s.text_fixed)) : [];
    this._detail.matchPos = Math.max(0, this._detail.matches.findIndex((s) => s.idx === focusIdx));
    this._renderFinder();
    this._nowIdx = -1;
  }

  // ---- replace in this recording, export --------------------------------

  async _replaceAll() {
    const d = this._detail;
    const find = this._$("repFind").value.trim();
    const to = this._$("repTo").value.trim();
    const msg = this._$("repMsg");
    if (!d || !find) return;
    await this._settleEditor();
    // Asked once: every matching line is stored as fixed by hand, and there is no single undo.
    const ask = `${find}\u0000${to}`;
    if (this._repAsk !== ask) {
      const count = d.segments.filter((s) => s.text_fixed !== "" && (s.text_fixed ?? s.text ?? "").includes(find)).length;
      if (!count) {
        msg.textContent = "그 말이 나온 줄이 없어요.";
        return;
      }
      this._repAsk = ask;
      msg.textContent = `${count.toLocaleString()}줄에서 “${find}”을(를) ${to ? `“${to}”(으)로 바꿔요` : "지워요"}. 맞으면 한 번 더 눌러 주세요.`;
      return;
    }
    this._repAsk = null;
    try {
      const res = await this._ws({ type: `${DOMAIN}/replace_in_recording`, recording_id: d.rec.id, find, replace: to });
      const data = await this._ws({ type: `${DOMAIN}/transcript`, recording_id: d.rec.id });
      d.segments = data.segments.filter((s) => s.text || s.text_fixed || s.failed);
      this._renderLines();
      this._onTime(this._$("audio")?.currentTime || 0);
      msg.textContent = res.changed_lines ? `${res.changed_lines.toLocaleString()}줄을 바꿨어요.` : "그 말이 나온 줄이 없어요.";
    } catch (err) {
      msg.textContent = `바꾸지 못했어요: ${err.message || err}`;
    }
  }

  _exportText() {
    const { rec, segments } = this._detail;
    const out = [who(rec), `${KIND_LABEL[rec.kind] || ""} · ${fmtDate(rec.started_at)}${rec.duration ? ` · ${fmtDuration(rec.duration)}` : ""}`];
    if (rec.title) out.push(`제목: ${rec.title}`);
    if (rec.summary) out.push("", "[요약]", rec.summary);
    if ((rec.todos || []).length) out.push("", "[할 일]", ...rec.todos.map((t) => `- ${t}`));
    if ((rec.events || []).length) out.push("", "[일정]", ...rec.events.map((e) => `- ${fmtEvent(e)}`));
    if (rec.note) out.push("", "[메모]", rec.note);
    out.push("", "[대본]");
    for (const s of segments) {
      if (!this._prefs.raw && s.text_fixed === "") continue;
      const text = this._lineText(s);
      if (text) out.push(`${fmtTime(s.start_s)}  ${namedSpeakers(text).replace(/\n/g, "\n       ")}`);
    }
    return out.join("\n");
  }

  async _copyExport(button) {
    const text = this._exportText();
    let ok = false;
    try {
      await navigator.clipboard.writeText(text);
      ok = true;
    } catch (_err) {
      // No clipboard API on plain http: fall back to a hidden text box.
      const box = document.createElement("textarea");
      box.value = text;
      box.style.cssText = "position:fixed;opacity:0";
      this.shadowRoot.appendChild(box);
      box.select();
      try {
        ok = document.execCommand("copy");
      } catch (_err2) {
        ok = false;
      }
      box.remove();
    }
    this._toast(ok ? "요약과 대본을 복사했어요" : "복사하지 못했어요. 옆의 받기 버튼으로 파일로 받아 주세요.", !ok);
    button.classList.toggle("on", ok);
    setTimeout(() => button.classList.remove("on"), 2000);
  }

  _downloadExport() {
    const { rec } = this._detail;
    const name = `통화노트_${String(rec.started_at || "").slice(0, 10)}_${who(rec)}`.replace(/[\\/:*?"<>|\s]+/g, "_");
    const url = URL.createObjectURL(new Blob(["\ufeff" + this._exportText()], { type: "text/plain;charset=utf-8" }));
    const a = document.createElement("a");
    a.href = url;
    a.download = `${name}.txt`;
    this.shadowRoot.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000); // the Android app reads it a little later
  }

  // The recording as a file: as it is on the server, or as MP3 (made there first).
  async _downloadAudio(button, format) {
    const { rec } = this._detail;
    const label = button.textContent;
    button.disabled = true;
    if (format === "mp3") button.textContent = "MP3 만드는 중…";
    try {
      const { path, name } = await this._ws({ type: `${DOMAIN}/download_link`, recording_id: rec.id, format });
      const a = document.createElement("a");
      a.href = path;
      a.download = name;
      this.shadowRoot.appendChild(a);
      a.click();
      a.remove();
      this._toast(format === "mp3" ? "MP3 파일을 받고 있어요" : "원본 파일을 받고 있어요");
    } catch (err) {
      this._toast(`파일을 받지 못했어요: ${err.message || err}`, true);
    } finally {
      button.disabled = false;
      button.textContent = label;
    }
  }

  // ---- fixing a line by hand -------------------------------------------

  _editLine(idx) {
    const seg = this._detail?.segments.find((s) => s.idx === idx);
    const line = this.shadowRoot.querySelector(`#lines .line[data-idx="${idx}"]`);
    if (!seg || !line) return;
    if (this.shadowRoot.querySelector("#lines .line.editing")) this._renderLines();
    const target = this.shadowRoot.querySelector(`#lines .line[data-idx="${idx}"]`);
    const shown = seg.text_fixed || seg.text || "";
    target.className = "line editing";
    target.removeAttribute("title");
    target.innerHTML = `<span class="time">${fmtTime(seg.start_s)}</span>
      <div class="editor">
        <textarea maxlength="4000" placeholder="들리는 대로 적어 주세요">${esc(shown)}</textarea>
        ${seg.text ? `<div class="raw">받아쓰기 원문: ${esc(seg.text)}</div>` : ""}
        <div class="btns">
          <button class="chip on" data-act="save">저장</button>
          <button class="chip" data-act="next" title="저장하고 바로 다음 줄을 고쳐요 (Tab)">저장 후 다음 줄</button>
          <button class="chip" data-act="cancel">취소</button>
          <button class="chip" data-act="loop" title="이 줄만 되풀이해서 들어요">반복 듣기</button>
          <button class="chip" data-act="listen" title="이 줄을 처음부터 다시 듣기">▶ 다시 듣기</button>
          ${seg.text_fixed != null ? `<button class="chip" data-act="revert" title="고친 내용을 버리고 받아쓰기 원문으로">원문으로</button>` : ""}
          <span class="hint" id="edMsg">Ctrl+Enter 저장 · Tab 저장 후 다음 · Esc 취소</span>
        </div>
      </div>`;
    const area = target.querySelector("textarea");
    area.focus();
    area.setSelectionRange(area.value.length, area.value.length);
  }

  _toggleLoop(line, button) {
    const audio = this._$("audio");
    if (this._loop) {
      this._loop = null;
      button.classList.remove("on");
      return;
    }
    const start = Math.max(0, Number(line.dataset.start) - LEAD_IN);
    const seg = this._detail.segments.find((s) => s.idx === Number(line.dataset.idx));
    this._loop = { start, end: seg.end_s };
    button.classList.add("on");
    this._seek(start, true);
    if (audio && audio.currentTime >= seg.end_s) audio.currentTime = start;
  }

  // True when the line was stored. quiet: the caller draws the lines itself.
  async _saveLine(idx, text, next = false, quiet = false) {
    const d = this._detail;
    const seg = d?.segments.find((s) => s.idx === idx);
    if (!seg) return false;
    try {
      const msg = { type: `${DOMAIN}/edit_segment`, recording_id: d.rec.id, idx };
      if (text !== null) msg.text = text;
      const res = await this._ws(msg);
      seg.text_fixed = res.text_fixed;
      seg.fixed_by = res.fixed_by;
      if (quiet) return true;
      this._renderLines();
      if (next) {
        const following = d.segments.find((s) => s.idx > idx && s.text_fixed !== "");
        if (following) {
          this._editLine(following.idx);
          this._seek(following.start_s - LEAD_IN, true);
          return true;
        }
      }
      this._onTime(this._$("audio")?.currentTime || 0);
      return true;
    } catch (err) {
      const m = this._$("edMsg");
      if (m) m.textContent = `저장하지 못했어요: ${err.message || err}`;
      this._toast(`줄을 저장하지 못했어요: ${err.message || err}`, true);
      return false;
    }
  }

  _renderFinder() {
    const finder = this._$("finder");
    if (!finder) return;
    const { matches, matchPos, keyword } = this._detail;
    if (!matches.length) {
      finder.innerHTML = "";
      return;
    }
    finder.innerHTML = `<span>“${esc(keyword)}” ${matchPos + 1}/${matches.length}</span>
      <button class="icon" data-find="-1" title="이전"><ha-icon icon="mdi:chevron-up"></ha-icon></button>
      <button class="icon" data-find="1" title="다음"><ha-icon icon="mdi:chevron-down"></ha-icon></button>`;
  }

  _jumpMatch(step) {
    const d = this._detail;
    if (!d.matches.length) return;
    d.matchPos = (d.matchPos + step + d.matches.length) % d.matches.length;
    const seg = d.matches[d.matchPos];
    d.focusIdx = seg.idx;
    this.shadowRoot.querySelectorAll("#lines .line").forEach((l) => l.classList.toggle("focus", Number(l.dataset.idx) === seg.idx));
    this._renderFinder();
    this._seek(seg.start_s - LEAD_IN, true);
    this._scrollTo(seg.idx);
  }

  _seek(seconds, play) {
    const audio = this._$("audio");
    if (!audio) return;
    const target = Math.max(0, seconds);
    audio.currentTime = Number.isFinite(audio.duration) ? Math.min(target, audio.duration) : target;
    if (play) audio.play().catch(() => { /* autoplay blocked: the user presses play */ });
  }

  _scrollTo(idx) {
    const line = this.shadowRoot.querySelector(`#lines .line[data-idx="${idx}"]`);
    if (line) line.scrollIntoView({ block: "center" });
  }

  _onTime(t) {
    const segs = this._detail?.segments;
    if (!segs || !segs.length) return;
    // Last segment that starts at or before t (segments are in time order).
    let lo = 0;
    let hi = segs.length - 1;
    let found = -1;
    while (lo <= hi) {
      const mid = (lo + hi) >> 1;
      if (segs[mid].start_s <= t) {
        found = mid;
        lo = mid + 1;
      } else hi = mid - 1;
    }
    const idx = found >= 0 && t < segs[found].end_s + 1 ? segs[found].idx : -1;
    if (idx === this._nowIdx) return;
    this._nowIdx = idx;
    const linesEl = this._$("lines");
    linesEl.querySelector(".line.now")?.classList.remove("now");
    if (idx < 0) return;
    const line = linesEl.querySelector(`.line[data-idx="${idx}"]`);
    if (!line) return;
    line.classList.add("now");
    // Not while the owner is typing, and not for a few seconds after they scrolled
    // themselves: following must not drag them away from what they are reading.
    const typing = ["TEXTAREA", "INPUT"].includes(this.shadowRoot.activeElement?.tagName);
    if (this._$("follow")?.checked && !typing && Date.now() - (this._userScrollAt || 0) > FOLLOW_PAUSE_MS) {
      let { top, bottom } = linesEl.getBoundingClientRect();
      if (linesEl.scrollHeight <= linesEl.clientHeight + 1) {
        // Phone layout: the page scrolls, not the transcript box, and the player covers the top.
        const detail = this._$("detail");
        const page = detail.getBoundingClientRect();
        const player = detail.querySelector(".player:not([hidden])")?.getBoundingClientRect();
        top = Math.max(page.top, player ? player.bottom : page.top);
        bottom = page.bottom;
      }
      const r = line.getBoundingClientRect();
      if (r.top < top || r.bottom > bottom) line.scrollIntoView({ block: "center", behavior: "smooth" });
    }
  }
}

// A tab that was open during an update loads the new file next to the old one:
// keep the element it already has (a reload shows the new panel).
if (!customElements.get("ha-call-note-panel")) customElements.define("ha-call-note-panel", HaCallNotePanel);
