"""
Historical test of the rule sets on point-in-time data.

    python -m invest.backtest        # needs SEC_USER_AGENT; writes site/data/backtest.json
                                     # (the live rules) and site/data/backtest-compare.json (1.1, 2.0 and 2.1)

- Reviews on every 15 March and 15 September from 2012 to the last one before today, run by the same
  code as the live job (screen.py and portfolio.py), once per rule set (invest/rules.py), on the
  same data.
- Universe at each review: the S&P 500 members on that date (fja05680/sp500 history, carried forward to
  later tickers through its rename log; Wikipedia's current list after the history ends), traced to SEC CIKs and Yahoo prices where they still exist.
- Fundamentals: SEC companyfacts, using only figures filed on or before the review date.
- Prices: Yahoo Finance daily closes. Returns use adjusted closes; market value uses closes
  un-adjusted for later splits; momentum uses adjusted closes up to a month before the review.
- Benchmarks: SPY, QUAL (from its launch in July 2013), and an equal-weight portfolio of every company
  scored at each review (same data and dates, so the fairest yardstick for the screen itself).
- After-tax shadow for an Indian resident (TaxLedger): every trade mirrored, gains and losses in
  rupees (Yahoo INR=X), short-term gains 31.2%, long-term (held over 24 months) 13%, dividends 31.2%
  with the 25% US withholding credited, tax paid out of each sale, losses carried forward; SPY held
  throughout gets the same dividend tax and pays 13% on its gain at the end.
- The daily check between reviews, as live since 29 December 2026 (portfolio.daily_check), on every
  trading day, with each sale booked at the next close: an 8-K item 4.02 (restatement), an item 1.03 when
  the filing's text shows the company itself filing for bankruptcy or saying it will (sec.bankruptcy_kind),
  leaving the S&P 500 (absent from the list on two trading days in a row), an annual report still missing
  after its grace period (form NT 10-K, then no 10-K), and a bank closed by regulators. 1.1, 2.0 and 2.1 also
  run with the weekly check used before (Fridays; item 1.03 or 4.02 sold at once), to show what changed.
- Banks (rules 2.2): the S&P 500's Diversified and Regional Banks (past members by SEC SIC code), on bank
  measures from SEC filings. SVB, which Yahoo no longer prices, is added from a stored price history
  (invest/data/manual_prices.json) and counts as a total loss from 10 March 2023. First Republic and
  Signature never filed with the SEC and cannot be added.
Not modelled: trading costs, surcharge, new money.
"""
from __future__ import annotations

import bisect
import datetime as dt
import gzip
import io
import json
import logging
import math
import os
import sys
import time
import zipfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

import numpy as np
import pandas as pd
import requests

from invest import config, portfolio, screen, sec, universe
from invest import rules as rules_mod
from invest.prices import HistPrices, Market  # noqa: F401 - shared with the live review
from invest.run import DATA, write_json

logger = logging.getLogger("invest.backtest")

OUT_PATH = DATA / "backtest.json"
COMPARE_PATH = DATA / "backtest-compare.json"
START_YEAR = 2012
# S&P 500 membership history (fja05680/sp500). Since its rebuild of December 2026 the list uses the tickers
# that traded on each day; its change log records every ticker change ("rename"), which carries each company
# forward to its later ticker, as the historical test needs to trace companies through today's tickers.
HISTORY_BASE = "https://raw.githubusercontent.com/fja05680/sp500/"
HISTORY_URL = HISTORY_BASE + "master/S%26P%20500%20Historical%20Components.csv"
RENAMES_URL = HISTORY_BASE + "master/inputs/sp500_changes.csv"
# The list as it was before the rebuild (each company under its later ticker), pinned to its last update of
# 7 September 2026: the list the tests of 13 to 16 December 2026 read. Used only if the rebuilt files fail.
OLD_HISTORY_URL = (HISTORY_BASE + "a2430f2af0c79ddf0748e91de11bdeb1616ab5a7/"
                   "S%26P%20500%20Historical%20Components%20%26%20Changes%20(Updated).csv")
HISTORY_SOURCES = {
    "rebuilt": "fja05680/sp500, S&P 500 Historical Components.csv (tickers that traded on each day, carried "
               "forward to each company's later ticker through the list's rename log)",
    "pinned": "fja05680/sp500 as of 7 September 2026, S&P 500 Historical Components & Changes (Updated).csv "
              "(each company under its later ticker)",
}
SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
COMPANYFACTS_ZIP_URL = "https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip"
BENCHMARKS = ("SPY", "QUAL")
# Kept with the exported inputs for wider studies (equal-weight S&P 500 and style funds); not used by run().
STUDY_TICKERS = ("RSP", "MTUM", "VLUE", "USMV", "SPLV", "IWM", "QQQ", "IWD", "IWF")
FACTOR_URLS = {
    "ff5_daily.zip": "https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/"
                     "F-F_Research_Data_5_Factors_2x3_daily_CSV.zip",
    "momentum_daily.zip": "https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/"
                          "F-F_Momentum_Factor_daily_CSV.zip",
}
EXPORT_START = dt.date(2009, 1, 1)   # prices from here; members on the 15th of every month from 2010
RF_TICKER = "^IRX"   # 13-week Treasury bill yield, for Sharpe ratios and alpha
FX_TICKER = "INR=X"  # rupees per US dollar, for Indian tax
ST_RATE = 0.312      # short-term gains (held 24 months or less): 30% slab + 4% cess
LT_RATE = 0.13       # long-term gains: 12.5% + 4% cess
DIV_RATE = 0.312     # dividends: slab rate; the 25% US withholding is credited against it

# Old ticker -> current ticker, for companies that kept their SEC registration (same CIK) when the
# ticker changed. Used only when the old ticker is no longer in SEC's ticker list.
RENAMES = {
    "FB": "META", "ANTM": "ELV", "ABC": "COR", "PKI": "RVTY", "FISV": "FI", "FI": "FISV",
    "WLTW": "WTW", "RE": "EG", "FLT": "CPAY", "HFC": "DINO", "CTL": "LUMN", "BLL": "BALL",
    "COG": "CTRA", "DISCA": "WBD", "DISCK": "WBD", "NLOK": "GEN", "SYMC": "GEN", "UTX": "RTX",
    "HRS": "LHX", "JEC": "J", "DPS": "KDP", "PCLN": "BKNG", "KORS": "CPRI", "COH": "TPR",
    "LB": "BBWI", "WYN": "TNL", "WYND": "TNL", "CHK": "EXE", "ARNC": "HWM", "GPS": "GAP",
    "TMK": "GL", "ADS": "BFH", "HCP": "DOC", "PEAK": "DOC", "DWDP": "DD",
}

NEEDED_GAAP = set(sec.NET_INCOME_TAGS + sec.OCF_TAGS + ("Assets",) + sec.EQUITY_TAGS + sec.TOTAL_EQUITY_TAGS
                  + sec.BORROWING_TAGS + sec.LEASE_TAGS + sec.SHARE_COUNT_TAGS + sec.EBIT_TAGS + sec.CASH_TAGS
                  + sec.SHORT_INVESTMENT_TAGS + sec.BANK_TAGS)

# Past members Yahoo no longer prices, with a stored price history (ticker -> CIK, name; prices in the file).
MANUAL_PRICES_PATH = Path(__file__).resolve().parent / "data" / "manual_prices.json"
MANUAL_TRACE = {"SIVB": (719739, "SVB Financial Group")}
# Banks closed by regulators whose holding company the test covers: CIK -> failure (FDIC failed-bank list).
BANK_FAILURES = {719739: {"date": "2023-03-10", "name": "Silicon Valley Bank"}}
# The 15 item 1.03 filings since 2010 by the companies the test covered before banks, read by hand on 29
# December 2026: what each reports. The daily check's pass mark is that its text check gets the sale
# decision right for all 15 (own petitions and notices sell; the rest are flagged).
EXPECTED_1_03 = {
    (1326160, "2011-07-07"): "unrelated",     # Duke Energy: merger papers, no item 1.03 in the document
    (6201, "2011-11-29"): "own",              # AMR Corp: petition
    (732717, "2012-01-13"): "unrelated",      # AT&T: credit agreement, heading mislabelled 1.03
    (6201, "2013-10-23"): "plan",
    (1064728, "2016-04-13"): "own",           # Peabody Energy
    (1064728, "2017-03-20"): "plan",
    (1013871, "2017-06-14"): "subsidiary",    # NRG: GenOn
    (1013871, "2017-12-18"): "subsidiary",
    (1031296, "2018-04-05"): "subsidiary",    # FirstEnergy: FirstEnergy Solutions
    (1004980, "2019-01-14"): "notice",        # PG&E: 15-day notice that it will file
    (1004980, "2019-01-29"): "own",
    (1004980, "2020-06-24"): "plan",
    (895126, "2020-06-29"): "own",            # Chesapeake Energy
    (895126, "2021-01-19"): "plan",
    (1415404, "2026-08-03"): "subsidiary",    # EchoStar: Hughes Satellite Systems
}
TEXT_CAP = 200_000    # characters of a filing's text kept with the inputs
EVENTS_SINCE = dt.date(2010, 1, 1)   # filings read from here, so the text check meets all 15 filings above


# ----------------------------------------------------------------------------
# Dates
# ----------------------------------------------------------------------------
def review_dates(start_year: int, until: dt.date) -> List[dt.date]:
    out = []
    for y in range(start_year, until.year + 1):
        for m, d in config.REVIEW_DATES:
            day = dt.date(y, m, d)
            if day <= until:
                out.append(day)
    return out


def fridays(start: dt.date, end: dt.date) -> List[dt.date]:
    first = start + dt.timedelta(days=(4 - start.weekday()) % 7)
    return [first + dt.timedelta(weeks=i) for i in range(((end - first).days // 7) + 1)]


# ----------------------------------------------------------------------------
# Point-in-time fundamentals
# ----------------------------------------------------------------------------
def slim(company_facts: Dict[str, Any]) -> Dict[str, Any]:
    """Only the tags the screen reads, to keep memory and filtering cheap."""
    facts = company_facts.get("facts") or {}
    gaap = {k: v for k, v in (facts.get("us-gaap") or {}).items() if k in NEEDED_GAAP}
    dei = {k: v for k, v in (facts.get("dei") or {}).items() if k == "EntityCommonStockSharesOutstanding"}
    return {"facts": {"us-gaap": gaap, "dei": dei}}


def as_of(slim_facts: Dict[str, Any], day: dt.date) -> Dict[str, Any]:
    """The facts as they stood on `day`: only figures filed on or before it."""
    cut = day.isoformat()

    def section(sec_: Dict[str, Any]) -> Dict[str, Any]:
        return {tag: {"units": {u: [f for f in items if (f.get("filed") or "9999") <= cut]
                                for u, items in (body.get("units") or {}).items()}}
                for tag, body in sec_.items()}

    facts = slim_facts.get("facts") or {}
    return {"facts": {"us-gaap": section(facts.get("us-gaap") or {}), "dei": section(facts.get("dei") or {})}}


# ----------------------------------------------------------------------------
# Prices
# ----------------------------------------------------------------------------
def unsplit_closes(close: pd.DataFrame, splits: pd.DataFrame) -> pd.DataFrame:
    """Yahoo's closes are adjusted for later splits; undo that, so price x shares filed at the time
    gives the market value at the time. A split with ratio r on day d divides earlier closes by r."""
    splits = splits.reindex(index=close.index, columns=close.columns).fillna(0.0)
    ratio = splits.where(splits > 0, 1.0)
    incl = ratio.iloc[::-1].cumprod().iloc[::-1]      # product of ratios on or after each day
    after = incl / ratio                                # strictly after each day
    return close * after


class AsOf:
    """The price interface portfolio.update_values expects, cut off at one day."""

    def __init__(self, hp: HistPrices, day: dt.date):
        self.hp, self.day = hp, day

    def last_date(self, ticker: str) -> Optional[dt.date]:
        return self.hp.adj_at(ticker, self.day)[0]

    def last_adj(self, ticker: str) -> Optional[float]:
        return self.hp.adj_at(ticker, self.day)[1]

    def last_close(self, ticker: str) -> Optional[float]:
        return self.hp.raw_at(ticker, self.day)[1]

    def adj_on_or_before(self, ticker: str, day: dt.date) -> Optional[float]:
        return self.hp.adj_at(ticker, min(day, self.day))[1]


# ----------------------------------------------------------------------------
# Indian tax (after-tax shadow of a portfolio)
# ----------------------------------------------------------------------------
class TaxLedger:
    """Mirrors a portfolio's trades and tracks what an Indian resident would keep after tax.

    Gains and losses are measured in rupees (cost at the rupee rate on the purchase date, proceeds at
    the rate on the sale date). A sale pays its tax at once out of the proceeds: 31.2% on gains held 24
    months or less, 13% on longer ones. Losses are carried forward: short-term losses offset any gain,
    long-term losses only long-term gains. Dividends are taxed at 31.2% as they arrive and the rest is
    reinvested in the same holding (added to its cost; its holding period is not restarted)."""

    def __init__(self, size: int, fx: Callable[[dt.date], float], start: float = 100.0):
        self.size, self.fx = size, fx
        self.cash = float(start)
        self.pos: Dict[int, Dict[str, Any]] = {}
        self.st_loss = 0.0          # short-term losses carried forward, rupees
        self.lt_loss = 0.0          # long-term losses carried forward, rupees
        self.gains_tax_inr = 0.0
        self.div_tax_inr = 0.0
        self.done = 0               # actions already mirrored
        self._left, self._per = 0, 0.0

    def nav(self) -> float:
        return self.cash + sum(p["value"] for p in self.pos.values())

    def roll(self, hp: HistPrices, day: dt.date) -> None:
        for p in self.pos.values():
            if day <= p["day"]:
                continue
            a0, a1 = hp.adj_at(p["ticker"], p["day"])[1], hp.adj_at(p["ticker"], day)[1]
            if not a0 or not a1:
                continue
            dratio = hp.dfac_at(p["ticker"], day) / hp.dfac_at(p["ticker"], p["day"])
            gross = p["value"] * (a1 / a0) / dratio           # price move only
            dividend = gross * max(dratio - 1.0, 0.0)
            tax = dividend * DIV_RATE
            rate = self.fx(day)
            p["value"] = gross + dividend - tax
            p["cost_inr"] += (dividend - tax) * rate
            self.div_tax_inr += tax * rate
            p["day"] = day

    def _tax(self, gain_inr: float, long_term: bool) -> float:
        if gain_inr <= 0:
            if long_term:
                self.lt_loss -= gain_inr
            else:
                self.st_loss -= gain_inr
            return 0.0
        g = gain_inr
        if long_term:
            use = min(g, self.lt_loss)
            self.lt_loss -= use
            g -= use
        use = min(g, self.st_loss)
        self.st_loss -= use
        g -= use
        return g * (LT_RATE if long_term else ST_RATE)

    def _sell(self, cik: int, fraction: float, day: dt.date) -> None:
        p = self.pos.get(cik)
        if p is None:
            return
        fraction = min(max(fraction, 0.0), 1.0)
        value, cost = p["value"] * fraction, p["cost_inr"] * fraction
        rate = self.fx(day)
        tax_inr = self._tax(value * rate - cost, day >= portfolio.long_term_after(p["bought"]))
        self.gains_tax_inr += tax_inr
        self.cash += value - tax_inr / rate
        if fraction >= 1.0 - 1e-9:
            del self.pos[cik]
        else:
            p["value"] -= value
            p["cost_inr"] -= cost

    def mirror(self, actions: List[Dict[str, Any]]) -> None:
        """Apply the portfolio's new BUY / SELL / TRIM actions, in order."""
        for a in actions[self.done:]:
            kind = a.get("action")
            cik = int(a["cik"]) if a.get("cik") is not None else None
            day = dt.date.fromisoformat(a["date"])
            if kind == "SELL":
                if a.get("zero") and cik in self.pos:      # a failed bank with no price: nothing left
                    self.pos[cik]["value"] = 0.0
                self._sell(cik, 1.0, day)
            elif kind == "CIK" and a.get("old_cik") is not None and int(a["old_cik"]) in self.pos:
                self.pos[cik] = self.pos.pop(int(a["old_cik"]))     # same company, new SEC number
            elif kind == "TRIM":
                self._sell(cik, float(a.get("fraction") or 0.0), day)
            elif kind == "BUY":
                if self._left <= 0:
                    n = int(a.get("batch") or 1)
                    self._per = max(0.0, min(self.nav() / self.size, self.cash / n))
                    self._left = n
                self._left -= 1
                bought = dt.date.fromisoformat(a.get("bought_on") or a["date"])
                self.cash -= self._per
                self.pos[cik] = {"ticker": a["ticker"], "value": self._per, "bought": bought, "day": bought,
                                 "cost_inr": self._per * self.fx(bought)}
        self.done = len(actions)

    def liquidation_value(self, day: dt.date) -> float:
        """What would be left after selling everything on `day` and paying the tax."""
        twin = TaxLedger(self.size, self.fx)
        twin.cash, twin.st_loss, twin.lt_loss = self.cash, self.st_loss, self.lt_loss
        twin.pos = {k: dict(v) for k, v in self.pos.items()}
        for cik in list(twin.pos):
            twin._sell(cik, 1.0, day)
        return twin.cash


def fx_lookup(hp: HistPrices) -> Tuple[Callable[[dt.date], float], bool]:
    """Rupees per dollar on or before a day; (constant 1.0, False) if the series is missing."""
    if hp.first_date(FX_TICKER) is None:
        return (lambda d: 1.0), False

    def fx(day: dt.date) -> float:
        v = hp.raw_at(FX_TICKER, day)[1]
        return v if v else 1.0
    return fx, True


def index_after_tax(days: List[dt.date], hp: HistPrices, fx: Callable[[dt.date], float],
                    ticker: str = "SPY") -> Tuple[List[float], float]:
    """An index fund bought on days[0] and held: weekly values after dividend tax, and the value left
    after selling on the last day and paying tax on the gain."""
    led = TaxLedger(1, fx)
    start = hp.adj_at(ticker, days[0])[0] or days[0]
    led.mirror([{"action": "BUY", "cik": 0, "ticker": ticker, "date": days[0].isoformat(), "batch": 1,
                 "bought_on": start.isoformat()}])
    values = []
    for d in days:
        led.roll(hp, d)
        values.append(led.nav())
    return values, led.liquidation_value(days[-1])


# ----------------------------------------------------------------------------
# Simulation
# ----------------------------------------------------------------------------
def _recent(hp: HistPrices, ticker: str, day: dt.date, max_age_days: int = 10) -> Optional[float]:
    d, v = hp.raw_at(ticker, day)
    return v if d is not None and (day - d).days <= max_age_days else None


def review_inputs(day: dt.date, universe_on: Callable[[dt.date], pd.DataFrame], facts: Dict[int, Dict[str, Any]],
                  hp: HistPrices) -> Dict[str, Any]:
    """The unscored table for one review day (the same for every rule set) and what the log needs."""
    uni = universe_on(day)
    active = uni[~uni["sector"].isin(config.EXCLUDED_SECTORS)]
    banks = set(active.loc[active["sector"] == config.BANK_GROUP, "cik"].astype(int))

    def measure(c: int) -> Dict[str, Any]:
        if c not in facts:
            return {"missing": ["no SEC data"]}
        f = as_of(facts[c], day)
        return sec.bank_metrics(f, day) if c in banks else sec.company_metrics(f, day)
    metrics = {int(c): measure(int(c)) for c in active["cik"]}
    closes = {t: _recent(hp, t, day) for t in uni["ticker"]}
    return {"table": screen.build_table(uni, metrics, closes, Market(hp, day)), "uni": uni,
            "active": active, "closes": closes}


def trading_days(hp: HistPrices, start: dt.date, end: dt.date) -> List[dt.date]:
    a = hp._adj.get("SPY")
    if a is None:
        return []
    days = a[0].astype(object)
    return [d for d in days if start <= d <= end]


def _between(rows: List[Dict[str, Any]], dates: List[str], lo: str, hi: str) -> List[Dict[str, Any]]:
    """Rows (sorted by date, with their dates in `dates`) dated from lo to hi."""
    return rows[bisect.bisect_left(dates, lo):bisect.bisect_right(dates, hi)]


def simulate(reviews: List[dt.date], end: dt.date, universe_on: Callable[[dt.date], pd.DataFrame],
             facts: Dict[int, Dict[str, Any]], hp: HistPrices, rules: Optional[rules_mod.Rules] = None,
             fx: Optional[Callable[[dt.date], float]] = None,
             inputs_on: Optional[Callable[[dt.date], Dict[str, Any]]] = None,
             events: Optional[Dict[int, List[Dict[str, Any]]]] = None, daily: bool = False,
             members: Optional[Callable[[dt.date], set]] = None,
             failures: Optional[Dict[int, Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Run one rule set through history. universe_on(day) returns the members on that day with
    ticker, name, sector, cik (already traced to current tickers and CIKs). inputs_on(day) may supply
    cached review inputs so that several rule sets share them. events (CIK -> SEC filings, as
    sec.event_history gives them; item 1.03 rows with the "kind" read from their text) replays the check
    between reviews; None skips it. daily=True replays the daily check (portfolio.daily_check) on every
    trading day, with members(day) the CIKs in the S&P 500 on that day and failures the failed banks
    (CIK -> {date, name}); daily=False the weekly check used before 29 December 2026."""
    rules = rules or rules_mod.V1_1
    fx = fx or (lambda d: 1.0)
    inputs_on = inputs_on or (lambda d: review_inputs(d, universe_on, facts, hp))
    state = portfolio.new_state(reviews[0], rules)
    ledger = TaxLedger(rules.portfolio_size, fx)
    review_set = set(reviews)
    curve: List[Dict[str, Any]] = []
    log: List[Dict[str, Any]] = []
    ew_value, ew_base = 100.0, {}
    last_day = reviews[0]
    weeks = set(fridays(reviews[0], end))
    trading = set(trading_days(hp, reviews[0], max(weeks) if weeks else end)) if daily else set()
    days = sorted(review_set | weeks | trading)
    by_cik = {int(c): (rows, [f["date"] for f in rows]) for c, rows in (events or {}).items()}

    def ew_now(day: dt.date) -> float:
        if not ew_base:
            return ew_value
        ratios = [(hp.adj_at(t, day)[1] or base) / base for t, base in ew_base.items()]
        return ew_value * float(np.mean(ratios))

    for day in days:
        last_day = day
        iso = day.isoformat()
        px = AsOf(hp, day)
        portfolio.update_values(state, px)
        ledger.roll(hp, day)
        if daily:
            portfolio.book_pending(state, hp.adj_at("SPY", day)[0] or day)
            ledger.mirror(state["actions"])
        portfolio.scheduled_sells(state, day)
        ledger.mirror(state["actions"])
        if state["positions"] and (events is not None or daily) and (not daily or day in trading):
            got = {}
            for p in state["positions"]:
                rows, dates = by_cik.get(int(p["cik"]), ([], []))
                got[p["ticker"]] = _between(rows, dates, p["bought_on"], iso)
            if daily:
                present = (lambda p, m=members(day): int(p["cik"]) in m) if members is not None else None
                failed = {c: f for c, f in (failures or {}).items() if f["date"] <= iso}
                portfolio.daily_check(state, day, got, present, failed, sell_new=True)
            else:
                portfolio.apply_events(state, got, day)
            ledger.mirror(state["actions"])
        if day in review_set:
            got = inputs_on(day)
            uni, active, closes = got["uni"], got["active"], got["closes"]
            table = screen.score(got["table"], rules)
            price_date = hp.adj_at("SPY", day)[0] or day
            nav_before = portfolio.nav(state)
            before = {int(p["cik"]): float(p["value"]) for p in state["positions"]}
            summary = portfolio.review(state, table, price_date, day, rules)
            ledger.mirror(state["actions"])
            after = {int(p["cik"]): float(p["value"]) for p in state["positions"]}
            sold_value = sum(v - after.get(c, 0.0) for c, v in before.items() if v > after.get(c, 0.0) + 1e-12)
            ew_value = ew_now(day)
            scored = table[table["scored"]]
            ew_base = {r.ticker: hp.adj_at(r.ticker, day)[1] for r in scored.itertuples(index=False)
                       if hp.adj_at(r.ticker, day)[1]}
            log.append({
                "date": day.isoformat(), "members": int(uni.attrs.get("members", len(uni))),
                "traced": int(len(uni)), "priced": int(sum(v is not None for v in closes.values())),
                "active": int(len(active)), "scored": summary["scored"], "passed": summary["passed"],
                "buys": summary["buys"], "sells": summary["sells"], "tax_holds": summary["tax_holds"],
                "trims": summary.get("trims", 0), "watch": summary.get("watch", 0),
                "holdings": [p["ticker"] for p in state["positions"]],
                "sectors": dict(sorted(Counter(p["sector"] for p in state["positions"]).items())),
                "with_momentum": int(scored["mom"].notna().sum()) if "mom" in scored else None,
                "with_share_growth": int(scored["share_growth"].notna().sum()) if "share_growth" in scored else None,
                "with_ebit": int(scored["ebit_ev"].notna().sum()) if "ebit_ev" in scored else None,
                "banks_scored": int((scored["sector"] == config.BANK_GROUP).sum()),
                "banks_bought": [p["ticker"] for p in state["positions"] if p["sector"] == config.BANK_GROUP],
                "cash_share": round(state["cash"] / nav_before, 4) if nav_before else None,
                "turnover": round(sold_value / nav_before, 4) if nav_before else None,
            })
            logger.info("Rules %s, %s: %d members, %d traced, %d scored, %d passed; %d buys, %d sells, %d trims",
                        rules.name, day, log[-1]["members"], len(uni), summary["scored"], summary["passed"],
                        summary["buys"], summary["sells"], log[-1]["trims"])
        if state["inception_date"] and (day in weeks or day in review_set):
            curve.append({"date": day.isoformat(), "model": round(portfolio.nav(state), 4),
                          "after_tax": round(ledger.nav(), 4),
                          "EW": round(ew_now(day), 4), "cash": round(float(state["cash"]), 4),
                          "n": len(state["positions"])})
    return {"curve": curve, "reviews": log, "closed": state["closed"], "positions": state["positions"],
            "trims": state.get("trims", []), "alerts": state["alerts"],
            "tax": {"gains_tax_inr": ledger.gains_tax_inr, "dividend_tax_inr": ledger.div_tax_inr,
                    "liquidation_value": ledger.liquidation_value(last_day), "last_day": last_day.isoformat()}}


def add_benchmarks(curve: List[Dict[str, Any]], hp: HistPrices) -> None:
    """SPY from the start at 100; QUAL from its first price, starting at the model's value then."""
    if not curve:
        return
    d0 = dt.date.fromisoformat(curve[0]["date"])
    spy0 = hp.adj_at("SPY", d0)[1]
    q_start = None
    for pt in curve:
        day = dt.date.fromisoformat(pt["date"])
        spy = hp.adj_at("SPY", day)[1]
        pt["SPY"] = round(100.0 * spy / spy0, 4) if spy and spy0 else None
        qd, q = hp.adj_at("QUAL", day)
        if q is None or qd is None or (day - qd).days > 10:
            pt["QUAL"] = None
            continue
        if q_start is None:
            q_start = (q, pt["model"])
        pt["QUAL"] = round(q_start[1] * q / q_start[0], 4)


# ----------------------------------------------------------------------------
# Statistics
# ----------------------------------------------------------------------------
def _weekly(curve: List[Dict[str, Any]], key: str) -> pd.Series:
    s = pd.Series({pd.Timestamp(p["date"]): p.get(key) for p in curve}, dtype=float).dropna()
    return s[s.index.weekday == 4]


def stats(curve: List[Dict[str, Any]], key: str, rf: Optional[pd.Series] = None,
          bench: str = "SPY") -> Dict[str, Any]:
    v = _weekly(curve, key)
    if len(v) < 10:
        return {}
    r = v.pct_change().dropna()
    years = (v.index[-1] - v.index[0]).days / 365.25
    rf_w = (rf.reindex(r.index, method="ffill").fillna(0.0) / 100.0 / 52.0) if rf is not None else 0.0 * r
    ex = r - rf_w
    out = {
        "start": v.index[0].date().isoformat(), "end": v.index[-1].date().isoformat(),
        "total_return": float(v.iloc[-1] / v.iloc[0] - 1),
        "cagr": float((v.iloc[-1] / v.iloc[0]) ** (1 / years) - 1) if years > 0 else None,
        "volatility": float(r.std() * math.sqrt(52)),
        "sharpe": float(ex.mean() / ex.std() * math.sqrt(52)) if ex.std() > 0 else None,
        "max_drawdown": float((v / v.cummax() - 1).min()),
    }
    if key != bench:
        b = _weekly(curve, bench).reindex(v.index)
        br = b.pct_change().reindex(r.index)
        ok = br.notna()
        if ok.sum() > 20:
            y, x = ex[ok].values, (br[ok] - rf_w[ok]).values
            X = np.column_stack([np.ones_like(x), x])
            coef, *_ = np.linalg.lstsq(X, y, rcond=None)
            resid = y - X @ coef
            n, k = X.shape
            s2 = resid @ resid / (n - k)
            se = np.sqrt(np.diag(s2 * np.linalg.inv(X.T @ X)))
            active = r[ok] - br[ok]
            out.update({
                "vs": bench, "beta": float(coef[1]), "alpha_annual": float(coef[0] * 52),
                "alpha_t": float(coef[0] / se[0]) if se[0] > 0 else None,
                "tracking_error": float(active.std() * math.sqrt(52)),
                "information_ratio": float(active.mean() / active.std() * math.sqrt(52)) if active.std() > 0 else None,
            })
    return out


def calendar_years(curve: List[Dict[str, Any]], keys: Iterable[str]) -> List[Dict[str, Any]]:
    frame = pd.DataFrame([{**{"date": pd.Timestamp(p["date"])}, **{k: p.get(k) for k in keys}} for p in curve])
    frame = frame.set_index("date").astype(float)
    rows = []
    prev = frame.iloc[0]
    for year, grp in frame.groupby(frame.index.year):
        last = grp.iloc[-1]
        row = {"year": int(year), "partial": bool(year == frame.index[0].year or year == frame.index[-1].year)}
        for k in keys:
            row[k] = None if pd.isna(last[k]) or pd.isna(prev[k]) else float(last[k] / prev[k] - 1)
        rows.append(row)
        prev = last.where(last.notna(), prev)
    return rows


# ----------------------------------------------------------------------------
# Data loading (network)
# ----------------------------------------------------------------------------
def later_ticker_map(changes_csv: str) -> Callable[[str, dt.date], str]:
    """From the rebuilt list's change log: (ticker, day) -> the ticker the same company traded under last,
    following each ticker change (reason "rename") that took effect after `day`."""
    ch = pd.read_csv(io.StringIO(changes_csv), dtype=str)
    ren = ch[(ch["reason"].str.strip() == "rename") & (ch["action"].str.strip() == "remove")]
    nxt: Dict[str, List[Tuple[dt.date, str]]] = {}
    for r in ren.itertuples(index=False):
        d = pd.to_datetime(r.date, errors="coerce")
        new = str(r.related or "").strip().upper()
        if pd.isna(d) or not new or new == "NAN":
            continue
        nxt.setdefault(str(r.ticker).strip().upper(), []).append((d.date(), new))
    for steps in nxt.values():
        steps.sort()

    def later(ticker: str, day: dt.date) -> str:
        for _ in range(50):                       # a chain of renames, never a loop
            step = next(((d, n) for d, n in nxt.get(ticker, ()) if d > day), None)
            if step is None:
                break
            day, ticker = step
        return ticker
    return later


def parse_history(text: str, later: Optional[Callable[[str, dt.date], str]] = None) -> pd.DataFrame:
    """Rows of (date, sorted tickers as Yahoo spells them), oldest first, from a date,tickers file."""
    raw = pd.read_csv(io.StringIO(text))
    rows = []
    for d, s in zip(pd.to_datetime(raw.iloc[:, 0], errors="coerce"), raw.iloc[:, 1].astype(str)):
        if pd.isna(d):
            continue
        day = d.date()
        names = [t.strip().upper() for t in s.split(",") if t.strip()]
        if later is not None:
            names = [later(t, day) for t in names]
        rows.append((day, sorted({t.replace(".", "-") for t in names})))
    return pd.DataFrame(rows, columns=["date", "tickers"]).sort_values("date").reset_index(drop=True)


def load_history(session: requests.Session) -> Tuple[pd.DataFrame, str]:
    """Rows of (date, tickers in the S&P 500 on that date), oldest first, each company under its later
    ticker, and which list they came from (a key of HISTORY_SOURCES): the rebuilt list, or the list as it
    was before the rebuild if the rebuilt files cannot be read."""
    def get(url: str, min_size: int) -> Optional[str]:
        try:
            r = session.get(url, timeout=120)
        except requests.RequestException:
            return None
        return r.text if r.status_code == 200 and len(r.content) > min_size else None

    text, log = get(HISTORY_URL, 100_000), get(RENAMES_URL, 10_000)
    if text and log:
        return parse_history(text, later_ticker_map(log)), "rebuilt"
    old = get(OLD_HISTORY_URL, 100_000)
    if old:
        logger.warning("The rebuilt S&P 500 membership list could not be read; using the list as it was "
                       "on 7 September 2026, before its rebuild.")
        return parse_history(old), "pinned"
    raise RuntimeError("The historical S&P 500 membership file could not be downloaded.")


def members_on(history: pd.DataFrame, day: dt.date) -> Optional[List[str]]:
    """Members on `day`; None outside the history (the caller then uses the current list)."""
    rows = history[history["date"] <= day]
    if rows.empty or (day - history["date"].iat[-1]).days > 45:
        return None
    return list(rows["tickers"].iat[-1])


def sic_sector(sic: Optional[int]) -> str:
    """Rough GICS sector from an SEC SIC code (only for companies no longer in the index)."""
    if sic is None:
        return "Unknown"
    s = int(sic)
    if 1300 <= s <= 1399 or 2900 <= s <= 2999:
        return "Energy"
    if (1000 <= s <= 1499 or 2400 <= s <= 2499 or 2600 <= s <= 2699 or 2800 <= s <= 2829
            or 2850 <= s <= 2899 or 3000 <= s <= 3099 or 3200 <= s <= 3399):
        return "Materials"
    if 2830 <= s <= 2836 or 3841 <= s <= 3851 or 5122 == s or 8000 <= s <= 8099:
        return "Health Care"
    if 2000 <= s <= 2199 or 2840 <= s <= 2844 or s in (5140, 5141, 5149, 5180, 5411, 5412, 5331, 5399, 5912):
        return "Consumer Staples"
    if 3570 <= s <= 3579 or 3600 <= s <= 3699 or 3820 <= s <= 3829 or 3860 <= s <= 3869 or 7370 <= s <= 7379:
        return "Information Technology"
    if 2700 <= s <= 2799 or 4800 <= s <= 4899 or 7810 <= s <= 7829 or s == 7311:
        return "Communication Services"
    if 4900 <= s <= 4949 or 4960 <= s <= 4999:
        return "Utilities"
    if 6500 <= s <= 6599 or s == 6798:
        return "Real Estate"
    if 6000 <= s <= 6799:
        return "Financials"
    if (2200 <= s <= 2399 or 2500 <= s <= 2599 or 3100 <= s <= 3199 or 3630 <= s <= 3639
            or 3711 <= s <= 3716 or 3900 <= s <= 3999 or 5200 <= s <= 5999 or 7000 <= s <= 7099
            or 7200 <= s <= 7299 or 7500 <= s <= 7599 or 7900 <= s <= 7999):
        return "Consumer Discretionary"
    return "Industrials"


def fetch_prices(tickers: List[str], start: dt.date) -> Tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Close, adjusted close and split ratios for each ticker, in batches, with one retry."""
    import yfinance as yf

    def grab(batch: List[str]):
        data = yf.download(batch, start=start.isoformat(), auto_adjust=False, actions=True, progress=False,
                           threads=True, group_by="column", multi_level_index=True)
        out = {}
        for name in ("Close", "Adj Close", "Stock Splits"):
            if data is None or data.empty or name not in data.columns.get_level_values(0):
                out[name] = pd.DataFrame(columns=batch, dtype=float)
            else:
                out[name] = data[name].reindex(columns=batch).astype(float)
        return out

    parts: Dict[str, List[pd.DataFrame]] = {"Close": [], "Adj Close": [], "Stock Splits": []}
    todo = sorted(set(tickers))
    for attempt in range(2):
        missing = []
        for i in range(0, len(todo), 80):
            batch = todo[i:i + 80]
            got = grab(batch)
            for k in parts:
                parts[k].append(got[k])
            missing += [t for t in batch if got["Adj Close"][t].dropna().empty]
        if not missing or attempt:
            break
        logger.info("Retrying %d tickers without prices", len(missing))
        todo = missing
    merged = {}
    for k, frames in parts.items():
        df = pd.concat(frames, axis=1)
        df = df.T.groupby(level=0).max().T if df.columns.duplicated().any() else df
        df.index = pd.to_datetime(df.index)
        if getattr(df.index, "tz", None) is not None:
            df.index = df.index.tz_localize(None)
        merged[k] = df.sort_index()
    return merged["Close"], merged["Adj Close"], merged["Stock Splits"]


def download_companyfacts(client: sec.SecClient, path: Path, attempts: int = 3) -> zipfile.ZipFile:
    """SEC's bulk file of every company's facts (about 1.4 GB), with retries: a broken connection is common."""
    if not path.exists():
        tmp = path.with_suffix(".part")
        for attempt in range(1, attempts + 1):
            logger.info("Downloading SEC companyfacts bulk file (attempt %d)", attempt)
            try:
                with client.session.get(COMPANYFACTS_ZIP_URL, stream=True, timeout=900) as r:
                    r.raise_for_status()
                    with open(tmp, "wb") as f:
                        for chunk in r.iter_content(1 << 20):
                            f.write(chunk)
                tmp.replace(path)
                break
            except requests.RequestException as e:
                logger.warning("SEC companyfacts download failed: %r", e)
                if attempt == attempts:
                    raise
                time.sleep(30 * attempt)
    return zipfile.ZipFile(path)


# ----------------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------------
def _trace(ticker: str, by_ticker: Dict[str, Any], secmap: Dict[str, Tuple[int, str]]
           ) -> Optional[Tuple[str, int, str]]:
    for cand in (ticker, RENAMES.get(ticker)):
        if not cand:
            continue
        if cand in by_ticker:
            r = by_ticker[cand]
            return cand, int(r.cik), r.name
        if cand in secmap:
            return cand, secmap[cand][0], secmap[cand][1].title()
    if ticker in MANUAL_TRACE:
        return ticker, MANUAL_TRACE[ticker][0], MANUAL_TRACE[ticker][1]
    return None


def manual_prices(index: pd.DatetimeIndex, path: Path = MANUAL_PRICES_PATH) -> Dict[str, pd.Series]:
    """Daily closes for the tickers in the stored file, on the trading days of `index`: each month-end
    close on the month's last trading day, the daily points as given, carried forward to `until`."""
    try:
        blob = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    out = {}
    days = pd.DatetimeIndex(index).sort_values()
    for ticker, spec in blob.items():
        if ticker.startswith("_"):
            continue
        points = {}
        for month, v in (spec.get("monthly") or {}).items():
            in_month = days[(days.year == int(month[:4])) & (days.month == int(month[5:7]))]
            if len(in_month):
                points[in_month[-1]] = float(v)
        for d, v in (spec.get("daily") or {}).items():
            points[pd.Timestamp(d)] = float(v)
        if not points:
            continue
        s = pd.Series(points).sort_index()
        span = days[(days >= s.index[0]) & (days <= pd.Timestamp(spec.get("until") or s.index[-1]))]
        out[ticker] = s.reindex(span.union(s.index)).ffill().reindex(span)
    return out


def overlay_manual(close: pd.DataFrame, adj: pd.DataFrame, splits: pd.DataFrame
                   ) -> Tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame]:
    """Adds the stored price histories for tickers Yahoo has no prices for."""
    ref = adj["SPY"].dropna().index if "SPY" in adj else adj.index
    add = {t: s_ for t, s_ in manual_prices(ref).items() if t not in adj or adj[t].dropna().empty}
    if not add:
        return close, adj, splits
    idx = close.index.union(adj.index).union(next(iter(add.values())).index)
    extra = pd.DataFrame(add).reindex(idx)
    close = pd.concat([close.drop(columns=list(add), errors="ignore").reindex(idx), extra], axis=1)
    adj = pd.concat([adj.drop(columns=list(add), errors="ignore").reindex(idx), extra], axis=1)
    splits = pd.concat([splits.drop(columns=list(add), errors="ignore").reindex(idx),
                        pd.DataFrame(0.0, index=idx, columns=list(add))], axis=1)
    return close, adj, splits


def gather(today: dt.date, dates: Iterable[dt.date], price_start: dt.date, extra_tickers: Iterable[str] = (),
           factors: bool = False) -> Dict[str, Any]:
    """Everything the historical test reads from the network: the S&P 500 lists, SEC tickers, sectors and
    company facts for every company that was a member on one of `dates`, and prices from `price_start`."""
    dates = sorted(dates)
    session = requests.Session()
    client = sec.SecClient()
    current = universe.load_sp500(session)
    by_ticker = {r.ticker: r for r in current.itertuples(index=False)}
    history, history_source = load_history(session)
    secmap = {str(v["ticker"]).upper().replace(".", "-"): (int(v["cik_str"]), str(v["title"]))
              for v in (client.get_json(SEC_TICKERS_URL) or {}).values()}
    logger.info("Membership history %s to %s; SEC ticker list %d", history["date"].iat[0],
                history["date"].iat[-1], len(secmap))
    all_tickers = set(current["ticker"])
    for day in dates:
        all_tickers |= set(members_on(history, day) or [])
    traced = {t: _trace(t, by_ticker, secmap) for t in sorted(all_tickers)}
    sectors = {int(r.cik): r.sector for r in current.itertuples(index=False)}
    banks = {int(r.cik) for r in current.itertuples(index=False)
             if str(getattr(r, "sub_industry", "")) in config.BANK_SUB_INDUSTRIES}
    subs_seen: Dict[int, Dict[str, Any]] = {}
    for t, hit in traced.items():
        if hit and hit[1] not in sectors:
            try:
                subs = client.submissions(hit[1]) or {}
            except sec.FetchError:
                subs = {}
            if subs:
                subs_seen[hit[1]] = subs
            sic = pd.to_numeric(subs.get("sic"), errors="coerce")
            sectors[hit[1]] = sic_sector(None if pd.isna(sic) else int(sic))
            if not pd.isna(sic) and int(sic) in config.BANK_SICS:
                banks.add(hit[1])
    logger.info("Tickers: %d seen, %d traced to a CIK; %d banks", len(traced),
                sum(v is not None for v in traced.values()), len(banks))

    ciks = sorted({hit[1] for hit in traced.values()
                   if hit and (sectors.get(hit[1]) not in config.EXCLUDED_SECTORS or hit[1] in banks)})
    zpath = Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "companyfacts.zip"
    facts: Dict[int, Dict[str, Any]] = {}
    with download_companyfacts(client, zpath) as zf:
        names = set(zf.namelist())
        for cik in ciks:
            name = f"CIK{cik:010d}.json"
            if name in names:
                facts[cik] = slim(json.loads(zf.read(name)))
    logger.info("SEC facts for %d of %d companies", len(facts), len(ciks))

    events: Dict[int, List[Dict[str, Any]]] = {}
    unread: List[int] = []
    since = min(dates[0], EVENTS_SINCE) if dates else EVENTS_SINCE

    def history_of(cik: int):
        try:
            subs = subs_seen.get(cik) or client.submissions(cik) or {}
            rows = sec.event_history(client, cik, since, submissions=subs)
            names_ = sec.registrant_names(subs)
            for r in rows:
                if "1.03" in r["items"]:
                    r["names"] = names_
                    try:
                        text = sec.filing_text(client, r.get("doc_url"))
                    except sec.FetchError as e:
                        logger.warning("Text of %s not read: %s", r.get("doc_url"), e)
                        text = None
                    r["text"] = text[:TEXT_CAP] if text else None
            return cik, rows, None
        except sec.FetchError as e:
            return cik, None, e

    with ThreadPoolExecutor(max_workers=4) as pool:      # SecClient keeps the shared rate limit
        for cik, rows, err in pool.map(history_of, ciks):
            if err is not None:
                unread.append(cik)
                logger.warning("8-K history not read for CIK %s: %s", cik, err)
            else:
                events[cik] = rows
    sells = sum(any(i in config.SELL_EVENT_ITEMS for i in f["items"]) for fs in events.values() for f in fs)
    texts = sum(bool(f.get("text")) for fs in events.values() for f in fs if "1.03" in f["items"])
    logger.info("8-K history for %d of %d companies; %d bankruptcy or restatement filings since %s; %d item "
                "1.03 texts read", len(events), len(ciks), sells, since, texts)

    yahoo = sorted({hit[0] for hit in traced.values() if hit and hit[0] not in MANUAL_TRACE}
                   | set(BENCHMARKS) | {RF_TICKER, FX_TICKER} | set(extra_tickers))
    close, adj, splits = fetch_prices(yahoo, price_start)
    data = {"today": today, "current": current, "history": history, "secmap": secmap, "sectors": sectors,
            "banks": sorted(banks), "facts": facts, "close": close, "adj": adj, "splits": splits, "factors": {},
            "history_source": history_source,
            "events": events, "events_meta": {"since": since.isoformat(), "companies": len(ciks),
                                              "read": len(events), "unread": unread}}
    if factors:
        for name, url in FACTOR_URLS.items():
            try:
                r = session.get(url, timeout=120)
                if r.status_code == 200:
                    data["factors"][name] = r.content
            except requests.RequestException as e:
                logger.warning("Factor file %s not downloaded: %r", name, e)
    return data


def save_inputs(data: Dict[str, Any], folder: Path) -> None:
    """Writes gather()'s result so the test can be rerun without the network (load_inputs)."""
    folder.mkdir(parents=True, exist_ok=True)
    meta = {"today": data["today"].isoformat(), "current": data["current"].to_dict(orient="records"),
            "history": [{"date": d.isoformat(), "tickers": list(t)}
                        for d, t in zip(data["history"]["date"], data["history"]["tickers"])],
            "secmap": {k: list(v) for k, v in data["secmap"].items()},
            "history_source": data.get("history_source", "pinned"),
            "sectors": {str(k): v for k, v in data["sectors"].items()},
            "banks": sorted(int(c) for c in data.get("banks") or [])}
    with gzip.open(folder / "meta.json.gz", "wt", encoding="utf-8") as f:
        json.dump(meta, f)
    with gzip.open(folder / "facts.json.gz", "wt", encoding="utf-8") as f:
        json.dump({str(k): v for k, v in data["facts"].items()}, f)
    for name in ("close", "adj", "splits"):
        data[name].to_csv(folder / f"{name}.csv.gz", compression={"method": "gzip", "mtime": 0})
    if data.get("events") is not None:
        with gzip.open(folder / "events.json.gz", "wt", encoding="utf-8") as f:
            json.dump({"meta": data.get("events_meta") or {},
                       "events": {str(k): v for k, v in data["events"].items()}}, f)
    for name, blob in data["factors"].items():
        (folder / name).write_bytes(blob)


def load_inputs(folder: Path) -> Dict[str, Any]:
    with gzip.open(folder / "meta.json.gz", "rt", encoding="utf-8") as f:
        meta = json.load(f)
    with gzip.open(folder / "facts.json.gz", "rt", encoding="utf-8") as f:
        facts = {int(k): v for k, v in json.load(f).items()}
    frames = {}
    for name in ("close", "adj", "splits"):
        df = pd.read_csv(folder / f"{name}.csv.gz", index_col=0)
        df.index = pd.to_datetime(df.index)
        frames[name] = df.astype(float)
    history = pd.DataFrame({"date": [dt.date.fromisoformat(r["date"]) for r in meta["history"]],
                            "tickers": [r["tickers"] for r in meta["history"]]})
    events, events_meta = None, None      # inputs exported before 26 December 2026 have no 8-K history
    if (folder / "events.json.gz").exists():
        with gzip.open(folder / "events.json.gz", "rt", encoding="utf-8") as f:
            blob = json.load(f)
        events = {int(k): v for k, v in blob["events"].items()}
        events_meta = blob.get("meta") or {}
    return {"today": dt.date.fromisoformat(meta["today"]), "current": pd.DataFrame(meta["current"]),
            "events": events, "events_meta": events_meta,
            "history_source": meta.get("history_source", "pinned"),   # exports before 26 December 2026
            "history": history, "secmap": {k: (int(v[0]), str(v[1])) for k, v in meta["secmap"].items()},
            "sectors": {int(k): v for k, v in meta["sectors"].items()}, "facts": facts,
            "banks": [int(c) for c in meta.get("banks") or []],      # exports before 29 December 2026: none
            "factors": {p.name: p.read_bytes() for p in folder.glob("*.zip")}, **frames}


def run(today: dt.date) -> Dict[str, Any]:
    reviews = review_dates(START_YEAR, today - dt.timedelta(days=1))
    return evaluate(gather(today, reviews, dt.date(START_YEAR - 1, 1, 1)), today)


def classify_events(events: Optional[Dict[int, List[Dict[str, Any]]]], banks: Iterable[int]
                    ) -> List[Dict[str, Any]]:
    """Reads each item 1.03 filing's text (sec.bankruptcy_kind) and stores its kind on the row; returns the
    report of every such filing, with the kind expected for the 15 read by hand (EXPECTED_1_03)."""
    report = []
    banks = set(int(c) for c in banks)
    for cik, rows in (events or {}).items():
        for f in rows:
            if "1.03" not in f["items"]:
                continue
            kind, why = sec.bankruptcy_kind(f.get("text"), f.get("names") or [], bank=int(cik) in banks)
            f["kind"] = kind
            expected = EXPECTED_1_03.get((int(cik), f["date"]))
            report.append({"cik": int(cik), "date": f["date"], "name": (f.get("names") or [""])[0],
                           "kind": kind, "sells": kind in config.BANKRUPTCY_SELL_KINDS, "expected": expected,
                           "decision_right": None if expected is None else
                           (kind in config.BANKRUPTCY_SELL_KINDS) == (expected in config.BANKRUPTCY_SELL_KINDS),
                           "kind_right": None if expected is None else kind == expected,
                           "sentence": why[:300], "url": f.get("url")})
    return sorted(report, key=lambda r: (r["date"], r["cik"]))


def daily_sales(res: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Sales made between reviews: 8-K items, leaving the S&P 500, a late annual report, a failed bank."""
    keys = ("8-K item", "left the S&P 500 (not in the list", "annual report still not filed", "its bank,")
    return [{k: c.get(k) for k in ("ticker", "name", "bought_on", "sold_on", "return", "reason")}
            for c in res["closed"] if str(c.get("reason", "")).startswith(keys)]


def evaluate(data: Dict[str, Any], today: dt.date) -> Dict[str, Any]:
    """The historical test of every rule set on gathered (or loaded) inputs; no network."""
    current, history, secmap, sectors, facts = (data["current"], data["history"], data["secmap"],
                                                data["sectors"], data["facts"])
    by_ticker = {r.ticker: r for r in current.itertuples(index=False)}
    banks = set(int(c) for c in data.get("banks") or [])
    banks |= {int(r.cik) for r in current.itertuples(index=False)
              if str(getattr(r, "sub_industry", "")) in config.BANK_SUB_INDUSTRIES}
    banks |= {c for c, _ in MANUAL_TRACE.values()}

    def trace(ticker: str) -> Optional[Tuple[str, int, str]]:
        return _trace(ticker, by_ticker, secmap)

    reviews = review_dates(START_YEAR, today - dt.timedelta(days=1))
    all_tickers = set(current["ticker"])
    for day in reviews:
        all_tickers |= set(members_on(history, day) or [])
    traced = {t: trace(t) for t in sorted(all_tickers)}

    def sector_of(cik: int) -> str:
        if cik in banks:
            return config.BANK_GROUP
        return sectors.get(cik, "Unknown")

    def universe_on(day: dt.date) -> pd.DataFrame:
        names = members_on(history, day)
        names = list(current["ticker"]) if names is None else names
        rows, seen = [], set()
        for t in names:
            hit = traced.get(t) or trace(t)
            if not hit or hit[1] in seen or sector_of(hit[1]) == "Unknown":
                continue
            seen.add(hit[1])
            rows.append({"ticker": hit[0], "name": hit[2], "sector": sector_of(hit[1]),
                         "sub_industry": "", "cik": hit[1], "source": "history"})
        df = pd.DataFrame(rows)
        df.attrs["members"] = len(names)
        return df

    hist_dates = list(history["date"])
    member_sets: Dict[Any, set] = {}

    def members(day: dt.date) -> set:
        """CIKs in the S&P 500 on `day` (the current list after the history ends), as universe_on traces them."""
        i = bisect.bisect_right(hist_dates, day) - 1
        key = "current" if i < 0 or (day - hist_dates[-1]).days > 45 else i
        if key not in member_sets:
            names = list(current["ticker"]) if key == "current" else history["tickers"].iat[i]
            member_sets[key] = {hit[1] for hit in ((traced.get(t) or trace(t)) for t in names) if hit}
        return member_sets[key]

    close, adj, splits = overlay_manual(data["close"], data["adj"], data["splits"])
    yahoo = sorted({hit[0] for hit in traced.values() if hit} | set(BENCHMARKS) | {RF_TICKER, FX_TICKER})
    raw = unsplit_closes(close, splits)
    hp = HistPrices(adj, raw, close, splits)
    priced = sum(hp.first_date(t) is not None for t in yahoo)
    logger.info("Prices for %d of %d tickers", priced, len(yahoo))
    end = hp.adj_at("SPY", today)[0]
    fx, fx_ok = fx_lookup(hp)
    logger.info("Rupee rates: %s", "found" if fx_ok else "missing, so tax is worked out in dollars")
    rf = close.get(RF_TICKER)
    rf = rf.dropna() if rf is not None and not rf.dropna().empty else None

    cache: Dict[dt.date, Dict[str, Any]] = {}

    def inputs_on(day: dt.date) -> Dict[str, Any]:
        if day not in cache:
            cache[day] = review_inputs(day, universe_on, facts, hp)
        return cache[day]

    events = data.get("events")
    filings_1_03 = classify_events(events, banks)
    failures = {c: f for c, f in BANK_FAILURES.items()}
    results: Dict[str, Dict[str, Any]] = {}
    weekly: Dict[str, Dict[str, Any]] = {}
    for rules in (rules_mod.V1_1, rules_mod.V2_0, rules_mod.V2_1, rules_mod.V2_2):
        res = simulate(reviews, end, universe_on, facts, hp, rules, fx, inputs_on, events, daily=True,
                       members=members, failures=failures)
        add_benchmarks(res["curve"], hp)
        results[rules.name] = res
        if not rules.banks:            # the weekly check used before 29 December 2026, for comparison
            old = simulate(reviews, end, universe_on, facts, hp, rules, fx, inputs_on, events, daily=False)
            add_benchmarks(old["curve"], hp)
            weekly[rules.name] = old
    days = [dt.date.fromisoformat(p["date"]) for p in results["1.1"]["curve"]]
    spy_values, spy_liquidation = index_after_tax(days, hp, fx)
    spy_at = {d.isoformat(): round(v, 4) for d, v in zip(days, spy_values)}
    for res in list(results.values()) + list(weekly.values()):
        for p in res["curve"]:
            p["SPY_after_tax"] = spy_at.get(p["date"])
    start_day, end_day = days[0], days[-1]
    held = []          # every priced member at the first review, equal-weighted and never sold: no stock picking
    for t in universe_on(reviews[0])["ticker"]:
        d0, a0 = hp.adj_at(t, reviews[0])
        a1 = hp.adj_at(t, end_day)[1]
        if d0 is not None and (reviews[0] - d0).days <= 10 and a0 and a1:
            held.append(a1 / a0)
    hold_years = (end_day - reviews[0]).days / 365.25
    ew_hold = {"cagr": float(np.mean(held)) ** (1 / hold_years) - 1 if held and hold_years > 0 else None,
               "companies": len(held)}

    def after_tax(liquidation: float) -> Dict[str, Any]:
        years = (end_day - start_day).days / 365.25
        return {"liquidation_value": liquidation,
                "cagr_usd": (liquidation / 100.0) ** (1 / years) - 1,
                "cagr_inr": (liquidation * fx(end_day) / (100.0 * fx(start_day))) ** (1 / years) - 1}

    def summary(res: Dict[str, Any], rules: rules_mod.Rules) -> Dict[str, Any]:
        curve, log = res["curve"], res["reviews"]
        keys = ("model", "EW", "SPY", "QUAL")
        metrics = {k: stats(curve, k, rf) for k in keys}
        qual_window = [p for p in curve if p.get("QUAL") is not None]
        metrics["model_vs_QUAL"] = stats(qual_window, "model", rf, bench="QUAL")
        metrics["model_vs_EW"] = stats(curve, "model", rf, bench="EW")
        metrics["after_tax"] = stats(curve, "after_tax", rf)
        coverage = {
            "members_avg": float(np.mean([r["members"] for r in log])),
            "traced_avg": float(np.mean([r["traced"] for r in log])),
            "scored_avg": float(np.mean([r["scored"] for r in log])),
            "active_avg": float(np.mean([r["active"] for r in log])),
            "banks_scored_avg": float(np.mean([r.get("banks_scored", 0) for r in log])),
        }
        holding_days = [c["held_days"] for c in res["closed"]]
        turnover = [r["turnover"] for r in log[1:] if r["turnover"] is not None]
        coverage["turnover_per_review_avg"] = float(np.mean(turnover)) if turnover else None
        years = (end_day - start_day).days / 365.25
        trades = {"closed": len(res["closed"]), "trims": len(res["trims"]), "event_sales": daily_sales(res),
                  "median_holding_days": float(np.median(holding_days)) if holding_days else None,
                  "long_term_share": float(np.mean([c["long_term"] for c in res["closed"]]))
                  if res["closed"] else None,
                  "sold_per_year": float(sum(turnover) / years) if turnover and years > 0 else None}
        if rules.banks:
            trades["bank_holdings"] = [{k: c.get(k) for k in ("ticker", "bought_on", "sold_on", "return", "reason")}
                                       for c in res["closed"] if c.get("sector") == config.BANK_GROUP] + \
                [{"ticker": p["ticker"], "bought_on": p["bought_on"], "sold_on": None,
                  "return": round(float(p["growth"]) - 1, 6), "reason": "still held"}
                 for p in res["positions"] if p["sector"] == config.BANK_GROUP]
        tax = dict(res["tax"], **after_tax(res["tax"]["liquidation_value"]))
        return {"rules_version": rules.version, "metrics": metrics, "coverage": coverage, "trades": trades,
                "after_tax": tax, "years": calendar_years(curve, keys + ("after_tax", "SPY_after_tax")),
                "reviews": log}

    meta = {
        "generated": today.isoformat(), "first_review": reviews[0].isoformat(),
        "last_review": reviews[-1].isoformat(), "end": end.isoformat() if end else None,
        "reviews_count": len(reviews),
        "history_source": HISTORY_SOURCES.get(data.get("history_source") or "pinned", "fja05680/sp500"),
        "history_end": history["date"].iat[-1].isoformat(),
        "events": (dict(data.get("events_meta") or {}, modelled=True, check="daily") if events is not None
                   else {"modelled": False}),
        "banks": {"companies": len(banks), "with_facts": sum(int(c) in facts for c in banks),
                  "manual_prices": sorted(MANUAL_TRACE), "failures": failures},
    }
    by_rules = {name: summary(res, rules_mod.ALL[name]) for name, res in results.items()}
    by_weekly = {name: summary(res, rules_mod.ALL[name]) for name, res in weekly.items()}
    spy_after = after_tax(spy_liquidation)
    r11, r20 = by_rules["1.1"], by_rules["2.0"]
    a11, a20, aspy = r11["after_tax"]["cagr_inr"], r20["after_tax"]["cagr_inr"], spy_after["cagr_inr"]
    dd20, ddspy = r20["metrics"]["model"]["max_drawdown"], r11["metrics"]["SPY"]["max_drawdown"]
    decision = {
        "rule": "Switch if 2.0 beats 1.1 after tax by at least 1 point a year; real money only if 2.0 is "
                "within 0.5 points a year of SPY held throughout after tax and its worst fall is no more "
                "than 5 points deeper (fixed 13 December 2026, before the test).",
        "after_tax_cagr_inr": {"1.1": a11, "2.0": a20, "SPY": aspy},
        "gap_2_0_vs_1_1": a20 - a11, "gap_2_0_vs_spy": a20 - aspy,
        "worst_fall": {"2.0": dd20, "SPY": ddspy},
        "switch_to_2_0": bool(a20 - a11 >= 0.01),
        "real_money": bool(a20 >= aspy - 0.005 and dd20 >= ddspy - 0.05),
    }
    r21 = by_rules["2.1"]
    a21 = r21["after_tax"]["cagr_inr"]
    decision_2_1 = {
        "chosen": "15 December 2026, by the owner, after this test had been run: rules 2.0's buying, never "
                  "selling unless a stock leaves the S&P 500. The decision rule forbids judging a change on the "
                  "results that prompted it, so 2.1 is judged on two years of live results.",
        "after_tax_cagr_inr": a21, "gap_2_1_vs_spy": a21 - aspy,
        "worst_fall": r21["metrics"]["model"]["max_drawdown"],
        "ew_hold_from_first_review": ew_hold,
    }
    r22 = by_rules["2.2"]
    a22, dd21, dd22 = r22["after_tax"]["cagr_inr"], r21["metrics"]["model"]["max_drawdown"], \
        r22["metrics"]["model"]["max_drawdown"]
    decision_2_2 = {
        "rule": "Banks join (rules 2.2) if, with them, the after-tax return is no more than 0.3 points a year "
                "below 2.1's on the same data and the worst fall no more than 2 points deeper (fixed 29 "
                "December 2026, before the test).",
        "after_tax_cagr_inr": {"2.1": a21, "2.2": a22}, "gap_2_2_vs_2_1": a22 - a21,
        "worst_fall": {"2.1": dd21, "2.2": dd22}, "worst_fall_gap": dd22 - dd21,
        "passes": bool(a22 >= a21 - 0.003 and dd22 >= dd21 - 0.02),
        "bank_holdings": r22["trades"].get("bank_holdings", []),
        "banks_scored_avg": r22["coverage"]["banks_scored_avg"],
    }
    known = [f for f in filings_1_03 if f["expected"] is not None]
    daily_check = {
        "rule": "Pass mark (fixed 29 December 2026, before the test): the text check gets the sale decision "
                "right for all 15 item 1.03 filings read by hand (own petitions and PG&E's notice sell; the "
                "other 10 are flagged), and the two-week live dry run makes no false sale. The replayed "
                "returns below are reported but do not decide.",
        "filings_1_03": filings_1_03, "known": len(known),
        "decisions_right": sum(bool(f["decision_right"]) for f in known),
        "kinds_right": sum(bool(f["kind_right"]) for f in known),
        "text_check_passes": bool(len(known) == len(EXPECTED_1_03) and all(f["decision_right"] for f in known)),
        "effect": {name: {"daily": {"after_tax_cagr_inr": by_rules[name]["after_tax"]["cagr_inr"],
                                    "cagr": by_rules[name]["metrics"]["model"].get("cagr"),
                                    "worst_fall": by_rules[name]["metrics"]["model"].get("max_drawdown"),
                                    "sales": by_rules[name]["trades"]["event_sales"]},
                          "weekly": {"after_tax_cagr_inr": by_weekly[name]["after_tax"]["cagr_inr"],
                                     "cagr": by_weekly[name]["metrics"]["model"].get("cagr"),
                                     "worst_fall": by_weekly[name]["metrics"]["model"].get("max_drawdown"),
                                     "sales": by_weekly[name]["trades"]["event_sales"]}}
                   for name in by_weekly},
    }
    merged = []
    curves = {name: {p["date"]: p for p in res["curve"]} for name, res in results.items()}
    for p in results["1.1"]["curve"]:
        row = {"date": p["date"], "EW": p["EW"], "SPY": p.get("SPY"), "SPY_after_tax": p.get("SPY_after_tax")}
        for name, key in (("1.1", "r11"), ("2.0", "r20"), ("2.1", "r21"), ("2.2", "r22")):
            q = curves[name].get(p["date"], {})
            row[key], row[key + "_after_tax"] = q.get("model"), q.get("after_tax")
        merged.append(row)
    compare = dict(meta, **{
        "fx": FX_TICKER if fx_ok else "unavailable (tax worked out in dollars)",
        "tax_assumptions": {"short_term": ST_RATE, "long_term": LT_RATE, "dividends": DIV_RATE,
                            "long_term_after_months": config.LONG_TERM_MONTHS,
                            "notes": "Tax paid out of each sale; losses carried forward without expiry; "
                                     "dividends taxed as received and reinvested; surcharge, trading "
                                     "costs and new money not modelled."},
        "spy_after_tax": spy_after, "rules": by_rules, "decision": decision, "decision_2_1": decision_2_1,
        "decision_2_2": decision_2_2, "daily_check": daily_check,
        "weekly_check": {name: {k: v for k, v in r.items() if k != "reviews"} for name, r in by_weekly.items()},
        "curve": merged,
    })
    active = by_rules[rules_mod.active().name]
    live = dict(meta, **{
        "rules_version": active["rules_version"], "metrics": active["metrics"], "years": active["years"],
        "coverage": active["coverage"], "trades": active["trades"], "after_tax": active["after_tax"],
        "spy_after_tax": spy_after, "reviews": active["reviews"],
        "curve": results[rules_mod.active().name]["curve"],
    })
    return live, compare


def main(argv: List[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    today = dt.datetime.now(dt.timezone.utc).date()
    if "--export" in argv:     # python -m invest.backtest --export DIR: save the inputs for offline studies
        folder = Path(argv[argv.index("--export") + 1])
        dates = [dt.date(y, m, 15) for y in range(EXPORT_START.year + 1, today.year + 1) for m in range(1, 13)
                 if dt.date(y, m, 15) < today]
        save_inputs(gather(today, dates, EXPORT_START, STUDY_TICKERS, factors=True), folder)
        logger.info("Inputs saved to %s", folder)
        return 0
    live, compare = run(today)
    write_json(OUT_PATH, live)
    write_json(COMPARE_PATH, compare)
    for name, r in compare["rules"].items():
        logger.info("Rules %s | pre-tax %s | after tax %s | trades %s", name, json.dumps(r["metrics"]["model"]),
                    json.dumps(r["after_tax"]), json.dumps(r["trades"]))
    logger.info("SPY after tax %s", json.dumps(compare["spy_after_tax"]))
    logger.info("Decision %s", json.dumps(compare["decision"]))
    logger.info("Banks (2.2) %s", json.dumps({k: v for k, v in compare["decision_2_2"].items()
                                              if k != "bank_holdings"}))
    logger.info("Daily check: %d of %d item 1.03 decisions right", compare["daily_check"]["decisions_right"],
                compare["daily_check"]["known"])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
