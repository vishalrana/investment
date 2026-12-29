"""Model portfolio: state, the twice-yearly review, and the weekly update between reviews."""
from __future__ import annotations

import datetime as dt
import logging
import math
from collections import Counter
from typing import Any, Dict, List, Optional

import pandas as pd
from dateutil.relativedelta import relativedelta

from invest import config, screen
from invest import rules as rules_mod

logger = logging.getLogger(__name__)


def _date(s: Optional[str]) -> Optional[dt.date]:
    return dt.date.fromisoformat(s[:10]) if s else None


def long_term_after(bought: dt.date) -> dt.date:
    """First day a sale counts as long-term in India (held MORE than 24 months)."""
    return bought + relativedelta(months=config.LONG_TERM_MONTHS) + dt.timedelta(days=1)


def next_review_due(today: dt.date) -> dt.date:
    days = [dt.date(y, m, d) for y in (today.year, today.year + 1) for m, d in config.REVIEW_DATES]
    return min(d for d in days if d > today)


def new_state(today: dt.date, rules: Optional[rules_mod.Rules] = None) -> Dict[str, Any]:
    rules = rules or rules_mod.active()
    return {
        "rules_version": rules.version,
        "portfolio_size": rules.portfolio_size,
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
    entry = {"date": day.isoformat(), "action": action, "ticker": p["ticker"], "cik": p.get("cik"),
             "name": p.get("name"), "sector": p.get("sector"), "reason": reason}
    entry.update(extra)
    state["actions"].append(entry)


def sell(state: Dict[str, Any], p: Dict[str, Any], day: dt.date, reason: str, **extra) -> None:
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
         held_days=record["held_days"], **extra)


def buy(state: Dict[str, Any], row: Any, amount: float, day: dt.date, price_date: dt.date, tier: str,
        batch: int = 1) -> None:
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
    reason = {"buy": "top 20% of the ranking",
              "keep": "best remaining stock above the keep line (not enough in the top 20%)",
              "sector": "top 20% of its sector, for an open sector slot",
              "spare": "top 20% of its sector, for a slot no sector could fill"}[tier]
    _log(state, day, "BUY", p, reason, rank=p["composite_pct"], batch=batch, bought_on=p["bought_on"])


def trim(state: Dict[str, Any], p: Dict[str, Any], fraction: float, day: dt.date, reason: str) -> None:
    """Sell part of a holding (rules 2.0: a position above 10% of the portfolio, long-term shares only)."""
    proceeds = float(p["value"]) * fraction
    state["cash"] = float(state["cash"]) + proceeds
    p["value"] = float(p["value"]) - proceeds
    state.setdefault("trims", []).append({"ticker": p["ticker"], "date": day.isoformat(),
                                          "fraction": round(fraction, 6), "bought_on": p["bought_on"]})
    _log(state, day, "TRIM", p, reason, fraction=round(fraction, 6))


def _r(x: Any, n: int = 2) -> Optional[float]:
    try:
        return None if x is None or pd.isna(x) else round(float(x), n)
    except (TypeError, ValueError):
        return None


def _name_key(name: Any) -> str:
    words = [w for w in "".join(c.lower() if c.isalnum() else " " for c in str(name or "")).split()
             if w not in ("the", "inc", "corp", "co", "company", "corporation", "plc", "ltd", "holdings")]
    return words[0] if words else ""


def match_rows(state: Dict[str, Any], table: pd.DataFrame, today: dt.date) -> Dict[int, Any]:
    """Each holding's row in the review table, by the company's SEC number (CIK). A holding whose number
    is gone but whose ticker is still in the index under a new number with the same name (a new holding
    company, as Disney in 2019) is the same company: it takes the new number instead of being sold."""
    rows = {int(r.cik): r for r in table.itertuples(index=False)}
    by_ticker = {str(r.ticker): r for r in table.itertuples(index=False)}
    out: Dict[int, Any] = {}
    for p in state["positions"]:
        cik = int(p["cik"])
        row = rows.get(cik)
        if row is None:
            alt = by_ticker.get(str(p["ticker"]))
            if alt is not None and int(alt.cik) not in {int(q["cik"]) for q in state["positions"]} \
                    and _name_key(alt.name) and _name_key(alt.name) == _name_key(p.get("name")):
                p["cik"] = int(alt.cik)
                _log(state, today, "CIK", p, f"same ticker and name under a new SEC number "
                     f"({cik} -> {int(alt.cik)}); kept as the same company", old_cik=cik)
                row = alt
        if row is not None:
            out[id(p)] = row
    return out


# ----------------------------------------------------------------------------
# Review (twice a year)
# ----------------------------------------------------------------------------
def review(state: Dict[str, Any], table: pd.DataFrame, price_date: dt.date, today: dt.date,
           rules: Optional[rules_mod.Rules] = None) -> Dict[str, Any]:
    """Apply the fixed rules to the scored table. Returns a summary of what changed."""
    rules = rules or rules_mod.active()
    if rules.value_measure == "ev":            # rules 2.0 and 2.1
        return review_v2(state, table, price_date, today, rules)
    start_actions = len(state["actions"])
    nav_now = nav(state)
    matched = match_rows(state, table, today)

    for p in list(state["positions"]):
        row = matched.get(id(p))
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
            buy(state, row, per, today, price_date, tier, batch=len(picks))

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


def sector_targets(table: pd.DataFrame, size: int) -> Dict[str, int]:
    """Rules 2.0: slots per sector in proportion to the market value of the scored companies, at least
    one each, summing to `size` (largest remainders get the leftover slots)."""
    s = table[table["scored"]]
    caps = pd.to_numeric(s["market_cap"], errors="coerce").groupby(s["sector"]).sum()
    caps = caps[caps > 0]
    if caps.empty:
        return {}
    raw = (caps / caps.sum() * size).to_dict()
    slots = {k: max(1, int(math.floor(v))) for k, v in raw.items()}
    while sum(slots.values()) < size:
        k = max(raw, key=lambda x: (raw[x] - slots[x], x))
        slots[k] += 1
    while sum(slots.values()) > size:
        over = [x for x in slots if slots[x] > 1]
        if not over:
            break
        k = min(over, key=lambda x: (raw[x] - slots[x], x))
        slots[k] -= 1
    return slots


def review_v2(state: Dict[str, Any], table: pd.DataFrame, price_date: dt.date, today: dt.date,
              rules: rules_mod.Rules) -> Dict[str, Any]:
    """Rules 2.0 (long hold): sell only after `confirm_reviews` reviews in a row outside the keep zone;
    winners under 24 months are held through rank slips but not through repeated gate failures;
    trim positions above `trim_above` of the portfolio from long-term shares; fill sector slots set in
    proportion to market value from the top 20% of each sector. Rules 2.1 (sell_only_forced) keeps every
    holding until it leaves the S&P 500, whatever its rank, checks, sector label or size."""
    start_actions = len(state["actions"])
    nav_now = nav(state)
    matched = match_rows(state, table, today)
    keep_line = f"the keep line (top {100 - rules.keep_pct:.0f}% of its sector)"

    for p in list(state["positions"]):
        row = matched.get(id(p))
        if row is None:
            sell(state, p, today, "left the S&P 500")
            continue
        if rules.sell_only_forced:
            p["ticker"], p["name"], p["sector"] = row.ticker, row.name, row.sector
            if bool(row.scored):
                p["composite_pct"], p["passes"] = _r(row.composite_pct), bool(row.keepable)
            p["strikes"], p["gate_strikes"], p["status"], p["sell_after"], p["note"] = 0, 0, "hold", None, None
            weak = getattr(row, "gate_capital", None)
            if (rules.bank_capital_sell and row.sector == config.BANK_GROUP and bool(row.scored)
                    and weak is not None and not pd.isna(weak) and not bool(weak)):
                sell(state, p, today, "marked capital in the weakest 20% of banks at the review "
                                      f"({_r(100 * float(row.capital), 2)}% of tangible assets)")
            continue
        if bool(row.excluded):
            sell(state, p, today, f"now classed as {row.sector}, which the rules exclude")
            continue
        p["ticker"], p["name"], p["sector"] = row.ticker, row.name, row.sector
        if not bool(row.scored):
            p["note"] = f"Data gap at the {today.isoformat()} review ({row.missing}); kept until the next review."
            continue
        p["composite_pct"], p["passes"], p["note"] = _r(row.composite_pct), bool(row.keepable), None
        gate_fail = not bool(row.keepable)
        rank_fail = float(row.composite_pct) < rules.keep_pct
        if not (gate_fail or rank_fail):
            p["strikes"], p["gate_strikes"] = 0, 0
            p["status"], p["sell_after"] = "hold", None
            continue
        p["strikes"] = int(p.get("strikes") or 0) + 1
        p["gate_strikes"] = int(p.get("gate_strikes") or 0) + 1 if gate_fail else 0
        why = ("failed the quality check: " + "; ".join(screen.failed_checks(row._asdict(), rules, keep=True))
               if gate_fail else f"below {keep_line}")
        if p["strikes"] < rules.confirm_reviews:
            p["status"] = "watch"
            _log(state, today, "WATCH", p, f"{why}; sold only if still outside the keep zone at the next review")
            continue
        if p["gate_strikes"] >= rules.confirm_reviews:
            sell(state, p, today, f"{why}, at {rules.confirm_reviews} reviews in a row")
            continue
        lt = long_term_after(_date(p["bought_on"]))
        if today < lt and float(p["growth"]) > 1.0:
            if p.get("status") != "tax_hold":
                p["status"], p["sell_after"] = "tax_hold", lt.isoformat()
                _log(state, today, "TAX_HOLD", p,
                     f"outside the keep zone at {rules.confirm_reviews} reviews in a row ({why}), but selling "
                     f"before {lt.isoformat()} would be a short-term gain; sell on or after that date",
                     sell_after=lt.isoformat())
            continue
        sell(state, p, today, f"outside the keep zone at {rules.confirm_reviews} reviews in a row ({why})")

    if rules.trim_above:
        total = nav(state)
        for p in list(state["positions"]):
            if float(p["value"]) > rules.trim_above * total and today >= long_term_after(_date(p["bought_on"])):
                fraction = 1.0 - rules.trim_above * total / float(p["value"])
                trim(state, p, fraction, today,
                     f"grew above {rules.trim_above:.0%} of the portfolio; trimmed back from shares held over 24 months")

    size = rules.portfolio_size
    open_slots = size - len(state["positions"])
    picks = []
    if open_slots > 0:
        targets = sector_targets(table, size)
        counts = Counter(p["sector"] for p in state["positions"])
        held = {int(p["cik"]) for p in state["positions"]}
        zone = table[table["scored"] & table["buyable"] & (table["composite_pct"] >= rules.buy_pct)]
        zone = zone.sort_values(["composite_pct", "composite", "cfa_pct", "ticker"],
                                ascending=[False, False, False, True])
        by_sector: Dict[str, List[Any]] = {}
        for r in zone.itertuples(index=False):
            by_sector.setdefault(r.sector, []).append(r)
        while len(picks) < open_slots:
            options = [(targets[s] - counts[s], s) for s in targets
                       if targets[s] - counts[s] > 0 and any(int(r.cik) not in held for r in by_sector.get(s, []))]
            if not options:
                break
            _, s = max(options)
            row = next(r for r in by_sector[s] if int(r.cik) not in held)
            picks.append((row, "sector"))
            held.add(int(row.cik))
            counts[s] += 1
        for row in zone.itertuples(index=False):
            if len(picks) >= open_slots:
                break
            if int(row.cik) in held:
                continue
            picks.append((row, "spare"))
            held.add(int(row.cik))
            counts[row.sector] += 1
    if picks:
        per = min(nav_now / size, float(state["cash"]) / len(picks))
        for row, tier in picks:
            buy(state, row, per, today, price_date, tier, batch=len(picks))

    state["rules_version"] = rules.version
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
        "passed": int(table["buyable"].sum()),
        "in_buy_zone": int((table["buyable"] & (table["composite_pct"] >= rules.buy_pct)).sum()),
        "buys": sum(a["action"] == "BUY" for a in actions),
        "sells": sum(a["action"] == "SELL" for a in actions),
        "tax_holds": sum(a["action"] == "TAX_HOLD" for a in actions),
        "watch": sum(a["action"] == "WATCH" for a in actions),
        "trims": sum(a["action"] == "TRIM" for a in actions),
        "unfilled_slots": size - len(state["positions"]),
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


def roll(item: Dict[str, Any], prices, ticker: str) -> Optional[str]:
    """Roll one position or benchmark forward to the latest close (total return, splits safe).
    Returns a warning when there is no usable price."""
    last_day = prices.last_date(ticker)
    prev_day = _date(item["price_date"])
    if last_day is None:
        return f"No price for {ticker}"
    if last_day <= prev_day:
        return None
    prev = prices.adj_on_or_before(ticker, prev_day)
    now = prices.last_adj(ticker)
    if not prev or not now:
        return f"No price history for {ticker} around {prev_day}"
    ratio = now / prev
    item["value"] = float(item["value"]) * ratio
    if "growth" in item:
        item["growth"] = float(item["growth"]) * ratio
        item["last_close"] = _r(prices.last_close(ticker), 4)
    item["price_date"] = last_day.isoformat()
    return None


def _latest_price_date(state: Dict[str, Any]) -> None:
    dates = [_date(p["price_date"]) for p in state["positions"]] + \
            [_date(b["price_date"]) for b in state["benchmarks"].values()]
    if dates:
        state["price_date"] = max(dates).isoformat()


def update_values(state: Dict[str, Any], prices) -> List[str]:
    """Roll every position and benchmark forward to the latest close (total return, splits safe)."""
    warnings = []
    items = [(p["ticker"], p) for p in state["positions"]] + list(state["benchmarks"].items())
    for ticker, item in items:
        w = roll(item, prices, ticker)
        if w:
            warnings.append(w)
    _latest_price_date(state)
    return warnings


def rename(state: Dict[str, Any], p: Dict[str, Any], new: str, day: dt.date, source: str) -> None:
    """A holding's ticker changed (the company is the same: same SEC number)."""
    old = p["ticker"]
    p["ticker"] = new
    _log(state, day, "TICKER", p, f"ticker changed from {old} to {new} ({source})", old_ticker=old)


def scheduled_sells(state: Dict[str, Any], today: dt.date) -> None:
    for p in list(state["positions"]):
        if p.get("status") == "tax_hold" and p.get("sell_after") and _date(p["sell_after"]) <= today:
            sell(state, p, today, "24-month mark passed; it was outside the keep zone at the last review")


# ----------------------------------------------------------------------------
# Daily check (rules 2.1 and later; weekly before 29 December 2026)
# ----------------------------------------------------------------------------
def nt_deadline(notice: dt.date) -> dt.date:
    """End of the 15-day grace period a late annual report gets (SEC rule 12b-25), counted from the notice
    and moved off a weekend. The check waits one more trading day, for holidays."""
    d = notice + dt.timedelta(days=config.NT_10K_GRACE_DAYS)
    while d.weekday() >= 5:
        d += dt.timedelta(days=1)
    return d


def mark_sale(state: Dict[str, Any], p: Dict[str, Any], day: dt.date, reason: str, rule: str,
              fallback: str = "last") -> bool:
    """Decide a sale, to be booked at the next close (book_pending). `day` is the last close known when it
    was decided. fallback: what a holding with no later close is booked at after PENDING_MAX_RUNS trading
    days: its last close ("last") or nothing ("zero", for a failed bank)."""
    if p.get("pending_sale"):
        return False
    p["pending_sale"] = {"decided": day.isoformat(), "reason": reason, "rule": rule, "fallback": fallback, "runs": 0}
    _log(state, day, "SELLING", p, f"{reason}; sold at the next close")
    return True


def would_sell(state: Dict[str, Any], p: Dict[str, Any], day: dt.date, reason: str, rule: str) -> bool:
    """Dry run of a new sale rule (before config.DAILY_SELL_FROM): recorded once, nothing sold."""
    key = f"{p['cik']}|{rule}"
    if any(w.get("key") == key for w in state.setdefault("would_sell", [])):
        return False
    state["would_sell"].append({"key": key, "date": day.isoformat(), "ticker": p["ticker"], "name": p.get("name"),
                                "rule": rule, "reason": reason})
    state["would_sell"] = state["would_sell"][-100:]
    return True


def book_pending(state: Dict[str, Any], market_day: dt.date) -> List[Dict[str, Any]]:
    """Book the sales decided by an earlier check at the first close after the decision (each holding is
    rolled to its latest close first). A holding with no newer close while the market has one waits; after
    PENDING_MAX_RUNS such trading days it is booked at its last close, or at zero for a failed bank."""
    booked = []
    for p in list(state["positions"]):
        ps = p.get("pending_sale")
        if not ps:
            continue
        decided = _date(ps["decided"])
        if _date(p["price_date"]) > decided:
            sell(state, p, _date(p["price_date"]), ps["reason"], rule=ps.get("rule"))
            booked.append(p)
            continue
        if market_day <= decided or market_day.isoformat() in ps.setdefault("waited", []):
            continue
        ps["waited"].append(market_day.isoformat())
        ps["runs"] = len(ps["waited"])
        if ps["runs"] >= config.PENDING_MAX_RUNS:
            if ps.get("fallback") == "zero":
                p["value"], p["growth"] = 0.0, 0.0
                sell(state, p, market_day, f"{ps['reason']}; no price for {ps['runs']} trading days, booked at zero",
                     rule=ps.get("rule"), zero=True)
            else:
                sell(state, p, market_day, f"{ps['reason']}; no price for {ps['runs']} trading days, booked at its "
                                           f"last close ({p['price_date']})", rule=ps.get("rule"))
            booked.append(p)
    return booked


SALE_ITEMS_FIRST = ("1.03", "4.02")


def daily_check(state: Dict[str, Any], day: dt.date, events: Dict[str, List[Dict[str, Any]]],
                present: Optional[Any] = None, failed_banks: Optional[Dict[int, Dict[str, Any]]] = None,
                sell_new: bool = True) -> Dict[str, List[Dict[str, Any]]]:
    """One daily check of every holding, after the US close of `day`.

    events: ticker -> SEC filings since purchase (sec.recent_8k_items rows; an item 1.03 row carries the
    "kind" read from its text). Sells (booked at the next close): item 4.02; item 1.03 when the company itself
    filed for bankruptcy, said it will, or its bank was put into receivership (config.BANKRUPTCY_SELL_KINDS).
    Alerts for every other listed item. New sale rules, only reported while sell_new is False (dry run):
    an annual report still missing when its grace period ends (form NT 10-K, then no 10-K); leaving the
    S&P 500 (present(p) False on REMOVAL_CONFIRM_RUNS trading days in a row; None means the list could not
    be read); the company's bank closed by regulators (failed_banks: CIK -> {date, name})."""
    out: Dict[str, List[Dict[str, Any]]] = {"selling": [], "would_sell": [], "flags": []}
    seen = {a.get("accn") for a in state["alerts"] if a.get("accn")}

    def new_rule(p: Dict[str, Any], reason: str, rule: str, fallback: str = "last") -> None:
        if sell_new:
            if mark_sale(state, p, day, reason, rule, fallback):
                out["selling"].append({"ticker": p["ticker"], "name": p.get("name"), "reason": reason})
        elif would_sell(state, p, day, reason, rule):
            out["would_sell"].append({"ticker": p["ticker"], "name": p.get("name"), "reason": reason})

    for p in list(state["positions"]):
        rows = events.get(p["ticker"], [])
        for f in rows:
            if f.get("accn") in seen:
                continue
            items = sorted(f["items"], key=lambda i: (i not in SALE_ITEMS_FIRST, f["items"].index(i)))
            for item in items:
                label = config.SELL_EVENT_ITEMS.get(item) or config.ALERT_EVENT_ITEMS.get(item)
                if not label:
                    continue
                alert = {"date": f["date"], "ticker": p["ticker"], "item": item, "what": label,
                         "accn": f.get("accn"), "url": f.get("url")}
                sale = item == "4.02"
                if item == "1.03":
                    kind = f.get("kind") or "unread"
                    alert["kind"], alert["kind_text"] = kind, config.BANKRUPTCY_KINDS.get(kind, kind)
                    sale = kind in config.BANKRUPTCY_SELL_KINDS
                if f.get("note"):
                    alert["note"] = f["note"]
                alert["action"] = "selling" if sale else "check"
                state["alerts"].append(alert)
                seen.add(f.get("accn"))
                if sale:
                    extra = f" ({alert['kind_text']})" if item == "1.03" else ""
                    reason = f"8-K item {item}: {label}{extra} (filed {f['date']})"
                    if mark_sale(state, p, day, reason, f"8-K {item}"):
                        out["selling"].append({"ticker": p["ticker"], "name": p.get("name"), "reason": reason})
                else:
                    out["flags"].append(alert)
        for f in rows:
            if "NT 10-K" not in f["items"]:
                continue
            notice = _date(f["date"])
            deadline = nt_deadline(notice)
            if day <= deadline:
                continue
            if any("10-K" in g["items"] and notice <= _date(g["date"]) <= day for g in rows):
                continue
            new_rule(p, f"annual report still not filed after its grace period ended on {deadline.isoformat()} "
                        f"(late-filing notice of {notice.isoformat()})", f"NT 10-K {f.get('accn')}")
        if present is not None:
            here = present(p)
            if here is False:
                days = p.setdefault("absent_days", [])
                if day.isoformat() not in days:
                    days.append(day.isoformat())
                if len(days) >= config.REMOVAL_CONFIRM_RUNS:
                    new_rule(p, f"left the S&P 500 (not in the list from {days[0]})", "left the S&P 500")
            elif here is True:
                p.pop("absent_days", None)
        fb = (failed_banks or {}).get(int(p["cik"]))
        if fb and fb["date"] >= p["bought_on"]:
            new_rule(p, f"its bank, {fb['name']}, was closed by regulators on {fb['date']} (FDIC)", "bank failed",
                     fallback="zero")
    return out


def apply_events(state: Dict[str, Any], events: Dict[str, List[Dict[str, Any]]], today: dt.date) -> None:
    """Filings only, as the weekly check of rules 2.1 before 29 December 2026 did: a sale item sells at once
    at the latest value (item 1.03 whatever the filing says). Kept for the historical test's comparison."""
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
