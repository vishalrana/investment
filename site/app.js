(function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const bad = (x) => x == null || isNaN(x);
  const pct = (x, d = 1) => (bad(x) ? "–" : (x >= 0 ? "+" : "−") + Math.abs(x * 100).toFixed(d) + "%");
  const pctU = (x, d = 1) => (bad(x) ? "–" : (x < 0 ? "−" : "") + Math.abs(x * 100).toFixed(d) + "%");
  const num = (x, d = 2) => (bad(x) ? "–" : Number(x).toFixed(d));
  const cls = (x) => (bad(x) ? "" : x >= 0 ? "up" : "down");
  const fmtDate = (iso) => {
    if (!iso) return "–";
    const d = new Date(String(iso).slice(0, 10) + "T00:00:00Z");
    return d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
  };
  const daysUntil = (iso) => Math.round((new Date(String(iso).slice(0, 10) + "T00:00:00Z") - Date.now()) / 86400000);
  const topPct = (p) => (bad(p) ? "–" : "top " + Math.max(1, Math.round(100 - p)) + "%");
  const isV2 = (o) => String((o && o.rules_version) || "").startsWith("2.");
  const sizeOf = (state) => state.portfolio_size || (isV2(state) ? 30 : 25);
  const ver = (v) => esc(String(v || "").split(" ")[0]);
  const plural = (n, one, many) => n + " " + (n === 1 ? one : many);
  const cap = (t) => { const x = String(t || ""); return x.charAt(0).toUpperCase() + x.slice(1); };
  const india = (iso, opts) => new Date(iso).toLocaleString("en-GB", Object.assign({ timeZone: "Asia/Kolkata" }, opts));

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

  // ------------------------------------------------------------------ TradingView links
  // A ticker opens the full chart; a company name opens the symbol's overview page (fundamentals, news).
  // The listing exchange (NYSE or NASDAQ, from SEC) makes TradingView pick the US listing, not a
  // same-named symbol elsewhere; without it the bare ticker is used.
  let EXCH = {};
  const tvName = (t) => String(t).replace(/-/g, ".");
  const tvSym = (t) => (EXCH[t] ? EXCH[t] + ":" : "") + tvName(t);
  const chartUrl = (t) => "https://www.tradingview.com/chart/?symbol=" + encodeURIComponent(tvSym(t));
  const overviewUrl = (t) => (EXCH[t] ? `https://www.tradingview.com/symbols/${EXCH[t]}-${encodeURIComponent(tvName(t))}/` : chartUrl(t));
  const tk = (t, name) => `<a class="tk" href="${esc(chartUrl(t))}" target="_blank" rel="noopener" ` +
    `title="${esc((name ? name + ": " : "") + "chart on TradingView (new tab)")}">${esc(t)}</a>`;
  const co = (t, name) => `<a class="co" href="${esc(overviewUrl(t))}" target="_blank" rel="noopener" ` +
    `title="${esc((name || t) + ": overview and financials on TradingView (new tab)")}">${esc(name || t)}</a>`;

  function nav(state) {
    return state.cash + state.positions.reduce((a, p) => a + p.value, 0);
  }

  // ------------------------------------------------------------------ what needs doing
  function collectTodo(state) {
    const items = [];
    let sells = 0, look = 0;
    const lr = state.last_review;
    const since = lr ? lr.date : null;
    const buys = {};
    for (const a of state.actions || []) {
      if ((!since || a.date < since) && !(a.action === "TICKER" && daysUntil(a.date) > -90)) continue;
      if (a.action === "BUY") { (buys[a.date] = buys[a.date] || []).push(a); continue; }
      const verb = { SELL: "Sell", TRIM: "Trim", WATCH: "Watch", TAX_HOLD: "Hold for tax", TICKER: "New ticker",
        CIK: "New SEC number", SELLING: "Selling" }[a.action] || a.action;
      const sale = ["SELL", "TRIM", "SELLING"].includes(a.action);
      if (sale) sells++; else if (a.action !== "TICKER" && a.action !== "CIK") look++;
      let extra = "";
      if (a.action === "SELL" && !bad(a.ret)) extra = `, ${pct(a.ret)} (${a.long_term ? "long-term" : "short-term"})`;
      if (a.action === "TRIM" && !bad(a.fraction)) extra = `: sell ${pctU(a.fraction, 0)} of the holding`;
      items.push({ tag: sale ? "sell" : a.action === "TICKER" || a.action === "CIK" ? "info" : "look", label: verb,
        title: `${tk(a.ticker, a.name)} ${esc(a.name || "")}${extra}`,
        body: `${esc(cap(a.reason))} <span class="mark">${fmtDate(a.date)}</span>` });
    }
    const buyItems = Object.keys(buys).sort().map((date) => {
      const list = buys[date];
      return { tag: "buy", label: "Buy", title: `${plural(list.length, "stock", "stocks")} from the ${fmtDate(date)} review, in equal amounts`,
        body: "Each is in the top 20% of its sector and passed every buy check." + (list.length > 1 ? " They are the holdings below." : ""),
        chips: list.map((a) => `<li><a href="${esc(chartUrl(a.ticker))}" target="_blank" rel="noopener" ` +
          `title="${esc(`${a.name || a.ticker}, ${topPct(a.rank)} of its sector: chart on TradingView`)}">${esc(a.ticker)}</a></li>`).join("") };
    });
    const said = { sold: "The model sold it.", selling: "The model sells it at the next US close." };
    for (const a of (state.alerts || []).filter((x) => daysUntil(x.date) > -90)) {
      const sale = a.action === "sold" || a.action === "selling";
      if (sale) sells++; else look++;
      const what = esc(a.what) + (a.kind_text ? ": " + esc(a.kind_text) : "") + (a.note ? " (" + esc(a.note) + ")" : "");
      items.push({ tag: sale ? "sell" : "look", label: a.action === "sold" ? "Sold" : a.action === "selling" ? "Selling" : "Check",
        title: `${tk(a.ticker)} ${String(a.item).startsWith("NT ") ? "form" : "8-K item"} ${esc(a.item)}, filed ${fmtDate(a.date)}`,
        body: `${what}. ${said[a.action] || "Read the filing; nothing is sold on this."} ` +
          (a.url ? `<a href="${esc(a.url)}" target="_blank" rel="noopener">Open the filing</a>` : "") });
    }
    for (const w of (state.would_sell || []).filter((x) => daysUntil(x.date) > -90)) {
      look++;
      items.push({ tag: "dry", label: "Dry run", title: `Would sell ${tk(w.ticker, w.name)} ${esc(w.name || "")}`,
        body: `${esc(cap(w.reason))}. Not sold: this rule sells from ${fmtDate((state.daily_check || {}).sell_new_from)}. <span class="mark">${fmtDate(w.date)}</span>` });
    }
    for (const f of (state.flags || []).filter((x) => daysUntil(x.date) > -30)) {
      if (/^(8-K item|form) /.test(String(f.what || ""))) continue;     // listed above with its filing
      look++;
      items.push({ tag: "look", label: "Flag", title: `${tk(f.ticker)} ${esc(f.what)}`,
        body: `Nothing is sold on a flag; check the news. <span class="mark">${fmtDate(f.date)}</span>` });
    }
    for (const p of state.positions) {
      if (p.no_price_since) {
        look++;
        items.push({ tag: "look", label: "No price", title: `${tk(p.ticker, p.name)} has had no price since ${fmtDate(p.no_price_since)}`, body: esc(p.note || "") });
      }
      if (p.status === "tax_hold") {
        items.push({ tag: "look", label: "Hold for tax", title: `Sell ${tk(p.ticker, p.name)} on or after ${fmtDate(p.sell_after)}`,
          body: `Outside the keep zone at the last review; waiting for the 24-month mark (${pct(p.growth - 1)} so far).` });
      }
    }
    const rank = { sell: 0, dry: 1, look: 1, buy: 2, info: 3 };
    const all = items.concat(buyItems.reverse()).map((it, i) => [it, i]);
    all.sort((a, b) => (rank[a[0].tag] - rank[b[0].tag]) || (a[1] - b[1]));
    return { items: all.map(([it]) => it), sells, look };
  }

  // ------------------------------------------------------------------ top of the page
  function renderTop(state, todo) {
    const st = state.status || {};
    const last = state.last_run ? new Date(state.last_run) : null;
    const stale = last && (Date.now() - last.getTime()) > 36 * 3600 * 1000;
    let text, mood;
    if (st.ok === false) { text = "The last update ran into a problem."; mood = "bad"; }
    else if (stale) { text = `No check since ${india(state.last_run, { day: "numeric", month: "short" })}.`; mood = "look"; }
    else if (todo.sells) {
      text = (todo.sells === 1 ? "One holding is being sold" : `${todo.sells} holdings are being sold`) +
        (todo.look ? `, and ${todo.look === 1 ? "one more thing needs" : todo.look + " more things need"} a look.` : ".");
      mood = "look";
    }
    else if (todo.look) { text = todo.look === 1 ? "One thing needs a look." : `${todo.look} things need a look.`; mood = "look"; }
    else { text = "No sales or warnings today."; mood = "ok"; }
    $("verdict").className = "verdict " + mood;
    $("verdict-text").textContent = text;
    $("checked").textContent = last ? `Checked on ${india(state.last_run, { day: "numeric", month: "short", year: "numeric" })} at ` +
      `${india(state.last_run, { hour: "2-digit", minute: "2-digit", hour12: false })} India time, with prices to ${fmtDate(state.price_date)}.` : "";
    const notes = [];
    const msg = String(st.message || "").replace(/\s*Daily update done\.\s*$/, "").trim();
    if (msg && msg !== "Daily update done.") notes.push(msg);
    if (st.ok === false && st.warnings && st.warnings.length) notes.push(st.warnings[st.warnings.length - 1]);
    const dc = state.daily_check;
    if (dc && !dc.sell_new) notes.push(`Until ${fmtDate(dc.sell_new_from)}, three new sale rules (leaving the index between reviews, a failed bank, a late annual report) only say what they would sell.`);
    $("update").hidden = !notes.length;
    $("update").textContent = notes.join(" ");

    const total = nav(state);
    const cash = total > 0 ? state.cash / total : 0;
    const h = state.history || [];
    const first = h[0], end = h[h.length - 1];
    const figs = [];
    if (first && end) {
      const r = end.portfolio / first.portfolio - 1;
      const bench = ["SPY", "QUAL"].filter((b) => first[b] && end[b]).map((b) => `${b} ${pct(end[b] / first[b] - 1)}`);
      figs.push([`Model since ${fmtDate(state.inception_date)}`, `<span class="${cls(r)}">${pct(r)}</span>`, bench.join(", ")]);
    } else {
      figs.push(["Model since the start", "–", "starts after the first review"]);
    }
    figs.push(["Holdings", esc(`${state.positions.length} of ${sizeOf(state)}`), `${pctU(cash, 0)} of the model in cash`]);
    const due = state.next_review_due, dueIn = due ? daysUntil(due) : null;
    figs.push(["Next review", esc(fmtDate(due)), dueIn == null ? "" : dueIn > 0 ? `in ${plural(dueIn, "day", "days")}` : "due now"]);
    $("figures").innerHTML = figs.map(([k, v, s]) => `<div><dt>${esc(k)}</dt><dd class="v">${v}</dd><dd class="s">${esc(s)}</dd></div>`).join("");
  }

  function renderTodo(state, todo) {
    if (!todo.items.length) {
      $("todo").innerHTML = `<p class="empty">Nothing to do until the next review on ${fmtDate(state.next_review_due)}.</p>`;
      return;
    }
    $("todo").innerHTML = `<ul class="todo">` + todo.items.map((it) =>
      `<li><span class="tag ${it.tag}">${esc(it.label)}</span><div><p class="t">${it.title}</p>` +
      (it.body ? `<p class="r">${it.body}</p>` : "") + (it.chips ? `<ul class="chips">${it.chips}</ul>` : "") + `</div></li>`).join("") + `</ul>`;
  }

  // ------------------------------------------------------------------ holdings
  let holdSort = { key: "rank", dir: -1 };
  function renderHoldings(state) {
    const el = $("holdings");
    $("holdings-count").textContent = state.positions.length ? plural(state.positions.length, "stock", "stocks") : "";
    if (!state.positions.length) {
      el.innerHTML = "<tbody><tr><td class='empty'>No holdings yet. The first review fills the portfolio.</td></tr></tbody>";
      return;
    }
    const keyOf = { ticker: (p) => p.ticker, ret: (p) => p.growth - 1, rank: (p) => p.composite_pct || 0, bought: (p) => p.bought_on };
    const rows = [...state.positions].sort((a, b) => {
      const x = keyOf[holdSort.key](a), y = keyOf[holdSort.key](b);
      return (x < y ? -1 : x > y ? 1 : 0) * holdSort.dir || a.ticker.localeCompare(b.ticker);
    });
    const statusOf = (p) => p.status === "tax_hold" ? `sell after ${fmtDate(p.sell_after)}` : p.status === "watch" ? "watch" :
      p.no_price_since ? (p.listing === "gone" ? "no longer trades" : "no price") : p.note ? "data gap" : "";
    const withStatus = rows.some((p) => statusOf(p));
    const th = (key, label, extra) => {
      const sort = holdSort.key === key ? ` aria-sort="${holdSort.dir > 0 ? "ascending" : "descending"}"` : "";
      return `<th${sort} class="${extra || ""}"><button type="button" data-sort="${key}">${label}</button></th>`;
    };
    const head = `<thead><tr>${th("ticker", "Ticker")}<th>Company</th><th class="opt">Sector</th>${th("bought", "Bought", "opt")}` +
      `<th class="opt">Long-term from</th><th class="num opt">Buy price</th><th class="num opt">Last</th>${th("ret", "Return", "num")}` +
      `${th("rank", isV2(state) ? "Rank in sector" : "Rank", "opt")}${withStatus ? "<th>Status</th>" : ""}</tr></thead>`;
    const body = rows.map((p) => {
      const lt = p.long_term_after && daysUntil(p.long_term_after) <= 0;
      const status = statusOf(p);
      return `<tr><td>${tk(p.ticker, p.name)}</td><td class="co-cell">${co(p.ticker, p.name)}` +
        `<span class="sub2">${esc(p.sector)}, ${topPct(p.composite_pct)} of its sector</span></td>` +
        `<td class="opt">${esc(p.sector)}</td><td class="opt">${fmtDate(p.bought_on)}</td>` +
        `<td class="opt">${lt ? "reached" : fmtDate(p.long_term_after)}</td><td class="num opt">${num(p.buy_price)}</td>` +
        `<td class="num opt">${num(p.last_close)}</td><td class="num ${cls(p.growth - 1)}">${pct(p.growth - 1)}</td>` +
        `<td class="opt">${topPct(p.composite_pct)}</td>${withStatus ? `<td title="${esc(p.note || "")}">${status ? `<span class="flag">${esc(status)}</span>` : ""}</td>` : ""}</tr>`;
    }).join("");
    el.innerHTML = head + "<tbody>" + body + "</tbody>";
    el.querySelectorAll("th button").forEach((b) => b.addEventListener("click", () => {
      const k = b.dataset.sort;
      holdSort = holdSort.key === k ? { key: k, dir: -holdSort.dir } : { key: k, dir: k === "ticker" || k === "bought" ? 1 : -1 };
      renderHoldings(state);
      const again = el.querySelector(`th button[data-sort="${k}"]`);
      if (again) again.focus();
    }));
    $("holdings-note").textContent = "Returns include dividends. Rank in sector is from the latest review. Long-term from: the first day a sale " +
      "counts as a long-term gain in India (held more than 24 months), from the model's purchase date.";
  }

  // ------------------------------------------------------------------ charts
  const redraws = [];
  let resizeTimer = null;
  window.addEventListener("resize", () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => redraws.forEach((f) => f()), 150);
  });
  const SVG = "http://www.w3.org/2000/svg";
  const tsOf = (iso) => new Date(String(iso).slice(0, 10) + "T00:00:00Z").getTime();

  function niceStep(raw) {
    const p = Math.pow(10, Math.floor(Math.log10(raw)));
    const m = raw / p;
    return (m <= 1 ? 1 : m <= 2 ? 2 : m <= 2.5 ? 2.5 : m <= 5 ? 5 : 10) * p;
  }

  // cfg: points [{date, <key>: value}], series [{key, label, cls}], log, axis(v), tip(v), endKey, aria, table
  function lineChart(el, cfg) {
    const draw = () => {
      const pts = cfg.points;
      const W = Math.max(280, Math.round(el.clientWidth || 600));
      const H = Math.round(Math.min(340, Math.max(220, W * 0.42)));
      const L = 52, R = cfg.endKey ? 70 : 14, T = 12, B = 30;
      const vals = [];
      for (const p of pts) for (const s of cfg.series) if (!bad(p[s.key])) vals.push(p[s.key]);
      let lo = Math.min(...vals), hi = Math.max(...vals);
      const f = cfg.log ? Math.log : (v) => v;
      let flo = f(lo), fhi = f(hi);
      const pad = (fhi - flo) * 0.06 || (cfg.log ? 0.05 : 0.01);
      flo -= pad; fhi += pad;
      const x0 = tsOf(pts[0].date), x1 = tsOf(pts[pts.length - 1].date);
      const x = (iso) => L + ((tsOf(iso) - x0) / Math.max(1, x1 - x0)) * (W - L - R);
      const y = (v) => T + ((fhi - f(v)) / (fhi - flo)) * (H - T - B);
      let ticks = [], step = 0;
      if (cfg.log) {
        for (let t = 25; t <= hi * 2; t *= 2) if (f(t) >= flo && f(t) <= fhi) ticks.push(t);
      } else {
        step = niceStep((fhi - flo) / 4);
        flo = Math.min(flo, Math.floor(lo / step) * step);
        fhi = Math.max(fhi, Math.ceil(hi / step) * step);
        for (let t = Math.ceil(flo / step - 1e-9) * step; t <= fhi + 1e-12; t += step) ticks.push(Math.round(t / step) * step);
      }
      const years = (x1 - x0) / (365.25 * 86400000);
      let xt = [];
      if (years > 3) {
        const y0 = new Date(x0).getUTCFullYear() + 1, y1 = new Date(x1).getUTCFullYear();
        const every = years > 10 ? (W < 520 ? 4 : 2) : (W < 520 && years > 5 ? 2 : 1);
        for (let yy = y0; yy <= y1; yy += every) xt.push([`${yy}-01-01`, String(yy)]);
      } else {
        const mid = pts[Math.floor((pts.length - 1) / 2)].date;
        xt = [[pts[0].date, fmtDate(pts[0].date)], [mid, fmtDate(mid)], [pts[pts.length - 1].date, fmtDate(pts[pts.length - 1].date)]];
        if (pts.length < 3) xt = [xt[0], xt[2]];
      }
      let g = `<g class="grid">`;
      for (const t of ticks) g += `<line x1="${L}" x2="${W - R}" y1="${y(t).toFixed(1)}" y2="${y(t).toFixed(1)}" class="${!cfg.log && t === 0 ? "base" : ""}"/>`;
      g += `</g>`;
      let labels = ticks.map((t) => `<text class="tick" x="${L - 8}" y="${(y(t) + 4).toFixed(1)}" text-anchor="end">${esc(cfg.axis(t, step))}</text>`).join("");
      labels += xt.map(([d, s], i) => {
        const anchor = years > 3 ? "middle" : i === 0 ? "start" : i === xt.length - 1 ? "end" : "middle";
        return `<text class="tick" x="${x(d).toFixed(1)}" y="${H - 8}" text-anchor="${anchor}">${esc(s)}</text>`;
      }).join("");
      const order = [...cfg.series].reverse();          // the model is listed first and drawn last, on top
      const lines = order.map((s) => {
        let d = "", pen = false;
        for (const p of pts) {
          if (bad(p[s.key])) { pen = false; continue; }
          d += `${pen ? "L" : "M"}${x(p.date).toFixed(1)},${y(p[s.key]).toFixed(1)}`;
          pen = true;
        }
        return `<path class="ln ${s.cls}" d="${d}"/>`;
      }).join("");
      let end = "";
      if (cfg.endKey) {
        for (let i = pts.length - 1; i >= 0; i--) {
          const v = pts[i][cfg.endKey];
          if (bad(v)) continue;
          const ex = x(pts[i].date), ey = y(v);
          end = `<circle class="end model" cx="${ex.toFixed(1)}" cy="${ey.toFixed(1)}" r="4"/>` +
            `<text class="endlab" x="${(ex + 9).toFixed(1)}" y="${(ey + 4).toFixed(1)}">${esc(cfg.tip(v))}</text>`;
          break;
        }
      }
      el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" width="${W}" height="${H}" role="img" aria-label="${esc(cfg.aria)}">${g}${labels}${lines}${end}` +
        `<line class="cross" x1="0" x2="0" y1="${T}" y2="${H - B}" visibility="hidden"/>` +
        `<rect class="hit" x="${L}" y="${T}" width="${W - L - R}" height="${H - T - B}"/></svg>` +
        `<ul class="legend">${cfg.series.map((s) => `<li><i class="${s.cls}"></i>${esc(s.label)}</li>`).join("")}</ul>` +
        (cfg.table ? `<details><summary>Show the numbers</summary><div class="scroll"><table class="t">${cfg.table()}</table></div></details>` : "");
      el.tabIndex = 0;
      el.setAttribute("aria-label", cfg.aria + ". Use the arrow keys to read the values.");
      const svg = el.querySelector("svg"), cross = el.querySelector(".cross"), hit = el.querySelector(".hit");
      let tip = null, idx = -1;
      const show = (i) => {
        idx = Math.max(0, Math.min(pts.length - 1, i));
        const p = pts[idx], px = x(p.date);
        cross.setAttribute("x1", px); cross.setAttribute("x2", px); cross.setAttribute("visibility", "visible");
        if (!tip) { tip = document.createElement("div"); tip.className = "tip"; el.appendChild(tip); }
        tip.textContent = "";
        const d = document.createElement("div"); d.className = "d"; d.textContent = fmtDate(p.date); tip.appendChild(d);
        for (const s of cfg.series) {
          if (bad(p[s.key])) continue;
          const row = document.createElement("div"); row.className = "row";
          const key = document.createElement("i"); key.className = s.cls;
          const b = document.createElement("b"); b.textContent = cfg.tip(p[s.key]);
          const lab = document.createElement("span"); lab.textContent = s.label;
          row.append(key, b, lab); tip.appendChild(row);
        }
        const scale = svg.getBoundingClientRect().width / W;
        const left = px * scale, tw = tip.offsetWidth;
        const want = left + 14 + tw > el.clientWidth ? left - tw - 14 : left + 14;
        tip.style.left = Math.round(Math.max(0, Math.min(el.clientWidth - tw, want))) + "px";
        tip.style.top = Math.round(T * scale + 4) + "px";
      };
      const hide = () => { cross.setAttribute("visibility", "hidden"); if (tip) { tip.remove(); tip = null; } idx = -1; };
      const nearest = (clientX) => {
        const r = svg.getBoundingClientRect();
        const t = x0 + ((clientX - r.left) / (r.width / W) - L) / (W - L - R) * (x1 - x0);
        let best = 0, dist = Infinity;
        pts.forEach((p, i) => { const dd = Math.abs(tsOf(p.date) - t); if (dd < dist) { dist = dd; best = i; } });
        return best;
      };
      hit.addEventListener("pointermove", (e) => show(nearest(e.clientX)));
      hit.addEventListener("pointerdown", (e) => show(nearest(e.clientX)));
      hit.addEventListener("pointerleave", (e) => { if (e.pointerType !== "touch") hide(); });
      el.onkeydown = (e) => {
        const step = pts.length > 200 ? 4 : 1;
        if (e.key === "ArrowRight") { show(idx < 0 ? pts.length - 1 : idx + step); e.preventDefault(); }
        else if (e.key === "ArrowLeft") { show(idx < 0 ? pts.length - 1 : idx - step); e.preventDefault(); }
        else if (e.key === "Home") { show(0); e.preventDefault(); }
        else if (e.key === "End") { show(pts.length - 1); e.preventDefault(); }
        else if (e.key === "Escape") hide();
      };
      el.onblur = hide;
    };
    draw();
    redraws.push(draw);
  }

  function renderPerf(state) {
    const h = state.history || [];
    const el = $("chart");
    if (h.length < 2) {
      $("perf-lead").textContent = "";
      el.innerHTML = "<p class='empty'>The chart starts after the first update following the first review.</p>";
      return;
    }
    const keys = [["portfolio", "model", "Model", "model"], ["SPY", "SPY", "SPY (S&P 500)", "bench"], ["QUAL", "QUAL", "QUAL (quality ETF)", "ctx"]]
      .filter(([k]) => h.every((p) => p[k] != null));
    const pts = h.map((p) => { const o = { date: p.date }; for (const [k, out] of keys) o[out] = p[k] / h[0][k] - 1; return o; });
    const last = pts[pts.length - 1];
    const days = Math.round((tsOf(last.date) - tsOf(pts[0].date)) / 86400000);
    $("perf-lead").textContent = `Since ${fmtDate(pts[0].date)} the model is ${last.model >= 0 ? "up" : "down"} ${pctU(Math.abs(last.model))}` +
      (last.SPY != null ? `, against ${pct(last.SPY)} for SPY` : "") + (last.QUAL != null ? ` and ${pct(last.QUAL)} for QUAL` : "") + "." +
      (days < 365 ? ` That is ${plural(days, "day", "days")}, far too short to judge the rules.` : "");
    lineChart(el, {
      points: pts, log: false, endKey: "model",
      series: keys.map(([, out, label, c]) => ({ key: out, label, cls: c })),
      axis: (v, step) => (Math.abs(v) < 1e-9 ? "0%" : pct(v, step < 0.01 ? 1 : 0)),
      tip: (v) => pct(v, 1),
      aria: "Model against SPY and QUAL since the start, change in percent",
      table: () => "<thead><tr><th>Date</th>" + keys.map(([, , label]) => `<th class="num">${esc(label)}</th>`).join("") + "</tr></thead><tbody>" +
        pts.map((p) => `<tr><td>${fmtDate(p.date)}</td>` + keys.map(([, out]) => `<td class="num">${pct(p[out])}</td>`).join("") + "</tr>").join("") + "</tbody>",
    });
  }

  // ------------------------------------------------------------------ latest review
  const GATES_1 = [["gate_profit", "profit"], ["gate_cash", "cash"], ["gate_cfa", "cash/assets"], ["gate_debt", "debt"]];
  const GATES_2 = GATES_1.concat([["gate_mom", "trend"], ["gate_iss", "new shares"]]);
  const GATES_BANK = [["gate_profit", "profit"], ["gate_capital", "capital"], ["gate_growth", "loan growth"],
    ["gate_mom", "trend"], ["gate_iss", "new shares"]];

  function renderSlots(review) {
    const sec = (review.sectors || []).filter((r) => r.slots || r.held);
    $("slots-box").hidden = !sec.length;
    if (!sec.length) return;
    const rows = [...sec].sort((a, b) => b.slots - a.slots || b.held - a.held);
    const total = sec.reduce((a, r) => a + r.slots, 0), held = sec.reduce((a, r) => a + r.held, 0);
    $("slots").innerHTML = rows.map((r) => {
      const own = Math.min(r.slots, r.held), spare = Math.max(0, r.held - r.slots), open = Math.max(0, r.slots - r.held);
      const sq = "<i></i>".repeat(own) + '<i class="spare"></i>'.repeat(spare) + '<i class="open"></i>'.repeat(open);
      const said = `${plural(r.slots, "slot", "slots")}, ${r.held} held` + (spare ? `, ${spare} of them in spare slots` : "") + (open ? `, ${open} open` : "");
      return `<div class="sn">${esc(r.sector)}</div><div class="sq" role="img" aria-label="${esc(r.sector + ": " + said)}">${sq}` +
        `<span class="sc">${esc(plural(r.slots, "slot", "slots") + ", " + r.held + " held")}</span></div>`;
    }).join("");
    $("slots-key").innerHTML = `<div class="slot-key"><span><i></i>held</span><span><i class="spare"></i>held in a slot another sector could not fill</span>` +
      `<span><i class="open"></i>open: in cash until the next review</span></div><p class="note">${held} of ${total} slots are filled.</p>`;
  }

  function renderReview(state, review) {
    if (!review) {
      $("review-summary").innerHTML = "<p class='empty'>No review has run yet.</p>";
      return;
    }
    const v2 = isV2(review);
    const sold = review.sells ? `${review.sells} sold` : "nothing sold";
    $("review-summary").innerHTML = `<p class="lead-s">Run on ${fmtDate(review.date)} with the closing prices of ${fmtDate(review.price_date)}, ` +
      `under rules ${ver(review.rules_version)}. Of ${review.universe} companies, ${review.excluded_sector} are in excluded sectors and ` +
      `${review.scored} could be scored. <b>${review.passed} passed every buy check</b>, ${review.in_buy_zone} of them in ` +
      `${v2 ? "the top 20% of their sector" : "the top 20%"}. ${review.buys} bought, ${sold}` +
      `${review.unfilled_slots ? `, ${plural(review.unfilled_slots, "slot", "slots")} left in cash` : ""}.</p>`;
    renderSlots(review);
    const ranking = review.ranking || [];
    $("rank-box").hidden = !ranking.length;
    const held = new Set(state.positions.map((p) => p.ticker));
    const isBank = (r) => r.sector === "Banks";
    const banks = ranking.some(isBank);
    const gates = v2 ? GATES_2 : GATES_1;
    const passN = ranking.filter((r) => r.passes).length;
    const btnPass = $("show-pass"), btnAll = $("show-all"), figs = $("show-figures");
    btnPass.textContent = `Passed every check (${passN})`;
    $("rank-sum").textContent = `See the ranking: ${passN} of ${ranking.length} scored companies passed every buy check`;
    btnAll.textContent = `All scored (${ranking.length})`;
    let all = false;
    const draw = () => {
      btnPass.setAttribute("aria-pressed", String(!all));
      btnAll.setAttribute("aria-pressed", String(all));
      const rows = ranking.filter((r) => all || r.passes);
      const more = figs.checked;
      const failed = (r) => {
        const f = (isBank(r) ? GATES_BANK : gates).filter(([k]) => r[k] === false).map(([, label]) => label);
        return f.length ? `<span class="fails">fails ${esc(f.join(", "))}</span>` : `<span class="fails">not scored on every check</span>`;
      };
      let head = `<thead><tr><th class="num">#</th><th>Ticker</th><th>Company</th><th class="opt">Sector</th><th>${v2 ? "Rank in sector" : "Rank"}</th>`;
      if (more && v2) {
        head += `<th class="num">Cash flow / assets</th><th class="num">Debt / assets</th><th class="num">EBIT / EV</th><th class="num">Cash flow / EV</th>` +
          (banks ? `<th class="num">Marked capital</th><th class="num">Loan growth, 3 years</th>` : "") +
          `<th class="num">12-month trend</th><th class="num">Share change</th>`;
      } else if (more) {
        head += `<th class="num">Cash flow / assets</th><th class="num">Debt / assets</th><th class="num">Book / price</th>`;
      }
      head += (all ? `<th class="opt">Buy checks</th>` : "") + `<th></th></tr></thead>`;
      const body = rows.map((r, i) => {
        let tds = `<td class="num">${i + 1}</td><td>${tk(r.ticker, r.name)}</td><td class="co-cell">${co(r.ticker, r.name)}<span class="sub2">${esc(r.sector)}</span></td>` +
          `<td class="opt">${esc(r.sector)}</td><td>${topPct(r.composite_pct)}</td>`;
        if (more && v2) {
          tds += `<td class="num">${num(r.cfa, 3)}</td><td class="num">${num(r.da, 3)}</td><td class="num">${num(r.ebit_ev, 3)}</td>` +
            `<td class="num">${num(r.ocf_ev, 3)}</td>` +
            (banks ? `<td class="num">${bad(r.capital) ? "–" : pctU(r.capital, 1)}</td><td class="num">${bad(r.loan_growth) ? "–" : pct(r.loan_growth, 1) + " a year"}</td>` : "") +
            `<td class="num ${cls(r.mom)}">${pct(r.mom, 0)}</td><td class="num">${pct(r.share_growth, 1)}</td>`;
        } else if (more) {
          tds += `<td class="num">${num(r.cfa, 3)}</td><td class="num">${num(r.da, 3)}</td><td class="num">${num(r.bm, 3)}</td>`;
        }
        tds += (all ? `<td class="opt">${r.passes ? "passed" : failed(r)}</td>` : "") + `<td>${held.has(r.ticker) ? '<span class="mark held">held</span>' : ""}</td>`;
        return `<tr>${tds}</tr>`;
      }).join("");
      $("ranking").innerHTML = head + "<tbody>" + body + "</tbody>";
    };
    btnPass.onclick = () => { all = false; draw(); };
    btnAll.onclick = () => { all = true; draw(); };
    figs.onchange = draw;
    draw();
    const un = review.unscored || [];
    $("unscored-box").hidden = !un.length;
    $("unscored").innerHTML = "<thead><tr><th>Ticker</th><th>Company</th><th class='opt'>Sector</th><th>Missing</th></tr></thead><tbody>" +
      un.map((r) => `<tr><td>${tk(r.ticker, r.name)}</td><td class="co-cell">${co(r.ticker, r.name)}</td><td class="opt">${esc(r.sector)}</td>` +
        `<td class="wrap-ok">${esc(r.missing)}</td></tr>`).join("") + "</tbody>";
    const cov = review.coverage;
    const notes = [];
    if (cov) notes.push(`<p>${cov.with_trend} of ${cov.scored} scored companies had a 12-month price trend, ${cov.with_share_change} a share count from ` +
      `a year earlier and ${cov.with_ebit} an operating profit (EBIT) figure. Without EBIT, value is measured by cash flow ÷ EV alone.</p>`);
    if (banks) notes.push(`<p>Banks are ranked only against each other: half on marked capital (equity after goodwill, other intangibles and ` +
      `losses on bonds held to maturity, as a share of tangible assets; more is better), half on slow loan growth over 3 years. A bank must make a ` +
      `profit for its shareholders, not be in the weakest 20% of banks for capital or the fastest 20% for loan growth, and pass the usual trend ` +
      `and new-share checks; one in the weakest 20% for capital at a review is sold.</p>`);
    notes.push(`<p>Figures: cash flow and EBIT over the last 12 months; debt and assets from the latest balance sheet; EV = market value + debt − cash. ` +
      `The 12-month trend skips the latest month. Rank in sector is the share of the sector's scored companies ranked below.</p>`);
    $("data-box").hidden = false;
    $("review-data").innerHTML = notes.join("");
  }

  // ------------------------------------------------------------------ closed positions
  function renderClosed(state) {
    const rows = [...(state.closed || [])].reverse();
    if (!rows.length) {
      $("closed").innerHTML = `<p class="empty">None yet. The model has sold nothing since it started on ${fmtDate(state.inception_date)}.</p>`;
      return;
    }
    $("closed").innerHTML = `<div class="scroll"><table class="t"><thead><tr><th>Ticker</th><th>Company</th><th class="opt">Bought</th><th>Sold</th>` +
      `<th class="num opt">Days</th><th class="num">Return</th><th class="opt">Tax</th><th class="opt">Reason</th></tr></thead><tbody>` +
      rows.map((c) => `<tr><td>${tk(c.ticker, c.name)}</td><td class="co-cell">${co(c.ticker, c.name)}</td><td class="opt">${fmtDate(c.bought_on)}</td>` +
        `<td>${fmtDate(c.sold_on)}</td><td class="num opt">${c.held_days}</td><td class="num ${cls(c.return)}">${pct(c.return)}</td>` +
        `<td class="opt">${c.long_term ? "long-term" : "short-term"}</td><td class="opt wrap-ok">${esc(c.reason)}</td></tr>`).join("") +
      `</tbody></table></div>`;
  }

  function renderRulesHistory(state) {
    const prev = state.previous;
    const hist = state.rules_history || [];
    const cont = hist.length ? hist[hist.length - 1] : null;   // a rules change that kept the portfolio
    const parts = [];
    if (cont) parts.push(`Rules ${ver(cont.to)} since ${fmtDate(cont.date)}, carrying on the rules ${ver(cont.from)} portfolio` +
      `${prev ? " built on " + fmtDate(prev.until) : ""}.`);
    else if (prev) parts.push(`Rules ${ver(state.rules_version)} since ${fmtDate(prev.until)}.`);
    if (prev) {
      const link = prev.file ? ` <a href="https://github.com/${REPO}/blob/main/site/${esc(prev.file)}" target="_blank" rel="noopener">See the archived portfolio</a>.` : "";
      parts.push(`The rules ${ver(prev.rules_version)} paper portfolio${prev.inception_date ? " from " + fmtDate(prev.inception_date) : ""} ` +
        `was replaced on ${fmtDate(prev.until)}.${link}`);
    }
    $("rules-history").innerHTML = parts.join(" ");
    $("rules-history").hidden = !parts.length;
  }

  // ------------------------------------------------------------------ historical test
  function renderCompare(c) {
    $("bt-section").hidden = false;
    const R = (k) => c.rules[k] || {};
    const r22 = R("2.2"), r21 = R("2.1"), r2 = R("2.0"), r1 = R("1.1");
    const live = r22.metrics ? r22 : r21;
    const liveName = r22.metrics ? "2.2" : "2.1";
    const m = live.metrics || {}, base = (r1.metrics || m);
    const spy = base.SPY || m.SPY || {};
    const at = (r) => r.after_tax && r.after_tax.cagr_inr;
    const spyAt = c.spy_after_tax && c.spy_after_tax.cagr_inr;
    $("bt-lead").textContent = `From ${fmtDate(c.first_review)} to ${fmtDate(c.end)}, the live rules (${liveName}) made ${pctU(at(live))} a year ` +
      `after Indian tax, in rupees. Holding SPY throughout made ${pctU(spyAt)}.`;
    $("bt-sub").textContent = `Before tax, in dollars: ${pctU(m.model && m.model.cagr)} a year against ${pctU(spy.cagr)}. Worst fall: ` +
      `${pctU(m.model && m.model.max_drawdown)} against ${pctU(spy.max_drawdown)}. ${c.reviews_count} reviews, each using only the SEC filings ` +
      `and S&P 500 members known on its date. The chart shows the growth of $100 before tax, on a scale where each gridline doubles.`;
    const key22 = r22.metrics ? "r22" : "r21";
    const series = [{ key: key22, label: `Rules ${liveName} (live)`, cls: "model" }, { key: "SPY", label: "SPY held throughout", cls: "bench" },
      { key: "EW", label: "Equal-weight universe", cls: "ctx" }].filter((s) => c.curve.some((p) => p[s.key] != null));
    lineChart($("bt-chart"), {
      points: c.curve, log: true, endKey: key22, series,
      axis: (v) => "$" + Math.round(v), tip: (v) => "$" + Math.round(v),
      aria: `Growth of $100 before tax: rules ${liveName}, SPY and the equal-weight universe, ${fmtDate(c.first_review)} to ${fmtDate(c.end)}`,
      table: () => {
        const byYear = {};
        for (const p of c.curve) byYear[p.date.slice(0, 4)] = p;          // the last point of each year
        return "<thead><tr><th>End of</th>" + series.map((s) => `<th class="num">${esc(s.label)}</th>`).join("") + "</tr></thead><tbody>" +
          Object.keys(byYear).sort().map((yy) => `<tr><td>${fmtDate(byYear[yy].date)}</td>` +
            series.map((s) => `<td class="num">${bad(byYear[yy][s.key]) ? "–" : "$" + Math.round(byYear[yy][s.key])}</td>`).join("") + "</tr>").join("") + "</tbody>";
      },
    });
    const row = (label, s, afterTax, strong) => s && s.cagr != null ? `<tr${strong ? ' class="strong"' : ""}><td>${label}</td>` +
      `<td class="num">${pctU(s.cagr)}</td><td class="num">${afterTax == null ? "–" : pctU(afterTax)}</td><td class="num">${pctU(s.max_drawdown)}</td>` +
      `<td class="num opt">${pctU(s.volatility)}</td><td class="num opt">${num(s.sharpe, 2)}</td></tr>` : "";
    $("bt-metrics").innerHTML = "<thead><tr><th></th><th class='num'>A year, before tax ($)</th><th class='num'>A year, after tax (₹)</th>" +
      "<th class='num'>Worst fall</th><th class='num opt'>Volatility</th><th class='num opt'>Sharpe</th></tr></thead><tbody>" +
      row("Rules 2.2 (live)", r22.metrics && r22.metrics.model, at(r22), true) + row("Rules 2.1", r21.metrics && r21.metrics.model, at(r21)) +
      row("Rules 2.0", r2.metrics && r2.metrics.model, at(r2)) + row("Rules 1.1", r1.metrics && r1.metrics.model, at(r1)) +
      row("Equal-weight universe", base.EW) + row("SPY held throughout", spy, spyAt) +
      row(`QUAL (from ${fmtDate(base.QUAL && base.QUAL.start)})`, base.QUAL) + "</tbody>";

    const d = c.decision || {}, d21 = c.decision_2_1 || {}, ewh = d21.ew_hold_from_first_review || {};
    const points = [];
    if (ewh.cagr != null) points.push(`Buying every one of the ${ewh.companies} companies with prices at the first review and never selling made ` +
      `${pctU(ewh.cagr)} a year before tax, more than SPY's ${pctU(spy.cagr)}. Gaps in the early data flatter never selling, so most of the lead ` +
      `over SPY is not stock picking, and the model is judged on its live results.`);
    if (m.model && m.model.alpha_annual != null) points.push(`Against SPY before tax, rules ${liveName} earned ${pct(m.model.alpha_annual)} a year ` +
      `more than its market exposure explains (t = ${num(m.model.alpha_t, 1)}). A t-value below about 2 means it could easily be luck.`);
    if (c.decision_2_2) points.push("No full banking crisis is in the data: First Republic and Signature never filed with the SEC, " +
      "so the bank results will look better than banks can turn out.");
    $("bt-points").innerHTML = points.map((p) => `<li>${esc(p)}</li>`).join("");

    const gap = (x, dp = 1) => (bad(x) ? "–" : (x >= 0 ? "+" : "−") + Math.abs(x * 100).toFixed(dp) + " points a year");
    const dec = [];
    dec.push(`Switch from 1.1 to 2.0 if 2.0 beats 1.1 after tax by at least 1 point a year: ${gap(d.gap_2_0_vs_1_1)}, ` +
      `${d.switch_to_2_0 ? "met" : "under the bar on this data (it was met, +1.5 points, on the data of 15 December 2026, when the portfolio switched)"}.`);
    dec.push(`Real money only if within 0.5 points a year of SPY after tax, with a worst fall no more than 5 points deeper: ${gap(d.gap_2_0_vs_spy)}, ` +
      `${d.real_money ? "met" : "not met. So an S&P 500 index fund holds the core, and this model runs on paper or with a small share, judged again on two years of live results"}.`);
    if (r21.metrics) dec.push(`Rules 2.1, chosen on 15 December 2026 after this test had been run, keeps 2.0's buying and sells only when a company ` +
      `leaves the S&P 500: ${gap(d21.gap_2_1_vs_spy)} against SPY after tax here.`);
    const b = c.decision_2_2;
    if (b) {
      const a = b.after_tax_cagr_inr || {}, w = b.worst_fall || {};
      const heldB = (b.bank_holdings || []).map((h) => h.ticker + " (" + String(h.bought_on).slice(0, 4) + ")").join(", ");
      dec.push(`Banks join (rules 2.2) if, with them, the after-tax return is no more than 0.3 points a year below 2.1's and the worst fall no ` +
        `more than 2 points deeper (fixed 29 December 2026, before the test): ${pctU(a["2.2"], 2)} against ${pctU(a["2.1"], 2)} (${gap(b.gap_2_2_vs_2_1, 2)}), ` +
        `worst fall ${pctU(w["2.2"])} against ${pctU(w["2.1"])}: ${b.passes ? "passed" : "failed, so banks stay out"}. About ` +
        `${Math.round(b.banks_scored_avg || 0)} banks could be scored at a review; ${heldB ? "banks held: " + heldB : "no bank was bought"}.`);
    }
    const dc = c.daily_check;
    if (dc) {
      const e = dc.effect || {};
      const one = (k) => (e[k] ? `${k}: ${pctU(e[k].daily.after_tax_cagr_inr, 2)} against ${pctU(e[k].weekly.after_tax_cagr_inr, 2)}` : "");
      dec.push(`Daily check (from 29 December 2026): the bankruptcy text check got ${dc.decisions_right} of ${dc.known} filings read by hand right ` +
        `(${dc.kinds_right} of ${dc.known} also of the right kind), ${dc.text_check_passes ? "meeting" : "short of"} its pass mark. After tax, daily ` +
        `against the old weekly check: ${["2.1", "2.0", "1.1"].map(one).filter(Boolean).join("; ")}. Such sales are rare, so these differences decide nothing.`);
    }
    $("bt-decisions").innerHTML = dec.map((x) => `<li>${esc(x)}</li>`).join("");

    const byYear = (rs) => { const o = {}; for (const r of rs.years || []) o[r.year] = r; return o; };
    const y22 = byYear(r22), y21 = byYear(r21), y2 = byYear(r2), y1 = byYear(r1);
    const yrs = (r22.years && r22.years.length ? r22.years : r21.years) || [];
    const cell = (v, strong) => `<td class="num ${strong ? cls(v) : ""}">${bad(v) ? "–" : pct(v)}</td>`;
    $("bt-years").innerHTML = "<thead><tr><th>Year</th>" + (r22.years ? "<th class='num'>Rules 2.2</th>" : "") +
      "<th class='num'>Rules 2.1</th><th class='num opt'>Rules 2.0</th><th class='num opt'>Rules 1.1</th><th class='num opt'>Equal-weight</th>" +
      "<th class='num'>SPY</th></tr></thead><tbody>" +
      yrs.map((r) => `<tr><td>${r.year}${r.partial ? " (part)" : ""}</td>` + (r22.years ? cell((y22[r.year] || {}).model, true) : "") +
        cell((y21[r.year] || {}).model) + `<td class="num opt">${bad((y2[r.year] || {}).model) ? "–" : pct(y2[r.year].model)}</td>` +
        `<td class="num opt">${bad((y1[r.year] || {}).model) ? "–" : pct(y1[r.year].model)}</td><td class="num opt">${bad(r.EW) ? "–" : pct(r.EW)}</td>` +
        cell(r.SPY) + "</tr>").join("") + "</tbody>";

    const t22 = live.trades || {}, t2 = r2.trades || {}, t1 = r1.trades || {}, cov = r2.coverage || {}, tax = c.tax_assumptions || {}, ev = c.events || {};
    const yearsOf = (days) => (bad(days) ? "–" : num(days / 365.25, 1));
    const evSales = (t) => (t.event_sales || []);
    const names = [...new Set(evSales(t22).map((x) => x.ticker + " " + String(x.sold_on).slice(0, 4)))].join(", ");
    const notes = [];
    notes.push(`<p>Rules ${liveName} sold ${plural(t22.closed || 0, "holding", "holdings")} in the whole period` +
      (names ? `: ${esc(names)}` : "") + `. ` + (ev.modelled ? `The daily check is replayed on every trading day from every company's SEC filing ` +
      `history (${num(ev.read, 0)} of ${num(ev.companies, 0)} companies read).` : "Events between reviews are not replayed.") + `</p>`);
    notes.push(`<p>Rules 2.0 sold ${pctU(t2.sold_per_year, 0)} of the portfolio a year and held its median stock ${yearsOf(t2.median_holding_days)} years; ` +
      `${pctU(t2.long_term_share, 0)} of its sales were long-term for Indian tax. Rules 1.1: ${pctU(t1.sold_per_year, 0)}, ${yearsOf(t1.median_holding_days)} years, ` +
      `${pctU(t1.long_term_share, 0)}.</p>`);
    notes.push(`<p>Tax: ${pctU(tax.short_term, 1)} on gains held 24 months or less and on dividends, ${pctU(tax.long_term, 1)} on longer ones, in rupees; ` +
      `losses carried forward. SPY pays the same dividend tax, and its gains tax when sold at the end. Fund fees are inside SPY's and QUAL's prices.</p>`);
    notes.push(`<p>Coverage: on average ${num(cov.traced_avg, 0)} of ${num(cov.members_avg, 0)} index members could be traced to SEC filings and prices, ` +
      `and ${num(cov.scored_avg, 0)} of ${num(cov.active_avg, 0)} eligible companies were scored. Companies later taken over or bankrupt are mostly ` +
      `missing, which flatters the rule sets and the equal-weight universe more than SPY and QUAL, and flatters never selling most. Market values use ` +
      `the latest cover-page share count, adjusted for later stock splits, with counts filed in the wrong unit rescaled.</p>`);
    notes.push(`<p>Not included: trading costs, currency conversion costs, the tax surcharge and new money. One 15-year path is a small sample; ` +
      `1.1 and 2.0 were fixed before this test was run, 2.1 after it; 2.2's rules and pass mark were fixed before its test, but after some of its 2022 data had been looked at.</p>`);
    $("bt-notes").innerHTML = notes.join("");
  }

  function renderBacktest(bt, cmp) {
    if (cmp && cmp.rules && cmp.curve && cmp.curve.length > 1) return renderCompare(cmp);
    if (!bt || !bt.curve || bt.curve.length < 2) return;
    $("bt-section").hidden = false;
    const m = bt.metrics || {};
    $("bt-lead").textContent = `The rules (version ${bt.rules_version}) made ${pctU(m.model && m.model.cagr)} a year before tax from ` +
      `${fmtDate(bt.first_review)} to ${fmtDate(bt.end)}; SPY made ${pctU(m.SPY && m.SPY.cagr)}.`;
    $("bt-sub").textContent = "Growth of $100 before tax, on a scale where each gridline doubles.";
    lineChart($("bt-chart"), {
      points: bt.curve, log: true, endKey: "model",
      series: [{ key: "model", label: "Model", cls: "model" }, { key: "SPY", label: "SPY", cls: "bench" }, { key: "EW", label: "Equal-weight universe", cls: "ctx" }],
      axis: (v) => "$" + Math.round(v), tip: (v) => "$" + Math.round(v), aria: "Growth of $100 before tax",
    });
  }

  async function main() {
    try {
      const [state, review, bt, cmp, ex] = await Promise.all([getJSON("data/state.json"), getJSON("data/review-latest.json"),
        getJSON("data/backtest.json"), getJSON("data/backtest-compare.json"), getJSON("data/exchanges.json")]);
      if (!state) throw new Error("no portfolio file was found.");
      EXCH = (ex && ex.exchanges) || {};
      const todo = collectTodo(state);
      renderTop(state, todo);
      renderTodo(state, todo);
      renderHoldings(state);
      renderPerf(state);
      renderReview(state, review);
      renderClosed(state);
      renderRulesHistory(state);
      renderBacktest(bt, cmp);
      $("meta").textContent = `Rules ${state.rules_version}. Prices as of ${fmtDate(state.price_date)}.`;
    } catch (e) {
      $("verdict").className = "verdict bad";
      $("verdict-text").textContent = "The portfolio could not be loaded.";
      $("checked").textContent = "Reload the page in a minute. If it keeps failing, the data file is missing or broken: " + e.message;
    }
  }
  main();
})();
