(function () {
  "use strict";
  const NAME = "Quality Hold";
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const bad = (x) => x == null || isNaN(x);
  const pct = (x, d = 1) => (bad(x) ? "–" : (x >= 0 ? "+" : "−") + Math.abs(x * 100).toFixed(d) + "%");
  const pctU = (x, d = 1) => (bad(x) ? "–" : (x < 0 ? "−" : "") + Math.abs(x * 100).toFixed(d) + "%");
  const cls = (x) => (bad(x) ? "" : x >= 0 ? "up" : "down");
  const fmtDate = (iso) => {
    if (!iso) return "–";
    const d = new Date(String(iso).slice(0, 10) + "T00:00:00Z");
    return d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
  };
  const daysUntil = (iso) => Math.round((new Date(String(iso).slice(0, 10) + "T00:00:00Z") - Date.now()) / 86400000);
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
  // A ticker opens the full chart; a company name opens the symbol's overview page (financials, news).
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

  const nav = (state) => state.cash + state.positions.reduce((a, p) => a + p.value, 0);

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
      const sale = a.action === "SELL" || a.action === "SELLING";
      const info = a.action === "TICKER" || a.action === "CIK";
      if (sale) sells++; else if (!info) look++;
      const verb = { SELL: "Sell", SELLING: "Selling", TICKER: "New ticker", CIK: "New SEC number" }[a.action] || cap(String(a.action).toLowerCase());
      const extra = a.action === "SELL" && !bad(a.ret) ? `, ${pct(a.ret)} (${a.long_term ? "long-term" : "short-term"})` : "";
      items.push({ tag: sale ? "sell" : info ? "info" : "look", label: verb,
        title: `${tk(a.ticker, a.name)} ${esc(a.name || "")}${extra}`,
        body: `${esc(cap(a.reason))} <span class="mark">${fmtDate(a.date)}</span>` });
    }
    const held = new Set(state.positions.map((p) => p.ticker));
    // A review's purchases are listed only when they add to an existing portfolio; the first fill is
    // simply the holdings table.
    const buyItems = Object.keys(buys).sort().filter((date) => {
      const list = buys[date];
      return !(list.length === state.positions.length && list.every((a) => held.has(a.ticker)));
    }).map((date) => {
      const list = buys[date];
      return { tag: "buy", label: "Buy", title: `Buy ${plural(list.length, "stock", "stocks")}, in equal amounts`,
        body: `Chosen at the ${fmtDate(date)} review.`,
        chips: list.map((a) => `<li><a href="${esc(chartUrl(a.ticker))}" target="_blank" rel="noopener" ` +
          `title="${esc((a.name || a.ticker) + ": chart on TradingView")}">${esc(a.ticker)}</a></li>`).join("") };
    });
    const said = { sold: "Sold.", selling: "Sold at the next US close." };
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
      items.push({ tag: "dry", label: "Would sell", title: `${tk(w.ticker, w.name)} ${esc(w.name || "")}`,
        body: `${esc(cap(w.reason))}. Not sold: this rule sells from ${fmtDate((state.daily_check || {}).sell_new_from)}. <span class="mark">${fmtDate(w.date)}</span>` });
    }
    for (const f of (state.flags || []).filter((x) => daysUntil(x.date) > -30)) {
      if (/^(8-K item|form) /.test(String(f.what || ""))) continue;     // listed above with its filing
      look++;
      items.push({ tag: "look", label: "Flag", title: `${tk(f.ticker)} ${esc(f.what)}`,
        body: `Nothing is sold on a flag; check the news. <span class="mark">${fmtDate(f.date)}</span>` });
    }
    for (const p of state.positions) {
      if (!p.no_price_since) continue;
      look++;
      items.push({ tag: "look", label: "No price", title: `${tk(p.ticker, p.name)} has had no price since ${fmtDate(p.no_price_since)}`, body: esc(p.note || "") });
    }
    const rank = { sell: 0, dry: 1, look: 1, buy: 2, info: 3 };
    const all = items.concat(buyItems.reverse()).map((it, i) => [it, i]);
    all.sort((a, b) => (rank[a[0].tag] - rank[b[0].tag]) || (a[1] - b[1]));
    const out = all.map(([it]) => it);
    const m = state.market || {};
    if (m.alert) out.unshift(marketItem(m));
    return { items: out, sells, look, market: m.alert ? m : null };
  }

  // The market-fall buy alert: on from the first close 20% below the S&P 500's record until a new record.
  const fall = (x) => (Math.abs(x) * 100).toFixed(1) + "%";
  function marketItem(m) {
    const a = m.alert, bl = a.buy_list, idx = esc(m.index || "S&P 500");
    const stocks = bl && bl.stocks ? bl.stocks : [];
    const chip = (t, title) => `<li><a href="${esc(chartUrl(t))}" target="_blank" rel="noopener" ` +
      `title="${esc(title)}">${esc(t)}</a></li>`;
    const held = stocks.filter((x) => x.held).length;
    const heldText = !held ? "" : held === stocks.length ? " (all held already)"
      : ` (${held} of them held already)`;
    const list = stocks.length
      ? `Stocks passing every buy check on ${fmtDate(bl.date)}, best first${heldText}, and SPY as the simple alternative. `
      : bl ? `No stock passed every buy check on ${fmtDate(bl.date)}; SPY is the simple choice. `
        : "The list of stocks passing every buy check is retried daily; SPY is the simple choice meanwhile. ";
    return { tag: "buy", label: "Buy",
      title: `The ${idx} closed ${fall(a.below_record)} below its record on ${fmtDate(a.date)}`,
      body: `${esc(a.history || "")} Now ${fall(m.below_record)} below the record of ${fmtDate(m.record_date)}. ` +
        list + "Nothing is sold, and the model portfolio does not trade on this alert.",
      chips: stocks.map((x) => chip(x.ticker, `${x.name}, ${x.sector}, rank ${Math.round(x.rank)}` +
        `${x.held ? ", already held" : ""}: chart on TradingView`)).join("") +
        chip("SPY", "SPY, the whole S&P 500 in one fund: chart on TradingView") };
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
    else if (todo.market && todo.market.below_record <= (todo.market.line ?? -0.2)) {
      // the headline while the index is still 20% or more down; the to-do item stays until a new record
      text = `Buy alert: the ${todo.market.index || "S&P 500"} is ${fall(todo.market.below_record)} below its record` +
        (todo.look ? `, and ${todo.look === 1 ? "one more thing needs" : todo.look + " more things need"} a look.` : ".");
      mood = "look";
    }
    else if (todo.look) { text = todo.look === 1 ? "One thing needs a look." : `${todo.look} things need a look.`; mood = "look"; }
    else { text = "No sales or warnings today."; mood = "ok"; }
    $("verdict").className = "verdict " + mood;
    $("verdict-text").textContent = text;
    $("checked").textContent = last ? `Checked on ${india(state.last_run, { day: "numeric", month: "short", year: "numeric" })} at ` +
      `${india(state.last_run, { hour: "2-digit", minute: "2-digit", hour12: false })} India time, with prices to ${fmtDate(state.price_date)}.` : "";
    if (st.ok === false) {
      const w = st.warnings && st.warnings.length ? st.warnings[st.warnings.length - 1] : st.message;
      $("update").textContent = w || "";
      $("update").hidden = !w;
    }

    const total = nav(state);
    const cash = total > 0 ? state.cash / total : 0;
    const h = state.history || [];
    const first = h[0], end = h[h.length - 1];
    const figs = [];
    if (first && end) {
      const r = end.portfolio / first.portfolio - 1;
      figs.push([`Since ${fmtDate(state.inception_date)}`, `<span class="${cls(r)}">${pct(r)}</span>`,
        first.SPY && end.SPY ? `SPY ${pct(end.SPY / first.SPY - 1)}` : ""]);
    } else {
      figs.push(["Since the start", "–", "starts after the first review"]);
    }
    figs.push(["Holdings", esc(`${state.positions.length} of ${state.portfolio_size || 30}`), `${pctU(cash, 0)} in cash`]);
    const due = state.next_review_due, dueIn = due ? daysUntil(due) : null;
    figs.push(["Next review", esc(fmtDate(due)), dueIn == null ? "" : dueIn > 0 ? `in ${plural(dueIn, "day", "days")}` : "due now"]);
    $("figures").innerHTML = figs.map(([k, v, s]) => `<div><dt>${esc(k)}</dt><dd class="v">${v}</dd><dd class="s">${esc(s)}</dd></div>`).join("");
  }

  function renderTodo(todo) {
    $("todo-section").hidden = !todo.items.length;
    $("todo").innerHTML = `<ul class="todo">` + todo.items.map((it) =>
      `<li><span class="tag ${it.tag}">${esc(it.label)}</span><div><p class="t">${it.title}</p>` +
      (it.body ? `<p class="r">${it.body}</p>` : "") + (it.chips ? `<ul class="chips">${it.chips}</ul>` : "") + `</div></li>`).join("") + `</ul>`;
  }

  // ------------------------------------------------------------------ holdings
  let holdSort = { key: "ticker", dir: 1 };
  function renderHoldings(state) {
    const el = $("holdings");
    const ps = state.positions;
    const bought = [...new Set(ps.map((p) => p.bought_on))];
    $("holdings-count").textContent = ps.length ? plural(ps.length, "stock", "stocks") +
      (bought.length === 1 ? `, all bought on ${fmtDate(bought[0])}` : "") : "";
    if (!ps.length) {
      el.innerHTML = "<tbody><tr><td class='empty'>No holdings yet. The first review fills the portfolio.</td></tr></tbody>";
      $("holdings-note").textContent = "";
      return;
    }
    const keyOf = { ticker: (p) => p.ticker, ret: (p) => p.growth - 1, bought: (p) => p.bought_on };
    const rows = [...ps].sort((a, b) => {
      const x = keyOf[holdSort.key](a), y = keyOf[holdSort.key](b);
      return (x < y ? -1 : x > y ? 1 : 0) * holdSort.dir || a.ticker.localeCompare(b.ticker);
    });
    const statusOf = (p) => (p.no_price_since ? (p.listing === "gone" ? "no longer trades" : "no price") : p.note ? "data gap" : "");
    const withStatus = rows.some((p) => statusOf(p));
    const withBought = bought.length > 1;
    const th = (key, label, extra) => {
      const sort = holdSort.key === key ? ` aria-sort="${holdSort.dir > 0 ? "ascending" : "descending"}"` : "";
      return `<th${sort} class="${extra || ""}"><button type="button" data-sort="${key}">${label}</button></th>`;
    };
    const head = `<thead><tr>${th("ticker", "Ticker")}<th>Company</th><th class="opt">Sector</th>` +
      `${withBought ? th("bought", "Bought", "opt") : ""}${th("ret", "Return", "num")}${withStatus ? "<th>Status</th>" : ""}</tr></thead>`;
    const body = rows.map((p) => {
      const status = statusOf(p);
      return `<tr><td>${tk(p.ticker, p.name)}</td><td class="co-cell">${co(p.ticker, p.name)}<span class="sub2">${esc(p.sector)}</span></td>` +
        `<td class="opt">${esc(p.sector)}</td>${withBought ? `<td class="opt">${fmtDate(p.bought_on)}</td>` : ""}` +
        `<td class="num ${cls(p.growth - 1)}">${pct(p.growth - 1)}</td>` +
        (withStatus ? `<td title="${esc(p.note || "")}">${status ? `<span class="flag">${esc(status)}</span>` : ""}</td>` : "") + `</tr>`;
    }).join("");
    el.innerHTML = head + "<tbody>" + body + "</tbody>";
    el.querySelectorAll("th button").forEach((b) => b.addEventListener("click", () => {
      const k = b.dataset.sort;
      holdSort = holdSort.key === k ? { key: k, dir: -holdSort.dir } : { key: k, dir: k === "ret" ? -1 : 1 };
      renderHoldings(state);
      const again = el.querySelector(`th button[data-sort="${k}"]`);
      if (again) again.focus();
    }));
    const lt = [...new Set(ps.map((p) => p.long_term_after).filter(Boolean))];
    $("holdings-note").textContent = "Bought in equal amounts; returns include dividends. A ticker opens its chart on TradingView, a company name its financials." +
      (lt.length === 1 ? ` Sales count as long-term gains in India from ${fmtDate(lt[0])}.` : "");
  }

  function renderClosed(state) {
    const rows = [...(state.closed || [])].reverse();
    $("closed-section").hidden = !rows.length;
    if (!rows.length) return;
    $("closed").innerHTML = `<div class="scroll"><table class="t"><thead><tr><th>Ticker</th><th>Company</th><th>Sold</th>` +
      `<th class="num">Return</th><th class="opt">Why</th></tr></thead><tbody>` +
      rows.map((c) => `<tr><td>${tk(c.ticker, c.name)}</td><td class="co-cell">${co(c.ticker, c.name)}</td><td>${fmtDate(c.sold_on)}</td>` +
        `<td class="num ${cls(c.return)}">${pct(c.return)}</td><td class="opt wrap-ok">${esc(cap(c.reason))}</td></tr>`).join("") +
      `</tbody></table></div>`;
  }

  // ------------------------------------------------------------------ charts
  const redraws = [];
  let resizeTimer = null;
  window.addEventListener("resize", () => {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(() => redraws.forEach((f) => f()), 150);
  });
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
        const half = (x0 + x1) / 2;
        const mid = pts.reduce((a, p) => (Math.abs(tsOf(p.date) - half) < Math.abs(tsOf(a.date) - half) ? p : a), pts[0]).date;
        xt = [[pts[0].date, fmtDate(pts[0].date)], [mid, fmtDate(mid)], [pts[pts.length - 1].date, fmtDate(pts[pts.length - 1].date)]];
        const room = (d) => Math.min(x(d) - x(pts[0].date), x(pts[pts.length - 1].date) - x(d)) >= 110;
        if (pts.length < 3 || !room(mid)) xt = [xt[0], xt[2]];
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
        const jump = pts.length > 200 ? 4 : 1;
        if (e.key === "ArrowRight") { show(idx < 0 ? pts.length - 1 : idx + jump); e.preventDefault(); }
        else if (e.key === "ArrowLeft") { show(idx < 0 ? pts.length - 1 : idx - jump); e.preventDefault(); }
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
    const keys = [["portfolio", "model", NAME, "model"], ["SPY", "SPY", "SPY (S&P 500)", "bench"]].filter(([k]) => h.every((p) => p[k] != null));
    const pts = h.map((p) => { const o = { date: p.date }; for (const [k, out] of keys) o[out] = p[k] / h[0][k] - 1; return o; });
    const last = pts[pts.length - 1];
    const days = Math.round((tsOf(last.date) - tsOf(pts[0].date)) / 86400000);
    $("perf-lead").textContent = `Since ${fmtDate(pts[0].date)}, ${NAME} is ${last.model >= 0 ? "up" : "down"} ${pctU(Math.abs(last.model))}` +
      (last.SPY != null ? `, against ${pct(last.SPY)} for SPY` : "") + "." +
      (days < 365 ? ` That is ${plural(days, "day", "days")}, far too short to judge.` : "");
    lineChart(el, {
      points: pts, log: false, endKey: "model",
      series: keys.map(([, out, label, c]) => ({ key: out, label, cls: c })),
      axis: (v, step) => (Math.abs(v) < 1e-9 ? "0%" : pct(v, step < 0.01 ? 1 : 0)),
      tip: (v) => pct(v, 1),
      aria: `${NAME} against SPY since the start, change in percent`,
    });
  }

  // ------------------------------------------------------------------ past test
  function renderPast(c) {
    const r = c && c.rules && c.rules["2.2"];
    const m = r && r.metrics;
    if (!m || !m.model || !c.curve || c.curve.length < 2) return;
    const spy = m.SPY || {};
    const at = r.after_tax && r.after_tax.cagr_inr, spyAt = c.spy_after_tax && c.spy_after_tax.cagr_inr;
    $("bt").hidden = false;
    $("bt-lead").textContent = `Tested on every review from ${fmtDate(c.first_review)} to ${fmtDate(c.end)}, it made ${pctU(at)} a year ` +
      `after Indian tax, in rupees, against ${pctU(spyAt)} for SPY held throughout (${pctU(m.model.cagr)} against ${pctU(spy.cagr)} ` +
      `before tax, in dollars). Worst fall: ${pctU(m.model.max_drawdown)} against ${pctU(spy.max_drawdown)}.`;
    const box = $("bt-box");
    let drawn = false;
    box.addEventListener("toggle", () => {
      if (!box.open || drawn) return;
      drawn = true;
      lineChart($("bt-chart"), {
        points: c.curve, log: true, endKey: "r22",
        series: [{ key: "r22", label: NAME, cls: "model" }, { key: "SPY", label: "SPY held throughout", cls: "bench" }],
        axis: (v) => "$" + Math.round(v), tip: (v) => "$" + Math.round(v),
        aria: `Growth of $100 before tax, ${NAME} against SPY, ${fmtDate(c.first_review)} to ${fmtDate(c.end)}, each gridline doubles`,
      });
    });
  }

  async function main() {
    try {
      const [state, cmp, ex] = await Promise.all([getJSON("data/state.json"), getJSON("data/backtest-compare.json"), getJSON("data/exchanges.json")]);
      if (!state) throw new Error("no portfolio file was found.");
      EXCH = (ex && ex.exchanges) || {};
      const todo = collectTodo(state);
      renderTop(state, todo);
      renderTodo(todo);
      renderHoldings(state);
      renderClosed(state);
      renderPerf(state);
      renderPast(cmp);
    } catch (e) {
      $("verdict").className = "verdict bad";
      $("verdict-text").textContent = "The portfolio could not be loaded.";
      $("checked").textContent = "Reload the page in a minute. If it keeps failing, the data file is missing or broken: " + e.message;
    }
  }
  main();
})();
