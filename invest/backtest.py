"""
Historical test of the current rules on point-in-time data.

    python -m invest.backtest        # needs SEC_USER_AGENT; writes site/data/backtest.json

- Reviews on every 15 March and 15 September from 2012 to the last one before today, run by the same
  code as the live job (screen.py and portfolio.py: 25 stocks, sector cap, buy and keep lines,
  24-month tax hold).
- Universe at each review: the S&P 500 members on that date (fja05680/sp500 history; Wikipedia's
  current list after the history ends), traced to SEC CIKs and Yahoo prices where they still exist.
- Fundamentals: SEC companyfacts, using only figures filed on or before the review date.
- Prices: Yahoo Finance daily closes. Returns use adjusted closes; market value uses closes
  un-adjusted for later splits.
- Benchmarks: SPY, QUAL (from its launch in July 2013), and an equal-weight portfolio of every company
  scored at each review (same data and dates, so the fairest yardstick for the screen itself).
Not modelled: trading costs, taxes, dividend withholding, and the 8-K bankruptcy sell between reviews.
"""
from __future__ import annotations

import datetime as dt
import io
import json
import logging
import math
import os
import sys
import zipfile
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

import numpy as np
import pandas as pd
import requests

from invest import config, portfolio, screen, sec, universe
from invest.run import DATA, write_json

logger = logging.getLogger("invest.backtest")

OUT_PATH = DATA / "backtest.json"
START_YEAR = 2012
HISTORY_URLS = tuple(
    f"https://raw.githubusercontent.com/fja05680/sp500/{branch}/"
    "S%26P%20500%20Historical%20Components%20%26%20Changes%20(Updated).csv"
    for branch in ("master", "main"))
SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
COMPANYFACTS_ZIP_URL = "https://www.sec.gov/Archives/edgar/daily-index/xbrl/companyfacts.zip"
BENCHMARKS = ("SPY", "QUAL")
RF_TICKER = "^IRX"   # 13-week Treasury bill yield, for Sharpe ratios and alpha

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
                  + sec.BORROWING_TAGS + sec.LEASE_TAGS + sec.SHARE_COUNT_TAGS)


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


class HistPrices:
    """Daily history with fast 'last value on or before a day' lookups."""

    def __init__(self, adj: pd.DataFrame, raw: pd.DataFrame):
        self._adj = {t: self._arrays(adj[t]) for t in adj.columns}
        self._raw = {t: self._arrays(raw[t]) for t in raw.columns}

    @staticmethod
    def _arrays(s: pd.Series) -> Tuple[np.ndarray, np.ndarray]:
        s = s.dropna()
        s = s[s > 0]
        return pd.to_datetime(s.index).values.astype("datetime64[D]"), s.values.astype(float)

    @staticmethod
    def _at(table: Dict[str, Tuple[np.ndarray, np.ndarray]], ticker: str,
            day: dt.date) -> Tuple[Optional[dt.date], Optional[float]]:
        a = table.get(ticker)
        if a is None or not len(a[0]):
            return None, None
        i = int(np.searchsorted(a[0], np.datetime64(day, "D"), side="right")) - 1
        if i < 0:
            return None, None
        return a[0][i].astype(object), float(a[1][i])

    def adj_at(self, ticker: str, day: dt.date):
        return self._at(self._adj, ticker, day)

    def raw_at(self, ticker: str, day: dt.date):
        return self._at(self._raw, ticker, day)

    def first_date(self, ticker: str) -> Optional[dt.date]:
        a = self._adj.get(ticker)
        return a[0][0].astype(object) if a is not None and len(a[0]) else None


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
# Simulation
# ----------------------------------------------------------------------------
def _recent(hp: HistPrices, ticker: str, day: dt.date, max_age_days: int = 10) -> Optional[float]:
    d, v = hp.raw_at(ticker, day)
    return v if d is not None and (day - d).days <= max_age_days else None


def simulate(reviews: List[dt.date], end: dt.date, universe_on: Callable[[dt.date], pd.DataFrame],
             facts: Dict[int, Dict[str, Any]], hp: HistPrices) -> Dict[str, Any]:
    """Run the live rules through history. universe_on(day) returns the members on that day with
    ticker, name, sector, cik (already traced to current tickers and CIKs)."""
    state = portfolio.new_state(reviews[0])
    review_set = set(reviews)
    curve: List[Dict[str, Any]] = []
    log: List[Dict[str, Any]] = []
    ew_value, ew_base = 100.0, {}

    def ew_now(day: dt.date) -> float:
        if not ew_base:
            return ew_value
        ratios = [(hp.adj_at(t, day)[1] or base) / base for t, base in ew_base.items()]
        return ew_value * float(np.mean(ratios))

    for day in sorted(review_set | set(fridays(reviews[0], end))):
        px = AsOf(hp, day)
        portfolio.update_values(state, px)
        portfolio.scheduled_sells(state, day)
        if day in review_set:
            uni = universe_on(day)
            active = uni[~uni["sector"].isin(config.EXCLUDED_SECTORS)]
            metrics = {int(c): (sec.company_metrics(as_of(facts[int(c)], day), day) if int(c) in facts
                                else {"missing": ["no SEC data"]}) for c in active["cik"]}
            closes = {t: _recent(hp, t, day) for t in uni["ticker"]}
            table = screen.score(screen.build_table(uni, metrics, closes))
            price_date = hp.adj_at("SPY", day)[0] or day
            nav_before = portfolio.nav(state)
            before = {int(p["cik"]): float(p["value"]) for p in state["positions"]}
            summary = portfolio.review(state, table, price_date, day)
            after = {int(p["cik"]) for p in state["positions"]}
            sold_value = sum(v for c, v in before.items() if c not in after)
            ew_value = ew_now(day)
            scored = table[table["scored"]]
            ew_base = {r.ticker: hp.adj_at(r.ticker, day)[1] for r in scored.itertuples(index=False)
                       if hp.adj_at(r.ticker, day)[1]}
            log.append({
                "date": day.isoformat(), "members": int(uni.attrs.get("members", len(uni))),
                "traced": int(len(uni)), "priced": int(sum(v is not None for v in closes.values())),
                "active": int(len(active)), "scored": summary["scored"], "passed": summary["passed"],
                "buys": summary["buys"], "sells": summary["sells"], "tax_holds": summary["tax_holds"],
                "holdings": [p["ticker"] for p in state["positions"]],
                "cash_share": round(state["cash"] / nav_before, 4) if nav_before else None,
                "turnover": round(sold_value / nav_before, 4) if nav_before else None,
            })
            logger.info("%s: %d members, %d traced, %d scored, %d passed; %d buys, %d sells",
                        day, log[-1]["members"], len(uni), summary["scored"], summary["passed"],
                        summary["buys"], summary["sells"])
        if state["inception_date"]:
            curve.append({"date": day.isoformat(), "model": round(portfolio.nav(state), 4),
                          "EW": round(ew_now(day), 4), "cash": round(float(state["cash"]), 4),
                          "n": len(state["positions"])})
    return {"curve": curve, "reviews": log, "closed": state["closed"], "positions": state["positions"]}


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
def load_history(session: requests.Session) -> pd.DataFrame:
    """Rows of (date, tickers in the S&P 500 on that date), oldest first."""
    for url in HISTORY_URLS:
        try:
            r = session.get(url, timeout=120)
        except requests.RequestException:
            continue
        if r.status_code == 200 and len(r.content) > 100_000:
            raw = pd.read_csv(io.StringIO(r.text))
            dates = pd.to_datetime(raw.iloc[:, 0], errors="coerce")
            ticks = raw.iloc[:, 1].astype(str).map(
                lambda s: sorted({t.strip().upper().replace(".", "-") for t in s.split(",") if t.strip()}))
            df = pd.DataFrame({"date": dates.dt.date, "tickers": ticks}).dropna(subset=["date"])
            return df.sort_values("date").reset_index(drop=True)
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


def download_companyfacts(client: sec.SecClient, path: Path) -> zipfile.ZipFile:
    if not path.exists():
        tmp = path.with_suffix(".part")
        logger.info("Downloading SEC companyfacts bulk file")
        with client.session.get(COMPANYFACTS_ZIP_URL, stream=True, timeout=900) as r:
            r.raise_for_status()
            with open(tmp, "wb") as f:
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk)
        tmp.replace(path)
    return zipfile.ZipFile(path)


# ----------------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------------
def run(today: dt.date) -> Dict[str, Any]:
    session = requests.Session()
    client = sec.SecClient()
    current = universe.load_sp500(session)
    by_ticker = {r.ticker: r for r in current.itertuples(index=False)}
    history = load_history(session)
    secmap = {str(v["ticker"]).upper().replace(".", "-"): (int(v["cik_str"]), str(v["title"]))
              for v in (client.get_json(SEC_TICKERS_URL) or {}).values()}
    logger.info("Membership history %s to %s; SEC ticker list %d", history["date"].iat[0],
                history["date"].iat[-1], len(secmap))

    def trace(ticker: str) -> Optional[Tuple[str, int, str]]:
        for cand in (ticker, RENAMES.get(ticker)):
            if not cand:
                continue
            if cand in by_ticker:
                r = by_ticker[cand]
                return cand, int(r.cik), r.name
            if cand in secmap:
                return cand, secmap[cand][0], secmap[cand][1].title()
        return None

    reviews = review_dates(START_YEAR, today - dt.timedelta(days=1))
    all_tickers = set(current["ticker"])
    for day in reviews:
        all_tickers |= set(members_on(history, day) or [])
    traced = {t: trace(t) for t in sorted(all_tickers)}
    sectors = {int(r.cik): r.sector for r in current.itertuples(index=False)}
    for t, hit in traced.items():
        if hit and hit[1] not in sectors:
            try:
                subs = client.submissions(hit[1]) or {}
            except sec.FetchError:
                subs = {}
            sic = pd.to_numeric(subs.get("sic"), errors="coerce")
            sectors[hit[1]] = sic_sector(None if pd.isna(sic) else int(sic))
    logger.info("Tickers: %d seen, %d traced to a CIK", len(traced), sum(v is not None for v in traced.values()))

    def universe_on(day: dt.date) -> pd.DataFrame:
        names = members_on(history, day)
        names = list(current["ticker"]) if names is None else names
        rows, seen = [], set()
        for t in names:
            hit = traced.get(t) or trace(t)
            if not hit or hit[1] in seen or sectors.get(hit[1], "Unknown") == "Unknown":
                continue
            seen.add(hit[1])
            rows.append({"ticker": hit[0], "name": hit[2], "sector": sectors.get(hit[1], "Unknown"),
                         "sub_industry": "", "cik": hit[1], "source": "history"})
        df = pd.DataFrame(rows)
        df.attrs["members"] = len(names)
        return df

    ciks = sorted({hit[1] for hit in traced.values() if hit and sectors.get(hit[1]) not in config.EXCLUDED_SECTORS})
    zpath = Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "companyfacts.zip"
    facts: Dict[int, Dict[str, Any]] = {}
    with download_companyfacts(client, zpath) as zf:
        names = set(zf.namelist())
        for cik in ciks:
            name = f"CIK{cik:010d}.json"
            if name in names:
                facts[cik] = slim(json.loads(zf.read(name)))
    logger.info("SEC facts for %d of %d companies", len(facts), len(ciks))

    yahoo = sorted({hit[0] for hit in traced.values() if hit} | set(BENCHMARKS) | {RF_TICKER})
    close, adj, splits = fetch_prices(yahoo, dt.date(START_YEAR - 1, 6, 1))
    raw = unsplit_closes(close, splits)
    hp = HistPrices(adj, raw)
    priced = sum(hp.first_date(t) is not None for t in yahoo)
    logger.info("Prices for %d of %d tickers", priced, len(yahoo))
    end = hp.adj_at("SPY", today)[0]

    result = simulate(reviews, end, universe_on, facts, hp)
    add_benchmarks(result["curve"], hp)
    rf = close.get(RF_TICKER)
    rf = rf.dropna() if rf is not None and not rf.dropna().empty else None
    keys = ("model", "EW", "SPY", "QUAL")
    metrics = {k: stats(result["curve"], k, rf) for k in keys}
    qual_window = [p for p in result["curve"] if p.get("QUAL") is not None]
    metrics["model_vs_QUAL"] = stats(qual_window, "model", rf, bench="QUAL")
    metrics["model_vs_EW"] = stats(result["curve"], "model", rf, bench="EW")
    reviews_log = result["reviews"]
    coverage = {
        "members_avg": float(np.mean([r["members"] for r in reviews_log])),
        "traced_avg": float(np.mean([r["traced"] for r in reviews_log])),
        "scored_avg": float(np.mean([r["scored"] for r in reviews_log])),
        "active_avg": float(np.mean([r["active"] for r in reviews_log])),
    }
    holding_days = [c["held_days"] for c in result["closed"]]
    turnover = [r["turnover"] for r in reviews_log[1:] if r["turnover"] is not None]
    coverage["turnover_per_review_avg"] = float(np.mean(turnover)) if turnover else None
    return {
        "generated": today.isoformat(), "rules_version": config.RULES_VERSION,
        "first_review": reviews[0].isoformat(), "last_review": reviews[-1].isoformat(),
        "end": end.isoformat() if end else None, "reviews_count": len(reviews),
        "history_source": "fja05680/sp500 (S&P 500 Historical Components & Changes)",
        "history_end": history["date"].iat[-1].isoformat(),
        "metrics": metrics, "years": calendar_years(result["curve"], keys), "coverage": coverage,
        "trades": {"closed": len(result["closed"]),
                   "median_holding_days": float(np.median(holding_days)) if holding_days else None,
                   "long_term_share": float(np.mean([c["long_term"] for c in result["closed"]]))
                   if result["closed"] else None},
        "reviews": reviews_log, "curve": result["curve"],
    }


def main(argv: List[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    today = dt.datetime.now(dt.timezone.utc).date()
    out = run(today)
    write_json(OUT_PATH, out)
    m = out["metrics"]
    logger.info("Model %s | SPY %s | EW %s", json.dumps(m["model"]), json.dumps(m["SPY"]), json.dumps(m["EW"]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
