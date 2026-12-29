(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const pct = (x, d = 1) => (x == null || isNaN(x) ? "–" : (x >= 0 ? "+" : "") + (x * 100).toFixed(d) + "%");
  const num = (x, d = 2) => (x == null || isNaN(x) ? "–" : Number(x).toFixed(d));
  const cls = (x) => (x == null ? "" : x >= 0 ? "pos" : "neg");
  const fmtDate = (iso) => {
    if (!iso) return "–";
    const d = new Date(iso.slice(0, 10) + "T00:00:00Z");
    return d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
  };
  const daysUntil = (iso) => Math.round((new Date(iso.slice(0, 10) + "T00:00:00Z") - Date.now()) / 86400000);
  const topPct = (p) => (p == null ? "–" : "top " + Math.max(1, Math.round(100 - p)) + "%");
  const share = (x, d = 0) => pct(x, d).replace("+", "");
  const isV2 = (o) => String((o && o.rules_version) || "").startsWith("2.");
  const sizeOf = (state) => state.portfolio_size || (isV2(state) ? 30 : 25);

  // The daily job commits site/data/ to GitHub. Read it from the latest commit there, so updates
  // show without a new Vercel deploy and every file comes from the same commit. Fall back to the
  // branch (GitHub caches it for a few minutes), then to the copy bundled with this deploy.
  const REPO = "vishalrana/investment";
  let sourcesPromise = null;

  function dataSources() {
    if (!sourcesPromise) {
      sourcesPromise = (async () => {
        const list = [`https://raw.githubusercontent.com/${REPO}/main/site/`, ""];
        try {
          const r = await fetch(`https://api.github.com/repos/${REPO}/commits/main`,
            { headers: { Accept: "application/vnd.github.sha" }, cache: "no-store" });
          const sha = r.ok ? (await r.text()).trim() : "";
          if (/^[0-9a-f]{40}$/.test(sha)) list.unshift(`https://raw.githubusercontent.com/${REPO}/${sha}/site/`);
        } catch (e) {
          // GitHub API unreachable or rate-limited: use the branch
        }
        return list;
      })();
    }
    return sourcesPromise;
  }

  async function getJSON(path) {
    for (const base of await dataSources()) {
      try {
        const r = await fetch(base + path + "?v=" + Date.now(), { cache: "no-store" });
        if (r.ok) return await r.json();
      } catch (e) {
        // unreachable or not JSON: try the next source
      }
    }
    return null;
  }

  function nav(state) {
    return state.cash + state.positions.reduce((a, p) => a + p.value, 0);
  }

  function renderStatus(state) {
    const el = $("status");
    const st = state.status || {};
    el.hidden = false;
    el.className = "status" + (st.ok === false ? " warn" : "");
    let msg = esc(st.message || "");
    if (state.last_run) msg += " <span class='note'>Last run " + esc(state.last_run.replace("T", " ").slice(0, 16)) + " UTC.</span>";
    const dc = state.daily_check;
    if (dc) msg += ` <span class='note'>Checked every morning since ${fmtDate(dc.since)}: SEC filings, the S&amp;P 500 list and, for banks, the FDIC's failed banks. ` +
      (dc.sell_new ? "Every sale rule is live." : `Three new sale rules (leaving the index between reviews, a failed bank, a late annual report) only report what they would sell until ${fmtDate(dc.sell_new_from)}.`) + "</span>";
    const prev = state.previous;
    const ver = (v) => esc(String(v || "").split(" ")[0]);
    const hist = state.rules_history || [];
    const cont = hist.length ? hist[hist.length - 1] : null;   // a rules change that kept the portfolio
    if (cont) {
      msg += ` <span class='note'>Rules ${ver(cont.to)} since ${fmtDate(cont.date)}, carrying on the rules ${ver(cont.from)} portfolio` +
        `${prev ? " built on " + fmtDate(prev.until) : ""}.</span>`;
    }
    if (prev) {
      const link = prev.file ? ` <a href="https://github.com/${REPO}/blob/main/site/${esc(prev.file)}" target="_blank" rel="noopener">Archived portfolio</a>.` : "";
      const from = prev.inception_date ? " from " + fmtDate(prev.inception_date) : "";
      msg += cont
        ? ` <span class='note'>The rules ${ver(prev.rules_version)} paper portfolio${from} was replaced on ${fmtDate(prev.until)}.${link}</span>`
        : ` <span class='note'>Rules ${ver(state.rules_version)} since ${fmtDate(prev.until)}; ` +
          `the rules ${ver(prev.rules_version)} paper portfolio${from} was replaced.${link}</span>`;
    }
    el.innerHTML = msg;
  }

  function renderCards(state) {
    const n = state.positions.length;
    const total = nav(state);
    const cashShare = total > 0 ? state.cash / total : 0;
    const h = state.history || [];
    const first = h[0], last = h[h.length - 1];
    let perf = "–", perfSub = "starts after the first review";
    if (first && last) {
      perf = pct(last.portfolio / first.portfolio - 1);
      const parts = [];
      for (const b of ["SPY", "QUAL"]) if (first[b] && last[b]) parts.push(b + " " + pct(last[b] / first[b] - 1));
      perfSub = (parts.join(" · ") || "") + " · since " + fmtDate(state.inception_date);
    }
    const due = state.next_review_due;
    const dueIn = due ? daysUntil(due) : null;
    const cards = [
      ["Next review", fmtDate(due), dueIn == null ? "" : dueIn > 0 ? "in " + dueIn + " days" : "due now"],
      ["Holdings", n + " / " + sizeOf(state), "cash " + (cashShare * 100).toFixed(1) + "% of the model"],
      ["Model since start", perf, perfSub],
      ["Last review", fmtDate(state.last_review && state.last_review.date),
        state.last_review ? state.last_review.passed + " of " + state.last_review.scored + " scored companies passed" + (isV2(state) ? " every buy check" : "") : "not yet run"],
    ];
    $("cards").innerHTML = cards.map(([k, v, s]) =>
      `<div class="card"><div class="k">${esc(k)}</div><div class="v ${k === "Model since start" && first ? cls(last.portfolio / first.portfolio - 1) : ""}">${esc(v)}</div><div class="s">${esc(s)}</div></div>`).join("");
  }

  function renderTodo(state) {
    const items = [];
    const lr = state.last_review;
    const actions = state.actions || [];
    const since = lr ? lr.date : null;
    for (const a of actions) {
      if ((!since || a.date < since) && !(a.action === "TICKER" && daysUntil(a.date) > -90)) continue;
      const kind = a.action === "BUY" ? "buy" : ["SELL", "TRIM", "SELLING"].includes(a.action) ? "sell" : "hold";
      const verb = { BUY: "Buy", SELL: "Sell", TRIM: "Trim", WATCH: "Watch", TAX_HOLD: "Hold for tax",
        TICKER: "New ticker", CIK: "New SEC number", SELLING: "Selling" }[a.action] || a.action;
      let extra = "";
      if (a.action === "SELL" && a.ret != null) extra = " · " + pct(a.ret) + (a.long_term ? " · long-term" : " · short-term");
      if (a.action === "BUY" && a.rank != null) extra = " · " + topPct(a.rank) + (isV2(state) ? " of its sector" : "");
      if (a.action === "TRIM" && a.fraction != null) extra = " · sell " + share(a.fraction) + " of the holding";
      items.push(`<div class="todo-item ${kind}"><div class="t">${verb} ${esc(a.ticker)} <span class="note">${esc(a.name || "")} · ${fmtDate(a.date)}${extra}</span></div><div class="r">${esc(a.reason)}</div></div>`);
    }
    for (const p of state.positions) {
      if (p.no_price_since) {
        items.push(`<div class="todo-item hold"><div class="t">${esc(p.ticker)}: no price since ${fmtDate(p.no_price_since)}</div><div class="r">${esc(p.note || "")}</div></div>`);
      }
      if (p.status === "tax_hold") {
        items.push(`<div class="todo-item hold"><div class="t">Sell ${esc(p.ticker)} on or after ${fmtDate(p.sell_after)}</div><div class="r">Outside the keep zone at the last review; waiting for the 24-month mark (${pct(p.growth - 1)} so far).</div></div>`);
      }
    }
    const recentAlerts = (state.alerts || []).filter((a) => daysUntil(a.date) > -90);
    const said = { sold: "The model sold it.", selling: "The model sells it at the next close." };
    for (const a of recentAlerts) {
      const what = esc(a.what) + (a.kind_text ? ": " + esc(a.kind_text) : "") + (a.note ? " (" + esc(a.note) + ")" : "");
      items.push(`<div class="todo-item sell"><div class="t">${esc(a.ticker)}: ${String(a.item).startsWith("NT ") ? "form" : "8-K item"} ${esc(a.item)} on ${fmtDate(a.date)}</div><div class="r">${what}. ${said[a.action] || "Check the filing before the next review."} ${a.url ? `<a href="${esc(a.url)}" target="_blank" rel="noopener">Filing</a>` : ""}</div></div>`);
    }
    for (const w of (state.would_sell || []).filter((x) => daysUntil(x.date) > -90)) {
      items.push(`<div class="todo-item hold"><div class="t">Dry run: would sell ${esc(w.ticker)} <span class="note">${esc(w.name || "")} · ${fmtDate(w.date)}</span></div><div class="r">${esc(w.reason)}. Not sold: this rule sells from ${fmtDate((state.daily_check || {}).sell_new_from)}.</div></div>`);
    }
    for (const f of (state.flags || []).filter((x) => daysUntil(x.date) > -30)) {
      if (/^(8-K item|form) /.test(String(f.what || ""))) continue;     // listed above with its filing
      items.push(`<div class="todo-item hold"><div class="t">${esc(f.ticker)}: flag on ${fmtDate(f.date)}</div><div class="r">${esc(f.what)}. Nothing is sold on a flag; check the news.</div></div>`);
    }
    $("todo").innerHTML = items.length ? items.join("") :
      `<p class="empty">Nothing to do until the next review on ${fmtDate(state.next_review_due)}.</p>`;
  }

  function renderHoldings(state) {
    const rows = [...state.positions].sort((a, b) => (b.composite_pct || 0) - (a.composite_pct || 0));
    if (!rows.length) {
      $("holdings").innerHTML = "<tr><td class='empty'>No holdings yet. The first review fills the portfolio.</td></tr>";
      return;
    }
    const head = "<tr><th>Ticker</th><th>Company</th><th>Sector</th><th>Bought</th><th>Long-term from</th><th class='num'>Buy price</th><th class='num'>Last</th><th class='num'>Return</th><th>" + (isV2(state) ? "Rank in sector" : "Rank") + "</th><th>Status</th></tr>";
    const body = rows.map((p) => {
      const lt = p.long_term_after && daysUntil(p.long_term_after) <= 0;
      const status = p.status === "tax_hold" ? `<span class="pill hold">sell after ${fmtDate(p.sell_after)}</span>` :
        p.status === "watch" ? `<span class="pill hold" title="Outside the keep zone at the last review; sold only if still outside at the next one">watch</span>` :
        p.no_price_since ? `<span class="pill hold" title="${esc(p.note || "")}">${p.listing === "gone" ? "no longer trades" : "no price"}</span>` :
        p.note ? `<span class="pill hold" title="${esc(p.note)}">data gap</span>` : `<span class="pill">hold</span>`;
      return `<tr><td><b>${esc(p.ticker)}</b></td><td>${esc(p.name)}</td><td>${esc(p.sector)}</td><td>${fmtDate(p.bought_on)}</td>` +
        `<td>${lt ? "reached" : fmtDate(p.long_term_after)}</td><td class="num">${num(p.buy_price)}</td><td class="num">${num(p.last_close)}</td>` +
        `<td class="num ${cls(p.growth - 1)}">${pct(p.growth - 1)}</td><td>${topPct(p.composite_pct)}</td><td>${status}</td></tr>`;
    }).join("");
    $("holdings").innerHTML = head + body;
    $("holdings-note").textContent = "Returns include dividends. 'Long-term from' is the first day a sale counts as a long-term gain in India (held more than 24 months), based on the model's purchase date.";
  }

  function renderChart(state) {
    const h = state.history || [];
    const el = $("chart");
    if (h.length < 2) {
      el.innerHTML = "<p class='empty'>The chart starts after the first update following the first review.</p>";
      return;
    }
    const series = [["portfolio", "Model", "var(--accent)"], ["SPY", "SPY", "var(--spy)"], ["QUAL", "QUAL", "var(--qual)"]]
      .filter(([k]) => h.every((p) => p[k] != null));
    const W = Math.max(300, Math.round(el.clientWidth - 20)), H = Math.max(200, Math.min(300, Math.round(W * 0.4)));
    const L = 44, R = 10, T = 10, B = 26;
    const vals = h.flatMap((p) => series.map(([k]) => (p[k] / h[0][k]) * 100));
    let lo = Math.min(...vals), hi = Math.max(...vals);
    const pad = (hi - lo) * 0.08 || 2; lo -= pad; hi += pad;
    const x = (i) => L + (i * (W - L - R)) / (h.length - 1);
    const y = (v) => T + ((hi - v) * (H - T - B)) / (hi - lo);
    const ticks = 4;
    let grid = "";
    for (let i = 0; i <= ticks; i++) {
      const v = lo + ((hi - lo) * i) / ticks;
      grid += `<line x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}" stroke="#e4e3de"/><text x="${L - 6}" y="${y(v) + 4}" font-size="11" text-anchor="end" fill="#6b6b66">${v.toFixed(hi - lo < 8 ? 1 : 0)}</text>`;
    }
    const labelIdx = [0, Math.floor((h.length - 1) / 2), h.length - 1];
    const xl = labelIdx.map((i) => `<text x="${x(i)}" y="${H - 6}" font-size="11" text-anchor="${i === 0 ? "start" : i === h.length - 1 ? "end" : "middle"}" fill="#6b6b66">${fmtDate(h[i].date)}</text>`).join("");
    const lines = series.map(([k, , color]) => {
      const d = h.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y((p[k] / h[0][k]) * 100).toFixed(1)}`).join("");
      return `<path d="${d}" fill="none" stroke="${color}" stroke-width="${k === "portfolio" ? 2.4 : 1.6}"/>`;
    }).join("");
    el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Model against SPY and QUAL, start = 100">${grid}${xl}${lines}</svg>` +
      `<div class="legend">${series.map(([k, label, color]) => `<span><i style="background:${color}"></i>${label} ${pct(h[h.length - 1][k] / h[0][k] - 1)}</span>`).join("")}</div>`;
  }

  const GATES_1 = [["gate_profit", "profit"], ["gate_cash", "cash"], ["gate_cfa", "cash/assets"], ["gate_debt", "debt"]];
  const GATES_2 = GATES_1.concat([["gate_mom", "trend"], ["gate_iss", "new shares"]]);
  const GATES_BANK = [["gate_profit", "profit"], ["gate_capital", "capital"], ["gate_growth", "loan growth"],
    ["gate_mom", "trend"], ["gate_iss", "new shares"]];

  function renderReview(state, review) {
    if (!review) {
      $("review-summary").innerHTML = "<p class='empty'>No review has run yet.</p>";
      $("ranking").innerHTML = "";
      $("unscored-box").hidden = true;
      $("sectors-box").hidden = true;
      return;
    }
    const v2 = isV2(review);
    const zone = v2 ? "the top 20% of their sector" : "the top 20%";
    const counts = [review.buys + " buys", review.sells + " sells"];
    if (v2) counts.push((review.watch || 0) + " on watch");
    counts.push(review.tax_holds + " tax holds");
    if (v2 && review.trims) counts.push(review.trims + " trims");
    $("review-summary").innerHTML = `<p>Run on ${fmtDate(review.date)} with prices from ${fmtDate(review.price_date)} (rules ${esc(String(review.rules_version || "").split(" ")[0])}): ` +
      `${review.universe} companies, ${review.excluded_sector} in excluded sectors, ${review.scored} scored, ` +
      `<b>${review.passed} passed</b> ${v2 ? "every buy check" : "the quality check"}, ${review.in_buy_zone} of them in ${zone}. ` +
      `${counts.join(", ")}${review.unfilled_slots ? ", " + review.unfilled_slots + " slots left in cash" : ""}.</p>` +
      (review.coverage ? `<p class="note">Data: ${review.coverage.with_trend} of ${review.coverage.scored} scored companies had a 12-month price trend, ` +
        `${review.coverage.with_share_change} a share count from a year earlier and ${review.coverage.with_ebit} an operating profit (EBIT) figure; ` +
        `without EBIT, value is measured by cash flow ÷ EV alone.</p>` : "") +
      ((review.ranking || []).some((r) => r.sector === "Banks") ? `<p class="note">Banks (rules 2.2) are ranked only against each other: half on marked capital ` +
        `(equity after goodwill, other intangibles and losses on bonds held to maturity, as a share of tangible assets; more is better), half on slow loan growth ` +
        `over 3 years. A bank must make a profit for its shareholders, not be in the weakest 20% of banks for capital or the fastest 20% for loan growth, and pass ` +
        `the usual trend and new-share checks; one in the weakest 20% for capital at a review is sold.</p>` : "");
    const sec = review.sectors || [];
    $("sectors-box").hidden = !sec.length;
    $("sectors").innerHTML = "<tr><th>Sector</th><th class='num'>Slots</th><th class='num'>Held</th></tr>" +
      sec.map((r) => `<tr><td>${esc(r.sector)}</td><td class="num">${r.slots}</td><td class="num">${r.held}</td></tr>`).join("");
    const held = new Set(state.positions.map((p) => p.ticker));
    const gates = v2 ? GATES_2 : GATES_1;
    const isBank = (r) => r.sector === "Banks";
    const failed = (r) => '<span class="pill fail">' + (isBank(r) ? GATES_BANK : gates).filter(([k]) => r[k] === false).map(([, label]) => label).join(", ") + "</span>";
    const banks = (review.ranking || []).some(isBank);
    const draw = () => {
      const all = $("show-all").checked;
      const rows = review.ranking.filter((r) => all || r.passes);
      let head, body;
      if (v2) {
        head = "<tr><th>#</th><th>Ticker</th><th>Company</th><th>Sector</th><th>Rank in sector</th><th class='num'>Cash flow / assets</th>" +
          "<th class='num'>Debt / assets</th><th class='num'>EBIT / EV</th><th class='num'>Cash flow / EV</th>" +
          (banks ? "<th class='num'>Marked capital</th><th class='num'>Loan growth, 3 years</th>" : "") + "<th class='num'>12-month trend</th>" +
          "<th class='num'>Share change</th><th>Buy checks</th><th></th></tr>";
        body = rows.map((r, i) => `<tr><td>${i + 1}</td><td><b>${esc(r.ticker)}</b></td><td>${esc(r.name)}</td><td>${esc(r.sector)}</td>` +
          `<td>${topPct(r.composite_pct)}</td><td class="num">${num(r.cfa, 3)}</td><td class="num">${num(r.da, 3)}</td>` +
          `<td class="num">${num(r.ebit_ev, 3)}</td><td class="num">${num(r.ocf_ev, 3)}</td>` +
          (banks ? `<td class="num">${r.capital == null ? "–" : share(r.capital, 1)}</td><td class="num">${r.loan_growth == null ? "–" : pct(r.loan_growth, 1) + "/yr"}</td>` : "") +
          `<td class="num ${cls(r.mom)}">${pct(r.mom, 0)}</td>` +
          `<td class="num">${pct(r.share_growth, 1)}</td><td>${r.passes ? '<span class="pill">pass</span>' : failed(r)}</td>` +
          `<td>${held.has(r.ticker) ? "held" : ""}</td></tr>`).join("");
      } else {
        head = "<tr><th>#</th><th>Ticker</th><th>Company</th><th>Sector</th><th>Rank</th><th class='num'>Cash flow / assets</th><th class='num'>Debt / assets</th><th class='num'>Book / price</th><th>Checks</th><th></th></tr>";
        body = rows.map((r, i) => `<tr><td>${i + 1}</td><td><b>${esc(r.ticker)}</b></td><td>${esc(r.name)}</td><td>${esc(r.sector)}</td>` +
          `<td>${topPct(r.composite_pct)}</td><td class="num">${num(r.cfa, 3)}</td><td class="num">${num(r.da, 3)}</td><td class="num">${num(r.bm, 3)}</td>` +
          `<td>${r.passes ? '<span class="pill">pass</span>' : failed(r)}</td><td>${held.has(r.ticker) ? "held" : ""}</td></tr>`).join("");
      }
      $("ranking").innerHTML = head + body;
    };
    $("show-all").onchange = draw;
    draw();
    const un = review.unscored || [];
    $("unscored-box").hidden = !un.length;
    $("unscored").innerHTML = "<tr><th>Ticker</th><th>Company</th><th>Sector</th><th>Missing</th></tr>" +
      un.map((r) => `<tr><td>${esc(r.ticker)}</td><td>${esc(r.name)}</td><td>${esc(r.sector)}</td><td>${esc(r.missing)}</td></tr>`).join("");
  }

  function renderClosed(state) {
    const rows = [...(state.closed || [])].reverse();
    if (!rows.length) {
      $("closed").innerHTML = "<tr><td class='empty'>None yet.</td></tr>";
      return;
    }
    $("closed").innerHTML = "<tr><th>Ticker</th><th>Company</th><th>Bought</th><th>Sold</th><th class='num'>Days</th><th class='num'>Return</th><th>Tax</th><th>Reason</th></tr>" +
      rows.map((c) => `<tr><td><b>${esc(c.ticker)}</b></td><td>${esc(c.name)}</td><td>${fmtDate(c.bought_on)}</td><td>${fmtDate(c.sold_on)}</td>` +
        `<td class="num">${c.held_days}</td><td class="num ${cls(c.return)}">${pct(c.return)}</td><td>${c.long_term ? "long-term" : "short-term"}</td><td>${esc(c.reason)}</td></tr>`).join("");
  }

  function lineChart(el, points, series) {
    const W = Math.max(300, Math.round(el.clientWidth - 20)), H = Math.max(200, Math.min(320, Math.round(W * 0.45)));
    const L = 44, R = 10, T = 10, B = 26;
    const vals = points.flatMap((p) => series.map(([k]) => p[k]).filter((v) => v != null));
    let lo = Math.min(...vals), hi = Math.max(...vals);
    const pad = (hi - lo) * 0.06 || 2; lo -= pad; hi += pad;
    const x = (i) => L + (i * (W - L - R)) / (points.length - 1);
    const y = (v) => T + ((hi - v) * (H - T - B)) / (hi - lo);
    let grid = "";
    for (let i = 0; i <= 4; i++) {
      const v = lo + ((hi - lo) * i) / 4;
      grid += `<line x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}" stroke="#e4e3de"/><text x="${L - 6}" y="${y(v) + 4}" font-size="11" text-anchor="end" fill="#6b6b66">${v.toFixed(0)}</text>`;
    }
    const idx = [0, Math.floor((points.length - 1) / 2), points.length - 1];
    const xl = idx.map((i) => `<text x="${x(i)}" y="${H - 6}" font-size="11" text-anchor="${i === 0 ? "start" : i === points.length - 1 ? "end" : "middle"}" fill="#6b6b66">${fmtDate(points[i].date)}</text>`).join("");
    const lines = series.map(([k, , color, width]) => {
      let d = "", pen = false;
      points.forEach((p, i) => {
        if (p[k] == null) { pen = false; return; }
        d += `${pen ? "L" : "M"}${x(i).toFixed(1)},${y(p[k]).toFixed(1)}`;
        pen = true;
      });
      return `<path d="${d}" fill="none" stroke="${color}" stroke-width="${width || 1.6}"/>`;
    }).join("");
    const last = (k) => { for (let i = points.length - 1; i >= 0; i--) if (points[i][k] != null) return points[i][k]; return null; };
    el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Growth of 100">${grid}${xl}${lines}</svg>` +
      `<div class="legend">${series.map(([k, label, color]) => `<span><i style="background:${color}"></i>${label} ${last(k) == null ? "" : num(last(k), 0)}</span>`).join("")}</div>`;
  }

  function renderCompare(c) {
    $("bt-section").hidden = false;
    const r21 = c.rules["2.1"] || {}, r2 = c.rules["2.0"] || {}, r1 = c.rules["1.1"] || {}, r22 = c.rules["2.2"] || {};
    const m21 = r21.metrics || {}, m2 = r2.metrics || {}, m1 = r1.metrics || {}, m22 = r22.metrics || {};
    const d = c.decision || {}, d21 = c.decision_2_1 || {}, ewh = d21.ew_hold_from_first_review || {};
    $("bt-summary").innerHTML = `<p>All rule sets run on the same ${c.reviews_count} reviews from ${fmtDate(c.first_review)} to ` +
      `${fmtDate(c.last_review)}, valued to ${fmtDate(c.end)}. Each review used only SEC figures filed before that date and the ` +
      `S&amp;P 500 members on that date. Growth of 100, before tax:</p>`;
    const series = [["r22", "Rules 2.2 (live: 2.1 with banks)", "var(--accent)", 2.4], ["r21", "Rules 2.1", "#a3612a"], ["r20", "Rules 2.0", "#3d6fb6"],
      ["r11", "Rules 1.1", "#7b8794"], ["EW", "Equal-weight universe", "#b5b4ad"], ["SPY", "SPY", "var(--spy)"]];
    lineChart($("bt-chart"), c.curve, series.filter((s) => c.curve.some((p) => p[s[0]] != null)));
    const row = (label, s, afterTax) => s && s.cagr != null ? `<tr><td>${label}</td><td class="num">${pct(s.cagr)}</td>` +
      `<td class="num">${afterTax == null ? "–" : pct(afterTax)}</td><td class="num">${share(s.volatility, 1)}</td>` +
      `<td class="num">${pct(s.max_drawdown)}</td><td class="num">${num(s.sharpe, 2)}</td></tr>` : "";
    $("bt-metrics").innerHTML = "<tr><th></th><th class='num'>Yearly return, $, before tax</th><th class='num'>Yearly return, ₹, after tax</th>" +
      "<th class='num'>Volatility</th><th class='num'>Worst fall</th><th class='num'>Sharpe</th></tr>" +
      row("Rules 2.2 (live: 2.1 with banks)", m22.model, r22.after_tax && r22.after_tax.cagr_inr) +
      row("Rules 2.1", m21.model, r21.after_tax && r21.after_tax.cagr_inr) +
      row("Rules 2.0", m2.model, r2.after_tax && r2.after_tax.cagr_inr) + row("Rules 1.1", m1.model, r1.after_tax && r1.after_tax.cagr_inr) +
      row("Equal-weight universe", m1.EW) + row("SPY held throughout", m1.SPY, c.spy_after_tax && c.spy_after_tax.cagr_inr) +
      row(`QUAL (from ${fmtDate(m1.QUAL && m1.QUAL.start)})`, m1.QUAL);
    const gap = (x) => x == null ? "–" : (x >= 0 ? "+" : "−") + Math.abs(x * 100).toFixed(1) + " points a year";
    const alpha = (label, s) => s && s.alpha_annual != null ? `${label}: ${pct(s.alpha_annual)} a year against SPY before tax (t = ${num(s.alpha_t, 1)}).` : "";
    $("bt-relative").textContent = `Decision rule, fixed before the test: switch to rules 2.0 if it beats 1.1 after tax by at least 1 point a year ` +
      `(result ${gap(d.gap_2_0_vs_1_1)}: ${d.switch_to_2_0 ? "met" : "under the bar on this data; it was met, +1.5 points, on the data of 15 December 2026, when the portfolio switched"}). Put real money behind it only if it is within ` +
      `0.5 points a year of SPY after tax, with a worst fall no more than 5 points deeper (result ${gap(d.gap_2_0_vs_spy)}: ` +
      `${d.real_money ? "met" : "not met, so an S&P 500 index fund holds the core and this model runs on paper or with a small share, judged again on two years of live results"}). ` +
      (r21.metrics ? `Rules 2.1, chosen on 15 December 2026 after this test had been run, keeps 2.0's buying but sells only when a company leaves the S&P 500: ` +
        `${gap(d21.gap_2_1_vs_spy)} against SPY after tax here. Most of that lead comes from gaps in the early data rather than stock picking: buying every one of the ` +
        `${ewh.companies == null ? "–" : ewh.companies} companies with prices at the first review and never selling earned ${pct(ewh.cagr)} a year before tax, against ` +
        `${pct(m1.SPY && m1.SPY.cagr)} for SPY. In the 15 December study, never selling trailed SPY from every later start (2014 to 2022), so 2.1 is judged on live results, not on this test. ` : "") +
      [alpha("Rules 2.1", m21.model), alpha("Rules 2.0", m2.model), alpha("Rules 1.1", m1.model)].filter(Boolean).join(" ") +
      " A t-value below about 2 means the difference could easily be luck." + bankText(c) + dailyText(c);
    const byYear = (rs) => { const o = {}; for (const r of rs.years || []) o[r.year] = r; return o; };
    const y21 = byYear(r21), y2 = byYear(r2), y1 = byYear(r1), y22 = byYear(r22);
    const base = (r21.years && r21.years.length ? r21.years : r2.years) || [];
    const yr = (v) => (v == null ? "–" : pct(v));
    $("bt-years").innerHTML = "<tr><th>Year</th><th class='num'>Rules 2.1</th>" + (r22.years ? "<th class='num'>Rules 2.2</th>" : "") +
      "<th class='num'>Rules 2.0</th><th class='num'>Rules 1.1</th><th class='num'>Equal-weight</th><th class='num'>SPY</th></tr>" +
      base.map((r) => { const v = (y21[r.year] || {}).model; return `<tr><td>${r.year}${r.partial ? " (part)" : ""}</td><td class="num ${cls(v)}">${yr(v)}</td>` +
        (r22.years ? `<td class="num">${yr((y22[r.year] || {}).model)}</td>` : "") +
        `<td class="num">${yr((y2[r.year] || {}).model)}</td><td class="num">${yr((y1[r.year] || {}).model)}</td><td class="num">${yr(r.EW)}</td><td class="num">${yr(r.SPY)}</td></tr>`; }).join("");
    const t21 = r21.trades || {}, t2 = r2.trades || {}, t1 = r1.trades || {}, cov = r2.coverage || {}, tax = c.tax_assumptions || {};
    const years = (days) => (days == null ? "–" : num(days / 365.25, 1));
    const ev = c.events || {};
    const evSales = (t) => (t.event_sales || []).length;
    const evText = ev.modelled ? `${ev.check === "daily" ? "The daily check is replayed on every trading day" : "Very bad events between reviews are replayed"} from every company's SEC filing history (${num(ev.read, 0)} of ${num(ev.companies, 0)} companies read): ` +
      `${evSales(t21)} sale${evSales(t21) === 1 ? "" : "s"} under 2.1, ${evSales(t2)} under 2.0, ${evSales(t1)} under 1.1` +
      ((t21.event_sales || []).concat(t2.event_sales || []).length ? ` (${[...new Set((t21.event_sales || []).concat(t2.event_sales || [], t1.event_sales || []).map((x) => x.ticker + " " + String(x.sold_on).slice(0, 4)))].join(", ")})` : "") + ". " :
      "Very bad events between reviews are not included. ";
    $("bt-notes").textContent = (r21.trades ? `Rules 2.1 sold ${t21.closed} holdings in the whole period${evSales(t21) ? "" : ", all of them companies that left the index"}. ` : "") + evText +
      `Rules 2.0 sold ${share(t2.sold_per_year)} of the portfolio a year and held its median stock ${years(t2.median_holding_days)} years; ` +
      `${share(t2.long_term_share)} of its sales were long-term for Indian tax (rules 1.1: ${share(t1.sold_per_year)}, ${years(t1.median_holding_days)} years, ${share(t1.long_term_share)}). ` +
      `Tax: ${share(tax.short_term, 1)} on gains held 24 months or less and on dividends, ${share(tax.long_term, 1)} on longer ones, in rupees; losses carried forward; ` +
      `SPY pays the same dividend tax and its gains tax when sold at the end. ` +
      `Coverage: on average ${num(cov.traced_avg, 0)} of ${num(cov.members_avg, 0)} index members could be traced to SEC filings and prices, ` +
      `and ${num(cov.scored_avg, 0)} of ${num(cov.active_avg, 0)} eligible companies were scored. Companies later taken over or bankrupt are mostly missing, ` +
      `which flatters the rule sets and the equal-weight universe more than SPY and QUAL, and flatters never selling most. Market values use the latest ` +
      `cover-page share count, adjusted for later stock splits, with counts filed in the wrong unit rescaled (fixed 15 December 2026). Not included: trading costs, ` +
      `the tax surcharge and new money. One 15-year path is a small sample; 1.1 and 2.0 were fixed before this test was run, 2.1 after; 2.2's rules and pass mark were fixed before its test, but after some of its 2022 data had been looked at.`;
  }

  function bankText(c) {
    const d = c.decision_2_2;
    if (!d) return "";
    const a = d.after_tax_cagr_inr || {}, w = d.worst_fall || {};
    const gap = (x) => x == null ? "–" : (x >= 0 ? "+" : "−") + Math.abs(x * 100).toFixed(2) + " points";
    const held = (d.bank_holdings || []).map((h) => h.ticker + " " + String(h.bought_on).slice(0, 4)).join(", ");
    return ` Banks (rules 2.2, pass mark fixed on 29 December 2026 before the test: no more than 0.3 points a year below 2.1 after tax and a worst fall no more than 2 points deeper): ` +
      `${pct(a["2.2"])} a year after tax against ${pct(a["2.1"])} for 2.1 (${gap(d.gap_2_2_vs_2_1)} a year), worst fall ${pct(w["2.2"])} against ${pct(w["2.1"])}: ` +
      `${d.passes ? "passed" : "failed, so banks stay out"}. On average ${num(d.banks_scored_avg, 1)} banks could be scored at a review` +
      (held ? `; banks held: ${held}` : "; no bank was bought") + ". SVB is in the test from a stored price history; First Republic and Signature never filed with the SEC and are missing, so no full banking crisis is in the data.";
  }

  function dailyText(c) {
    const d = c.daily_check;
    if (!d) return "";
    const e = d.effect || {};
    const one = (k) => e[k] ? `${k} ${pct(e[k].daily.after_tax_cagr_inr)} (weekly ${pct(e[k].weekly.after_tax_cagr_inr)})` : "";
    return ` Daily check (from 29 December 2026): the text check got ${d.decisions_right} of ${d.known} item 1.03 filings read by hand right ` +
      `(${d.kinds_right} of ${d.known} also of the right kind)${d.text_check_passes ? ", meeting its pass mark" : ", short of its pass mark"}. ` +
      `After tax with the daily check against the old weekly one: ${["2.1", "2.0", "1.1"].map(one).filter(Boolean).join(", ")}. Such sales are rare, so these differences decide nothing.`;
  }

  function renderBacktest(bt, cmp) {
    if (cmp && cmp.rules && cmp.curve && cmp.curve.length > 1) return renderCompare(cmp);
    if (!bt || !bt.curve || bt.curve.length < 2) return;
    $("bt-section").hidden = false;
    const m = bt.metrics || {};
    const cov = bt.coverage || {};
    $("bt-summary").innerHTML = `<p>The same rules (version ${esc(bt.rules_version)}) run on all ${bt.reviews_count} reviews from ` +
      `${fmtDate(bt.first_review)} to ${fmtDate(bt.last_review)}, valued to ${fmtDate(bt.end)}. Each review used only SEC figures ` +
      `filed before that date and the S&P 500 members on that date. Growth of 100:</p>`;
    lineChart($("bt-chart"), bt.curve, [["model", "Model", "var(--accent)", 2.4], ["EW", "Equal-weight universe", "#3d6fb6"],
      ["SPY", "SPY", "var(--spy)"], ["QUAL", "QUAL", "var(--qual)"]]);
    const row = (label, s) => s && s.cagr != null ? `<tr><td>${label}</td><td class="num">${pct(s.cagr)}</td><td class="num">${pct(s.volatility, 1).replace("+", "")}</td>` +
      `<td class="num">${pct(s.max_drawdown)}</td><td class="num">${num(s.sharpe, 2)}</td><td class="num">${pct(s.total_return, 0)}</td></tr>` : "";
    $("bt-metrics").innerHTML = "<tr><th></th><th class='num'>Yearly return</th><th class='num'>Volatility</th><th class='num'>Worst fall</th><th class='num'>Sharpe</th><th class='num'>Total</th></tr>" +
      row("Model", m.model) + row("Equal-weight universe", m.EW) + row("SPY", m.SPY) + row(`QUAL (from ${fmtDate(m.QUAL && m.QUAL.start)})`, m.QUAL);
    const rel = (label, s) => s && s.alpha_annual != null ?
      `${label}: alpha ${pct(s.alpha_annual)} a year (t = ${num(s.alpha_t, 1)}), beta ${num(s.beta, 2)}.` : "";
    $("bt-relative").textContent = [rel("Against SPY", m.model), rel("Against the equal-weight universe", m.model_vs_EW),
      rel("Against QUAL, since its launch", m.model_vs_QUAL)].filter(Boolean).join(" ") +
      " A t-value below about 2 means the difference could easily be luck.";
    const yr = (v) => (v == null ? "–" : pct(v));
    $("bt-years").innerHTML = "<tr><th>Year</th><th class='num'>Model</th><th class='num'>Equal-weight</th><th class='num'>SPY</th><th class='num'>QUAL</th></tr>" +
      (bt.years || []).map((r) => `<tr><td>${r.year}${r.partial ? " (part)" : ""}</td><td class="num ${cls(r.model)}">${yr(r.model)}</td>` +
        `<td class="num">${yr(r.EW)}</td><td class="num">${yr(r.SPY)}</td><td class="num">${yr(r.QUAL)}</td></tr>`).join("");
    const t = bt.trades || {};
    $("bt-notes").textContent = `Coverage: on average ${num(cov.traced_avg, 0)} of ${num(cov.members_avg, 0)} index members could be traced to SEC filings and prices, ` +
      `and ${num(cov.scored_avg, 0)} of ${num(cov.active_avg, 0)} eligible companies were scored. The membership history runs to ${fmtDate(bt.history_end)}; later reviews use today's list. ` +
      `Companies that were later taken over or went bankrupt are mostly missing, ` +
      `which flatters the model and the equal-weight universe more than SPY and QUAL; compare the model with the equal-weight universe first. ` +
      `Turnover averaged ${pct(cov.turnover_per_review_avg, 0).replace("+", "")} of the portfolio per review; the median holding lasted ${num(t.median_holding_days, 0)} days ` +
      `and ${pct(t.long_term_share, 0).replace("+", "")} of sales were long-term for Indian tax. Not included: trading costs, taxes, withholding on dividends, ` +
      `and the bankruptcy sell between reviews. One 15-year path is a small sample; the rules were fixed before this test was run.`;
  }

  async function main() {
    try {
      const [state, review, bt, cmp] = await Promise.all([getJSON("data/state.json"), getJSON("data/review-latest.json"),
        getJSON("data/backtest.json"), getJSON("data/backtest-compare.json")]);
      if (!state) throw new Error("No data yet.");
      renderStatus(state);
      renderCards(state);
      renderTodo(state);
      renderHoldings(state);
      renderChart(state);
      renderReview(state, review);
      renderClosed(state);
      renderBacktest(bt, cmp);
      $("meta").textContent = "Rules " + state.rules_version + ". Prices as of " + fmtDate(state.price_date) + ".";
    } catch (e) {
      const el = $("status");
      el.hidden = false;
      el.className = "status warn";
      el.textContent = "Could not load the portfolio data: " + e.message;
    }
  }
  main();
})();
