"""
SEC EDGAR access and the numbers the quality gate needs.

All figures come from companies' own XBRL filings (companyfacts API). Flow items (net income,
operating cash flow) are trailing twelve months; balance-sheet items (assets, debt, equity) are taken
at the latest balance-sheet date.
"""
from __future__ import annotations

import datetime as dt
import html
import logging
import os
import re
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
ANNUAL_FORMS = ("10-K", "10-K405", "10-KT")                          # an annual report, for the late-report check
FILING_INDEX_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{folder}/{accn}-index.htm"
FILING_DOC_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{folder}/{doc}"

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
# Banks (rules 2.2). Loans are tagged under the first name since 2020 (current expected credit losses) and
# under the second before; each date takes the first tag in this order that it has (gross loans first).
BANK_NI_TAGS = ("NetIncomeLossAvailableToCommonStockholdersBasic", "NetIncomeLoss", "ProfitLoss")
GOODWILL_TAGS = ("Goodwill",)
INTANGIBLE_TAGS = ("IntangibleAssetsNetExcludingGoodwill", "FiniteLivedIntangibleAssetsNet", "OtherIntangibleAssetsNet")
HTM_COST_TAGS = ("DebtSecuritiesHeldToMaturityExcludingAccruedInterestAfterAllowanceForCreditLoss",
                 "HeldToMaturitySecurities", "DebtSecuritiesHeldToMaturityAmortizedCostAfterAllowanceForCreditLoss",
                 "DebtSecuritiesHeldToMaturityExcludingAccruedInterestBeforeAllowanceForCreditLoss")
HTM_FAIR_TAGS = ("HeldToMaturitySecuritiesFairValue",)
HTM_LOSS_TAGS = ("HeldToMaturitySecuritiesAccumulatedUnrecognizedHoldingLoss",)
HTM_GAIN_TAGS = ("HeldToMaturitySecuritiesAccumulatedUnrecognizedHoldingGain",)
LOAN_TAGS = ("FinancingReceivableExcludingAccruedInterestBeforeAllowanceForCreditLoss",
             "LoansAndLeasesReceivableNetOfDeferredIncome", "LoansAndLeasesReceivableGrossCarryingAmount",
             "NotesReceivableGross", "FinancingReceivableExcludingAccruedInterestAfterAllowanceForCreditLoss",
             "LoansAndLeasesReceivableNetReportedAmount")
DEPOSIT_TAGS = ("Deposits",)
BANK_TAGS = (BANK_NI_TAGS + GOODWILL_TAGS + INTANGIBLE_TAGS + HTM_COST_TAGS + HTM_FAIR_TAGS + HTM_LOSS_TAGS
             + HTM_GAIN_TAGS + LOAN_TAGS + DEPOSIT_TAGS)
BANK_LOOKBACK_DAYS = 400   # goodwill, intangibles or a held-to-maturity book last tagged this long ago still count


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

    def get_text(self, url: str) -> Optional[str]:
        """A document's text, None when SEC has no such document (404); FetchError after repeated failures."""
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
                    return r.text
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
    """8-K filings, late-filing notices and annual reports on or after `since` in one block of SEC's filing
    columns. A notice or an annual report comes through with its form name as its one item ("10-K" for every
    annual form), which the late-report check reads."""
    forms = cols.get("form") or []
    dates = cols.get("filingDate") or []
    items = cols.get("items") or []
    accns = cols.get("accessionNumber") or []
    docs = cols.get("primaryDocument") or []
    out = []
    for i, form in enumerate(forms):
        annual = form in ANNUAL_FORMS
        if (form not in EVENT_FORMS and not annual) or i >= len(dates):
            continue
        filed = _d(dates[i])
        if filed < since:
            continue
        if annual:
            its = ["10-K"]
        elif form.startswith("NT "):
            its = [form]
        else:
            its = [x.strip() for x in str(items[i] if i < len(items) else "").split(",") if x.strip()]
        accn = accns[i] if i < len(accns) else ""
        folder = accn.replace("-", "")
        url = FILING_INDEX_URL.format(cik=cik, folder=folder, accn=accn) if accn else None
        doc = docs[i] if i < len(docs) else ""
        row = {"date": filed.isoformat(), "items": its, "accn": accn, "url": url, "form": form}
        if doc and accn:
            row["doc_url"] = FILING_DOC_URL.format(cik=cik, folder=folder, doc=doc)
        out.append(row)
    return out


def recent_8k_items(submissions: Optional[Dict[str, Any]], since: dt.date) -> List[Dict[str, Any]]:
    """8-K filings, late-filing notices and annual reports on or after `since`: [{date, items:[...], accn,
    url, form, doc_url}]. A notice (form NT 10-K or NT 10-Q) comes through with its form name as its one item,
    an annual report with "10-K". Reads the latest block of filings (at least the last year), which is
    enough for a check that runs every day."""
    if not submissions:
        return []
    recent = ((submissions.get("filings") or {}).get("recent")) or {}
    return _event_rows(recent, int(submissions.get("cik") or 0), since)


def event_history(client: "SecClient", cik: int, since: dt.date, keep: Optional[Iterable[str]] = None,
                  submissions: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """Every 8-K, late-filing notice and annual report since `since` that carries one of the `keep` items
    (default: the sell and alert items in config, and "10-K" for the late-report check), oldest first. Reads
    SEC's older pages of the filing history too, so the historical test can replay the daily check."""
    keep = set(keep) if keep is not None else (set(config.SELL_EVENT_ITEMS) | set(config.ALERT_EVENT_ITEMS)
                                               | {"10-K"})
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


EXCHANGES_URL = "https://www.sec.gov/files/company_tickers_exchange.json"   # ticker and listing exchange
TV_EXCHANGES = {"NYSE": "NYSE", "NASDAQ": "NASDAQ"}        # SEC's exchange name -> TradingView's prefix


def exchange_map(listing: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """Ticker, as Yahoo spells it (BF.B -> BF-B), -> its listing exchange as TradingView writes it (NYSE or
    NASDAQ), from SEC's company_tickers_exchange.json. Other venues (Cboe, OTC, none) are left out, so the
    site links the bare ticker for them."""
    out: Dict[str, str] = {}
    fields = list((listing or {}).get("fields") or [])
    try:
        ti, ei = fields.index("ticker"), fields.index("exchange")
    except ValueError:
        return out
    for row in (listing or {}).get("data") or []:
        try:
            t, e = str(row[ti]).strip().upper().replace(".", "-"), str(row[ei] or "").strip().upper()
        except (IndexError, TypeError):
            continue
        if t and e in TV_EXCHANGES and t not in out:
            out[t] = TV_EXCHANGES[e]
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


# ----------------------------------------------------------------------------
# Banks (rules 2.2)
# ----------------------------------------------------------------------------
def _pooled(inst: Dict[str, Dict[dt.date, float]], tags: Tuple[str, ...]) -> Dict[dt.date, Tuple[float, str]]:
    """Each balance-sheet date's value from the first tag in `tags` that has the date, with that tag."""
    out: Dict[dt.date, Tuple[float, str]] = {}
    for t in tags:
        for d, v in inst.get(t, {}).items():
            out.setdefault(d, (v, t))
    return out


def _latest(series: Dict[dt.date, Any], d: dt.date, lookback_days: int) -> Optional[dt.date]:
    dates = [x for x in series if x <= d and (d - x).days <= lookback_days]
    return max(dates) if dates else None


def _years_before(d: dt.date, years: int) -> dt.date:
    try:
        return d.replace(year=d.year - years)
    except ValueError:                      # 29 February
        return d.replace(year=d.year - years, day=28)


def bank_balance(gaap: Dict[str, Any], today: dt.date) -> Dict[str, Any]:
    """A bank's marked capital and loan growth at its latest balance sheet.

    Marked capital = (equity - goodwill - other intangibles - unrealised loss on held-to-maturity securities)
    / (assets - goodwill - other intangibles). Losses on securities available for sale are in equity already.
    Goodwill and intangibles last tagged within BANK_LOOKBACK_DAYS count; none tagged counts as zero. The
    held-to-maturity loss is amortised cost minus fair value on the latest date both are tagged (else the
    unrecognised loss and gain tags); a bank that tags no held-to-maturity book in that window has none, and
    one that tags a book without its fair value cannot be measured. Loan growth is the yearly rate between
    the loans at the latest balance sheet and those three years earlier (within 45 days), on the same tag
    where it has both dates."""
    assets = _instants(gaap, "Assets")
    if not assets:
        return {"status": "no_assets"}
    D = max(assets)
    if (today - D).days > config.MAX_FILING_AGE_DAYS:
        return {"status": "stale", "date": D.isoformat()}
    tags = (EQUITY_TAGS + GOODWILL_TAGS + INTANGIBLE_TAGS + HTM_COST_TAGS + HTM_FAIR_TAGS + HTM_LOSS_TAGS
            + HTM_GAIN_TAGS + LOAN_TAGS + DEPOSIT_TAGS)
    inst = {t: _instants(gaap, t) for t in tags}
    look = BANK_LOOKBACK_DAYS
    equity = next((inst[t][D] for t in EQUITY_TAGS if D in inst[t]), None)

    def recent(tag_set: Tuple[str, ...]) -> float:
        pooled = _pooled(inst, tag_set)
        d = _latest(pooled, D, look)
        return float(pooled[d][0]) if d is not None else 0.0

    goodwill, intangibles = recent(GOODWILL_TAGS), recent(INTANGIBLE_TAGS)
    cost, fair = _pooled(inst, HTM_COST_TAGS), _pooled(inst, HTM_FAIR_TAGS)
    both = {d: None for d in cost if d in fair}
    d_both = _latest(both, D, look)
    htm_loss: Optional[float]
    if d_both is not None:
        htm_loss, htm_date, htm_basis = cost[d_both][0] - fair[d_both][0], d_both, "amortised cost - fair value"
    else:
        loss, gain = _pooled(inst, HTM_LOSS_TAGS), _pooled(inst, HTM_GAIN_TAGS)
        d_lg = _latest({**loss, **gain}, D, look)
        d_cost = _latest(cost, D, look)
        if d_lg is not None:
            htm_loss = (loss.get(d_lg, (0.0,))[0]) - (gain.get(d_lg, (0.0,))[0])
            htm_date, htm_basis = d_lg, "unrecognised loss - gain"
        elif d_cost is None or not cost[d_cost][0]:
            htm_loss, htm_date, htm_basis = 0.0, None, "no held-to-maturity book"
        else:
            htm_loss, htm_date, htm_basis = None, d_cost, "held-to-maturity fair value not tagged"
    base = assets[D] - goodwill - intangibles
    capital = None
    if equity is not None and htm_loss is not None and base > 0:
        capital = (equity - goodwill - intangibles - htm_loss) / base

    loans = _pooled(inst, LOAN_TAGS)
    d_now = _latest(loans, D, 120)
    loans_now = loans_then = growth = None
    d_then = None
    if d_now is not None:
        loans_now, tag = loans[d_now]
        target = _years_before(d_now, config.BANK_LOAN_YEARS)

        def near(series: Dict[dt.date, Any]) -> Optional[dt.date]:
            c = [d for d in series if abs((d - target).days) <= 45]
            return min(c, key=lambda d: (abs((d - target).days), d)) if c else None

        d_then = near(inst[tag])
        if d_then is not None:
            loans_then = inst[tag][d_then]
        else:
            d_then = near(loans)
            loans_then = loans[d_then][0] if d_then is not None else None
        if loans_then and loans_then > 0 and loans_now > 0 and d_then is not None and d_now > d_then:
            growth = (loans_now / loans_then) ** (365.25 / (d_now - d_then).days) - 1.0
    deposits = next((inst[t][D] for t in DEPOSIT_TAGS if D in inst[t]), None)
    return {"status": "ok", "date": D.isoformat(), "assets": assets[D], "equity": equity,
            "goodwill": goodwill, "intangibles": intangibles, "htm_loss": htm_loss,
            "htm_date": htm_date.isoformat() if htm_date else None, "htm_basis": htm_basis,
            "capital": capital, "loans": loans_now, "loans_date": d_now.isoformat() if d_now else None,
            "loans_then": loans_then, "loans_then_date": d_then.isoformat() if d_then else None,
            "loan_growth": growth, "deposits": deposits}


def bank_metrics(company_facts: Optional[Dict[str, Any]], today: dt.date) -> Dict[str, Any]:
    """What the bank group needs (rules 2.2): net income to common shareholders over 12 months, marked
    capital, three-year loan growth, and the share counts every company has. Missing items are listed."""
    out = company_metrics(company_facts, today)
    out.update({"bank": True, "capital": None, "loan_growth": None})
    gaap = ((company_facts or {}).get("facts") or {}).get("us-gaap") or {}
    if not gaap:
        return out
    ni = ttm(gaap, BANK_NI_TAGS, today)
    bb = bank_balance(gaap, today)
    out.update({k: bb.get(k) for k in ("capital", "loan_growth", "goodwill", "intangibles", "htm_loss",
                                       "htm_date", "htm_basis", "loans", "loans_date", "loans_then",
                                       "loans_then_date", "deposits")})
    out.update({"ni_ttm": ni.value if ni else None, "period_end": ni.period_end.isoformat() if ni else None,
                "assets": bb.get("assets"), "equity": bb.get("equity"), "balance_date": bb.get("date")})
    missing = []
    if out["ni_ttm"] is None:
        missing.append("net income to common shareholders")
    if bb.get("status") == "stale":
        missing.append("balance sheet older than 200 days")
    elif bb.get("status") != "ok":
        missing.append("total assets")
    else:
        if bb.get("equity") is None:
            missing.append("equity")
        if bb.get("htm_loss") is None:
            missing.append("held-to-maturity fair value")
        if bb.get("loans") is None:
            missing.append("loans")
        elif bb.get("loan_growth") is None:
            missing.append(f"loans {config.BANK_LOAN_YEARS} years earlier")
    if out.get("shares") is None:
        missing.append("shares outstanding")
    out["missing"] = missing
    return out


# ----------------------------------------------------------------------------
# Filing text: item 1.03 (bankruptcy or receivership), read before selling
# ----------------------------------------------------------------------------
_SCRIPTS = re.compile(r"(?is)<(script|style)\b[^>]*>.*?</\1\s*>")
_BREAKS = re.compile(r"(?i)<\s*/?\s*(br|p|div|tr|li|h[1-6]|table|center|blockquote)\b[^>]*>")
_TAGS = re.compile(r"(?s)<[^>]*>")


def plain_text(doc: Optional[str]) -> str:
    """A filing document as plain text: one line per paragraph, table row or line break."""
    if not doc:
        return ""
    t = _SCRIPTS.sub(" ", doc)
    t = _BREAKS.sub("\n", t)
    t = _TAGS.sub(" ", t)
    t = html.unescape(t).replace("\xa0", " ").replace("\u200b", "")
    t = re.sub(r"[ \t\r\f\v]+", " ", t)
    t = re.sub(r" *\n[\n ]*", "\n", t)
    return t.strip()


def filing_text(client: "SecClient", url: Optional[str]) -> Optional[str]:
    """Plain text of a filing's main document; None if SEC has no such document. FetchError on failure."""
    if not url:
        return None
    doc = client.get_text(url)
    return plain_text(doc) if doc is not None else None


def registrant_names(submissions: Optional[Dict[str, Any]]) -> List[str]:
    """The company's name in SEC's records and its former names (AMR Corp is now American Airlines Group)."""
    subs = submissions or {}
    names = [str(subs.get("name") or "")] + [str(f.get("name") or "") for f in subs.get("formerNames") or []]
    return [n for n in dict.fromkeys(n.strip() for n in names) if n]


_HEADING = re.compile(r"(?im)^[ \t*\-\u2022]*items?\s*(\d{1,2})\s*\.\s*(\d{2})\b")
_ANY_ITEM = re.compile(r"(?i)\bitems?\s*(\d{1,2})\s*\.\s*(\d{2})\b")
_TITLE_103 = re.compile(r"[\s.:,;\-\u2013\u2014()]*(?:and\s+\d\.\d\d\s*)?bankruptcy\s+or\s+receivership", re.I)
_OTHER_TITLES = re.compile(
    r"[\s.:,;\-\u2013\u2014()]*(entry\s+into|termination\s+of|completion\s+of|results\s+of\s+operations|"
    r"creation\s+of|regulation\s+fd|other\s+events|financial\s+statements|departure|amendments?\s+to|"
    r"submission\s+of|unregistered\s+sales|material\s+modification|changes?\s+in)", re.I)
_BK_WORDS = re.compile(r"bankrupt|chapter\s+(?:11|7|15)\b|receiver|insolven|reorgani[sz]|voluntary\s+petition", re.I)
_PLAN = re.compile(r"\b(?:entered|issued|entry\s+of)\b.{0,200}?\bconfirming\b|\bconfirmed\s+(?:the|its|their)\b.{0,80}?\bplan\b"
                   r"|\bplan\b.{0,80}?\b(?:was|has\s+been|is|were|have\s+been)\s+confirmed\b|\border\s+confirming\b",
                   re.I | re.S)
_FILED = re.compile(r"\b(?:filed|commenced)\b", re.I)
_PETITION = re.compile(r"voluntary\s+petition|petitions?\s+for\s+relief|chapter\s+(?:11|7|15)\b|bankruptcy|"
                       r"reorgani[sz]ation|receivership", re.I)
_NOTICE = re.compile(r"\b(?:expects?|expected|intends?|intended|plans?|planned|anticipates?|anticipated|will)\b"
                     r"[^.]{0,80}?\b(?:file\s+(?:for\s+(?:reorgani[sz]ation|bankruptcy|relief|protection)|"
                     r"(?:a\s+)?voluntary\s+petitions?)|commence\s+(?:a|the)\s+(?:voluntary\s+)?(?:case|cases|"
                     r"chapter\s+11))", re.I)
_RECEIVER = re.compile(r"(?:federal\s+deposit\s+insurance\s+corporation|\bfdic\b)[^.]{0,250}?\breceiver\b|"
                       r"\breceiver\b[^.]{0,250}?(?:federal\s+deposit\s+insurance\s+corporation|\bfdic\b)", re.I)
_GENERIC_REF = re.compile(r"\b(?:the\s+company|the\s+corporation|the\s+registrant|the\s+parent|we)\b", re.I)
_SUFFIX = r"(?:incorporated|corporation|company|holdings|group|corp|inc|co|ltd|plc|l\.?l\.?c|n\.?a)"
_SUFFIX_WORDS = {"incorporated", "corporation", "company", "holdings", "group", "corp", "inc", "co", "ltd",
                 "plc", "llc", "na", "the", "de", "new"}
_GENERIC_FIRST = {"the", "first", "american", "united", "general", "national", "new", "pacific", "international",
                  "global", "bank", "citizens", "southern", "western", "eastern", "northern", "north", "south",
                  "east", "west", "central", "capital", "financial", "energy", "royal", "standard", "public",
                  "service", "great", "fifth", "us", "u.s.", "america", "consolidated", "universal"}
_ABBREVIATIONS = ("inc", "corp", "co", "ltd", "no", "l.l.c", "llc", "u.s", "n.a", "jr", "sr", "mr", "ms", "dr",
                  "st", "plc", "s.a", "n.v", "u.s.a", "e.g", "i.e", "approx", "sec", "nos", "vs")


def _sentences(text: str) -> List[str]:
    """Sentences, not split after abbreviations such as Inc. or Corp."""
    out, start = [], 0
    for m in re.finditer(r"[.!?][\"\u201d\u2019)]*\s+(?=[A-Z\"\u201c(])", text):
        word = re.search(r"([A-Za-z.]+)$", text[start:m.start()])
        if word and word.group(1).lower().rstrip(".") in _ABBREVIATIONS:
            continue
        out.append(text[start:m.end()].strip())
        start = m.end()
    out.append(text[start:].strip())
    return [s for s in out if s]


def _name_core(name: str) -> str:
    """'AMR CORP /DE/' -> 'AMR'; 'PG&E CORP' -> 'PG&E'; 'US BANCORP \\DE\\' -> 'US BANCORP'."""
    n = re.sub(r"[/\\][A-Za-z]{2,5}[/\\]?", " ", name)
    words = [w for w in re.split(r"[\s,]+", n.strip()) if w]
    while words and words[-1].lower().strip(".") in _SUFFIX_WORDS:
        words.pop()
    return " ".join(words)


def _ref_patterns(names: Iterable[str]) -> List[re.Pattern]:
    pats, seen = [], set()
    for name in names:
        core = _name_core(name)
        if not core:
            continue
        forms = [core]
        first = core.split()[0]
        if len(core.split()) > 1 and first.lower() not in _GENERIC_FIRST and len(first) >= 3:
            forms.append(first)
        for f in forms:
            key = f.lower()
            if key in seen:
                continue
            seen.add(key)
            body = r"\s+".join(re.escape(w) for w in f.split())
            pats.append(re.compile(r"(?<![\w&])" + body + r"(?:\s*,?\s*" + _SUFFIX + r"\b\.?)?(?![\w&])", re.I))
    return pats


def _valid_ref(subject: str, start: int, end: int) -> bool:
    """A reference to the company that makes it the subject: not inside a definition in brackets or quotes,
    not possessive ("EchoStar's subsidiary"), not "a subsidiary of X", not followed by a capitalised word that
    names another company ("FirstEnergy Solutions")."""
    before, after = subject[:start], subject[end:]
    if before.count("(") > before.count(")"):
        return False
    if before.count("\u201c") > before.count("\u201d") or before.count('"') % 2 == 1:
        return False
    if re.match(r"\s*[\u2019']s\b", after):
        return False
    if re.search(r"(?:subsidiar(?:y|ies)|affiliates?)\s+of\s+(?:the\s+)?$", before, re.I):
        return False
    nxt = re.match(r"\s+([A-Z][\w&.\-]*)", after)
    if nxt and nxt.group(1).lower().strip(".") not in _SUFFIX_WORDS:
        return False
    return True


def _names_company(subject: str, pats: List[re.Pattern]) -> bool:
    cut = re.search(r"subsidiar", subject, re.I)
    limit = cut.start() if cut else len(subject)
    for pat in [_GENERIC_REF] + pats:
        for m in pat.finditer(subject):
            if m.start() < limit and _valid_ref(subject, m.start(), m.end()):
                return True
    return False


def item_section(text: str, item: str = "1.03") -> Tuple[Optional[str], bool]:
    """The text under a filing's item heading, and whether the heading carries the item's own title (for
    1.03, "Bankruptcy or Receivership"). The section ends at the next item heading; a heading shared with the
    next item ("Item 1.03 ... Item 8.01 Other Events") takes that item's text too. (None, False) if absent."""
    major, minor = item.split(".")

    def is_item(m: re.Match) -> bool:
        return int(m.group(1)) == int(major) and m.group(2) == minor

    heads = list(_HEADING.finditer(text))
    starts = [m for m in heads if is_item(m)]
    if not starts:                           # a heading run into the text: only with the item's own title
        starts = [m for m in _ANY_ITEM.finditer(text) if is_item(m) and item == "1.03"
                  and _TITLE_103.match(text, m.end())]
    if not starts:
        return None, False
    titled = [m for m in starts if item != "1.03" or _TITLE_103.match(text, m.end())]
    head = titled[0] if titled else starts[0]
    later = [m for m in heads if m.start() > head.end() and not is_item(m)]
    end = later[0].start() if later else len(text)
    body = text[head.end():end]
    if len(re.sub(r"\W+", "", body)) < 100 and len(later) > 1:
        end = later[1].start()
        body = text[head.end():end]
    elif len(re.sub(r"\W+", "", body)) < 100 and later:
        body = text[head.end():]
    return body, bool(titled)


def bankruptcy_kind(text: Optional[str], names: Iterable[str] = (), bank: bool = False) -> Tuple[str, str]:
    """What an 8-K's item 1.03 reports, read from the filing's text: (kind, the sentence that decided it).
    Kinds (config.BANKRUPTCY_KINDS): own (the company filed for bankruptcy), notice (it says it will),
    bank_closed (a bank holding company's bank was put into receivership), plan (a court confirmed a plan to
    leave bankruptcy), subsidiary (others filed), unrelated (no bankruptcy item in the text), unclear,
    unread. Only own, notice and bank_closed sell (config.BANKRUPTCY_SELL_KINDS)."""
    if not text:
        return "unread", ""
    section, titled = item_section(text, "1.03")
    if section is None:
        return "unrelated", ""
    if not titled and _OTHER_TITLES.match(section):
        return "unrelated", section[:200].strip()
    flat = re.sub(r"\s+", " ", section).strip()
    if not _BK_WORDS.search(flat):
        return "unrelated", flat[:200]
    sents = _sentences(flat)
    pats = _ref_patterns(names)
    for s in sents:
        if _PLAN.search(s):
            return "plan", s[:400]
    petition_by_others = None
    for s in sents:
        m = _FILED.search(s)
        if m and _PETITION.search(s[m.end():]):
            if _names_company(s[:m.start()], pats):
                return "own", s[:400]
            petition_by_others = petition_by_others or s
    for s in sents:
        m = _NOTICE.search(s)
        if m and _names_company(s[:m.start()], pats):
            return "notice", s[:400]
    if bank:
        m = _RECEIVER.search(flat)
        if m:
            return "bank_closed", flat[max(0, m.start() - 150):m.end() + 50]
    if petition_by_others:
        return "subsidiary", petition_by_others[:400]
    return "unclear", flat[:300]


def same_company(a: Optional[str], b: Optional[str]) -> bool:
    """Company names equal once case, punctuation and endings such as Inc., Corp. or & Co. are ignored
    ("JPMORGAN CHASE&CO" and "JPMorgan Chase & Co.")."""
    def key(n: Optional[str]) -> str:
        words = re.findall(r"[A-Z0-9]+", str(n or "").upper().replace("\u2019", "").replace("'", ""))
        while words and words[-1] in {"INC", "INCORPORATED", "CORP", "CORPORATION", "CO", "COMPANY", "LTD", "PLC",
                                      "GROUP", "THE", "DE", "NEW", "NA", "HOLDINGS"}:
            words.pop()
        while words and words[0] == "THE":
            words.pop(0)
        return "".join(words)
    ka, kb = key(a), key(b)
    return bool(ka) and ka == kb
