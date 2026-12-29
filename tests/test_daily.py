"""The daily check of 29 December 2026: sales at the next close, the bankruptcy-text check, the new sale
rules and their dry run, flags, and the FDIC failed-bank lookup."""
import datetime as dt

import numpy as np
import pandas as pd
import pytest

from invest import config, portfolio, run, sec
from invest.prices import Prices

DAY = dt.date(2027, 1, 20)          # a Wednesday


def holding(ticker="AAA", cik=1, bought="2026-12-16", sector="Industrials", value=10.0, price_date=DAY):
    return {"ticker": ticker, "cik": cik, "name": f"{ticker} Corp", "sector": sector, "bought_on": bought,
            "value": value, "growth": 1.1, "price_date": price_date.isoformat(), "status": "hold"}


def state_with(*positions):
    st = portfolio.new_state(dt.date(2026, 12, 16))
    st["positions"] = list(positions)
    st["cash"] = 0.0
    return st


def filing(date, items, accn, kind=None):
    f = {"date": date, "items": items, "accn": accn, "url": f"https://sec/{accn}"}
    if kind:
        f["kind"] = kind
    return f


# --------------------------------------------------------------------------- sales at the next close
def test_a_restatement_is_sold_at_the_next_close_not_today():
    p = holding()
    st = state_with(p)
    out = portfolio.daily_check(st, DAY, {"AAA": [filing("2027-01-20", ["4.02"], "r1")]})
    assert [s["ticker"] for s in out["selling"]] == ["AAA"] and st["positions"] == [p]
    assert p["pending_sale"]["decided"] == DAY.isoformat() and st["alerts"][-1]["action"] == "selling"
    portfolio.book_pending(st, DAY)                      # no newer close yet: still held
    assert st["positions"] == [p]
    p["price_date"], p["value"] = "2027-01-21", 9.0      # the next close
    portfolio.book_pending(st, dt.date(2027, 1, 21))
    assert st["positions"] == [] and st["cash"] == pytest.approx(9.0)
    assert st["closed"][0]["sold_on"] == "2027-01-21" and st["closed"][0]["reason"].startswith("8-K item 4.02")
    out = portfolio.daily_check(st, DAY, {"AAA": [filing("2027-01-20", ["4.02"], "r1")]})
    assert out["selling"] == [] and len(st["alerts"]) == 1                    # once per filing


def test_bankruptcy_items_sell_only_on_the_companys_own_filing():
    ps = [holding("OWN", 1), holding("NOT", 2), holding("SUB", 3), holding("PLAN", 4), holding("RAW", 5)]
    st = state_with(*ps)
    ev = {"OWN": [filing("2027-01-19", ["1.03", "9.01"], "a1", "own")],
          "NOT": [filing("2027-01-19", ["1.03"], "a2", "notice")],
          "SUB": [filing("2027-01-19", ["1.03"], "a3", "subsidiary")],
          "PLAN": [filing("2027-01-19", ["1.03"], "a4", "plan")],
          "RAW": [filing("2027-01-19", ["1.03"], "a5")]}                      # text not read: flagged
    out = portfolio.daily_check(st, DAY, ev)
    assert sorted(s["ticker"] for s in out["selling"]) == ["NOT", "OWN"]
    assert sorted(f["ticker"] for f in out["flags"]) == ["PLAN", "RAW", "SUB"]
    kinds = {a["ticker"]: (a["kind"], a["action"]) for a in st["alerts"]}
    assert kinds["SUB"] == ("subsidiary", "check") and kinds["RAW"] == ("unread", "check")
    assert kinds["OWN"] == ("own", "selling")


def test_late_annual_report_rule_and_its_dry_run():
    notice = filing("2027-01-04", ["NT 10-K"], "n1")
    deadline = portfolio.nt_deadline(dt.date(2027, 1, 4))
    assert deadline == dt.date(2027, 1, 19)
    st = state_with(holding())
    out = portfolio.daily_check(st, deadline, {"AAA": [notice]}, sell_new=True)
    assert out["selling"] == [] and out["flags"][0]["item"] == "NT 10-K"      # flagged, still within grace
    out = portfolio.daily_check(st, DAY, {"AAA": [notice]}, sell_new=False)
    assert out["would_sell"] and "grace period" in out["would_sell"][0]["reason"] and not st["positions"][0].get("pending_sale")
    assert portfolio.daily_check(st, DAY, {"AAA": [notice]}, sell_new=False)["would_sell"] == []   # said once
    filed = filing("2027-01-20", ["10-K"], "k1")                             # filed a day late, before the run
    st2 = state_with(holding())
    assert portfolio.daily_check(st2, DAY, {"AAA": [notice, filed]})["selling"] == []
    st3 = state_with(holding())
    out = portfolio.daily_check(st3, DAY, {"AAA": [notice]}, sell_new=True)
    assert out["selling"] and st3["positions"][0]["pending_sale"]["rule"] == "NT 10-K n1"
    assert portfolio.nt_deadline(dt.date(2027, 1, 1)) == dt.date(2027, 1, 18)  # 16 Jan is a Saturday


def test_leaving_the_index_needs_two_trading_days_and_a_readable_list():
    p = holding()
    st = state_with(p)
    gone = lambda q: False
    portfolio.daily_check(st, DAY, {}, present=gone)
    portfolio.daily_check(st, DAY, {}, present=gone)                          # same close (a weekend run)
    assert not p.get("pending_sale") and p["absent_days"] == [DAY.isoformat()]
    portfolio.daily_check(st, DAY + dt.timedelta(days=1), {}, present=None)    # list not read: no change
    portfolio.daily_check(st, DAY + dt.timedelta(days=1), {}, present=lambda q: True)
    assert "absent_days" not in p                                             # back in the list: reset
    portfolio.daily_check(st, DAY, {}, present=gone)
    out = portfolio.daily_check(st, DAY + dt.timedelta(days=1), {}, present=gone)
    assert out["selling"][0]["reason"].startswith("left the S&P 500") and p["pending_sale"]["fallback"] == "last"


def test_a_failed_bank_is_booked_at_zero_without_a_price():
    p = holding("SIVB", 7, sector=config.BANK_GROUP)
    st = state_with(p)
    out = portfolio.daily_check(st, DAY, {}, failed_banks={7: {"date": "2027-01-20", "name": "Silicon Valley Bank"}})
    assert out["selling"] and p["pending_sale"]["fallback"] == "zero"
    market = DAY
    for i in range(config.PENDING_MAX_RUNS):
        market += dt.timedelta(days=1)
        portfolio.book_pending(st, market)
        portfolio.book_pending(st, market)                                    # a second run on the same close
    assert st["positions"] == [] and st["cash"] == 0.0 and st["closed"][0]["return"] == -1.0
    assert "booked at zero" in st["closed"][0]["reason"] and st["actions"][-1]["zero"] is True
    old = holding("OLD", 8, sector=config.BANK_GROUP, bought="2027-02-01")
    st2 = state_with(old)
    assert portfolio.daily_check(st2, DAY, {}, failed_banks={8: {"date": "2027-01-20", "name": "X"}})["selling"] == []


# --------------------------------------------------------------------------- the bankruptcy-text check
CASES = {
    "own": ("Item 1.03 Bankruptcy or Receivership.\nOn November 29, 2011, AMR Corporation (\u201cAMR\u201d) and "
            "certain of its direct and indirect domestic subsidiaries (collectively with AMR, the \u201cDebtors\u201d) "
            "filed voluntary petitions for relief under Chapter 11 of title 11 of the United States Code.\n"
            "Item 7.01 Regulation FD Disclosure.\nOther text.", ["American Airlines Group Inc.", "AMR CORP /DE/"]),
    "own-first-word": ("Item 1.03 Bankruptcy or Receivership\nOn April 13, 2016, Peabody and a majority of "
                       "Peabody\u2019s wholly owned domestic subsidiaries filed voluntary petitions for reorganization "
                       "under Chapter 11.", ["PEABODY ENERGY CORP"]),
    "subsidiary": ("Item 1.03. Bankruptcy or Receivership.\nOn March 31, 2018, FirstEnergy Solutions Corp. "
                   "(\u201cFES\u201d), together with its subsidiaries, each wholly owned subsidiaries of FirstEnergy "
                   "Corp. (\u201cFirstEnergy\u201d), filed voluntary petitions under Chapter 11.", ["FIRSTENERGY CORP"]),
    "subsidiary-possessive": ("Item 1.03 Bankruptcy or Receivership.\nOn July 28, 2026, EchoStar Corporation\u2019s "
                              "(\u201cEchoStar\u201d) subsidiary Hughes Satellite Systems Corporation and certain of its "
                              "subsidiaries filed voluntary petitions for relief under chapter 11.", ["EchoStar CORP"]),
    "notice": ("Item 1.03 Bankruptcy or Receivership.\nItem 8.01 Other Events.\nOn January 14, 2019, PG&E "
               "Corporation (the \u201cCorporation\u201d) announced that the Corporation and the Utility currently "
               "expect that they will file for reorganization under Chapter 11 on or about January 29, 2019.\n"
               "Item 9.01 Financial Statements and Exhibits.", ["PG&E CORP"]),
    "plan": ("Item 1.03 Bankruptcy or Receivership.\nAs previously disclosed, on June 28, 2020, the Company filed "
             "voluntary petitions. On January 13, 2021, the Court entered an order (the \u201cConfirmation Order\u201d) "
             "confirming the Plan.", ["CHESAPEAKE ENERGY CORP"]),
    "mislabelled": ("Item 1.03 Entry into a Material Definitive Agreement.\nOn January 12, 2012, AT&T Inc. entered "
                    "into a credit agreement. Events of default include bankruptcy.", ["AT&T INC."]),
    "absent": ("Item 8.01 Other Events.\nThe merger was announced.", ["DUKE ENERGY CORP"]),
}
WANT = {"own": "own", "own-first-word": "own", "subsidiary": "subsidiary", "subsidiary-possessive": "subsidiary",
        "notice": "notice", "plan": "plan", "mislabelled": "unrelated", "absent": "unrelated"}


@pytest.mark.parametrize("case", sorted(CASES))
def test_bankruptcy_text_check(case):
    text, names = CASES[case]
    assert sec.bankruptcy_kind(text, names)[0] == WANT[case]


def test_bankruptcy_text_check_for_banks_and_unread_texts():
    text = ("Item 1.03 Bankruptcy or Receivership.\nOn March 10, 2023, the California Department of Financial "
            "Protection and Innovation closed Silicon Valley Bank and appointed the Federal Deposit Insurance "
            "Corporation as receiver.")
    assert sec.bankruptcy_kind(text, ["SVB FINANCIAL GROUP"], bank=True)[0] == "bank_closed"
    assert sec.bankruptcy_kind(text, ["SVB FINANCIAL GROUP"], bank=False)[0] == "unclear"
    assert sec.bankruptcy_kind(None)[0] == "unread"
    assert set(config.BANKRUPTCY_SELL_KINDS) == {"own", "notice", "bank_closed"}


def test_plain_text_and_names():
    html = ("<html><style>p{x}</style><p><b>Item&nbsp;1.03</b> Bankruptcy or Receivership.</p>"
            "<p>On X, the Company filed.</p><table><tr><td>a</td><td>b</td></tr></table></html>")
    assert sec.plain_text(html) == "Item 1.03 Bankruptcy or Receivership.\nOn X, the Company filed.\na b"
    subs = {"name": "American Airlines Group Inc.", "formerNames": [{"name": "AMR CORP /DE/"}, {"name": ""}]}
    assert sec.registrant_names(subs) == ["American Airlines Group Inc.", "AMR CORP /DE/"]
    assert sec.same_company("JPMORGAN CHASE&CO", "JPMorgan Chase & Co.")
    assert not sec.same_company("FIRST REPUBLIC BANK", "First Horizon")


def test_filing_rows_carry_the_main_document():
    subs = {"cik": 7, "filings": {"recent": {"form": ["8-K", "10-K"], "filingDate": ["2027-01-19", "2027-01-10"],
                                             "items": ["1.03", ""], "accessionNumber": ["0000000007-27-000001", "k"],
                                             "primaryDocument": ["x8k.htm", "k.htm"]}}}
    rows = sec.recent_8k_items(subs, dt.date(2027, 1, 1))
    assert rows[0]["doc_url"] == "https://www.sec.gov/Archives/edgar/data/7/000000000727000001/x8k.htm"
    assert rows[1]["items"] == ["10-K"] and rows[1]["form"] == "10-K"


# --------------------------------------------------------------------------- flags and the FDIC lookup
def prices_for(values: dict, dividends: dict = None, days=None):
    days = days if days is not None else pd.bdate_range(end="2027-01-20", periods=len(next(iter(values.values()))))
    adj = pd.DataFrame(values, index=days)
    div = pd.DataFrame(0.0, index=days, columns=adj.columns)
    for t, pts in (dividends or {}).items():
        for d, v in pts.items():
            div.loc[pd.Timestamp(d), t] = v
    return Prices(close=adj.copy(), adj=adj, missing=[], splits=pd.DataFrame(0.0, index=days, columns=adj.columns),
                  dividends=div)


def test_price_fall_flag_once():
    n = 30
    spy = np.full(n, 100.0)
    fall = np.r_[np.full(n - 3, 50.0), [45.0, 40.0, 35.0]]
    px = prices_for({"SPY": spy, "AAA": fall})
    st = state_with(holding())
    flags = run.price_flags(st, px, DAY)
    assert len(flags) == 1 and flags[0]["ticker"] == "AAA" and "fell -30%" in flags[0]["what"]
    assert run.price_flags(st, px, DAY) == []


def test_dividend_cut_and_late_flags():
    days = pd.bdate_range("2025-12-01", "2027-01-20")
    n = len(days)
    quarterly = {"2026-01-15": 1.0, "2026-04-15": 1.0, "2026-07-15": 1.0, "2026-10-15": 0.3}
    px = prices_for({"SPY": np.full(n, 100.0), "AAA": np.full(n, 50.0)}, {"AAA": quarterly}, days)
    st = state_with(holding())
    flags = run.price_flags(st, px, DAY)
    assert [f["what"].split()[0] for f in flags] == ["dividend"]              # cut to under half
    late = {"2026-01-15": 1.0, "2026-04-15": 1.0, "2026-07-15": 1.0}
    px2 = prices_for({"SPY": np.full(n, 100.0), "AAA": np.full(n, 50.0)}, {"AAA": late}, days)
    flags2 = run.price_flags(state_with(holding()), px2, DAY)
    assert len(flags2) == 1 and "stopped?" in flags2[0]["what"]


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


class FakeFdic:
    def __init__(self, failures, institutions):
        self.failures, self.institutions = failures, institutions

    def get(self, url, timeout=None, params=None):
        if url == config.FDIC_FAILURES_URL:
            return FakeResponse({"data": [{"data": f} for f in self.failures]})
        cert = int(params["filters"].split(":")[1])
        return FakeResponse({"data": [{"data": i} for i in self.institutions if i["CERT"] == cert]})


def test_failed_bank_lookup_matches_the_holding_company():
    st = state_with(holding("SIVB", 7, bought="2022-09-16", sector=config.BANK_GROUP),
                    holding("JPM", 9, bought="2022-09-16", sector=config.BANK_GROUP), holding("MSFT", 3))
    st["positions"][0]["name"] = "SVB Financial"
    fdic = FakeFdic([{"NAME": "SILICON VALLEY BANK", "CERT": 24735, "FAILDATE": "3/10/2023"},
                     {"NAME": "SIGNATURE BANK", "CERT": 57053, "FAILDATE": "3/12/2023"}],
                    [{"NAME": "Silicon Valley Bank", "NAMEHCR": "SVB FINANCIAL GROUP", "CERT": 24735},
                     {"NAME": "Signature Bank", "NAMEHCR": "", "CERT": 57053}])
    got, warnings = run.failed_banks(st, {7: ["SVB FINANCIAL GROUP"], 9: ["JPMORGAN CHASE & CO"]}, session=fdic)
    assert got == {7: {"date": "2023-03-10", "name": "Silicon Valley Bank"}} and warnings == []
    assert run.failed_banks(state_with(holding()), {}, session=fdic) == ({}, [])      # no bank held: no request


def test_owner_note_lists_sales_dry_run_and_flags():
    title, body = run.owner_note(DAY, "Daily update done.", True, False, [], [], [],
                                 selling=[{"ticker": "AAA", "name": "A", "reason": "8-K item 4.02: x"}],
                                 would_sell=[{"ticker": "BBB", "name": "B", "reason": "left the S&P 500"}],
                                 flags=[{"ticker": "CCC", "what": "fell -30% against SPY"}])
    assert title.endswith("1 sale at the next close, 1 dry-run sale, 1 price or dividend flag")
    assert "### Selling at the next close" in body and "### Dry run" in body and "nothing is sold on a flag" in body


# --------------------------------------------------------------------------- the historical test, daily
def test_simulate_replays_the_daily_check():
    from invest import backtest as bt
    from invest import rules as R
    from tests.test_backtest import synthetic_facts
    rows = [{"ticker": f"T{i}", "name": f"Company {i}", "sector": ["Industrials", "Health Care", "Energy"][i % 3],
             "sub_industry": "", "cik": i, "source": "test"} for i in range(1, 31)]
    uni = pd.DataFrame(rows)

    def universe_on(day):
        df = uni.copy()
        df.attrs["members"] = 30
        return df

    facts = {i: bt.slim(synthetic_facts(i)) for i in range(1, 31)}
    idx = pd.bdate_range("2010-06-01", "2013-06-28")
    t = np.arange(len(idx))
    data = {tk: 50 + 0.02 * t * (1 + (j % 5) / 10) for j, tk in enumerate(uni["ticker"])}
    data["SPY"] = 100 + 0.03 * t
    adj = pd.DataFrame(data, index=idx)
    hp = bt.HistPrices(adj, adj.copy(), adj.copy(), pd.DataFrame(0.0, index=idx, columns=adj.columns))
    reviews = [dt.date(2012, 3, 15), dt.date(2012, 9, 15), dt.date(2013, 3, 15)]
    end = dt.date(2013, 6, 28)
    base = bt.simulate(reviews, end, universe_on, facts, hp, R.V2_1, daily=True, members=lambda d: set(range(1, 31)))
    held = [int(x[1:]) for x in base["reviews"][0]["holdings"]]
    out, bad, late = held[0], held[1], held[2]
    removed = dt.date(2012, 5, 7)                                     # a Monday

    def members(day):
        return set(range(1, 31)) - ({out} if day >= removed else set())
    events = {bad: [{"date": "2012-06-01", "items": ["4.02"], "accn": "x1", "url": None}],
              late: [{"date": "2012-07-02", "items": ["NT 10-K"], "accn": "n1", "url": None}]}
    def universe_after(day):
        df = universe_on(day)
        return df[df["cik"] != out] if day >= removed else df
    res = bt.simulate(reviews, end, universe_after, facts, hp, R.V2_1, events=events, daily=True, members=members)
    sold = {}
    for c in res["closed"]:
        sold.setdefault(c["ticker"], c)
    assert sold[f"T{out}"]["sold_on"] == "2012-05-09"                # absent 7 and 8 May, sold at the 9 May close
    assert sold[f"T{bad}"]["sold_on"] == "2012-06-04"                # filed Friday 1 June, sold Monday's close
    assert sold[f"T{late}"]["sold_on"] == "2012-07-19"               # grace ended 17 July; decided 18th, sold 19th
    assert res["curve"] and all(dt.date.fromisoformat(p["date"]).weekday() == 4 or
                                dt.date.fromisoformat(p["date"]) in reviews for p in res["curve"])
    weekly = bt.simulate(reviews, end, universe_after, facts, hp, R.V2_1, events=events)
    first = {}
    for c in weekly["closed"]:
        first.setdefault(c["ticker"], c["sold_on"])
    assert first == {f"T{bad}": "2012-06-01", f"T{out}": "2012-09-15"}  # weekly: at once; removal at the review
    assert [c["sold_on"] for c in bt.daily_sales(res)] == sorted(c["sold_on"] for c in res["closed"])
