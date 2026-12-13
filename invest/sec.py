"""
SEC EDGAR access and the numbers the quality gate needs.

All figures come from companies' own XBRL filings (companyfacts API). Flow items (net income,
operating cash flow, revenue, cost of revenue, gross profit) are trailing twelve months; balance
sheet items (assets, debt, equity) are taken at the latest balance-sheet date.
"""
from __future__ import annotations

import datetime as dt
import logging
import os
import threading
import time
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Tuple

import requests

from invest import config

logger = logging.getLogger(__name__)

COMPANY_FACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik:010d}.json"
FILING_INDEX_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{folder}/{accn}-index.htm"

REPORT_FORMS = {
    "10-K", "10-K/A", "10-Q", "10-Q/A", "10-KT", "10-KT/A", "10-QT", "10-QT/A",
    "20-F", "20-F/A", "40-F", "40-F/A",
}

NET_INCOME_TAGS = ("NetIncomeLoss", "ProfitLoss", "NetIncomeLossAvailableToCommonStockholdersBasic")
OCF_TAGS = ("NetCashProvidedByUsedInOperatingActivities",
            "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations")
GROSS_PROFIT_TAGS = ("GrossProfit",)
REVENUE_TAGS = (
    "Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax",
    "RevenueFromContractWithCustomerIncludingAssessedTax", "SalesRevenueNet",
    "SalesRevenueGoodsNet", "SalesRevenueServicesNet",
)
COST_TAGS = (
    "CostOfRevenue", "CostOfGoodsAndServicesSold", "CostOfGoodsSold", "CostOfServices",
    "CostOfGoodsAndServiceExcludingDepreciationDepletionAndAmortization",
)
EQUITY_TAGS = ("StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest")
# Interest-bearing borrowings (operating lease liabilities are left out on purpose: they are an
# operating cost, and counting them would penalise retailers and restaurants for renting stores).
DEBT_TAGS = (
    "LongTermDebt", "LongTermDebtNoncurrent", "LongTermDebtCurrent",
    "LongTermDebtAndCapitalLeaseObligations", "LongTermDebtAndCapitalLeaseObligationsCurrent",
    "ShortTermBorrowings", "CommercialPaper", "DebtCurrent",
    "FinanceLeaseLiability", "FinanceLeaseLiabilityNoncurrent", "FinanceLeaseLiabilityCurrent",
)
OTHER_DEBT_TAGS = (
    "SecuredDebt", "UnsecuredDebt", "SecuredLongTermDebt", "UnsecuredLongTermDebt", "NotesPayable",
    "LongTermNotesPayable", "SeniorNotes", "ConvertibleNotesPayable", "LineOfCredit",
    "LongTermLineOfCredit", "OtherLongTermDebt",
)
DILUTED_SHARES_TAGS = ("WeightedAverageNumberOfDilutedSharesOutstanding",
                       "WeightedAverageNumberOfShareOutstandingBasicAndDiluted")


class FetchError(RuntimeError):
    """A request kept failing after retries (network or SEC side), as opposed to missing data."""


# ----------------------------------------------------------------------------
# Network
# ----------------------------------------------------------------------------
class SecClient:
    """Polite SEC client: contact User-Agent, under 8 requests a second, retries with backoff."""

    MIN_INTERVAL_S = 0.13
    MAX_ATTEMPTS = 5

    def __init__(self, user_agent: Optional[str] = None, session: Optional[requests.Session] = None):
        ua = user_agent or os.environ.get("SEC_USER_AGENT", "").strip()
        if not ua:
            raise RuntimeError("SEC_USER_AGENT is not set (SEC requires a name and contact email).")
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": ua, "Accept-Encoding": "gzip, deflate"})
        self._lock = threading.Lock()
        self._last = 0.0

    def _throttle(self) -> None:
        with self._lock:
            wait = self.MIN_INTERVAL_S - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()

    def get_json(self, url: str) -> Optional[Dict[str, Any]]:
        """JSON body, None when SEC has no such document (404); FetchError after repeated failures."""
        last_err = ""
        for attempt in range(self.MAX_ATTEMPTS):
            self._throttle()
            try:
                r = self.session.get(url, timeout=60)
            except requests.RequestException as e:
                last_err = repr(e)
            else:
                if r.status_code == 404:
                    return None
                if r.status_code == 200:
                    try:
                        return r.json()
                    except ValueError as e:
                        last_err = f"bad JSON: {e}"
                else:
                    last_err = f"HTTP {r.status_code}"
            time.sleep(min(30.0, 1.5 * (2 ** attempt)))
        raise FetchError(f"{url}: {last_err}")

    def company_facts(self, cik: int) -> Optional[Dict[str, Any]]:
        return self.get_json(COMPANY_FACTS_URL.format(cik=int(cik)))

    def submissions(self, cik: int) -> Optional[Dict[str, Any]]:
        return self.get_json(SUBMISSIONS_URL.format(cik=int(cik)))


# ----------------------------------------------------------------------------
# Extraction (pure functions, unit-tested)
# ----------------------------------------------------------------------------
def _d(s: str) -> dt.date:
    return dt.date.fromisoformat(str(s)[:10])


def _near(a: dt.date, b: dt.date, tol_days: int) -> bool:
    return abs((a - b).days) <= tol_days


def _facts(section: Dict[str, Any], tag: str, unit: str) -> List[Dict[str, Any]]:
    items = ((section.get(tag) or {}).get("units") or {}).get(unit, [])
    return [f for f in items
            if f.get("form") in REPORT_FORMS and f.get("val") is not None and f.get("end")]


def _latest_by_key(facts: Iterable[Dict[str, Any]], key) -> Dict[Any, Dict[str, Any]]:
    """Most recently filed version of each fact (a restatement replaces the original)."""
    best: Dict[Any, Dict[str, Any]] = {}
    for f in facts:
        k = key(f)
        if k not in best or (f.get("filed") or "") > (best[k].get("filed") or ""):
            best[k] = f
    return best


@dataclass
class Flow:
    value: float
    period_end: dt.date
    method: str


def _ttm_one(facts: List[Dict[str, Any]], today: dt.date) -> Tuple[Optional[Flow], str]:
    """Trailing-twelve-month value from one tag's facts -> (Flow or None, status)."""
    dur = list(_latest_by_key((f for f in facts if f.get("start")),
                              key=lambda f: (f["start"], f["end"])).values())
    dur = [dict(f, _days=(_d(f["end"]) - _d(f["start"])).days + 1) for f in dur]
    dur = [f for f in dur if 80 <= f["_days"] <= 380]
    if not dur:
        return None, "no_facts"
    latest_end = max(_d(f["end"]) for f in dur)
    if (today - latest_end).days > config.MAX_FILING_AGE_DAYS:
        return None, "stale"
    annual = [f for f in dur if 350 <= f["_days"] <= 380]
    quarters = [f for f in dur if 80 <= f["_days"] <= 100]

    # 1. The latest period is a full fiscal year.
    for a in annual:
        if _d(a["end"]) == latest_end:
            return Flow(float(a["val"]), latest_end, "annual"), "ok"

    # 2. Last fiscal year + this year-to-date - last year's same year-to-date.
    prior = sorted((a for a in annual if _d(a["end"]) < latest_end), key=lambda a: a["end"])
    if prior:
        A = prior[-1]
        a_start, a_end = _d(A["start"]), _d(A["end"])
        ytd_cur = next((f for f in dur if _d(f["end"]) == latest_end
                        and _near(_d(f["start"]), a_end + dt.timedelta(days=1), 5)
                        and f["_days"] < 350), None)
        if ytd_cur is not None:
            prior_end = latest_end - dt.timedelta(days=365)
            ytd_prior = next((f for f in dur if _near(_d(f["end"]), prior_end, 10)
                              and _near(_d(f["start"]), a_start, 5)
                              and abs(f["_days"] - ytd_cur["_days"]) <= 10), None)
            if ytd_prior is not None:
                val = float(A["val"]) + float(ytd_cur["val"]) - float(ytd_prior["val"])
                return Flow(val, latest_end, "annual+ytd"), "ok"

    # 3. Four consecutive quarters ending at the latest period.
    q_by_end = {_d(q["end"]): q for q in quarters}
    chain, end = [], latest_end
    for _ in range(4):
        q = q_by_end.get(end) or next((q for e, q in q_by_end.items() if _near(e, end, 7)), None)
        if q is None:
            break
        chain.append(q)
        end = _d(q["start"]) - dt.timedelta(days=1)
    if len(chain) == 4:
        return Flow(sum(float(q["val"]) for q in chain), latest_end, "4q"), "ok"
    return None, "insufficient"


def ttm(section: Dict[str, Any], tags: Tuple[str, ...], today: dt.date, unit: str = "USD") -> Optional[Flow]:
    """Freshest trailing-twelve-month value across the tags (earlier tags win ties)."""
    best: Optional[Flow] = None
    for tag in tags:
        flow, _ = _ttm_one(_facts(section, tag, unit), today)
        if flow is None:
            continue
        flow.method = f"{flow.method}:{tag}"
        if best is None or flow.period_end > best.period_end:
            best = flow
    return best


def _instants(section: Dict[str, Any], tag: str, unit: str = "USD") -> Dict[dt.date, float]:
    facts = [f for f in _facts(section, tag, unit) if not f.get("start")]
    return {_d(e): float(f["val"]) for e, f in _latest_by_key(facts, key=lambda f: f["end"]).items()}


def gross_profit(gaap: Dict[str, Any], today: dt.date) -> Optional[Flow]:
    """Gross profit TTM: the GrossProfit line, else revenue minus cost of revenue for the same period."""
    gp = ttm(gaap, GROSS_PROFIT_TAGS, today)
    cost = ttm(gaap, COST_TAGS, today)
    rev_flows = []
    for tag in REVENUE_TAGS:
        f = ttm(gaap, (tag,), today)
        if f is not None:
            rev_flows.append(f)
    derived = None
    if cost is not None:
        same_period = [f for f in rev_flows if f.period_end == cost.period_end]
        if same_period:
            revenue = max(same_period, key=lambda f: f.value)   # total revenue, not a sub-line
            derived = Flow(revenue.value - cost.value, cost.period_end, f"revenue-cost({revenue.method};{cost.method})")
    if gp is not None and (derived is None or gp.period_end >= derived.period_end):
        return gp
    return derived


def balance_sheet(gaap: Dict[str, Any], today: dt.date) -> Dict[str, Any]:
    """Assets, borrowings and equity at the latest balance-sheet date."""
    assets = _instants(gaap, "Assets")
    if not assets:
        return {"status": "no_assets"}
    D = max(assets)
    if (today - D).days > config.MAX_FILING_AGE_DAYS:
        return {"status": "stale", "date": D.isoformat()}
    inst = {t: _instants(gaap, t) for t in EQUITY_TAGS + DEBT_TAGS + OTHER_DEBT_TAGS}

    def v(tag: str) -> Optional[float]:
        return inst.get(tag, {}).get(D)

    equity = next((v(t) for t in EQUITY_TAGS if v(t) is not None), None)

    ltd = v("LongTermDebt")
    if ltd is None:
        nc = v("LongTermDebtNoncurrent")
        if nc is None:
            nc = v("LongTermDebtAndCapitalLeaseObligations")
        cur = v("LongTermDebtCurrent")
        if cur is None:
            cur = v("LongTermDebtAndCapitalLeaseObligationsCurrent")
        if nc is not None or cur is not None:
            ltd = (nc or 0.0) + (cur or 0.0)
    short = v("ShortTermBorrowings")
    if short is None:
        short = v("CommercialPaper")
    if short is None and v("DebtCurrent") is not None and v("LongTermDebtCurrent") is not None:
        short = max(0.0, v("DebtCurrent") - v("LongTermDebtCurrent"))
    leases = v("FinanceLeaseLiability")
    if leases is None and (v("FinanceLeaseLiabilityNoncurrent") is not None
                           or v("FinanceLeaseLiabilityCurrent") is not None):
        leases = (v("FinanceLeaseLiabilityNoncurrent") or 0.0) + (v("FinanceLeaseLiabilityCurrent") or 0.0)
    if v("LongTermDebtAndCapitalLeaseObligations") is not None and v("LongTermDebt") is None:
        leases = None  # already inside the combined debt-and-lease line

    borrowings = [x for x in (ltd, short) if x is not None]
    if not borrowings:
        other = [v(t) for t in OTHER_DEBT_TAGS if v(t) is not None]
        if other:
            borrowings = [float(sum(other))]
    ever_tagged = any(inst.get(t) for t in DEBT_TAGS + OTHER_DEBT_TAGS)
    if borrowings:
        debt: Optional[float] = float(sum(borrowings)) + (leases or 0.0)
    elif not ever_tagged:
        debt = leases or 0.0          # never reported any borrowings: debt-free
    else:
        debt = None                   # reported debt before but not on this date: unknown
    return {"status": "ok", "date": D.isoformat(), "assets": assets[D], "equity": equity, "debt": debt}


def shares_outstanding(company_facts: Dict[str, Any], today: dt.date) -> Tuple[Optional[float], str]:
    """Common shares outstanding: the cover-page count (all classes in the latest filing), else
    the latest quarter's diluted weighted average."""
    dei = (company_facts.get("facts") or {}).get("dei") or {}
    items = (((dei.get("EntityCommonStockSharesOutstanding") or {}).get("units") or {}).get("shares") or [])
    items = [f for f in items if f.get("val") and f.get("accn") and f.get("end") and f.get("filed")]
    if items:
        newest = max(items, key=lambda f: (f["filed"], f["end"]))
        if (today - _d(newest["filed"])).days <= config.MAX_FILING_AGE_DAYS:
            same = {(f["end"], float(f["val"])) for f in items if f["accn"] == newest["accn"]}
            total = sum(v for _, v in same)
            if total > 0:
                return total, "cover"
    gaap = (company_facts.get("facts") or {}).get("us-gaap") or {}
    for tag in DILUTED_SHARES_TAGS:
        facts = [f for f in _facts(gaap, tag, "shares") if f.get("start")]
        if not facts:
            continue
        latest = list(_latest_by_key(facts, key=lambda f: (f["start"], f["end"])).values())
        newest_end = max(_d(f["end"]) for f in latest)
        if (today - newest_end).days > config.MAX_FILING_AGE_DAYS:
            continue
        at_end = [f for f in latest if _d(f["end"]) == newest_end]
        best = min(at_end, key=lambda f: (_d(f["end"]) - _d(f["start"])).days)
        if best.get("val"):
            return float(best["val"]), "diluted_weighted"
    return None, "missing"


def company_metrics(company_facts: Optional[Dict[str, Any]], today: dt.date) -> Dict[str, Any]:
    """Everything the screen needs for one company. Missing items are None, with reasons."""
    out: Dict[str, Any] = {"ni_ttm": None, "ocf_ttm": None, "gp_ttm": None, "assets": None,
                           "debt": None, "equity": None, "shares": None, "period_end": None,
                           "balance_date": None, "missing": [], "notes": {}}
    if not company_facts:
        out["missing"].append("no XBRL filings")
        return out
    gaap = (company_facts.get("facts") or {}).get("us-gaap") or {}
    if not gaap:
        out["missing"].append("no US GAAP facts")
        return out
    ni = ttm(gaap, NET_INCOME_TAGS, today)
    ocf = ttm(gaap, OCF_TAGS, today)
    gp = gross_profit(gaap, today)
    bs = balance_sheet(gaap, today)
    shares, share_src = shares_outstanding(company_facts, today)
    out.update({
        "ni_ttm": ni.value if ni else None,
        "ocf_ttm": ocf.value if ocf else None,
        "gp_ttm": gp.value if gp else None,
        "period_end": max((f.period_end for f in (ni, ocf, gp) if f), default=None),
        "assets": bs.get("assets"),
        "debt": bs.get("debt"),
        "equity": bs.get("equity"),
        "balance_date": bs.get("date"),
        "shares": shares,
        "share_source": share_src,
    })
    if out["period_end"] is not None:
        out["period_end"] = out["period_end"].isoformat()
    for key, label in (("ni_ttm", "net income"), ("ocf_ttm", "operating cash flow"),
                       ("gp_ttm", "gross profit"), ("assets", "total assets"), ("debt", "debt"),
                       ("equity", "equity"), ("shares", "shares outstanding")):
        if out[key] is None:
            out["missing"].append(label)
    if bs.get("status") == "stale":
        out["missing"].append("balance sheet older than 200 days")
    # Diagnostics for the job log: what the filing does report when an item is missing.
    if gp is None:
        out["notes"]["gross profit"] = (f"revenue tags {_fresh_tags(gaap, today, ('Revenue', 'Sales'))}, "
                                        f"cost tags {_fresh_tags(gaap, today, ('Cost',))}")
    if bs.get("status") == "ok" and bs.get("debt") is None:
        out["notes"]["debt"] = f"balance sheet {bs.get('date')}, debt tags last seen {_debt_last_seen(gaap)}"
    return out


def _fresh_tags(gaap: Dict[str, Any], today: dt.date, words: Tuple[str, ...], limit: int = 6) -> List[str]:
    """US GAAP tags named with one of `words` that have a USD period ending within the freshness limit."""
    found = []
    for tag in gaap:
        if not any(w in tag for w in words):
            continue
        ends = [_d(f["end"]) for f in _facts(gaap, tag, "USD") if f.get("start")]
        if ends and (today - max(ends)).days <= config.MAX_FILING_AGE_DAYS:
            found.append(tag)
    return sorted(found)[:limit]


def _debt_last_seen(gaap: Dict[str, Any]) -> Dict[str, str]:
    """Latest balance-sheet date of each borrowing tag the company has used (newest four)."""
    seen = {t: max(v).isoformat() for t in DEBT_TAGS + OTHER_DEBT_TAGS if (v := _instants(gaap, t))}
    return dict(sorted(seen.items(), key=lambda kv: kv[1], reverse=True)[:4])


def recent_8k_items(submissions: Optional[Dict[str, Any]], since: dt.date) -> List[Dict[str, Any]]:
    """8-K filings on or after `since`: [{date, items:[...], accn, url}]."""
    if not submissions:
        return []
    recent = ((submissions.get("filings") or {}).get("recent")) or {}
    forms = recent.get("form") or []
    dates = recent.get("filingDate") or []
    items = recent.get("items") or []
    accns = recent.get("accessionNumber") or []
    cik = int(submissions.get("cik") or 0)
    out = []
    for i, form in enumerate(forms):
        if form not in ("8-K", "8-K/A") or i >= len(dates):
            continue
        filed = _d(dates[i])
        if filed < since:
            continue
        its = [x.strip() for x in str(items[i] if i < len(items) else "").split(",") if x.strip()]
        accn = accns[i] if i < len(accns) else ""
        url = FILING_INDEX_URL.format(cik=cik, folder=accn.replace("-", ""), accn=accn) if accn else None
        out.append({"date": filed.isoformat(), "items": its, "accn": accn, "url": url})
    return out
