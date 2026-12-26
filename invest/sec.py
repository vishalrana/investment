"""
SEC EDGAR access and the numbers the quality gate needs.

All figures come from companies' own XBRL filings (companyfacts API). Flow items (net income,
operating cash flow) are trailing twelve months; balance-sheet items (assets, debt, equity) are taken
at the latest balance-sheet date.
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
SUBMISSIONS_PAGE_URL = "https://data.sec.gov/submissions/{name}"     # older pages of a long filing history
TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"       # every listed company: CIK and ticker
EVENT_FORMS = ("8-K", "8-K/A", "NT 10-K", "NT 10-Q")
FILING_INDEX_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{folder}/{accn}-index.htm"

REPORT_FORMS = {
    "10-K", "10-K/A", "10-Q", "10-Q/A", "10-KT", "10-KT/A", "10-QT", "10-QT/A",
    "20-F", "20-F/A", "40-F", "40-F/A",
}

NET_INCOME_TAGS = ("NetIncomeLoss", "ProfitLoss", "NetIncomeLossAvailableToCommonStockholdersBasic")
OCF_TAGS = ("NetCashProvidedByUsedInOperatingActivities",
            "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations")
EQUITY_TAGS = ("StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest")
TOTAL_EQUITY_TAGS = ("StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest", "StockholdersEquity")
# Interest-bearing borrowings. Operating lease liabilities are left out on purpose: they are an
# operating cost, and counting them would penalise retailers and restaurants for renting stores.
DEBT_TAGS = (
    "LongTermDebt", "LongTermDebtNoncurrent", "LongTermDebtCurrent",
    "LongTermDebtAndCapitalLeaseObligations", "LongTermDebtAndCapitalLeaseObligationsCurrent",
    "ShortTermBorrowings", "CommercialPaper", "DebtCurrent",
)
LEASE_TAGS = ("FinanceLeaseLiability", "FinanceLeaseLiabilityNoncurrent", "FinanceLeaseLiabilityCurrent")
# Totals some companies tag instead of the lines above (the first two include finance leases).
TOTAL_DEBT_TAGS = (
    "DebtAndCapitalLeaseObligations", "LongTermDebtAndCapitalLeaseObligationsIncludingCurrentMaturities",
    "DebtLongtermAndShorttermCombinedAmount",
)
# Less common lines, used only when none of the above is tagged at the date. Each family counts once:
# its total if tagged, otherwise the sum of its parts (first tag present in each group of synonyms).
OTHER_DEBT_FAMILIES = (
    (("ConvertibleNotesPayable",),
     (("ConvertibleDebtNoncurrent", "ConvertibleLongTermNotesPayable"),
      ("ConvertibleDebtCurrent", "ConvertibleNotesPayableCurrent"))),
    (("NotesPayable", "SeniorNotes"), (("LongTermNotesPayable", "SeniorLongTermNotes"), ("NotesPayableCurrent",))),
    (("LineOfCredit",), (("LongTermLineOfCredit",),)),
    (("SecuredDebt",), (("SecuredLongTermDebt",),)),
    (("UnsecuredDebt",), (("UnsecuredLongTermDebt",),)),
    (("OtherLongTermDebt",), (("OtherLongTermDebtNoncurrent",), ("OtherLongTermDebtCurrent",))),
)
OTHER_DEBT_TAGS = tuple(dict.fromkeys(
    t for totals, groups in OTHER_DEBT_FAMILIES for t in totals + tuple(x for g in groups for x in g)))
BORROWING_TAGS = DEBT_TAGS + TOTAL_DEBT_TAGS + OTHER_DEBT_TAGS
SHARE_COUNT_TAGS = ("WeightedAverageNumberOfDilutedSharesOutstanding",
                    "WeightedAverageNumberOfShareOutstandingBasicAndDiluted",
                    "WeightedAverageNumberOfSharesOutstandingBasic")
# Rules 2.0: operating income for EBIT / EV, and cash for enterprise value.
EBIT_TAGS = ("OperatingIncomeLoss",)
CASH_TAGS = ("CashAndCashEquivalentsAtCarryingValue",
             "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents", "Cash")
SHORT_INVESTMENT_TAGS = ("ShortTermInvestments", "MarketableSecuritiesCurrent",
                         "AvailableForSaleSecuritiesDebtSecuritiesCurrent")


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
    """Trailing-twelve-month value, with the tags pooled as synonyms: companies switch tags between
    years or between 10-K and 10-Q. For a period found under several tags the earliest tag in `tags`
    wins; within a tag the most recently filed figure wins (a restatement replaces the original)."""
    pooled: Dict[Tuple[str, str], Dict[str, Any]] = {}
    used: List[str] = []
    for tag in tags:
        facts = _latest_by_key((f for f in _facts(section, tag, unit) if f.get("start")),
                               key=lambda f: (f["start"], f["end"]))
        for key, f in facts.items():
            if key not in pooled:
                pooled[key] = f
                if tag not in used:
                    used.append(tag)
    flow, _ = _ttm_one(list(pooled.values()), today)
    if flow is not None:
        flow.method = f"{flow.method}:{'+'.join(used)}"
    return flow


def _instants(section: Dict[str, Any], tag: str, unit: str = "USD") -> Dict[dt.date, float]:
    facts = [f for f in _facts(section, tag, unit) if not f.get("start")]
    return {_d(e): float(f["val"]) for e, f in _latest_by_key(facts, key=lambda f: f["end"]).items()}


def _leases_at(inst: Dict[str, Dict[dt.date, float]], d: dt.date) -> Optional[float]:
    def v(tag: str) -> Optional[float]:
        return inst.get(tag, {}).get(d)
    if v("FinanceLeaseLiability") is not None:
        return v("FinanceLeaseLiability")
    if v("FinanceLeaseLiabilityNoncurrent") is not None or v("FinanceLeaseLiabilityCurrent") is not None:
        return (v("FinanceLeaseLiabilityNoncurrent") or 0.0) + (v("FinanceLeaseLiabilityCurrent") or 0.0)
    return None


def _borrowings_at(inst: Dict[str, Dict[dt.date, float]], d: dt.date) -> Optional[float]:
    """Borrowings plus finance leases on one balance-sheet date; None if no borrowing line is tagged."""
    def v(tag: str) -> Optional[float]:
        return inst.get(tag, {}).get(d)

    leases = _leases_at(inst, d)
    leases_inside = False
    ltd = v("LongTermDebt")                      # total long-term debt, current maturities included
    has_current_ltd = ltd is not None
    if ltd is None:
        nc, cur = v("LongTermDebtNoncurrent"), v("LongTermDebtCurrent")
        if nc is None and cur is None:
            nc = v("LongTermDebtAndCapitalLeaseObligations")
            cur = v("LongTermDebtAndCapitalLeaseObligationsCurrent")
            leases_inside = nc is not None or cur is not None
        if nc is not None or cur is not None:
            ltd = (nc or 0.0) + (cur or 0.0)
            has_current_ltd = cur is not None
    short = v("ShortTermBorrowings")
    if short is None:
        short = v("CommercialPaper")
    if short is None and v("DebtCurrent") is not None:
        if v("LongTermDebtCurrent") is not None:
            short = max(0.0, v("DebtCurrent") - v("LongTermDebtCurrent"))
        elif not has_current_ltd:
            short = v("DebtCurrent")             # current maturities and short-term borrowings together
    parts = [x for x in (ltd, short) if x is not None]
    if parts:
        return float(sum(parts)) + (0.0 if leases_inside else (leases or 0.0))
    for tag in TOTAL_DEBT_TAGS:
        if v(tag) is not None:
            includes_leases = tag != "DebtLongtermAndShorttermCombinedAmount"
            return float(v(tag)) + (0.0 if includes_leases else (leases or 0.0))
    other = []
    for totals, groups in OTHER_DEBT_FAMILIES:
        total = next((v(t) for t in totals if v(t) is not None), None)
        if total is None:
            pieces = [next((v(t) for t in g if v(t) is not None), None) for g in groups]
            pieces = [p for p in pieces if p is not None]
            total = float(sum(pieces)) if pieces else None
        if total is not None:
            other.append(total)
    if other:
        return float(sum(other)) + (leases or 0.0)
    return None


def balance_sheet(gaap: Dict[str, Any], today: dt.date) -> Dict[str, Any]:
    """Assets and equity at the latest balance-sheet date, and debt / assets.

    Debt is read at the latest date. If no borrowing line is tagged there (some companies tag debt only
    at fiscal year-end, or only with segment detail in quarters), the most recent earlier balance sheet
    within DEBT_LOOKBACK_DAYS is used, with its own assets. A company that tagged no borrowings for
    longer than that counts as debt-free, but only if equity is at least 30% of assets; otherwise
    debt stays unknown and the company is not scored.
    """
    assets = _instants(gaap, "Assets")
    if not assets:
        return {"status": "no_assets"}
    D = max(assets)
    if (today - D).days > config.MAX_FILING_AGE_DAYS:
        return {"status": "stale", "date": D.isoformat()}
    inst = {t: _instants(gaap, t) for t in EQUITY_TAGS + BORROWING_TAGS + LEASE_TAGS + CASH_TAGS
            + SHORT_INVESTMENT_TAGS}
    equity = next((inst[t][D] for t in EQUITY_TAGS if D in inst[t]), None)
    equity_total = next((inst[t][D] for t in TOTAL_EQUITY_TAGS if D in inst[t]), None)
    cash = next((inst[t][D] for t in CASH_TAGS if D in inst[t]), None)
    short_inv = next((inst[t][D] for t in SHORT_INVESTMENT_TAGS if D in inst[t]), None)
    cash_total = None if cash is None and short_inv is None else (cash or 0.0) + (short_inv or 0.0)

    debt, debt_date, basis = _borrowings_at(inst, D), D, "latest balance sheet"
    if debt is None:
        window = sorted({d for t in BORROWING_TAGS for d in inst[t]
                         if d < D and (D - d).days <= config.DEBT_LOOKBACK_DAYS}, reverse=True)
        for d in window:
            if d in assets and _borrowings_at(inst, d) is not None:
                debt, debt_date, basis = _borrowings_at(inst, d), d, "earlier balance sheet"
                break
        mostly_equity = (equity_total is not None and assets[D] > 0
                         and 1.0 - equity_total / assets[D] <= config.DEBT_FREE_MAX_NONEQUITY)
        if debt is None and not window and mostly_equity:
            debt, basis = (_leases_at(inst, D) or 0.0), "no borrowings reported"
    base = assets[debt_date]
    return {"status": "ok", "date": D.isoformat(), "assets": assets[D], "equity": equity, "debt": debt,
            "debt_date": debt_date.isoformat() if debt is not None else None, "debt_basis": basis,
            "da": debt / base if (debt is not None and base > 0) else None, "cash": cash_total}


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
    for tag in SHARE_COUNT_TAGS:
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


def cover_share_counts(company_facts: Dict[str, Any]) -> List[Tuple[dt.date, float, str]]:
    """Cover-page share counts, one per filing: (count date, all classes summed, filed date), oldest first.
    Cover counts are never restated, so counts from different years are comparable after splits."""
    dei = (company_facts.get("facts") or {}).get("dei") or {}
    items = (((dei.get("EntityCommonStockSharesOutstanding") or {}).get("units") or {}).get("shares") or [])
    groups: Dict[str, Dict[str, Any]] = {}
    for f in items:
        if not (f.get("val") and f.get("accn") and f.get("end") and f.get("filed")):
            continue
        g = groups.setdefault(f["accn"], {"end": f["end"], "filed": f["filed"], "vals": set()})
        g["vals"].add((f["end"], float(f["val"])))
        g["end"], g["filed"] = max(g["end"], f["end"]), max(g["filed"], f["filed"])
    out = [(_d(g["end"]), sum(v for _, v in g["vals"]), g["filed"]) for g in groups.values()]
    return sorted(c for c in out if c[1] > 0)


def share_count_change(company_facts: Dict[str, Any], today: dt.date
                       ) -> Optional[Tuple[float, dt.date, float, dt.date]]:
    """(shares now, their date, shares about a year earlier, their date) from cover counts, or None.
    Not adjusted for splits: the caller divides by the split ratio between the two dates."""
    counts = cover_share_counts(company_facts)
    if not counts:
        return None
    now = max(counts, key=lambda c: (c[2], c[0]))
    if (today - _d(now[2])).days > config.MAX_FILING_AGE_DAYS:
        return None
    target = now[0] - dt.timedelta(days=365)
    near = [c for c in counts if abs((c[0] - target).days) <= 75]
    if not near:
        return None
    then = min(near, key=lambda c: (abs((c[0] - target).days), c[2]))
    return now[1], now[0], then[1], then[0]


def company_metrics(company_facts: Optional[Dict[str, Any]], today: dt.date) -> Dict[str, Any]:
    """Everything the screen needs for one company. Missing items are None, with reasons."""
    out: Dict[str, Any] = {"ni_ttm": None, "ocf_ttm": None, "assets": None, "debt": None, "da": None,
                           "equity": None, "shares": None, "period_end": None, "balance_date": None,
                           "debt_date": None, "ebit_ttm": None, "cash": None, "shares_now": None,
                           "shares_now_date": None, "shares_then": None, "shares_then_date": None,
                           "missing": [], "notes": {}}
    if not company_facts:
        out["missing"].append("no XBRL filings")
        return out
    gaap = (company_facts.get("facts") or {}).get("us-gaap") or {}
    if not gaap:
        out["missing"].append("no US GAAP facts")
        return out
    ni = ttm(gaap, NET_INCOME_TAGS, today)
    ocf = ttm(gaap, OCF_TAGS, today)
    bs = balance_sheet(gaap, today)
    shares, share_src = shares_outstanding(company_facts, today)
    out.update({
        "ni_ttm": ni.value if ni else None,
        "ocf_ttm": ocf.value if ocf else None,
        "period_end": max((f.period_end for f in (ni, ocf) if f), default=None),
        "assets": bs.get("assets"),
        "debt": bs.get("debt"),
        "da": bs.get("da"),
        "debt_date": bs.get("debt_date"),
        "equity": bs.get("equity"),
        "balance_date": bs.get("date"),
        "shares": shares,
        "share_source": share_src,
        "cash": bs.get("cash"),
    })
    if share_src == "cover" and shares:
        # The cover count is as of its own date; screen.build_table applies later splits and checks its unit.
        counts = cover_share_counts(company_facts)
        newest = max(counts, key=lambda c: (c[2], c[0])) if counts else None
        if newest is not None and abs(newest[1] - shares) <= 1e-6 * shares:
            out["shares_date"] = newest[0].isoformat()
            out["share_history"] = [[c[0].isoformat(), c[1]] for c in counts
                                    if c is not newest and (newest[0] - c[0]).days <= 3 * 365]
    ebit = ttm(gaap, EBIT_TAGS, today)
    out["ebit_ttm"] = ebit.value if ebit else None
    change = share_count_change(company_facts, today)
    if change:
        out.update({"shares_now": change[0], "shares_now_date": change[1].isoformat(),
                    "shares_then": change[2], "shares_then_date": change[3].isoformat()})
    if out["period_end"] is not None:
        out["period_end"] = out["period_end"].isoformat()
    for key, label in (("ni_ttm", "net income"), ("ocf_ttm", "operating cash flow"), ("assets", "total assets"),
                       ("debt", "debt"), ("equity", "equity"), ("shares", "shares outstanding")):
        if out[key] is None:
            out["missing"].append(label)
    if bs.get("status") == "stale":
        out["missing"].append("balance sheet older than 200 days")
    # Diagnostics for the job log: what the filing does report when an item is missing.
    if ni is None:
        out["notes"]["net income"] = f"tags {_fresh_tags(gaap, today, ('NetIncome', 'ProfitLoss'))}"
    if ocf is None:
        out["notes"]["operating cash flow"] = f"tags {_fresh_tags(gaap, today, ('OperatingActivities',))}"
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
    """Latest balance-sheet date of each borrowing or lease tag the company has used (newest six)."""
    seen = {t: max(v).isoformat() for t in BORROWING_TAGS + LEASE_TAGS if (v := _instants(gaap, t))}
    return dict(sorted(seen.items(), key=lambda kv: kv[1], reverse=True)[:6])


def _event_rows(cols: Dict[str, Any], cik: int, since: dt.date) -> List[Dict[str, Any]]:
    """8-K filings and late-filing notices on or after `since` in one block of SEC's filing columns."""
    forms = cols.get("form") or []
    dates = cols.get("filingDate") or []
    items = cols.get("items") or []
    accns = cols.get("accessionNumber") or []
    out = []
    for i, form in enumerate(forms):
        if form not in EVENT_FORMS or i >= len(dates):
            continue
        filed = _d(dates[i])
        if filed < since:
            continue
        its = [form] if form.startswith("NT ") else \
            [x.strip() for x in str(items[i] if i < len(items) else "").split(",") if x.strip()]
        accn = accns[i] if i < len(accns) else ""
        url = FILING_INDEX_URL.format(cik=cik, folder=accn.replace("-", ""), accn=accn) if accn else None
        out.append({"date": filed.isoformat(), "items": its, "accn": accn, "url": url})
    return out


def recent_8k_items(submissions: Optional[Dict[str, Any]], since: dt.date) -> List[Dict[str, Any]]:
    """8-K filings and late-filing notices on or after `since`: [{date, items:[...], accn, url}]. A notice
    (form NT 10-K or NT 10-Q) comes through with its form name as its one item. Reads the latest block of
    filings (at least the last year), which is enough for a check that runs every week."""
    if not submissions:
        return []
    recent = ((submissions.get("filings") or {}).get("recent")) or {}
    return _event_rows(recent, int(submissions.get("cik") or 0), since)


def event_history(client: "SecClient", cik: int, since: dt.date, keep: Optional[Iterable[str]] = None,
                  submissions: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """Every 8-K and late-filing notice since `since` that carries one of the `keep` items (default: the
    sell and alert items in config), oldest first. Reads SEC's older pages of the filing history too, so
    the historical test can replay the weekly event check over many years."""
    keep = set(keep) if keep is not None else set(config.SELL_EVENT_ITEMS) | set(config.ALERT_EVENT_ITEMS)
    subs = submissions if submissions is not None else client.submissions(int(cik))
    if not subs:
        return []
    rows = recent_8k_items(subs, since)
    for page in (subs.get("filings") or {}).get("files") or []:
        to = page.get("filingTo")
        if to and _d(to) < since:
            continue
        older = client.get_json(SUBMISSIONS_PAGE_URL.format(name=page["name"])) or {}
        rows += _event_rows(older, int(cik), since)
    seen, out = set(), []
    for r in sorted(rows, key=lambda r: (r["date"], r["accn"])):
        its = [i for i in r["items"] if i in keep]
        if its and r["accn"] not in seen:
            seen.add(r["accn"])
            out.append(dict(r, items=its))
    return out


def ticker_map(listing: Optional[Dict[str, Any]]) -> Dict[int, List[str]]:
    """CIK -> its tickers, as Yahoo spells them (BRK.B -> BRK-B), from SEC's company_tickers.json."""
    out: Dict[int, List[str]] = {}
    for v in (listing or {}).values():
        try:
            cik, t = int(v["cik_str"]), str(v["ticker"]).strip().upper().replace(".", "-")
        except (KeyError, TypeError, ValueError):
            continue
        if t and t not in out.setdefault(cik, []):
            out[cik].append(t)
    return out
