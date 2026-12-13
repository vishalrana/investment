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

  // The weekly job commits site/data/ to GitHub. Read it from the latest commit there, so updates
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
      ["Holdings", n + " / 25", "cash " + (cashShare * 100).toFixed(1) + "% of the model"],
      ["Model since start", perf, perfSub],
      ["Last review", fmtDate(state.last_review && state.last_review.date),
        state.last_review ? state.last_review.passed + " of " + state.last_review.scored + " scored companies passed" : "not yet run"],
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
      if (!since || a.date < since) continue;
      const kind = a.action === "BUY" ? "buy" : a.action === "SELL" ? "sell" : "hold";
      const verb = a.action === "BUY" ? "Buy" : a.action === "SELL" ? "Sell" : "Hold for tax";
      let extra = "";
      if (a.action === "SELL" && a.ret != null) extra = " · " + pct(a.ret) + (a.long_term ? " · long-term" : " · short-term");
      if (a.action === "BUY" && a.rank != null) extra = " · " + topPct(a.rank);
      items.push(`<div class="todo-item ${kind}"><div class="t">${verb} ${esc(a.ticker)} <span class="note">${esc(a.name || "")} · ${fmtDate(a.date)}${extra}</span></div><div class="r">${esc(a.reason)}</div></div>`);
    }
    for (const p of state.positions) {
      if (p.status === "tax_hold") {
        items.push(`<div class="todo-item hold"><div class="t">Sell ${esc(p.ticker)} on or after ${fmtDate(p.sell_after)}</div><div class="r">Slipped below the keep line at the last review; waiting for the 24-month mark (${pct(p.growth - 1)} so far).</div></div>`);
      }
    }
    const recentAlerts = (state.alerts || []).filter((a) => daysUntil(a.date) > -90);
    for (const a of recentAlerts) {
      items.push(`<div class="todo-item sell"><div class="t">${esc(a.ticker)}: 8-K item ${esc(a.item)} on ${fmtDate(a.date)}</div><div class="r">${esc(a.what)}. ${a.action === "sold" ? "The model sold it." : "Check the filing before the next review."} ${a.url ? `<a href="${esc(a.url)}" target="_blank" rel="noopener">Filing</a>` : ""}</div></div>`);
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
    const head = "<tr><th>Ticker</th><th>Company</th><th>Sector</th><th>Bought</th><th>Long-term from</th><th class='num'>Buy price</th><th class='num'>Last</th><th class='num'>Return</th><th>Rank</th><th>Status</th></tr>";
    const body = rows.map((p) => {
      const lt = p.long_term_after && daysUntil(p.long_term_after) <= 0;
      const status = p.status === "tax_hold" ? `<span class="pill hold">sell after ${fmtDate(p.sell_after)}</span>` :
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
      el.innerHTML = "<p class='empty'>The chart starts after the first weekly update following the first review.</p>";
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

  function renderReview(state, review) {
    if (!review) {
      $("review-summary").innerHTML = "<p class='empty'>No review has run yet.</p>";
      $("ranking").innerHTML = "";
      $("unscored-box").hidden = true;
      return;
    }
    $("review-summary").innerHTML = `<p>Run on ${fmtDate(review.date)} with prices from ${fmtDate(review.price_date)}: ` +
      `${review.universe} companies, ${review.excluded_sector} in excluded sectors, ${review.scored} scored, ` +
      `<b>${review.passed} passed</b> the quality check, ${review.in_buy_zone} of them in the top 20%. ` +
      `${review.buys} buys, ${review.sells} sells, ${review.tax_holds} tax holds${review.unfilled_slots ? ", " + review.unfilled_slots + " slots left in cash" : ""}.</p>`;
    const held = new Set(state.positions.map((p) => p.ticker));
    const draw = () => {
      const all = $("show-all").checked;
      const rows = review.ranking.filter((r) => all || r.passes);
      const tick = (v) => (v ? "✓" : "✗");
      const head = "<tr><th>#</th><th>Ticker</th><th>Company</th><th>Sector</th><th>Rank</th><th class='num'>Cash flow / assets</th><th class='num'>Debt / assets</th><th class='num'>Book / price</th><th title='profit · cash · cash profitability · debt'>Checks</th><th></th></tr>";
      const body = rows.map((r, i) => `<tr><td>${i + 1}</td><td><b>${esc(r.ticker)}</b></td><td>${esc(r.name)}</td><td>${esc(r.sector)}</td>` +
        `<td>${topPct(r.composite_pct)}</td><td class="num">${num(r.cfa, 3)}</td><td class="num">${num(r.da, 3)}</td><td class="num">${num(r.bm, 3)}</td>` +
        `<td>${r.passes ? '<span class="pill">pass</span>' : '<span class="pill fail">' + [r.gate_profit, r.gate_cash, r.gate_cfa, r.gate_debt].map(tick).join(" ") + "</span>"}</td>` +
        `<td>${held.has(r.ticker) ? "held" : ""}</td></tr>`).join("");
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

  async function main() {
    try {
      const [state, review] = await Promise.all([getJSON("data/state.json"), getJSON("data/review-latest.json")]);
      if (!state) throw new Error("No data yet.");
      renderStatus(state);
      renderCards(state);
      renderTodo(state);
      renderHoldings(state);
      renderChart(state);
      renderReview(state, review);
      renderClosed(state);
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
