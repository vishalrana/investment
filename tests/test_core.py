import datetime as dt
import json

import numpy as np
import pandas as pd
import pytest

from invest import config, portfolio, screen, sec
from invest.prices import Prices


@pytest.fixture(autouse=True)
def rules_1_1(monkeypatch):
    """These tests describe rules 1.1, whichever set the live job runs."""
    monkeypatch.setattr(config, "ACTIVE_RULES", "1.1")

TODAY = dt.date(2026, 12, 13)


def fact(start, end, val, form="10-Q", filed="2026-11-01", accn="0000000000-26-000001"):
    f = {"end": end, "val": val, "form": form, "filed": filed, "accn": accn}
    if start:
        f["start"] = start
    return f


def section(**tags):
    return {tag: {"units": {"USD": facts}} for tag, facts in tags.items()}


# --------------------------------------------------------------------------- SEC extraction
def test_ttm_annual_plus_ytd():
    gaap = section(NetIncomeLoss=[
        fact("2025-01-01", "2025-12-31", 100, "10-K", "2026-02-15"),
        fact("2026-01-01", "2026-09-30", 90),
        fact("2025-01-01", "2025-09-30", 70),
        fact("2026-07-01", "2026-09-30", 30),
    ])
    f = sec.ttm(gaap, sec.NET_INCOME_TAGS, TODAY)
    assert f.value == pytest.approx(120)
    assert f.period_end == dt.date(2026, 9, 30)
    assert f.method.startswith("annual+ytd")


def test_ttm_latest_is_fiscal_year():
    gaap = section(NetIncomeLoss=[fact("2025-10-01", "2026-09-30", 55, "10-K", "2026-11-20"),
                                  fact("2026-07-01", "2026-09-30", 15)])
    assert sec.ttm(gaap, sec.NET_INCOME_TAGS, TODAY).value == 55


def test_ttm_four_quarters():
    gaap = section(NetCashProvidedByUsedInOperatingActivities=[
        fact("2025-10-01", "2025-12-31", 10), fact("2026-01-01", "2026-03-31", 11),
        fact("2026-04-01", "2026-06-30", 12), fact("2026-07-01", "2026-09-30", 13)])
    assert sec.ttm(gaap, sec.OCF_TAGS, TODAY).value == 46


def test_ttm_pools_synonym_tags():
    # Annual figure under one tag, this year's and last year's year-to-date under its synonym.
    gaap = section(
        NetCashProvidedByUsedInOperatingActivities=[fact("2025-01-01", "2025-12-31", 100, "10-K", "2026-02-15")],
        NetCashProvidedByUsedInOperatingActivitiesContinuingOperations=[
            fact("2026-01-01", "2026-09-30", 90), fact("2025-01-01", "2025-09-30", 70)])
    f = sec.ttm(gaap, sec.OCF_TAGS, TODAY)
    assert f.value == pytest.approx(120) and f.method.startswith("annual+ytd")
    # Where both tags report the same period, the first tag wins.
    both = dict(gaap, NetCashProvidedByUsedInOperatingActivities={"units": {"USD": [
        fact("2025-01-01", "2025-12-31", 100, "10-K", "2026-02-15"), fact("2026-01-01", "2026-09-30", 95)]}})
    assert sec.ttm(both, sec.OCF_TAGS, TODAY).value == pytest.approx(125)


def test_restatement_replaces_original():
    gaap = section(NetIncomeLoss=[fact("2025-10-01", "2026-09-30", 50, "10-K", "2026-11-01"),
                                  fact("2025-10-01", "2026-09-30", 40, "10-K/A", "2026-12-01")])
    assert sec.ttm(gaap, sec.NET_INCOME_TAGS, TODAY).value == 40


def test_balance_sheet_debt_rules():
    base = dict(Assets=[fact(None, "2026-09-30", 1000)], StockholdersEquity=[fact(None, "2026-09-30", 400)])
    bs = sec.balance_sheet(section(**base, LongTermDebt=[fact(None, "2026-09-30", 300)],
                                   ShortTermBorrowings=[fact(None, "2026-09-30", 50)],
                                   OperatingLeaseLiability=[fact(None, "2026-09-30", 999)]), TODAY)
    assert bs["debt"] == 350 and bs["assets"] == 1000 and bs["equity"] == 400   # operating leases excluded
    assert sec.balance_sheet(section(**base), TODAY)["debt"] == 0.0             # never borrowed
    gone = sec.balance_sheet(section(**base, LongTermDebt=[fact(None, "2025-09-30", 300)]), TODAY)
    assert gone["debt"] is None                                                  # unknown, not zero
    assert sec.balance_sheet(section(Assets=[fact(None, "2025-01-31", 1)]), TODAY)["status"] == "stale"


def test_debt_fallbacks():
    two_dates = dict(Assets=[fact(None, "2025-12-31", 900), fact(None, "2026-09-30", 1000)],
                     StockholdersEquity=[fact(None, "2026-09-30", 400)])
    # Debt tagged only at fiscal year-end: use that balance sheet, with its own assets.
    fy = sec.balance_sheet(section(**two_dates, LongTermDebt=[fact(None, "2025-12-31", 270)]), TODAY)
    assert fy["debt"] == 270 and fy["da"] == pytest.approx(0.3) and fy["debt_date"] == "2025-12-31"
    # Borrowings last tagged over 400 days ago: debt-free if equity is at least 30% of assets ...
    old = [fact(None, "2024-06-30", 300)]
    free = sec.balance_sheet(section(**two_dates, LongTermDebt=old,
                                     FinanceLeaseLiability=[fact(None, "2026-09-30", 10)]), TODAY)
    assert free["debt"] == 10 and free["da"] == pytest.approx(0.01)
    # ... otherwise unknown.
    thin = dict(two_dates, StockholdersEquity=[fact(None, "2026-09-30", 200)])
    assert sec.balance_sheet(section(**thin, LongTermDebt=old), TODAY)["debt"] is None
    # Convertible notes count, current and non-current once each.
    conv = sec.balance_sheet(section(**two_dates, ConvertibleDebtNoncurrent=[fact(None, "2026-09-30", 100)],
                                     ConvertibleNotesPayableCurrent=[fact(None, "2026-09-30", 20)]), TODAY)
    assert conv["debt"] == 120
    # Current debt tagged only as DebtCurrent is added to non-current long-term debt.
    cur = sec.balance_sheet(section(**two_dates, LongTermDebtNoncurrent=[fact(None, "2026-09-30", 300)],
                                    DebtCurrent=[fact(None, "2026-09-30", 40)]), TODAY)
    assert cur["debt"] == 340


def test_shares_cover_classes_summed_else_diluted():
    cf = {"facts": {"dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": [
        {"end": "2026-10-20", "val": 100, "accn": "A2", "filed": "2026-10-28", "form": "10-Q"},
        {"end": "2026-10-20", "val": 30, "accn": "A2", "filed": "2026-10-28", "form": "10-Q"},
        {"end": "2026-07-20", "val": 120, "accn": "A1", "filed": "2026-07-28", "form": "10-Q"}]}}}}}
    assert sec.shares_outstanding(cf, TODAY) == (130, "cover")
    cf2 = {"facts": {"us-gaap": {"WeightedAverageNumberOfDilutedSharesOutstanding": {"units": {"shares": [
        fact("2026-07-01", "2026-09-30", 77), fact("2026-01-01", "2026-09-30", 78)]}}}}}
    assert sec.shares_outstanding(cf2, TODAY) == (77, "diluted_weighted")


def test_recent_8k_items_and_url():
    subs = {"cik": "320193", "filings": {"recent": {
        "form": ["8-K", "10-Q", "8-K"], "filingDate": ["2026-12-01", "2026-11-01", "2026-01-01"],
        "items": ["1.03,9.01", "", "2.02"], "accessionNumber": ["0000320193-26-000099", "x", "y"]}}}
    out = sec.recent_8k_items(subs, dt.date(2026, 6, 1))
    assert len(out) == 1 and out[0]["items"] == ["1.03", "9.01"]
    assert out[0]["url"].endswith("/320193/000032019326000099/0000320193-26-000099-index.htm")


# --------------------------------------------------------------------------- screen
def make_table(n_per_sector=10, sectors=("Industrials", "Information Technology")):
    rows = []
    i = 0
    for s in sectors:
        for k in range(n_per_sector):
            i += 1
            rows.append({"ticker": f"T{i}", "name": f"Co {i}", "sector": s, "cik": i, "price": 10.0,
                         "ni_ttm": 10.0 if k != 0 else -1.0, "ocf_ttm": 12.0 if k != 1 else 5.0,
                         "assets": 100.0, "debt": 5.0 * k, "equity": 50.0,
                         "shares": 10.0, "market_cap": 100.0, "period_end": "2026-09-30",
                         "balance_date": "2026-09-30", "cfa": (k + 1) / 10, "da": 0.05 * k,
                         "bm": 0.5 + 0.1 * ((k * 7) % 10), "missing": ""})
    rows.append(dict(rows[0], ticker="BANK", cik=999, sector="Financials"))
    rows.append(dict(rows[0], ticker="GAP", cik=998, sector="Industrials", cfa=None, missing="operating cash flow"))
    return pd.DataFrame(rows)


def test_score_percentiles_and_gate():
    t = screen.score(make_table())
    assert not t.loc[t.ticker == "BANK", "scored"].item()
    assert not t.loc[t.ticker == "GAP", "scored"].item()
    ind = t[(t.sector == "Industrials") & t.scored]
    assert len(ind) == 10
    # top 40% by cash profitability = 4 stocks per sector pass gate_cfa
    assert int(ind["gate_cfa"].sum()) == 4
    # worst 20% by debt = 2 stocks per sector fail gate_debt
    assert int((~ind["gate_debt"].astype(bool)).sum()) == 2
    # passes needs all four
    for r in t[t.scored].itertuples():
        assert r.passes == (r.ni_ttm > 0 and r.ocf_ttm >= r.ni_ttm and r.cfa_pct > 60 and r.debt_pct <= 80)
    # sorted by composite
    comps = t[t.scored]["composite"].tolist()
    assert comps == sorted(comps, reverse=True)


# --------------------------------------------------------------------------- portfolio
def table_for_review(n=40, sectors=6):
    rows = []
    for i in range(n):
        rows.append({"ticker": f"S{i}", "name": f"Stock {i}", "sector": f"Sector{i % sectors}", "cik": i,
                     "price": 50.0 + i, "excluded": False, "scored": True, "passes": i % 7 != 3,
                     "composite": 100.0 - i, "composite_pct": 100.0 - i * 1.0, "cfa_pct": 80.0, "bm_pct": 50.0,
                     "debt_pct": 30.0, "missing": "", "gate_profit": True, "gate_cash": True,
                     "gate_cfa": i % 7 != 3, "gate_debt": True})
    return pd.DataFrame(rows)


def test_initial_review_fills_25_with_sector_cap():
    state = portfolio.new_state(TODAY)
    table = table_for_review()
    summary = portfolio.review(state, table, dt.date(2026, 12, 11), TODAY)
    pos = state["positions"]
    assert len(pos) == 25
    assert max(pd.Series([p["sector"] for p in pos]).value_counts()) <= config.MAX_PER_SECTOR
    assert all(p["passes"] for p in pos)
    assert portfolio.nav(state) == pytest.approx(100)
    assert all(p["value"] == pytest.approx(4.0) for p in pos)
    assert state["inception_date"] == "2026-12-11"
    assert state["next_review_due"] == "2027-03-15"
    assert summary["buys"] == 25
    # buy zone first: every top-20% passer that fits the sector cap is bought before keep-zone stocks
    tiers = [a for a in state["actions"] if a["action"] == "BUY"]
    assert tiers[0]["reason"].startswith("top 20%")


def test_review_sells_fails_tax_holds_and_refills():
    state = portfolio.new_state(TODAY)
    table = table_for_review()
    portfolio.review(state, table, dt.date(2026, 12, 11), TODAY)
    later = dt.date(2027, 3, 20)
    a, b, c = state["positions"][:3]
    a["growth"], a["value"] = 1.2, 4.8     # winner that slips below the keep line -> tax hold
    b["growth"], b["value"] = 0.9, 3.6     # loser that slips below the keep line -> sell
    t2 = table.copy()
    t2.loc[t2.cik == a["cik"], "composite_pct"] = 40.0
    t2.loc[t2.cik == b["cik"], "composite_pct"] = 40.0
    t2.loc[t2.cik == c["cik"], ["passes", "gate_cash"]] = [False, False]   # fails the gate -> sell
    summary = portfolio.review(state, t2, dt.date(2027, 3, 19), later)
    by = {p["cik"]: p for p in state["positions"]}
    assert by[a["cik"]]["status"] == "tax_hold" and by[a["cik"]]["sell_after"] == "2028-12-12"
    assert b["cik"] not in by and c["cik"] not in by
    assert summary["sells"] == 2 and summary["tax_holds"] == 1
    assert len(state["positions"]) == 25            # refilled
    sold_c = [x for x in state["closed"] if x["ticker"] == c["ticker"]][0]
    assert "operating cash flow" in sold_c["reason"]
    assert state["next_review_due"] == "2027-09-15"


def test_left_index_and_data_gap():
    state = portfolio.new_state(TODAY)
    table = table_for_review()
    portfolio.review(state, table, dt.date(2026, 12, 11), TODAY)
    a, b = state["positions"][:2]
    t2 = table[table.cik != a["cik"]].copy()
    t2.loc[t2.cik == b["cik"], ["scored", "missing"]] = [False, "operating cash flow"]
    portfolio.review(state, t2, dt.date(2027, 3, 19), dt.date(2027, 3, 20))
    ciks = {p["cik"] for p in state["positions"]}
    assert a["cik"] not in ciks
    kept = [p for p in state["positions"] if p["cik"] == b["cik"]][0]
    assert "Data gap" in kept["note"]


class FakePrices(Prices):
    def __init__(self, series):
        idx = pd.to_datetime(sorted({d for s in series.values() for d in s}))
        adj = pd.DataFrame({t: pd.Series(list(s.values()), index=pd.to_datetime(list(s.keys())))
                            for t, s in series.items()}).reindex(idx)
        super().__init__(close=adj.copy(), adj=adj, missing=[])


def test_update_values_chain_links_total_return():
    state = portfolio.new_state(TODAY)
    state["inception_date"] = "2026-12-11"
    state["positions"] = [{"ticker": "AAA", "cik": 1, "value": 4.0, "growth": 1.0, "price_date": "2026-12-11",
                           "bought_on": "2026-12-11", "status": "hold"}]
    state["cash"] = 0.0
    state["benchmarks"] = {"SPY": {"value": 100.0, "price_date": "2026-12-11"}}
    px = FakePrices({"AAA": {"2026-12-10": 9.0, "2026-12-11": 10.0, "2026-12-18": 11.0},
                     "SPY": {"2026-12-11": 500.0, "2026-12-18": 505.0}})
    warnings = portfolio.update_values(state, px)
    assert not warnings
    assert state["positions"][0]["value"] == pytest.approx(4.4)
    assert state["positions"][0]["growth"] == pytest.approx(1.1)
    assert state["benchmarks"]["SPY"]["value"] == pytest.approx(101.0)
    assert state["price_date"] == "2026-12-18"
    portfolio.record_history(state)
    portfolio.record_history(state)
    assert len(state["history"]) == 1 and state["history"][0]["portfolio"] == pytest.approx(4.4)


def test_scheduled_sell_and_events():
    state = portfolio.new_state(TODAY)
    base = {"cik": 1, "value": 5.0, "growth": 1.25, "price_date": "2028-12-15", "bought_on": "2026-12-11",
            "name": "x", "sector": "y"}
    state["positions"] = [dict(base, ticker="HOLD", status="tax_hold", sell_after="2028-12-12"),
                          dict(base, ticker="BK", cik=2, status="hold", sell_after=None),
                          dict(base, ticker="RS", cik=3, status="hold", sell_after=None),
                          dict(base, ticker="AU", cik=4, status="hold", sell_after=None)]
    state["cash"] = 0.0
    portfolio.scheduled_sells(state, dt.date(2028, 12, 16))
    assert [p["ticker"] for p in state["positions"]] == ["BK", "RS", "AU"]
    assert state["closed"][0]["long_term"] is True
    events = {"BK": [{"date": "2028-12-01", "items": ["1.03"], "accn": "a1", "url": "u"}],
              "RS": [{"date": "2028-12-02", "items": ["4.02"], "accn": "a2", "url": "u"}],
              "AU": [{"date": "2028-12-03", "items": ["4.01", "9.01"], "accn": "a3", "url": "u"}]}
    portfolio.apply_events(state, events, dt.date(2028, 12, 16))
    portfolio.apply_events(state, events, dt.date(2028, 12, 23))     # no duplicate alerts
    assert [p["ticker"] for p in state["positions"]] == ["AU"]           # a change of auditor only alerts
    assert [(a["ticker"], a["action"]) for a in state["alerts"]] == [("BK", "sold"), ("RS", "sold"), ("AU", "check")]
    assert state["cash"] == pytest.approx(15.0)


def test_dates():
    assert portfolio.long_term_after(dt.date(2026, 12, 11)) == dt.date(2028, 12, 12)
    assert portfolio.long_term_after(dt.date(2024, 2, 29)) == dt.date(2026, 3, 1)
    assert portfolio.next_review_due(dt.date(2026, 12, 13)) == dt.date(2027, 3, 15)
    assert portfolio.next_review_due(dt.date(2027, 3, 15)) == dt.date(2027, 9, 15)
    assert portfolio.next_review_due(dt.date(2027, 9, 18)) == dt.date(2028, 3, 15)


def test_json_writer_cleans_nan(tmp_path):
    from invest import run
    p = tmp_path / "x.json"
    run.write_json(p, {"a": float("nan"), "b": np.float64(1.5), "c": np.bool_(True), "d": dt.date(2026, 1, 2)})
    assert json.loads(p.read_text()) == {"a": None, "b": 1.5, "c": True, "d": "2026-01-02"}


def test_price_fetch_parses_multiindex_and_retries_missing():
    from invest import prices as pm
    idx = pd.to_datetime(["2026-12-10", "2026-12-11"])

    def frame(tickers, vals):
        cols = pd.MultiIndex.from_product([["Adj Close", "Close"], tickers], names=["Price", "Ticker"])
        data = [[v * 0.99 for v in vals] + vals, [v * 1.98 for v in vals] + [v * 2 for v in vals]]
        return pd.DataFrame(data, index=idx, columns=cols)

    calls = []

    def dl(tickers, start):
        calls.append(list(tickers))
        if len(tickers) > 1:   # batch call: BBB comes back empty
            df = frame(tickers, [10.0, float("nan")])
            return df
        return frame(tickers, [20.0])

    px = pm.fetch(["AAA", "BBB"], dt.date(2026, 12, 1), downloader=dl)
    assert px.missing == []
    assert px.last_close("AAA") == pytest.approx(20.0)
    assert px.last_close("BBB") == pytest.approx(40.0)
    assert px.last_date("BBB") == dt.date(2026, 12, 11)
    assert px.adj_on_or_before("AAA", dt.date(2026, 12, 10)) == pytest.approx(9.9)
    assert calls == [["AAA", "BBB"], ["BBB"]]


def test_missing_items_come_with_diagnostic_notes():
    gaap = section(
        NetIncomeLoss=[fact("2025-10-01", "2026-09-30", 50, "10-K")],
        Assets=[fact(None, "2026-09-30", 1000)],
        StockholdersEquity=[fact(None, "2026-09-30", 400)],
        LongTermDebt=[fact(None, "2025-09-30", 300)])
    m = sec.company_metrics({"facts": {"us-gaap": gaap}}, TODAY)
    assert "operating cash flow" in m["missing"] and "debt" in m["missing"]
    assert "operating cash flow" in m["notes"]
    assert "LongTermDebt" in m["notes"]["debt"] and "2025-09-30" in m["notes"]["debt"]
