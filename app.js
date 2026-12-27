/* AI Papers Bank — front-end */
(() => {
  "use strict";

  const $ = (sel) => document.querySelector(sel);
  const state = {
    current: null,      // loaded newsletter object
    history: [],        // [{issue, generated_at, ...}]
    shownIssue: null,
    cache: {},          // issue -> newsletter object
    countdownTimer: null,
  };

  /* ---------- helpers ---------- */

  const esc = (s) =>
    String(s ?? "").replace(/[&<>"']/g, (c) =>
      ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  const fmtDate = (iso) => {
    if (!iso) return "";
    const d = new Date(iso);
    if (isNaN(d)) return "";
    return d.toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" });
  };

  const fmtDateTime = (iso) => {
    if (!iso) return "";
    const d = new Date(iso);
    if (isNaN(d)) return "";
    return d.toLocaleString("en-US", {
      month: "short", day: "numeric", hour: "2-digit", minute: "2-digit",
      timeZone: "UTC", hour12: false,
    }) + " UTC";
  };

  const fmtNum = (n) => {
    n = Number(n) || 0;
    if (n >= 1e6) return (n / 1e6).toFixed(1) + "M";
    if (n >= 1e3) return (n / 1e3).toFixed(1) + "k";
    return String(n);
  };

  const authorsLine = (authors) => {
    if (!authors || !authors.length) return "";
    const head = authors.slice(0, 3).join(", ");
    return authors.length > 3 ? `${head} +${authors.length - 3}` : head;
  };

  const firstSentence = (s) => {
    s = String(s || "").trim();
    const m = s.match(/^[^.!?]*[.!?]/);
    return m ? m[0].trim() : s;
  };

  /* ---------- countdown ---------- */

  function startCountdown(nextIssueAt) {
    const box = $("#countdownBox");
    const el = $("#countdown");
    if (state.countdownTimer) clearInterval(state.countdownTimer);
    if (!nextIssueAt) { box.hidden = true; return; }
    const target = new Date(nextIssueAt).getTime();
    if (isNaN(target)) { box.hidden = true; return; }
    box.hidden = false;
    const tick = () => {
      let ms = target - Date.now();
      if (ms <= 0) { el.textContent = "due now!"; return; }
      const h = Math.floor(ms / 3600000);
      const m = Math.floor((ms % 3600000) / 60000);
      const s = Math.floor((ms % 60000) / 1000);
      el.textContent =
        String(h).padStart(2, "0") + ":" + String(m).padStart(2, "0") + ":" + String(s).padStart(2, "0");
    };
    tick();
    state.countdownTimer = setInterval(tick, 1000);
  }

  /* ---------- rendering ---------- */

  function scoreRing(score) {
    const r = 19, c = 2 * Math.PI * r;
    const off = c * (1 - Math.min(100, Math.max(0, score)) / 100);
    const color = score >= 70 ? "#ff5c7a" : score >= 45 ? "#7c5cff" : "#22d3ee";
    return `
      <div class="score-ring" title="Trend score ${score}/100">
        <svg width="46" height="46" viewBox="0 0 46 46">
          <circle class="ring-bg" cx="23" cy="23" r="${r}" fill="none" stroke-width="4"/>
          <circle class="ring-fg" cx="23" cy="23" r="${r}" fill="none" stroke-width="4"
                  stroke="${color}" stroke-linecap="round"
                  stroke-dasharray="${c.toFixed(1)}" stroke-dashoffset="${off.toFixed(1)}"/>
        </svg>
        <span class="score-val">${score}</span>
      </div>`;
  }

  function paperCard(p) {
    const top3 = p.rank <= 3 ? " top3" : "";
    const full = String(p.summary_text || "").trim();
    const takeaway = firstSentence(full);
    const long = full.length > 240;
    const why = p.why_it_matters
      ? `<div class="paper-why"><strong>Why it matters</strong>${esc(p.why_it_matters)}</div>`
      : "";
    const tags = (p.tags || []).map((t) => `<span class="tag">${esc(t)}</span>`).join("");
    const meta = [
      p.upvotes != null ? `<span class="up">▲ ${fmtNum(p.upvotes)}</span>` : "",
      p.comments ? `<span class="cmt">💬 ${p.comments}</span>` : "",
      p.published_at ? `<span>${fmtDate(p.published_at)}</span>` : "",
      authorsLine(p.authors) ? `<span>${esc(authorsLine(p.authors))}</span>` : "",
    ].filter(Boolean).join("");

    return `
      <article class="paper-card${top3}">
        <div class="rank-col">
          <span class="rank-num">#${p.rank}</span>
          ${scoreRing(p.score || 0)}
        </div>
        <div class="paper-body">
          <h3 class="paper-title"><a href="${esc(p.url_abs)}" target="_blank" rel="noopener">${esc(p.title)}</a></h3>
          <p class="paper-takeaway">${esc(takeaway)}</p>
          ${why}
          <div class="paper-summary-wrap${long ? " clamped" : ""}">
            <p class="paper-summary">${esc(full)}</p>
            ${long ? `<button class="expand-btn" type="button">Read full summary ▾</button>` : ""}
          </div>
          <div class="paper-meta">${meta}</div>
          <div class="tag-row">${tags}</div>
          <div class="link-row">
            <a class="link-chip primary" href="${esc(p.url_abs)}" target="_blank" rel="noopener">📄 arXiv</a>
            <a class="link-chip" href="${esc(p.url_pdf)}" target="_blank" rel="noopener">⬇ PDF</a>
            <a class="link-chip" href="${esc(p.url_hf)}" target="_blank" rel="noopener">🤗 HF page</a>
          </div>
        </div>
      </article>`;
  }

  function modelCard(m, i) {
    const tags = (m.tags || []).slice(0, 4)
      .map((t) => `<span class="model-tag">${esc(t)}</span>`).join("");
    return `
      <div class="model-card">
        <span class="model-rank">#${i + 1} ${m.pipeline_tag ? "· " + esc(m.pipeline_tag) : ""}</span>
        <span class="model-name"><a href="${esc(m.url)}" target="_blank" rel="noopener">${esc(m.id)}</a></span>
        <div class="model-stats">
          <span class="likes">♥ ${fmtNum(m.likes)}</span>
          <span class="dl">⬇ ${fmtNum(m.downloads)}</span>
          <span class="trend">🔥 ${fmtNum(m.trending_score)}</span>
        </div>
        <div class="model-tags">${tags}</div>
      </div>`;
  }

  function allRow(p, i) {
    return `
      <div class="all-row">
        <span class="all-rank">${i + 1}.</span>
        <span class="all-title"><a href="${esc(p.url_abs)}" target="_blank" rel="noopener">${esc(p.title)}</a></span>
        <span class="all-up">▲ ${fmtNum(p.upvotes)}</span>
      </div>`;
  }

  function render(nl) {
    state.shownIssue = nl.issue;
    document.title = `${nl.issue} · AI Papers Bank`;

    $("#heroKicker").textContent = nl.issue === state.current?.issue ? "Latest issue" : "Issue archive";
    $("#heroTitle").textContent = `AI research digest — ${fmtDate(nl.issue)}`;
    $("#heroSub").textContent =
      `${nl.stats?.papers_scanned ?? "?"} new AI papers scanned in the last 12-hour window · ` +
      `top ${nl.stats?.papers_summarized ?? "?"} summarized${nl.llm ? ` by ${nl.llm}` : ""} and ranked · ` +
      `${nl.stats?.models_tracked ?? "?"} trending models tracked.`;

    $("#statScanned").textContent = nl.stats?.papers_scanned ?? "–";
    $("#statSummarized").textContent = nl.stats?.papers_summarized ?? "–";
    $("#statModels").textContent = nl.stats?.models_tracked ?? "–";
    $("#statUpdated").textContent = fmtDateTime(nl.generated_at);

    const isLatest = nl.issue === state.current?.issue;
    startCountdown(isLatest ? nl.next_issue_at : null);
    if (!isLatest) $("#countdownBox").hidden = true;

    const papers = nl.trending_papers || [];
    $("#trendingList").innerHTML = papers.length
      ? papers.map(paperCard).join("")
      : `<div class="state-box">No papers in this issue.</div>`;

    const models = nl.trending_models || [];
    $("#modelsGrid").innerHTML = models.length
      ? models.map(modelCard).join("")
      : `<div class="state-box">No models in this issue.</div>`;

    const all = nl.all_papers || [];
    $("#allList").innerHTML = all.length
      ? all.map(allRow).join("")
      : `<div class="state-box">Nothing collected.</div>`;

    $("#footerMeta").textContent =
      `Issue ${nl.issue} · generated ${fmtDateTime(nl.generated_at)}` +
      (nl.llm ? ` · summaries: ${nl.llm}` : " · summaries: extractive");

    // keep select in sync
    const sel = $("#issueSelect");
    if (sel.value !== nl.issue) sel.value = nl.issue;
  }

  /* ---------- data loading ---------- */

  async function fetchJSON(url) {
    const r = await fetch(url + (url.includes("?") ? "&" : "?") + "t=" + Date.now());
    if (!r.ok) throw new Error(`${url} → HTTP ${r.status}`);
    return r.json();
  }

  async function loadIssue(issue) {
    if (state.cache[issue]) return state.cache[issue];
    if (issue === state.current?.issue) return state.current;
    return fetchJSON(`data/issues/${issue}.json`);
  }

  async function showIssue(issue) {
    try {
      const nl = await loadIssue(issue);
      render(nl);
    } catch (e) {
      $("#trendingList").innerHTML =
        `<div class="state-box error-box">Could not load issue ${esc(issue)}: ${esc(e.message)}</div>`;
    }
  }

  function fillIssueSelect() {
    const sel = $("#issueSelect");
    sel.innerHTML = state.history
      .map((h) => `<option value="${esc(h.issue)}">${esc(h.issue)}</option>`)
      .join("");
    if (state.current) sel.value = state.current.issue;
  }

  async function boot() {
    try {
      const [nl, hist] = await Promise.all([
        fetchJSON("data/newsletter.json"),
        fetchJSON("data/history.json").catch(() => []),
      ]);
      state.current = nl;
      state.cache[nl.issue] = nl;
      state.history = Array.isArray(hist) && hist.length ? hist : [{ issue: nl.issue, generated_at: nl.generated_at }];
      fillIssueSelect();
      render(nl);
    } catch (e) {
      $("#heroTitle").textContent = "AI Papers Bank";
      $("#trendingList").innerHTML =
        `<div class="state-box error-box">Could not load the newsletter: ${esc(e.message)}. ` +
        `The pipeline runs every 12 hours — try again shortly.</div>`;
    }
  }

  $("#issueSelect").addEventListener("change", (e) => showIssue(e.target.value));
  $("#refreshBtn").addEventListener("click", async () => {
    state.cache = {};
    await boot();
  });
  document.addEventListener("click", (e) => {
    const btn = e.target.closest(".expand-btn");
    if (!btn) return;
    const wrap = btn.closest(".paper-summary-wrap");
    const clamped = wrap.classList.toggle("clamped");
    btn.textContent = clamped ? "Read full summary ▾" : "Show less ▴";
  });

  boot();
})();