// 통화 노트 사이드바 패널 — 키워드 검색 → 그 시점부터 재생.
// No build step and no external CDN: plain custom element, HA theme variables.
// Every value from the database (names, transcript text) goes through esc()
// before it reaches innerHTML.

const DOMAIN = "ha_call_note";
const KIND_LABEL = { call: "통화", voice: "음성 메모", other: "기타" };
const PAGE = 100;
const SEARCH_LIMIT = 500;
const SIGN_SECONDS = 6 * 3600; // long enough to listen to a three-hour call
const LEAD_IN = 2; // start playback a little before the matching sentence

const esc = (value) =>
  String(value ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

const squash = (text) => String(text ?? "").replace(/\s+/g, "");

function keywordRegex(keyword) {
  const chars = [...squash(keyword)].map((c) => c.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"));
  return chars.length ? new RegExp(chars.join("\\s*"), "gi") : null;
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

function title(rec) {
  if (rec.who) return rec.who;
  return String(rec.name || "").replace(/\.[^.]+$/, "") || "이름 없는 녹음";
}

function statusBadge(rec) {
  if (rec.status === "processing") return `<span class="badge busy">변환 중 ${Math.floor(rec.progress || 0)}%</span>`;
  if (rec.status === "pending") return `<span class="badge">대기</span>`;
  if (rec.status === "error") return `<span class="badge bad">오류</span>`;
  return "";
}

const STYLE = `
:host { display: block; height: 100%; background: var(--primary-background-color); color: var(--primary-text-color);
  font-family: var(--paper-font-body1_-_font-family, Roboto, "Noto Sans KR", sans-serif); }
* { box-sizing: border-box; }
.app { display: flex; flex-direction: column; height: 100vh; }
header { display: flex; align-items: center; gap: 4px; height: var(--header-height, 56px); padding: 0 12px 0 4px; flex: none;
  background: var(--app-header-background-color, var(--primary-color)); color: var(--app-header-text-color, #fff);
  border-bottom: var(--app-header-border-bottom, none); }
header h1 { font-size: 20px; font-weight: 400; margin: 0 0 0 12px; flex: 1; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
header .stats { font-size: 13px; opacity: .85; white-space: nowrap; }
.toolbar { padding: 12px 16px 8px; display: flex; flex-direction: column; gap: 10px; flex: none; }
.search { display: flex; align-items: center; gap: 8px; background: var(--card-background-color); border-radius: 24px;
  padding: 0 6px 0 16px; height: 48px; border: 1px solid var(--divider-color); }
.search:focus-within { border-color: var(--primary-color); box-shadow: 0 0 0 1px var(--primary-color); }
.search input { flex: 1; border: 0; outline: 0; background: transparent; color: inherit; font: inherit; font-size: 16px; min-width: 0; }
.search ha-icon { color: var(--secondary-text-color); }
.chips { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
.chip { border: 1px solid var(--divider-color); background: var(--card-background-color); color: inherit; border-radius: 16px;
  padding: 5px 14px; font: inherit; font-size: 13px; cursor: pointer; }
.chip.on { background: var(--primary-color); border-color: var(--primary-color); color: var(--text-primary-color, #fff); }
.chips .note { font-size: 13px; color: var(--secondary-text-color); margin-left: auto; }
button.icon { border: 0; background: transparent; color: inherit; cursor: pointer; width: 40px; height: 40px; border-radius: 50%;
  display: inline-flex; align-items: center; justify-content: center; flex: none; }
button.icon:hover { background: rgba(127,127,127,.15); }
.body { flex: 1; display: grid; grid-template-columns: minmax(320px, 420px) 1fr; gap: 12px; padding: 0 16px 16px; min-height: 0; }
.body.narrow { grid-template-columns: 1fr; }
.body.narrow.has-detail .list { display: none; }
.body.narrow:not(.has-detail) .detail { display: none; }
.list, .detail { overflow-y: auto; min-height: 0; }
.card { background: var(--card-background-color); border-radius: var(--ha-card-border-radius, 12px);
  box-shadow: var(--ha-card-box-shadow, none); border: var(--ha-card-border-width, 1px) solid var(--ha-card-border-color, var(--divider-color)); }
.list .card { margin-bottom: 10px; overflow: hidden; }
.list .card.sel { border-color: var(--primary-color); }
.rec { display: block; width: 100%; text-align: left; border: 0; background: transparent; color: inherit; font: inherit;
  padding: 12px 14px; cursor: pointer; border-bottom: 1px solid var(--divider-color); }
.rec:last-child { border-bottom: 0; }
.rec:hover, .hit:hover { background: rgba(127,127,127,.08); }
.rec.sel { background: rgba(var(--rgb-primary-color, 3,169,244), .12); }
.rec .top { display: flex; align-items: center; gap: 8px; }
.rec .name { font-weight: 500; flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.meta { font-size: 13px; color: var(--secondary-text-color); margin-top: 2px; }
.badge { font-size: 11px; padding: 2px 8px; border-radius: 10px; background: rgba(127,127,127,.18); white-space: nowrap; }
.badge.busy { background: rgba(var(--rgb-primary-color, 3,169,244), .2); color: var(--primary-color); }
.badge.bad { background: rgba(219,68,55,.18); color: var(--error-color, #db4437); }
.group-head { padding: 12px 14px 6px; display: flex; align-items: baseline; gap: 8px; cursor: pointer; }
.group-head .name { font-weight: 500; flex: 1; }
.hit { display: flex; gap: 10px; width: 100%; text-align: left; border: 0; background: transparent; color: inherit; font: inherit;
  padding: 8px 14px; cursor: pointer; border-top: 1px solid var(--divider-color); line-height: 1.5; }
.time { font-variant-numeric: tabular-nums; color: var(--primary-color); font-size: 13px; flex: none; min-width: 48px; padding-top: 1px; }
.ctx { font-size: 14px; min-width: 0; }
.dim { color: var(--secondary-text-color); }
mark { background: rgba(255, 193, 7, .45); color: inherit; border-radius: 3px; padding: 0 1px; }
.more { display: block; width: 100%; padding: 12px; border: 0; background: transparent; color: var(--primary-color); font: inherit; cursor: pointer; }
.empty { padding: 32px 16px; text-align: center; color: var(--secondary-text-color); line-height: 1.6; }
.detail .card { display: flex; flex-direction: column; height: 100%; min-height: 360px; overflow: hidden; }
.dhead { padding: 12px 14px 0; display: flex; align-items: flex-start; gap: 6px; }
.dhead .t { flex: 1; min-width: 0; }
.dhead h2 { font-size: 18px; font-weight: 500; margin: 6px 0 2px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.player { padding: 10px 14px; border-bottom: 1px solid var(--divider-color); display: flex; flex-direction: column; gap: 8px; }
audio { width: 100%; }
.controls { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; font-size: 13px; }
.controls .chip { padding: 3px 10px; }
.controls label { display: inline-flex; align-items: center; gap: 4px; margin-left: auto; color: var(--secondary-text-color); cursor: pointer; }
.finder { display: flex; align-items: center; gap: 4px; color: var(--secondary-text-color); }
.warn { font-size: 13px; color: var(--secondary-text-color); padding: 8px 14px 0; }
.err { color: var(--error-color, #db4437); }
.lines { overflow-y: auto; flex: 1; padding: 6px 0 24px; }
.line { display: flex; gap: 10px; padding: 6px 14px; cursor: pointer; line-height: 1.6; border-left: 3px solid transparent; }
.line:hover { background: rgba(127,127,127,.08); }
.line.now { background: rgba(var(--rgb-primary-color, 3,169,244), .12); border-left-color: var(--primary-color); }
.line.focus { outline: 2px solid rgba(255, 193, 7, .7); outline-offset: -2px; }
.placeholder { display: flex; align-items: center; justify-content: center; height: 100%; color: var(--secondary-text-color); text-align: center; padding: 24px; }
`;

class HaCallNotePanel extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._started = false;
    this._narrow = false;
    this._kind = "";
    this._query = "";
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
      this._loadList(true);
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
  }

  disconnectedCallback() {
    clearInterval(this._statsTimer);
  }

  _ws(msg) {
    return this._hass.callWS(msg);
  }

  _build() {
    const root = this.shadowRoot;
    root.innerHTML = `
      <style>${STYLE}</style>
      <div class="app">
        <header><span id="menu"></span><h1>통화 노트</h1><span class="stats" id="stats"></span>
          <button class="icon" id="refresh" title="새로 고침"><ha-icon icon="mdi:refresh"></ha-icon></button></header>
        <div class="toolbar">
          <div class="search">
            <ha-icon icon="mdi:magnify"></ha-icon>
            <input id="q" type="search" placeholder="키워드로 검색 (예: 냉장고, 계약금)" autocomplete="off" enterkeyhint="search">
            <button class="icon" id="clear" title="지우기" hidden><ha-icon icon="mdi:close"></ha-icon></button>
          </div>
          <div class="chips" id="chips">
            <button class="chip on" data-kind="">전체</button>
            <button class="chip" data-kind="call">통화</button>
            <button class="chip" data-kind="voice">음성 메모</button>
            <button class="chip" data-kind="other">기타</button>
            <span class="note" id="note"></span>
          </div>
        </div>
        <div class="body" id="body">
          <div class="list" id="list"></div>
          <div class="detail" id="detail"><div class="card"><div class="placeholder">왼쪽에서 녹음이나 검색 결과를 고르면<br>여기서 대본을 보고 바로 들을 수 있어요.</div></div></div>
        </div>
      </div>`;

    this._menu = document.createElement("ha-menu-button");
    this._menu.hass = this._hass;
    this._menu.narrow = this._narrow;
    root.getElementById("menu").appendChild(this._menu);

    const input = root.getElementById("q");
    const clear = root.getElementById("clear");
    input.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") this._search(input.value);
      if (ev.key === "Escape") {
        input.value = "";
        this._search("");
      }
    });
    input.addEventListener("input", () => {
      clear.hidden = !input.value;
      if (!input.value && this._query) this._search("");
    });
    clear.addEventListener("click", () => {
      input.value = "";
      clear.hidden = true;
      this._search("");
      input.focus();
    });
    root.getElementById("refresh").addEventListener("click", () => {
      this._refreshStats();
      if (this._query) this._search(this._query);
      else this._loadList(true);
    });
    root.getElementById("chips").addEventListener("click", (ev) => {
      const chip = ev.target.closest(".chip");
      if (!chip) return;
      this._kind = chip.dataset.kind;
      root.querySelectorAll("#chips .chip").forEach((c) => c.classList.toggle("on", c === chip));
      if (this._query) this._renderList();
      else this._loadList(true);
    });
    root.getElementById("list").addEventListener("click", (ev) => this._onListClick(ev));
    this._applyLayout();
  }

  _applyLayout() {
    const body = this.shadowRoot.getElementById("body");
    if (!body) return;
    body.classList.toggle("narrow", this._narrow || window.innerWidth < 800);
    body.classList.toggle("has-detail", !!this._detail);
  }

  async _refreshStats() {
    try {
      const s = await this._ws({ type: `${DOMAIN}/stats` });
      const parts = [`완료 ${s.done.toLocaleString()}`];
      if (s.pending) parts.push(`대기 ${s.pending.toLocaleString()}`);
      if (s.error) parts.push(`오류 ${s.error.toLocaleString()}`);
      this.shadowRoot.getElementById("stats").textContent = parts.join(" · ");
    } catch (_err) {
      /* stats are decoration; the list shows the real error */
    }
  }

  async _loadList(reset) {
    const token = ++this._loadToken;
    const listEl = this.shadowRoot.getElementById("list");
    if (reset) {
      this._recordings = [];
      listEl.innerHTML = `<div class="empty">불러오는 중…</div>`;
    }
    try {
      const msg = { type: `${DOMAIN}/list`, limit: PAGE, offset: this._recordings.length };
      if (this._kind) msg.kind = this._kind;
      const res = await this._ws(msg);
      if (token !== this._loadToken) return;
      this._recordings = this._recordings.concat(res.recordings);
      this._hasMore = res.recordings.length === PAGE;
      this._renderList();
    } catch (err) {
      if (token === this._loadToken) listEl.innerHTML = `<div class="empty err">목록을 불러오지 못했어요: ${esc(err.message || err)}</div>`;
    }
  }

  async _search(raw) {
    const query = raw.trim();
    this._query = query;
    const root = this.shadowRoot;
    root.getElementById("clear").hidden = !root.getElementById("q").value;
    if (!query) {
      this._hits = null;
      this._loadList(true);
      return;
    }
    if (!squash(query)) return;
    const token = ++this._loadToken;
    root.getElementById("list").innerHTML = `<div class="empty">검색 중…</div>`;
    try {
      const res = await this._ws({ type: `${DOMAIN}/search`, keyword: query, limit: SEARCH_LIMIT });
      if (token !== this._loadToken) return;
      this._hits = res.hits;
      this._renderList();
    } catch (err) {
      if (token === this._loadToken) root.getElementById("list").innerHTML = `<div class="empty err">검색하지 못했어요: ${esc(err.message || err)}</div>`;
    }
  }

  _renderList() {
    const listEl = this.shadowRoot.getElementById("list");
    const note = this.shadowRoot.getElementById("note");
    const selId = this._detail?.rec.id;

    if (this._hits) {
      const hits = this._kind ? this._hits.filter((h) => h.kind === this._kind) : this._hits;
      const groups = new Map();
      for (const h of hits) {
        if (!groups.has(h.recording_id)) groups.set(h.recording_id, { rec: h, hits: [] });
        groups.get(h.recording_id).hits.push(h);
      }
      const capped = this._hits.length >= SEARCH_LIMIT ? " (최근 것부터 일부만)" : "";
      note.textContent = `${groups.size.toLocaleString()}개 녹음 · ${hits.length.toLocaleString()}곳${capped}`;
      if (!hits.length) {
        listEl.innerHTML = `<div class="empty">“${esc(this._query)}”이(가) 나온 곳이 없어요.<br>띄어쓰기는 무시하고 찾아요. 아직 변환되지 않은 녹음은 검색되지 않아요.</div>`;
        return;
      }
      listEl.innerHTML = [...groups.values()]
        .map(({ rec, hits: list }) => {
          const rows = list
            .map(
              (h) => `<button class="hit" data-rec="${h.recording_id}" data-idx="${h.idx}" data-start="${h.start_s}">
                <span class="time">${fmtTime(h.start_s)}</span>
                <span class="ctx">${snippet(h, this._query)}</span>
              </button>`,
            )
            .join("");
          return `<div class="card${rec.recording_id === selId ? " sel" : ""}">
              <div class="group-head" data-rec="${rec.recording_id}" data-start="${list[0].start_s}" data-idx="${list[0].idx}">
                <span class="name">${esc(title(rec))}</span><span class="badge">${esc(KIND_LABEL[rec.kind] || "")}</span>
              </div>
              <div class="meta" style="padding:0 14px 8px">${fmtDate(rec.started_at)}${rec.duration ? ` · ${fmtDuration(rec.duration)}` : ""} · ${list.length}곳</div>
              ${rows}
            </div>`;
        })
        .join("");
      return;
    }

    note.textContent = this._recordings.length ? `최근 녹음${this._hasMore ? "" : ` ${this._recordings.length.toLocaleString()}개`}` : "";
    if (!this._recordings.length) {
      listEl.innerHTML = `<div class="empty">아직 등록된 녹음이 없어요.<br>녹음 폴더에 파일이 들어오면 자동으로 나타나요.</div>`;
      return;
    }
    const rows = this._recordings
      .map(
        (r) => `<button class="rec${r.id === selId ? " sel" : ""}" data-rec="${r.id}">
          <div class="top"><span class="name">${esc(title(r))}</span>${statusBadge(r)}</div>
          <div class="meta">${esc(KIND_LABEL[r.kind] || "")} · ${fmtDate(r.started_at)}${r.duration ? ` · ${fmtDuration(r.duration)}` : ""}</div>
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
    const el = ev.target.closest("[data-rec]");
    if (!el) return;
    const recId = Number(el.dataset.rec);
    const start = el.dataset.start !== undefined ? Number(el.dataset.start) : null;
    const idx = el.dataset.idx !== undefined ? Number(el.dataset.idx) : null;
    this._openDetail(recId, start, idx, this._hits ? this._query : "");
  }

  async _openDetail(recId, start, focusIdx, keyword) {
    const detailEl = this.shadowRoot.getElementById("detail");
    const same = this._detail && this._detail.rec.id === recId;
    if (same && start !== null) {
      // Same recording already open: just jump, keep the player running.
      this._detail.focusIdx = focusIdx;
      this._detail.keyword = keyword;
      this._renderLines();
      this._seek(start - LEAD_IN, true);
      this._scrollTo(focusIdx);
      return;
    }
    const token = ++this._detailToken;
    detailEl.innerHTML = `<div class="card"><div class="placeholder">대본을 불러오는 중…</div></div>`;
    this._detail = { rec: { id: recId }, segments: [], keyword, focusIdx };
    this._applyLayout();
    this._renderList();
    try {
      const [data, signed] = await Promise.all([
        this._ws({ type: `${DOMAIN}/transcript`, recording_id: recId }),
        this._ws({ type: "auth/sign_path", path: `/api/${DOMAIN}/audio/${recId}`, expires: SIGN_SECONDS }),
      ]);
      if (token !== this._detailToken) return;
      this._detail = { rec: data.recording, segments: data.segments.filter((s) => s.text), keyword, focusIdx };
      this._renderDetail(signed.path, start);
      this._renderList();
    } catch (err) {
      if (token === this._detailToken) detailEl.innerHTML = `<div class="card"><div class="placeholder err">녹음을 열지 못했어요: ${esc(err.message || err)}</div></div>`;
    }
  }

  _closeDetail() {
    const audio = this.shadowRoot.getElementById("audio");
    if (audio) audio.pause();
    this._detail = null;
    this.shadowRoot.getElementById("detail").innerHTML = `<div class="card"><div class="placeholder">왼쪽에서 녹음이나 검색 결과를 고르면<br>여기서 대본을 보고 바로 들을 수 있어요.</div></div>`;
    this._applyLayout();
    this._renderList();
  }

  _renderDetail(audioUrl, start) {
    const { rec } = this._detail;
    const detailEl = this.shadowRoot.getElementById("detail");
    const unfinished =
      rec.status === "done"
        ? ""
        : rec.status === "error"
          ? `<div class="warn err">변환 중 오류가 난 녹음이에요. 들을 수는 있어요.</div>`
          : `<div class="warn">아직 변환 중이에요 (${Math.floor(rec.progress || 0)}%). 지금까지 된 부분만 보여요.</div>`;
    detailEl.innerHTML = `<div class="card">
        <div class="dhead">
          <button class="icon" id="back" title="목록으로"><ha-icon icon="mdi:arrow-left"></ha-icon></button>
          <div class="t"><h2>${esc(title(rec))}</h2>
            <div class="meta">${esc(KIND_LABEL[rec.kind] || "")} · ${fmtDate(rec.started_at)}${rec.duration ? ` · ${fmtDuration(rec.duration)}` : ""}</div></div>
        </div>
        ${unfinished}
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
            <label><input type="checkbox" id="follow" checked> 따라가기</label>
          </div>
        </div>
        <div class="lines" id="lines"></div>
      </div>`;

    const audio = detailEl.querySelector("#audio");
    this._nowIdx = -1;
    audio.addEventListener("timeupdate", () => this._onTime(audio.currentTime));
    audio.addEventListener("error", () => {
      const warn = document.createElement("div");
      warn.className = "warn err";
      warn.textContent = "녹음 파일을 재생할 수 없어요. 파일이 옮겨졌거나 브라우저가 지원하지 않는 형식일 수 있어요.";
      detailEl.querySelector(".player").prepend(warn);
    }, { once: true });
    if (start !== null && start !== undefined) {
      audio.addEventListener("loadedmetadata", () => this._seek(start - LEAD_IN, true), { once: true });
    }
    audio.src = audioUrl;

    detailEl.querySelector("#back").addEventListener("click", () => this._closeDetail());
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
    detailEl.querySelector('[data-rate="1"]').classList.add("on");
    detailEl.querySelector("#lines").addEventListener("click", (ev) => {
      const line = ev.target.closest(".line");
      if (line) this._seek(Number(line.dataset.start), true);
    });
    this._renderLines();
    if (this._detail.focusIdx !== null && this._detail.focusIdx !== undefined) this._scrollTo(this._detail.focusIdx);
  }

  _renderLines() {
    const { segments, keyword, focusIdx } = this._detail;
    const linesEl = this.shadowRoot.getElementById("lines");
    if (!linesEl) return;
    if (!segments.length) {
      linesEl.innerHTML = `<div class="empty">아직 변환된 문장이 없어요. 재생은 할 수 있어요.</div>`;
    } else {
      linesEl.innerHTML = segments
        .map(
          (s) => `<div class="line${s.idx === focusIdx ? " focus" : ""}" data-idx="${s.idx}" data-start="${s.start_s}">
            <span class="time">${fmtTime(s.start_s)}</span><span>${highlight(s.text, keyword)}</span></div>`,
        )
        .join("");
    }
    // Matches of the search word inside this recording, for ◀ ▶ jumping.
    const re = keyword ? keywordRegex(keyword) : null;
    this._detail.matches = re ? segments.filter((s) => { re.lastIndex = 0; return re.test(s.text); }) : [];
    this._detail.matchPos = Math.max(0, this._detail.matches.findIndex((s) => s.idx === focusIdx));
    this._renderFinder();
    this._nowIdx = -1;
  }

  _renderFinder() {
    const finder = this.shadowRoot.getElementById("finder");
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
    const audio = this.shadowRoot.getElementById("audio");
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
    const linesEl = this.shadowRoot.getElementById("lines");
    linesEl.querySelector(".line.now")?.classList.remove("now");
    if (idx < 0) return;
    const line = linesEl.querySelector(`.line[data-idx="${idx}"]`);
    if (!line) return;
    line.classList.add("now");
    if (this.shadowRoot.getElementById("follow")?.checked) {
      const box = linesEl.getBoundingClientRect();
      const r = line.getBoundingClientRect();
      if (r.top < box.top || r.bottom > box.bottom) line.scrollIntoView({ block: "center", behavior: "smooth" });
    }
  }
}

customElements.define("ha-call-note-panel", HaCallNotePanel);
