"""Model portfolio: state, the twice-yearly review, and the weekly update between reviews."""
from __future__ import annotations

import datetime as dt
import logging
from collections import Counter
from typing import Any, Dict, List, Optional

import pandas as pd
from dateutil.relativedelta import relativedelta

from invest import config, screen

logger = logging.getLogger(__name__)


def _date(s: Optional[str]) -> Optional[dt.date]:
    return dt.date.fromisoformat(s[:10]) if s else None


def long_term_after(bought: dt.date) -> dt.date:
    """First day a sale counts as long-term in India (held MORE than 24 months)."""
    return bought + relativedelta(months=config.LONG_TERM_MONTHS) + dt.timedelta(days=1)


def next_review_due(today: dt.date) -> dt.date:
    days = [dt.date(y, m, d) for y in (today.year, today.year + 1) for m, d in config.REVIEW_DATES]
    return min(d for d in days if d > today)


def new_state(today: dt.date) -> Dict[str, Any]:
    return {
        "rules_version": config.RULES_VERSION,
        "created": today.isoformat(),
        "inception_date": None,
        "next_review_due": today.isoformat(),
        "last_review": None,
        "last_run": None,
        "price_date": None,
        "cash": config.STARTING_VALUE,
        "positions": [],
        "benchmarks": {},
        "history": [],
        "closed": [],
        "actions": [],
        "alerts": [],
        "status": {"ok": True, "message": "Waiting for the first review."},
    }


def nav(state: Dict[str, Any]) -> float:
    return float(state["cash"]) + sum(float(p["value"]) for p in state["positions"])


# ----------------------------------------------------------------------------
# Trades
# ----------------------------------------------------------------------------
def _log(state: Dict[str, Any], day: dt.date, action: str, p: Dict[str, Any], reason: str, **extra) -> None:
    entry = {"date": day.isoformat(), "action": action, "ticker": p["ticker"], "name": p.get("name"),
             "sector": p.get("sector"), "reason": reason}
    entry.update(extra)
    state["actions"].append(entry)


def sell(state: Dict[str, Any], p: Dict[str, Any], day: dt.date, reason: str) -> None:
    state["cash"] = float(state["cash"]) + float(p["value"])
    state["positions"].remove(p)
    bought = _date(p["bought_on"])
    lt = long_term_after(bought)
    record = {"ticker": p["ticker"], "name": p.get("name"), "sector": p.get("sector"),
              "bought_on": p["bought_on"], "sold_on": day.isoformat(),
              "held_days": (day - bought).days, "return": round(float(p["growth"]) - 1, 6),
              "long_term": day >= lt, "reason": reason}
    state["closed"].append(record)
    _log(state, day, "SELL", p, reason, ret=record["return"], long_term=record["long_term"],
         held_days=record["held_days"])


def buy(state: Dict[str, Any], row: Any, amount: float, day: dt.date, price_date: dt.date, tier: str) -> None:
    p = {
        "ticker": row.ticker, "cik": int(row.cik), "name": row.name, "sector": row.sector,
        "bought_on": price_date.isoformat(), "buy_price": round(float(row.price), 4),
        "long_term_after": long_term_after(price_date).isoformat(),
        "value": float(amount), "growth": 1.0, "price_date": price_date.isoformat(),
        "last_close": round(float(row.price), 4), "status": "hold", "sell_after": None,
        "composite_pct": _r(row.composite_pct), "passes": True, "note": None,
    }
    state["cash"] = float(state["cash"]) - float(amount)
    state["positions"].append(p)
    reason = ("top 20% of the ranking" if tier == "buy" else
              "best remaining stock above the keep line (not enough in the top 20%)")
    _log(state, day, "BUY", p, reason, rank=p["composite_pct"])


def _r(x: Any, n: int = 2) -> Optional[float]:
    try:
        return None if x is None or pd.isna(x) else round(float(x), n)
    except (TypeError, ValueError):
        return None


# ----------------------------------------------------------------------------
# Review (twice a year)
# ----------------------------------------------------------------------------
def review(state: Dict[str, Any], table: pd.DataFrame, price_date: dt.date, today: dt.date) -> Dict[str, Any]:
    """Apply the fixed rules to the scored table. Returns a summary of what changed."""
    start_actions = len(state["actions"])
    nav_now = nav(state)
    rows = {int(r.cik): r for r in table.itertuples(index=False)}

    for p in list(state["positions"]):
        row = rows.get(int(p["cik"]))
        if row is None:
            sell(state, p, today, "left the S&P 500")
            continue
        if bool(row.excluded):
            sell(state, p, today, f"now classed as {row.sector}, which the rules exclude")
            continue
        p["ticker"], p["name"], p["sector"] = row.ticker, row.name, row.sector
        if not bool(row.scored):
            p["note"] = f"Data gap at the {today.isoformat()} review ({row.missing}); kept until the next review."
            continue
        p["composite_pct"], p["passes"], p["note"] = _r(row.composite_pct), bool(row.passes), None
        if not bool(row.passes):
            sell(state, p, today, "failed the quality check: " + "; ".join(screen.failed_checks(row._asdict())))
            continue
        if float(row.composite_pct) < config.KEEP_PERCENTILE:
            lt = long_term_after(_date(p["bought_on"]))
            if today < lt and float(p["growth"]) > 1.0:
                p["status"], p["sell_after"] = "tax_hold", lt.isoformat()
                _log(state, today, "TAX_HOLD", p,
                     f"slipped below the keep line, but selling before {lt.isoformat()} would be a "
                     f"short-term gain; sell on or after that date", sell_after=lt.isoformat())
            else:
                sell(state, p, today, "slipped below the keep line (top 50% of the ranking)")
            continue
        p["status"], p["sell_after"] = "hold", None

    slots = config.PORTFOLIO_SIZE - len(state["positions"])
    picks = []
    if slots > 0:
        held = {int(p["cik"]) for p in state["positions"]}
        sectors = Counter(p["sector"] for p in state["positions"])
        scored = table[table["scored"] & table["passes"]]
        tiers = (("buy", scored[scored["composite_pct"] >= config.BUY_PERCENTILE]),
                 ("keep", scored[(scored["composite_pct"] >= config.KEEP_PERCENTILE)
                                 & (scored["composite_pct"] < config.BUY_PERCENTILE)]))
        for tier, rows_df in tiers:
            for row in rows_df.itertuples(index=False):
                if len(picks) >= slots:
                    break
                if int(row.cik) in held or sectors[row.sector] >= config.MAX_PER_SECTOR:
                    continue
                picks.append((row, tier))
                held.add(int(row.cik))
                sectors[row.sector] += 1
    if picks:
        per = min(nav_now / config.PORTFOLIO_SIZE, float(state["cash"]) / len(picks))
        for row, tier in picks:
            buy(state, row, per, today, price_date, tier)

    if state["inception_date"] is None and state["positions"]:
        state["inception_date"] = price_date.isoformat()
    state["next_review_due"] = next_review_due(today).isoformat()
    actions = state["actions"][start_actions:]
    summary = {
        "date": today.isoformat(),
        "price_date": price_date.isoformat(),
        "universe": int(len(table)),
        "excluded_sector": int(table["excluded"].sum()),
        "scored": int(table["scored"].sum()),
        "passed": int(table["passes"].sum()),
        "in_buy_zone": int((table["passes"] & (table["composite_pct"] >= config.BUY_PERCENTILE)).sum()),
        "buys": sum(a["action"] == "BUY" for a in actions),
        "sells": sum(a["action"] == "SELL" for a in actions),
        "tax_holds": sum(a["action"] == "TAX_HOLD" for a in actions),
        "unfilled_slots": config.PORTFOLIO_SIZE - len(state["positions"]),
        "actions": actions,
    }
    state["last_review"] = {k: v for k, v in summary.items() if k != "actions"}
    return summary


# ----------------------------------------------------------------------------
# Weekly update (prices, scheduled sells, hard events)
# ----------------------------------------------------------------------------
def start_benchmarks(state: Dict[str, Any], prices, day: dt.date) -> None:
    for b in config.BENCHMARKS:
        if b not in state["benchmarks"] and prices.last_adj(b) is not None:
            state["benchmarks"][b] = {"value": config.STARTING_VALUE,
                                      "price_date": prices.last_date(b).isoformat()}


def update_values(state: Dict[str, Any], prices) -> List[str]:
    """Roll every position and benchmark forward to the latest close (total return, splits safe)."""
    warnings = []
    items = [(p["ticker"], p) for p in state["positions"]] + list(state["benchmarks"].items())
    for ticker, item in items:
        last_day = prices.last_date(ticker)
        prev_day = _date(item["price_date"])
        if last_day is None:
            warnings.append(f"No price for {ticker}")
            continue
        if last_day <= prev_day:
            continue
        prev = prices.adj_on_or_before(ticker, prev_day)
        now = prices.last_adj(ticker)
        if not prev or not now:
            warnings.append(f"No price history for {ticker} around {prev_day}")
            continue
        ratio = now / prev
        item["value"] = float(item["value"]) * ratio
        if "growth" in item:
            item["growth"] = float(item["growth"]) * ratio
            item["last_close"] = _r(prices.last_close(ticker), 4)
        item["price_date"] = last_day.isoformat()
    dates = [_date(p["price_date"]) for p in state["positions"]] + \
            [_date(b["price_date"]) for b in state["benchmarks"].values()]
    if dates:
        state["price_date"] = max(dates).isoformat()
    return warnings


def scheduled_sells(state: Dict[str, Any], today: dt.date) -> None:
    for p in list(state["positions"]):
        if p.get("status") == "tax_hold" and p.get("sell_after") and _date(p["sell_after"]) <= today:
            sell(state, p, today, "24-month mark passed; it had slipped below the keep line at the last review")


def apply_events(state: Dict[str, Any], events: Dict[str, List[Dict[str, Any]]], today: dt.date) -> None:
    """events: ticker -> 8-K filings since purchase. Bankruptcy sells; a restatement alerts."""
    seen = {a.get("accn") for a in state["alerts"]}
    for p in list(state["positions"]):
        for f in events.get(p["ticker"], []):
            if f["accn"] in seen:
                continue
            for item in f["items"]:
                label = config.SELL_EVENT_ITEMS.get(item) or config.ALERT_EVENT_ITEMS.get(item)
                if not label:
                    continue
                state["alerts"].append({"date": f["date"], "ticker": p["ticker"], "item": item,
                                        "what": label, "accn": f["accn"], "url": f["url"],
                                        "action": "sold" if item in config.SELL_EVENT_ITEMS else "check"})
                seen.add(f["accn"])
                if item in config.SELL_EVENT_ITEMS and p in state["positions"]:
                    sell(state, p, today, f"8-K item {item}: {label} (filed {f['date']})")


def record_history(state: Dict[str, Any]) -> None:
    if not state["inception_date"] or not state["price_date"]:
        return
    point = {"date": state["price_date"], "portfolio": round(nav(state), 4)}
    for b, v in state["benchmarks"].items():
        point[b] = round(float(v["value"]), 4)
    hist = state["history"]
    if hist and hist[-1]["date"] == point["date"]:
        hist[-1] = point
    else:
        hist.append(point)
