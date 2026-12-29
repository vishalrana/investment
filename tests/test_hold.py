"""Rules 2.1 (hold until a stock leaves the S&P 500) and the market-value repair of 15 December 2026."""
import datetime as dt

import pandas as pd
import pytest

from invest import portfolio, prices, screen
from invest import rules as R

TODAY = dt.date(2026, 12, 15)


def test_real_split_tells_splits_from_spin_off_factors():
    for r in (2.0, 3.0, 4.0, 1.5, 1.25, 20.0, 0.125, 1 / 3):
        assert prices.real_split(r), r
    for r in (1.158, 2.376, 1.289, 0.955, 1.04, 0.0):
        assert not prices.real_split(r), r


def market_with_splits():
    idx = pd.to_datetime(["2026-06-01", "2026-08-31", "2026-09-14"])
    px = pd.DataFrame({"AAA": [400.0, 100.0, 100.0], "BBB": [50.0, 43.2, 43.2]}, index=idx)
    splits = pd.DataFrame({"AAA": [0.0, 4.0, 0.0], "BBB": [0.0, 1.158, 0.0]}, index=idx)
    return prices.Market(prices.HistPrices(px, px, None, splits), dt.date(2026, 9, 15))


def test_split_factor_can_skip_spin_off_factors():
    m = market_with_splits()
    d0, d1 = dt.date(2026, 7, 1), dt.date(2026, 9, 15)
    assert m.split_factor("AAA", d0, d1, real_only=True) == 4.0
    assert m.split_factor("BBB", d0, d1) == pytest.approx(1.158)
    assert m.split_factor("BBB", d0, d1, real_only=True) == 1.0


def test_repaired_shares_applies_later_splits_and_fixes_units():
    m = market_with_splits()
    # Apple, September 2020: count from July, 4-for-1 split on 31 August, valued in September.
    assert screen.repaired_shares("AAA", 1e9, {"shares_date": "2026-07-20"}, 100.0, m) == pytest.approx(4e9)
    # A spin-off factor changes no share count.
    assert screen.repaired_shares("BBB", 1e9, {"shares_date": "2026-07-20"}, 43.2, m) == pytest.approx(1e9)
    # AMD, August 2012: the count was filed in millions; the company's other counts pick the unit.
    hist = [["2026-01-20", 7.0e8], ["2026-04-20", 7.01e8]]
    got = screen.repaired_shares("CCC", 7.07555106e14, {"shares_date": "2026-07-20", "share_history": hist}, 3.9, m)
    assert got == pytest.approx(7.07555106e8)
    # No unit gives a value an S&P 500 company could have: the count is dropped.
    assert screen.repaired_shares("CCC", 1.0, {"shares_date": "2026-07-20"}, 10.0, m) is None


def review_table(n=60, sectors=3):
    rows = []
    for i in range(n):
        s = i % sectors
        rank = 100.0 - (i // sectors) * 100.0 / (n // sectors)
        rows.append({"ticker": f"S{i}", "name": f"Stock {i}", "sector": f"Sector{s}", "cik": i, "price": 20.0,
                     "excluded": False, "scored": True, "buyable": True, "keepable": True, "passes": True,
                     "composite": rank, "composite_pct": rank, "cfa_pct": 90.0, "market_cap": [500.0, 300.0, 200.0][s],
                     "missing": "", "gate_profit": True, "gate_cash": True, "gate_cfa": True, "keep_cfa": True,
                     "gate_debt": True, "gate_mom": True, "gate_iss": True})
    return pd.DataFrame(rows)


def test_rules_2_1_holds_until_the_stock_leaves_the_index():
    rules = R.V2_1
    state = portfolio.new_state(TODAY, rules)
    table = review_table()
    portfolio.review(state, table, dt.date(2026, 12, 11), TODAY, rules)
    a, b, c, d = state["positions"][:4]
    a["growth"], b["growth"] = 0.5, 3.0                      # a loser and a winner under 24 months
    t2 = table.copy()
    t2.loc[t2.cik == a["cik"], "composite_pct"] = 5.0         # its rank collapses
    t2.loc[t2.cik == b["cik"], ["keepable", "buyable", "gate_profit"]] = [False, False, False]   # makes a loss
    t2.loc[t2.cik == d["cik"], ["excluded", "scored", "sector"]] = [True, False, "Financials"]    # relabelled
    t2 = t2[t2.cik != c["cik"]]                               # leaves the S&P 500
    for day in (dt.date(2027, 3, 15), dt.date(2027, 9, 15), dt.date(2028, 3, 15)):
        portfolio.review(state, t2, day - dt.timedelta(days=3), day, rules)
    held = {p["cik"] for p in state["positions"]}
    assert {a["cik"], b["cik"], d["cik"]} <= held and c["cik"] not in held
    assert [(x["ticker"], x["reason"]) for x in state["closed"]] == [(c["ticker"], "left the S&P 500")]
    assert all(p["status"] == "hold" for p in state["positions"])
    assert not any(x["action"] in ("WATCH", "TAX_HOLD", "TRIM") for x in state["actions"])
    assert len(state["positions"]) == len(held) <= 30        # the freed slot is filled again


def test_late_filing_notices_come_through_as_events():
    from invest import sec
    subs = {"cik": 5, "filings": {"recent": {
        "form": ["8-K", "NT 10-K", "10-K", "8-K"],
        "filingDate": ["2027-03-01", "2027-03-02", "2027-03-20", "2026-01-05"],
        "items": ["4.02,9.01", "", "", "1.03"],
        "accessionNumber": ["a1", "a2", "a3", "a4"]}}}
    got = sec.recent_8k_items(subs, dt.date(2026, 12, 15))
    assert [(g["accn"], g["items"]) for g in got] == [("a1", ["4.02", "9.01"]), ("a2", ["NT 10-K"]),
                                                      ("a3", ["10-K"])]      # annual reports, for the grace check
