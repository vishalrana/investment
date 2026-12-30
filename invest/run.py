"""
Entry point for the daily GitHub Actions job (weekly before 29 December 2026).

    python -m invest.run              # daily update; runs the review when one is due
    python -m invest.run --force-review

Every run (about 09:05 India time, after EDGAR closes for the US day): roll prices forward, book the sales
decided by the last run at the close since, and check every holding (portfolio.daily_check): its new SEC
filings, the S&P 500 list and, for a bank, the FDIC's failed-bank list; flag big price falls, dividend cuts
and missing prices. When a review is due (15 March / 15 September, or forced): fetch the S&P 500, SEC
filings and prices, score everything and apply the rules. A review that would rest on incomplete data is
not applied (exit code 2) and is retried by the next run.

When the active rules differ from those the saved portfolio was built under, the run starts a new
portfolio under the active rules with an immediate review, and archives the old one in site/data/archive/,
unless the active rules continue the saved ones (2.2 continues 2.1). If that review fails, nothing is saved
and the switch is retried by the next run.
"""
from __future__ import annotations

import copy
import datetime as dt
import json
import logging
import math
import os
import re
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

import numpy as np
import pandas as pd

from invest import config, market as market_mod, portfolio, prices as price_mod, screen, sec, universe
from invest import rules as rules_mod

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "site" / "data"
STATE_PATH = DATA / "state.json"
REVIEW_PATH = DATA / "review-latest.json"
ARCHIVE_DIR = DATA / "reviews"
STATE_ARCHIVE_DIR = DATA / "archive"
EXCHANGES_PATH = DATA / "exchanges.json"       # listing exchanges, for the site's TradingView links

# Columns of the published ranking, by the rules' value measure (1.1: book-to-market; 2.0: EV-based).
KEEP_COLS = {
    "bm": ["ticker", "name", "sector", "price", "composite_pct", "cfa_pct", "bm_pct", "debt_pct",
           "cfa", "da", "bm", "ni_ttm", "ocf_ttm", "period_end", "balance_date", "passes",
           "gate_profit", "gate_cash", "gate_cfa", "gate_debt"],
    "ev": ["ticker", "name", "sector", "price", "market_cap", "composite_pct", "cfa_pct", "value_pct",
           "ebit_ev_pct", "ocf_ev_pct", "debt_pct", "mom_pct", "iss_pct", "cfa", "da", "ebit_ev", "ocf_ev",
           "mom", "share_growth", "ni_ttm", "ocf_ttm", "ebit_ttm", "ev", "period_end", "balance_date",
           "passes", "buyable", "keepable", "gate_profit", "gate_cash", "gate_cfa", "gate_debt",
           "gate_mom", "gate_iss", "keep_cfa", "capital", "loan_growth", "capital_pct", "growth_pct",
           "gate_capital", "gate_growth"],
}

logger = logging.getLogger("invest")


class ReviewAborted(RuntimeError):
    pass


# ----------------------------------------------------------------------------
# JSON helpers
# ----------------------------------------------------------------------------
def _clean(o: Any) -> Any:
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, (np.bool_,)):
        return bool(o)
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating, float)):
        f = float(o)
        return None if math.isnan(f) or math.isinf(f) else f
    if isinstance(o, (dt.date, dt.datetime, pd.Timestamp)):
        return o.isoformat()[:10]
    return o


def write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(_clean(obj), indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def load_state(today: dt.date) -> Tuple[Dict[str, Any], Optional[Dict[str, Any]]]:
    """The saved state, or a fresh one. A state saved under other rules is not continued, unless the active
    rules say they continue those (2.2 continues a 2.1 portfolio: same holdings, banks bought from the next
    review); otherwise a fresh state under the active rules comes back with the old one beside it, archived
    once the new review works."""
    rules = rules_mod.active()
    if STATE_PATH.exists():
        state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        saved = state.get("rules_version", rules.version)
        if saved == rules.version:
            return state, None
        prev = rules_mod.by_version(saved)
        if rules.continues and prev is not None and prev.name == rules.continues:
            state["rules_version"] = rules.version
            state.setdefault("rules_history", []).append({"date": today.isoformat(), "from": saved,
                                                          "to": rules.version})
            return state, None
        return portfolio.new_state(today, rules), state
    return portfolio.new_state(today, rules), None


def archive_state(old: Dict[str, Any], today: dt.date) -> str:
    """Saves a replaced portfolio; returns its path as the site reads it."""
    name = str(old.get("rules_version") or "old").split()[0]
    path = STATE_ARCHIVE_DIR / f"state-rules-{name}-until-{today.isoformat()}.json"
    write_json(path, old)
    return f"data/archive/{path.name}"


# ----------------------------------------------------------------------------
# Review data
# ----------------------------------------------------------------------------
def fetch_metrics(client: sec.SecClient, ciks: List[int], today: dt.date, banks: Optional[set] = None):
    """SEC metrics per CIK (bank measures for the CIKs in `banks`), and the CIKs whose requests kept failing."""
    metrics: Dict[int, Dict] = {}
    failed: List[int] = []
    banks = banks or set()

    def one(cik: int):
        try:
            facts = client.company_facts(cik)
            m = sec.bank_metrics(facts, today) if cik in banks else sec.company_metrics(facts, today)
            return cik, m, None
        except sec.FetchError as e:
            return cik, None, e

    with ThreadPoolExecutor(max_workers=4) as pool:
        for fut in as_completed([pool.submit(one, c) for c in ciks]):
            cik, m, err = fut.result()
            if err is not None:
                logger.warning("SEC fetch failed for CIK %s: %s", cik, err)
                failed.append(cik)
            else:
                metrics[cik] = m
    return metrics, failed


def log_coverage(table: pd.DataFrame, metrics: Dict[int, Dict]) -> None:
    """Why companies could not be scored, so gaps can be diagnosed from the job log."""
    active = table[~table["excluded"]]
    gaps = active[~active["scored"]]
    if gaps.empty:
        return
    reasons = Counter(r for m in gaps["missing"] for r in (m.split(", ") if m else ["(no reason recorded)"]))
    logger.info("Scored %d of %d companies. Missing items: %s", len(active) - len(gaps), len(active),
                dict(reasons.most_common()))
    logger.info("Not scored, by sector: %s", gaps["sector"].value_counts().to_dict())
    for r in gaps.itertuples(index=False):
        notes = (metrics.get(int(r.cik)) or {}).get("notes") or {}
        extra = "; ".join(f"{k}: {v}" for k, v in notes.items())
        logger.info("  not scored %s (%s): %s%s", r.ticker, r.sector, r.missing or "(no reason recorded)",
                    f" [{extra}]" if extra else "")


def score_universe(client: sec.SecClient, today: dt.date, rules: rules_mod.Rules, extra_tickers: Iterable[str] = (),
                   since: Optional[str] = None):
    """What a review reads: the S&P 500 list, prices and SEC filings, every company scored under `rules`.
    Returns (universe, scored table, prices, price date). Raises ReviewAborted when the data are too thin."""
    trend = rules.value_measure == "ev"      # rules 2.0 reads a year of prices and the split history
    uni = universe.load_sp500()
    if rules.banks:
        uni = universe.with_bank_group(uni)
    active = uni[~uni["sector"].isin(config.EXCLUDED_SECTORS)]
    banks = {int(c) for c in active.loc[active["sector"] == config.BANK_GROUP, "cik"]}
    tickers = list(uni["ticker"]) + list(extra_tickers) + list(config.BENCHMARKS)
    start = today - dt.timedelta(days=config.PRICE_HISTORY_DAYS if trend else 21)
    if since:
        start = min(start, dt.date.fromisoformat(since) - dt.timedelta(days=10))
    px = price_mod.fetch(tickers, start, actions=trend)
    universe_missing = [t for t in px.missing if t in set(active["ticker"])]
    if len(universe_missing) > config.MAX_FETCH_FAILURE_SHARE * len(active):
        raise ReviewAborted(f"Prices missing for {len(universe_missing)} of {len(active)} stocks "
                            f"(e.g. {', '.join(universe_missing[:8])}).")
    bench_dates = [px.last_date(b) for b in config.BENCHMARKS if px.last_date(b)]
    if not bench_dates:
        raise ReviewAborted("No benchmark prices (SPY/QUAL).")
    price_date = max(bench_dates)

    metrics, failed = fetch_metrics(client, [int(c) for c in active["cik"]], today, banks)
    if len(failed) > config.MAX_FETCH_FAILURE_SHARE * len(active):
        raise ReviewAborted(f"SEC requests failed for {len(failed)} of {len(active)} companies.")

    closes = {t: px.last_close(t) for t in uni["ticker"]}
    market = px.market(price_date) if trend else None
    table = screen.score(screen.build_table(uni, metrics, closes, market), rules)
    log_coverage(table, metrics)
    scored_share = table["scored"].sum() / max(1, (~table["excluded"]).sum())
    if scored_share < config.MIN_SCORED_SHARE:
        raise ReviewAborted(f"Only {scored_share:.0%} of the universe could be scored.")
    in_scope = table[table["scored"]]
    if trend:
        with_trend = float(in_scope["mom"].notna().mean()) if len(in_scope) else 0.0
        if with_trend < config.MIN_TREND_SHARE:
            raise ReviewAborted(f"12-month price trend missing for {1 - with_trend:.0%} of the scored companies.")
    return uni, table, px, price_date


def run_review(state: Dict[str, Any], client: sec.SecClient, today: dt.date) -> Dict[str, Any]:
    rules = rules_mod.active()
    trend = rules.value_measure == "ev"
    uni, table, px, price_date = score_universe(client, today, rules, [p["ticker"] for p in state["positions"]],
                                                state.get("price_date"))
    in_scope = table[table["scored"]]

    portfolio.update_values(state, px)
    summary = portfolio.review(state, table, price_date, today, rules)
    if state["inception_date"]:
        portfolio.start_benchmarks(state, px, price_date)
    state["price_date"] = state.get("price_date") or price_date.isoformat()

    scored = in_scope.reindex(columns=KEEP_COLS[rules.value_measure]).to_dict(orient="records")
    unscored = table[~table["scored"] & ~table["excluded"]][["ticker", "name", "sector", "missing"]]
    details = dict(summary)
    details.update({
        "rules_version": rules.version,
        "ranking": scored,
        "unscored": unscored.to_dict(orient="records"),
        "sources": {"universe": str(uni["source"].iat[0]), "filings": "SEC EDGAR companyfacts",
                    "prices": "Yahoo Finance via yfinance"},
    })
    if rules.sector_slots:
        targets = portfolio.sector_targets(table, rules.portfolio_size)
        held = Counter(p["sector"] for p in state["positions"])
        details["sectors"] = [{"sector": s, "slots": n, "held": held.get(s, 0)}
                              for s, n in sorted(targets.items(), key=lambda kv: (-kv[1], kv[0]))]
    if trend:
        details["coverage"] = {"scored": int(len(in_scope)), "with_trend": int(in_scope["mom"].notna().sum()),
                               "with_share_change": int(in_scope["share_growth"].notna().sum()),
                               "with_ebit": int(in_scope["ebit_ev"].notna().sum())}
    write_json(REVIEW_PATH, details)
    write_json(ARCHIVE_DIR / f"review-{today.isoformat()}.json", details)
    return summary


def buy_list(state: Dict[str, Any], client: sec.SecClient, today: dt.date,
             rules: Optional[rules_mod.Rules] = None) -> Dict[str, Any]:
    """For the market-fall buy alert: the stocks that pass every buy check and stand in their group's buy zone
    today, best first (what a review would choose from). Nothing is bought; the portfolio is not touched."""
    rules = rules or rules_mod.active()
    uni, table, px, price_date = score_universe(client, today, rules, [p["ticker"] for p in state["positions"]])
    held = {int(p["cik"]) for p in state["positions"] if p.get("cik") is not None}
    zone = table[table["scored"] & table["buyable"] & (table["composite_pct"] >= rules.buy_pct)]
    zone = zone.sort_values(["composite_pct", "composite", "cfa_pct", "ticker"], ascending=[False, False, False, True])
    stocks = [{"ticker": str(r.ticker), "name": str(r.name or ""), "sector": str(r.sector),
               "rank": round(float(r.composite_pct), 1), "held": int(r.cik) in held}
              for r in zone.itertuples(index=False)]
    return {"date": price_date.isoformat(), "stocks": stocks, "passed": int(table["buyable"].sum()),
            "scored": int(table["scored"].sum())}


def market_check(state: Dict[str, Any], client: sec.SecClient, px, today: dt.date,
                 report: Dict[str, Any]) -> List[str]:
    """The market-fall buy alert (config.MARKET_*): moves the S&P 500's record close forward and, when the index
    first closes 20% or more below it, lists the stocks passing every buy check (retried on later runs if the
    list cannot be built). Puts what the owner should hear in report["market_alert"]. Never trades."""
    name = config.MARKET_INDEX_NAME
    closes = px.close.get(config.MARKET_INDEX) if px is not None else None
    if closes is None or closes.dropna().empty:
        return [f"No {name} price today; the market-fall alert was not checked."]
    closes = closes.dropna()
    warnings: List[str] = []
    if not (state.get("market") or {}).get("record"):        # first run: find the record far back
        try:
            longer = price_mod.fetch([config.MARKET_INDEX], dt.date.fromisoformat(config.MARKET_HISTORY_START))
            back = longer.close.get(config.MARKET_INDEX)
            if back is not None and not back.dropna().empty:
                closes = pd.concat([back.dropna(), closes])
        except Exception as e:  # noqa: BLE001 - the recent prices set the record instead
            warnings.append(f"{name} history not read ({e!r}); its record is taken from the last 400 days.")
    state["market"], started = market_mod.update(state.get("market"), closes)
    alert = state["market"].get("alert")
    if not alert:
        return warnings
    built = False
    if started or alert.get("buy_list") is None:
        try:
            alert["buy_list"] = buy_list(state, client, today)
            alert.pop("buy_list_error", None)
            built = True
        except Exception as e:  # noqa: BLE001 - the alert still goes out; the list is retried tomorrow
            logger.exception("Buy list for the market-fall alert not built")
            alert["buy_list"] = None
            alert["buy_list_error"] = str(e)[:300]
            warnings.append(f"Buy list for the market-fall alert not built ({e}); retried tomorrow.")
    alert["history"] = config.MARKET_ALERT_HISTORY
    if started or built:
        m = state["market"]
        report["market_alert"] = {"started": started, "alert": alert, "close": m["close"], "date": m["date"],
                                  "record": m["record"], "record_date": m["record_date"],
                                  "below_record": m["below_record"]}
    return warnings


# ----------------------------------------------------------------------------
# Weekly update
# ----------------------------------------------------------------------------
NO_PRICE_NOTE = "No price since"


def _clear_no_price(p: Dict[str, Any]) -> None:
    for k in ("no_price_since", "no_price_runs", "no_price_told", "listing"):
        p.pop(k, None)
    if str(p.get("note") or "").startswith(NO_PRICE_NOTE):
        p["note"] = None


def _behind(px, ticker: str) -> bool:
    """No price, or none for the last REMOVAL_CONFIRM_RUNS (2) trading days SPY has closes for."""
    last = px.last_date(ticker)
    if last is None:
        return True
    spy = getattr(px, "adj", None)
    if spy is None or "SPY" not in spy or spy["SPY"].dropna().empty:
        return False
    later = spy["SPY"].dropna().index
    return int((later.date > last).sum()) >= 2


def check_listings(state: Dict[str, Any], client: sec.SecClient, px, today: dt.date
                   ) -> Tuple[List[str], List[Dict[str, Any]]]:
    """Holdings without a price for 2 trading days. A ticker change is followed through the company's SEC number
    (CIK) in SEC's ticker list: the holding takes the new ticker and is valued from it. A company with no
    ticker left in that list has been taken over, merged or delisted: it keeps its last value (for a cash
    takeover, about the price paid) until the next review sells it as a company that left the S&P 500.
    Returns warnings, and the holdings to tell the owner about (once each)."""
    warnings: List[str] = []
    tell: List[Dict[str, Any]] = []
    for p in state["positions"]:
        if not _behind(px, p["ticker"]) and p.get("no_price_since"):
            _clear_no_price(p)
    stale = [p for p in state["positions"] if _behind(px, p["ticker"])]
    if not stale:
        return warnings, tell
    try:
        listing: Optional[Dict[int, List[str]]] = sec.ticker_map(client.get_json(sec.TICKERS_URL))
    except sec.FetchError as e:
        listing = None
        warnings.append(f"SEC ticker list not read: {e}")
    for p in stale:
        tickers = (listing or {}).get(int(p["cik"]), [])
        if tickers and p["ticker"] not in tickers:
            new, last = tickers[0], dt.date.fromisoformat(p["price_date"])
            try:
                fresh = price_mod.fetch([new], last - dt.timedelta(days=10))
            except Exception as e:  # noqa: BLE001 - keep the old ticker; try again next week
                fresh = None
                warnings.append(f"Prices for {new}, the new ticker of {p['ticker']}, not read: {e!r}")
            if fresh is not None and fresh.adj_on_or_before(new, last) and fresh.last_date(new):
                portfolio.rename(state, p, new, today, "the company's ticker in SEC's list")
                w = portfolio.roll(p, fresh, new)
                if w is None:
                    _clear_no_price(p)
                    continue
                warnings.append(w)
        gone = listing is not None and not tickers
        p["no_price_runs"] = int(p.get("no_price_runs") or 0) + 1
        p.setdefault("no_price_since", p["price_date"])
        p["listing"] = "gone" if gone else "listed"
        p["note"] = (f"{NO_PRICE_NOTE} {p['no_price_since']}"
                     + (": the company has no ticker left in SEC's list (taken over, merged or delisted)" if gone else "")
                     + ". Valued at its last close until it trades again or the next review sells it.")
        if (gone or p["no_price_runs"] >= 2) and not p.get("no_price_told"):
            p["no_price_told"] = True
            tell.append({"ticker": p["ticker"], "name": p.get("name"), "note": p["note"]})
    if state["positions"]:
        portfolio._latest_price_date(state)
    return warnings, tell


def membership(uni: pd.DataFrame):
    """present(p) for portfolio.daily_check: the holding's SEC number is in today's S&P 500 list, or its
    ticker is, under a company of the same name (a new holding company keeps the ticker)."""
    ciks = {int(c) for c in uni["cik"]}
    by_ticker = {str(r.ticker): r for r in uni.itertuples(index=False)}

    def present(p: Dict[str, Any]) -> bool:
        if int(p["cik"]) in ciks:
            return True
        r = by_ticker.get(str(p["ticker"]))
        return r is not None and bool(portfolio._name_key(r.name)) and \
            portfolio._name_key(r.name) == portfolio._name_key(p.get("name"))
    return present


RESIGNED = re.compile(r"\bresign|declin\w*\s+to\s+stand\s+for\s+re-?(?:appointment|election)", re.I)


def holding_filings(state: Dict[str, Any], client: sec.SecClient) -> Tuple[Dict[str, List[Dict[str, Any]]],
                                                                            Dict[int, List[str]], List[str]]:
    """Each holding's SEC filings since purchase. A new item 1.03 is read and classified first
    (sec.bankruptcy_kind); a new item 4.01 is read for whether the auditor resigned. A filing whose text
    cannot be fetched is left out today and read again tomorrow. Also returns each company's names."""
    seen = {a.get("accn") for a in state["alerts"] if a.get("accn")}
    events: Dict[str, List[Dict[str, Any]]] = {}
    names: Dict[int, List[str]] = {}
    warnings: List[str] = []
    for p in state["positions"]:
        try:
            subs = client.submissions(int(p["cik"]))
        except sec.FetchError as e:
            warnings.append(f"SEC filings not read for {p['ticker']}: {e}")
            continue
        names[int(p["cik"])] = sec.registrant_names(subs)
        rows = []
        for f in sec.recent_8k_items(subs, dt.date.fromisoformat(p["bought_on"])):
            if f["accn"] not in seen and ("1.03" in f["items"] or "4.01" in f["items"]):
                try:
                    text = sec.filing_text(client, f.get("doc_url"))
                except sec.FetchError as e:
                    warnings.append(f"Text of {p['ticker']}'s filing {f['accn']} not read; read again tomorrow: {e}")
                    continue
                if "1.03" in f["items"]:
                    f["kind"], f["why"] = sec.bankruptcy_kind(text, names[int(p["cik"])],
                                                              bank=p.get("sector") == config.BANK_GROUP)
                if "4.01" in f["items"] and text:
                    section = sec.item_section(text, "4.01")[0] or ""
                    if RESIGNED.search(section):
                        f["note"] = "auditor resigned"
            rows.append(f)
        events[p["ticker"]] = rows
    return events, names, warnings


def failed_banks(state: Dict[str, Any], names: Dict[int, List[str]], session=None
                 ) -> Tuple[Dict[int, Dict[str, Any]], List[str]]:
    """Held banks whose bank the FDIC lists as failed since purchase: CIK -> {date, name}. The failed bank's
    top holding company (FDIC NAMEHCR) must be the holding's company by name."""
    banks = [p for p in state["positions"] if p.get("sector") == config.BANK_GROUP]
    if not banks:
        return {}, []
    import requests
    session = session or requests.Session()
    since = min(p["bought_on"] for p in banks)
    try:
        r = session.get(config.FDIC_FAILURES_URL, timeout=60, params={
            "filters": f"FAILYR:[{since[:4]} TO *]", "fields": "NAME,CERT,FAILDATE", "limit": 100, "format": "json"})
        r.raise_for_status()
        rows = [d.get("data") or {} for d in (r.json().get("data") or [])]
    except Exception as e:  # noqa: BLE001 - nothing sold on a list that cannot be read; tried again tomorrow
        return {}, [f"FDIC failed-bank list not read: {e!r}"]
    out: Dict[int, Dict[str, Any]] = {}
    warnings: List[str] = []
    for row in rows:
        try:
            m, d, y = (int(x) for x in str(row.get("FAILDATE")).split("/"))
            when = dt.date(y, m, d).isoformat()
        except (TypeError, ValueError):
            continue
        if when < since:
            continue
        try:
            inst = session.get(config.FDIC_INSTITUTIONS_URL, timeout=60, params={
                "filters": f"CERT:{int(row['CERT'])}", "fields": "NAME,NAMEHCR,CERT", "limit": 5, "format": "json"})
            inst.raise_for_status()
            info = [x.get("data") or {} for x in (inst.json().get("data") or [])]
        except Exception as e:  # noqa: BLE001
            warnings.append(f"FDIC record of {row.get('NAME')} not read: {e!r}")
            continue
        holders = [i.get("NAMEHCR") for i in info if i.get("NAMEHCR")] + [i.get("NAME") for i in info]
        for p in banks:
            mine = [p.get("name")] + names.get(int(p["cik"]), [])
            if when >= p["bought_on"] and any(sec.same_company(h, n) for h in holders for n in mine):
                out[int(p["cik"])] = {"date": when, "name": str(row.get("NAME") or "").title()}
    return out, warnings


def price_flags(state: Dict[str, Any], px, day: dt.date) -> List[Dict[str, Any]]:
    """Flags, once each: a fall of 25% or more against SPY over 5 trading days, and a dividend stopped (none
    for 1.6 times the usual gap) or cut below half the usual amount. Nothing is sold on them."""
    flags: List[Dict[str, Any]] = []
    seen = state.setdefault("flags_seen", [])
    adj = getattr(px, "adj", None)
    if adj is None or "SPY" not in adj:
        return flags
    spy = adj["SPY"].dropna()

    def add(key: str, flag: Dict[str, Any]) -> None:
        if key not in seen:
            seen.append(key)
            flags.append(flag)

    for p in state["positions"]:
        t = p["ticker"]
        s_ = adj[t].dropna() if t in adj else pd.Series(dtype=float)
        n = config.PRICE_FALL_DAYS
        if len(s_) > n and s_.index[-1].date() == day and len(spy) > n:
            d0 = s_.index[-1 - n]
            m0, m1 = spy.asof(d0), spy.asof(s_.index[-1])
            rel = (s_.iloc[-1] / s_.iloc[-1 - n]) / (m1 / m0) - 1 if m0 and m1 else None
            recent = [k for k in seen if k.startswith(f"{p['cik']}|fall|")]
            last_flag = max((k.split("|")[2] for k in recent), default="")
            if rel is not None and rel <= config.PRICE_FALL_FLAG and last_flag < d0.date().isoformat():
                add(f"{p['cik']}|fall|{day.isoformat()}",
                    {"ticker": t, "what": f"fell {rel:.0%} against SPY over {n} trading days, to {day.isoformat()}"})
        divs = getattr(px, "dividends", None)
        if divs is None or t not in divs:
            continue
        d = divs[t].dropna()
        d = d[d > 0]
        if len(d) < 3:
            continue
        gaps = np.diff(d.index.values).astype("timedelta64[D]").astype(int)[-4:]
        usual_gap = float(np.median(gaps))
        usual = float(np.median(d.values[:-1][-4:]))
        last_day, last = d.index[-1].date(), float(d.values[-1])
        split_between = False
        sp = getattr(px, "splits", None)
        if sp is not None and t in sp:
            ss = sp[t].dropna()
            split_between = bool(((ss > 0) & (ss.index.date > d.index[-2].date())
                                  & (ss.index.date <= last_day)).any())
        if last < config.DIVIDEND_CUT_FLAG * usual and not split_between:
            add(f"{p['cik']}|cut|{last_day.isoformat()}",
                {"ticker": t, "what": f"dividend of {last:.4g} on {last_day.isoformat()}, under half the usual {usual:.4g}"})
        if usual_gap > 0 and (day - last_day).days > config.DIVIDEND_LATE_FACTOR * usual_gap:
            add(f"{p['cik']}|late|{last_day.isoformat()}",
                {"ticker": t, "what": f"no dividend since {last_day.isoformat()}; one usually comes every "
                                      f"{usual_gap:.0f} days (stopped?)"})
    state["flags_seen"] = seen[-300:]
    return flags


def write_exchanges(client: sec.SecClient, tickers: Iterable[str], today: dt.date) -> bool:
    """site/data/exchanges.json: the listing exchange (NYSE or NASDAQ) of each company the site can show, so its
    TradingView links open the right chart. Rewritten only when the list changes; if SEC's list cannot be read
    the file stays as it was (only the links depend on it). True when the file was written."""
    try:
        found = sec.exchange_map(client.get_json(sec.EXCHANGES_URL))
    except Exception as e:  # noqa: BLE001 - only the chart links depend on it
        logger.warning("Exchange list not read; the chart links keep the last one: %r", e)
        return False
    if not found:
        logger.warning("Exchange list empty or unreadable; the chart links keep the last one.")
        return False
    new = {t: found[t] for t in sorted({str(t) for t in tickers if t}) if t in found}
    old: Dict[str, str] = {}
    if EXCHANGES_PATH.exists():
        try:
            old = json.loads(EXCHANGES_PATH.read_text(encoding="utf-8")).get("exchanges") or {}
        except (OSError, ValueError, AttributeError):
            old = {}
    if not new or new == old:
        return False
    write_json(EXCHANGES_PATH, {"updated": today.isoformat(), "source": sec.EXCHANGES_URL, "exchanges": new})
    return True


def shown_tickers(state: Dict[str, Any], uni: Optional[pd.DataFrame]) -> List[str]:
    """Every ticker the site can show: the S&P 500 list, holdings, closed positions and actions."""
    out = {p.get("ticker") for p in state.get("positions") or []}
    out |= {c.get("ticker") for c in state.get("closed") or []}
    out |= {a.get("ticker") for a in state.get("actions") or []}
    if uni is not None and "ticker" in uni:
        out |= set(uni["ticker"].astype(str))
    return sorted(t for t in out if t)


def daily(state: Dict[str, Any], client: sec.SecClient, today: dt.date) -> Tuple[List[str], Dict[str, Any]]:
    """The run between reviews: prices, sales booked at the close since the last run, and the daily check.
    New sale rules only report what they would sell before config.DAILY_SELL_FROM."""
    warnings: List[str] = []
    report: Dict[str, Any] = {"no_price": [], "selling": [], "would_sell": [], "flags": [], "price_flags": [],
                              "market_alert": None}
    tickers = [p["ticker"] for p in state["positions"]] + list(state["benchmarks"])
    px = None
    if tickers:
        dates = [dt.date.fromisoformat(p["price_date"]) for p in state["positions"]] + \
                [dt.date.fromisoformat(b["price_date"]) for b in state["benchmarks"].values()]
        start = min(min(dates) - dt.timedelta(days=10), today - dt.timedelta(days=400))
        try:
            px = price_mod.fetch(tickers + ["SPY", config.MARKET_INDEX], start, actions=True)
            warnings += portfolio.update_values(state, px)
        except Exception as e:  # noqa: BLE001 - keep the last values; try again tomorrow
            px = None
            warnings.append(f"Price update failed: {e!r}")
        else:
            more, report["no_price"] = check_listings(state, client, px, today)
            held = {p["ticker"] for p in state["positions"]} | set(state["benchmarks"])
            warnings = [w for w in warnings
                        if not (w.startswith("No price for ") and w[len("No price for "):] not in held)] + more
    market_day = (px.last_date("SPY") if px is not None else None) or \
        dt.date.fromisoformat(state.get("price_date") or today.isoformat())
    portfolio.book_pending(state, market_day)
    portfolio.scheduled_sells(state, today)

    events, names, more = holding_filings(state, client)
    warnings += more
    present = None
    uni = None
    try:
        uni = universe.load_sp500()
        if str(uni["source"].iat[0]) == "wikipedia":
            present = membership(uni)
        else:
            warnings.append("S&P 500 list read from the backup source, which can lag; membership not checked today.")
    except Exception as e:  # noqa: BLE001 - membership not checked today
        warnings.append(f"S&P 500 list not read; membership not checked today: {e!r}")
    failed, more = failed_banks(state, names)
    warnings += more
    write_exchanges(client, shown_tickers(state, uni), today)
    sell_new = today.isoformat() >= config.DAILY_SELL_FROM
    out = portfolio.daily_check(state, market_day, events, present, failed, sell_new)
    report.update(out)
    if px is not None:
        report["price_flags"] = price_flags(state, px, market_day)
        warnings += market_check(state, client, px, today, report)
    return warnings, report


# ----------------------------------------------------------------------------
# Note for the owner (posted as a GitHub issue by the weekly job)
# ----------------------------------------------------------------------------
def _plural(n: int, word: str) -> str:
    return f"{n} {word}" + ("" if n == 1 else "s")


def market_lines(info: Dict[str, Any]) -> List[str]:
    """The buy-alert part of the owner's note: the fall, what history says, and the stocks to choose from."""
    a = info["alert"]
    name = config.MARKET_INDEX_NAME
    lines = [f"### Buy alert: the {name} is {abs(info['below_record']):.1%} below its record",
             f"The {name} closed at {a['close']:,.2f} on {a['date']}, {abs(a['below_record']):.1%} below its record "
             f"close of {a['record']:,.2f} on {a['record_date']}"
             + (f" (latest close {info['close']:,.2f} on {info['date']})." if info.get("date") != a["date"] else "."),
             "", config.MARKET_ALERT_HISTORY,
             "", "Nothing is sold, and the model portfolio does not trade on this alert. It is for money you have "
                 "set aside.", ""]
    bl = a.get("buy_list")
    if bl and bl.get("stocks"):
        lines.append(f"**Stocks passing every buy check on {bl['date']}**, best first (rank within the sector; "
                     '"held" means already in the model portfolio):')
        lines += [f"- **{x['ticker']}** {x['name']}, {x['sector']}, rank {x['rank']:.0f}"
                  + (" (held)" if x.get("held") else "") for x in bl["stocks"]]
        lines.append(f"- Or **SPY**: the whole {name} in one fund.")
    elif bl is not None:
        lines.append(f"No stock passed every buy check on {bl['date']}; SPY, the whole {name} in one fund, is "
                     f"the simple choice.")
    else:
        lines.append(f"The list of stocks passing every buy check could not be built today "
                     f"({a.get('buy_list_error') or 'data unavailable'}); it is retried tomorrow. SPY, the whole "
                     f"{name} in one fund, is the simple choice meanwhile.")
    lines += ["", f"The alert stays on the site until the {name} makes a new record close, which also re-arms it.", "",
              "---", ""]
    return lines


def owner_note(today: dt.date, message: str, ok: bool, reviewed: bool, alerts: List[Dict[str, Any]],
               actions: List[Dict[str, Any]], no_price: List[Dict[str, Any]],
               selling: Optional[List[Dict[str, Any]]] = None, would_sell: Optional[List[Dict[str, Any]]] = None,
               flags: Optional[List[Dict[str, Any]]] = None,
               market_alert: Optional[Dict[str, Any]] = None) -> Optional[Tuple[str, str]]:
    """Title and Markdown body of a note for the owner, or None when nothing needs their attention: sales
    decided (booked at the next close) or booked, what the dry run of the new sale rules would sell, 8-K
    alerts and price or dividend flags, trades, ticker or SEC-number changes, holdings without a price, a
    review done or not applied."""
    selling, would_sell, flags = selling or [], would_sell or [], flags or []
    sold = [a for a in alerts if a.get("action") == "sold"]
    check = [a for a in alerts if a.get("action") not in ("sold", "selling")]
    sold_tickers = {a["ticker"] for a in sold}
    trades = [a for a in actions if a["action"] in ("BUY", "SELL", "TRIM", "TAX_HOLD", "WATCH")
              and not (a["action"] == "SELL" and a["ticker"] in sold_tickers
                       and str(a.get("reason", "")).startswith("8-K item"))]
    ids = [a for a in actions if a["action"] in ("TICKER", "CIK")]
    parts = []
    if not ok:
        parts.append("review not applied")
    elif reviewed:
        buys = sum(a["action"] == "BUY" for a in actions)
        sells = sum(a["action"] == "SELL" for a in actions)
        parts.append(f"review done ({_plural(buys, 'buy')}, {_plural(sells, 'sell')})")
    elif trades:
        parts.append(_plural(len(trades), "trade"))
    if selling:
        parts.append(_plural(len(selling), "sale") + " at the next close")
    if sold:
        parts.append(_plural(len(sold), "sale") + " on an 8-K")
    if check:
        parts.append(_plural(len(check), "8-K alert") + " to check")
    if would_sell:
        parts.append(_plural(len(would_sell), "dry-run sale"))
    if flags:
        parts.append(_plural(len(flags), "price or dividend flag"))
    if ids:
        parts.append(_plural(len(ids), "ticker or SEC number change"))
    if no_price:
        parts.append("no price for " + _plural(len(no_price), "holding"))
    if market_alert:
        parts.insert(0, f"buy alert, the {config.MARKET_INDEX_NAME} is 20% below its record"
                     if market_alert.get("started") else "buy list for the market-fall alert")
    if not parts:
        return None
    title = f"Investment engine {today.isoformat()}: " + ", ".join(parts)
    lines = market_lines(market_alert) if market_alert else []
    lines += [message, ""]
    if selling:
        lines.append("### Selling at the next close")
        lines += [f"- **{a['ticker']}** ({a.get('name') or ''}): {a['reason']}." for a in selling]
        lines.append("")
    if sold or check:
        lines.append("### 8-K filings")
        for a in sold + check:
            verb = "Sold" if a in sold else "Check"
            link = f" ([filing]({a['url']}))" if a.get("url") else ""
            tail = "" if a in sold else " The model keeps it; decide whether it still belongs."
            what = f"form {a['item']}" if str(a["item"]).startswith("NT ") else f"8-K item {a['item']}"
            extra = f" ({a['kind_text']})" if a.get("kind_text") else ""
            extra += f" ({a['note']})" if a.get("note") else ""
            lines.append(f"- **{verb} {a['ticker']}**: {what}, {a['what'].lower()}{extra}, filed {a['date']}{link}.{tail}")
        lines.append("")
    if would_sell:
        lines.append(f"### Dry run: would sell (the new sale rules sell from {config.DAILY_SELL_FROM})")
        lines += [f"- **{w['ticker']}** ({w.get('name') or ''}): {w['reason']}. Not sold; check whether this "
                  f"sale would have been right." for w in would_sell]
        lines.append("")
    if flags:
        lines.append("### Price and dividend flags")
        lines += [f"- **{f['ticker']}**: {f['what']}. The model keeps it; nothing is sold on a flag." for f in flags]
        lines.append("")
    if trades:
        lines.append("### Trades")
        verbs = {"BUY": "Buy", "SELL": "Sell", "TRIM": "Trim", "TAX_HOLD": "Hold for tax", "WATCH": "Watch"}
        for a in trades:
            ret = f" ({a['ret']:+.1%})" if a["action"] == "SELL" and a.get("ret") is not None else ""
            lines.append(f"- {verbs[a['action']]} **{a['ticker']}** ({a.get('name') or ''}): {a.get('reason', '')}{ret}")
        lines.append("")
    if ids:
        lines.append("### Ticker and SEC number changes")
        lines += [f"- **{a['ticker']}** ({a.get('name') or ''}): {a.get('reason', '')}" for a in ids]
        lines.append("")
    if no_price:
        lines.append("### Holdings without a price")
        lines += [f"- **{h['ticker']}** ({h.get('name') or ''}): {h['note']}" for h in no_price]
        lines.append("")
    lines.append(f"Portfolio: {config.SITE_URL}")
    return title, "\n".join(lines) + "\n"


def first_note(today: dt.date) -> Tuple[str, str]:
    """Posted once, by the first run that can post notes, so the owner knows the notes reach them."""
    return (f"Investment engine {today.isoformat()}: notes to the owner are on",
            "From now on the daily job opens an issue like this one when something needs your attention:\n\n"
            "- a sale: a restatement (8-K item 4.02) or the company's own bankruptcy (item 1.03, read from the "
            "filing's text) sells a holding at the next close;\n"
            "- a flag for you to judge: other bankruptcy items, a cyber incident, debt default, delisting notice, "
            "change of auditor or late report, a fall of 25% against SPY in a week, a dividend cut or stopped;\n"
            "- trades, and every review (15 March and 15 September), done or not applied;\n"
            "- a holding whose ticker or SEC number changes, or that has no price (taken over or delisted).\n\n"
            "A quiet day posts nothing. Close an issue once you have read it.\n\n"
            f"Portfolio: {config.SITE_URL}\n")


def daily_note(today: dt.date) -> Tuple[str, str]:
    """Posted once, by the first daily run, to say what changed on 29 December 2026."""
    return (f"Investment engine {today.isoformat()}: the check now runs every day",
            "From today the job runs every morning at about 09:05 India time instead of every Saturday. It reads "
            "each holding's new SEC filings, the S&P 500 list and, for a bank, the FDIC's list of failed banks.\n\n"
            "- Sales are booked at the next US close after the run.\n"
            "- A bankruptcy filing (8-K item 1.03) sells only when its text shows the company itself filed or "
            "said it will; filings about a subsidiary or a confirmed plan are flagged instead.\n"
            f"- Three new sale rules run as a dry run until {config.DAILY_SELL_FROM}: leaving the S&P 500 between "
            "reviews, a bank closed by regulators, and an annual report still missing when its 15-day grace "
            "period ends. Until then they only say here what they would sell.\n\n"
            "At most one issue a day; none on most days.\n\n"
            f"Portfolio: {config.SITE_URL}\n")


def post_note(note: Optional[Tuple[str, str]]) -> None:
    """Leaves the note where the weekly job picks it up (NOTE_DIR), when there is one."""
    folder = os.environ.get("NOTE_DIR", "").strip()
    if not note or not folder:
        return
    Path(folder).mkdir(parents=True, exist_ok=True)
    (Path(folder) / "note-title.txt").write_text(note[0] + "\n", encoding="utf-8")
    (Path(folder) / "note-body.md").write_text(note[1], encoding="utf-8")


def main(argv: List[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    today = dt.datetime.now(dt.timezone.utc).date()
    force = "--force-review" in argv or os.environ.get("FORCE_REVIEW", "").strip().lower() == "true"
    state, old = load_state(today)
    rules = rules_mod.active()
    client = sec.SecClient()
    code = 0
    n_alerts, n_actions = len(state["alerts"]), len(state["actions"])
    reviewed = False
    continued = [h for h in state.get("rules_history", []) if h.get("date") == today.isoformat()]

    warnings, report = daily(state, client, today)
    due = state.get("next_review_due") and today >= dt.date.fromisoformat(state["next_review_due"])
    message = "Daily update done."
    if continued:
        message = (f"Rules {rules.name} now apply; the portfolio carries on from rules {continued[-1]['from'].split()[0]} "
                   f"unchanged, and banks can be bought from the next review. " + message)
    if force or due or old is not None:
        backup = copy.deepcopy(state)
        try:
            summary = run_review(state, client, today)
            reviewed = True
            message = (f"Review done on {summary['date']}: {summary['buys']} buys, {summary['sells']} sells, "
                       f"{summary['tax_holds']} tax holds.")
            if old is not None:
                state["previous"] = {"rules_version": old.get("rules_version"),
                                     "inception_date": old.get("inception_date"),
                                     "until": today.isoformat(), "file": archive_state(old, today)}
                message = f"Switched to rules {rules.name}; new portfolio built. " + message
        except Exception as e:  # noqa: BLE001 - a failed review leaves the portfolio exactly as it was
            logger.exception("Review not applied")
            if old is not None:
                logger.error("Switch to rules %s not applied; the saved portfolio is unchanged and the "
                             "switch is retried by the next run.", rules.version)
                post_note((f"Investment engine {today.isoformat()}: switch to rules {rules.name} not applied",
                           f"The new portfolio could not be built ({e}). The saved portfolio is unchanged; "
                           f"the switch is retried by the next run.\n\nPortfolio: {config.SITE_URL}\n"))
                return 2
            state.clear()
            state.update(backup)
            reason = str(e) if isinstance(e, ReviewAborted) else f"unexpected error ({e!r})."
            message = f"Review not applied on {today.isoformat()}: {reason} It will be retried tomorrow."
            code = 2
    portfolio.record_history(state)
    state["last_run"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    state["status"] = {"ok": code == 0, "message": message, "warnings": warnings[-20:]}
    flags = [dict(f, date=today.isoformat()) for f in report.get("price_flags") or []]
    flags += [{"date": today.isoformat(), "ticker": a["ticker"],
               "what": f"{'form' if str(a['item']).startswith('NT ') else '8-K item'} {a['item']}: {a['what']}"}
              for a in report.get("flags") or []]
    state["flags"] = (state.get("flags") or []) + flags
    state["flags"] = state["flags"][-100:]
    state["daily_check"] = {"since": (state.get("daily_check") or {}).get("since") or today.isoformat(),
                            "last": today.isoformat(), "sell_new_from": config.DAILY_SELL_FROM,
                            "sell_new": today.isoformat() >= config.DAILY_SELL_FROM}
    note = owner_note(today, message, code == 0, reviewed, state["alerts"][n_alerts:],
                      state["actions"][n_actions:], report.get("no_price") or [],
                      report.get("selling"), report.get("would_sell"), report.get("price_flags"),
                      report.get("market_alert"))
    if continued:                                      # the rules changed without a new portfolio (2.1 -> 2.2)
        what = f"rules {rules.name} now apply"
        note = (f"Investment engine {today.isoformat()}: {what}", f"{message}\n\nPortfolio: {config.SITE_URL}\n") \
            if note is None else (f"{note[0]}, {what}", note[1])
    if note is None and not state.get("notes_since"):
        note = first_note(today)
    if os.environ.get("NOTE_DIR", "").strip() and not state.get("daily_note_sent"):
        title, body = daily_note(today)                # once: what changed on 29 December 2026
        note = (title, body) if note is None else (note[0], note[1] + "\n---\n\n**" + title.split(": ", 1)[1].capitalize()
                                                               + ".** " + body)
        state["daily_note_sent"] = today.isoformat()
    if note is not None and os.environ.get("NOTE_DIR", "").strip():
        state["notes_since"] = state.get("notes_since") or today.isoformat()
    state["actions"] = state["actions"][-400:]
    state["alerts"] = state["alerts"][-300:]
    write_json(STATE_PATH, state)
    post_note(note)
    logger.info(message)
    for w in warnings:
        logger.warning(w)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
