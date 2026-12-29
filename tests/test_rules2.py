"""Rules 2.0, the shared rule definitions, and the Indian-tax shadow of the historical test."""
import datetime as dt

import numpy as np
import pandas as pd
import pytest

from invest import backtest as bt
from invest import config, portfolio, screen, sec
from invest import rules as R

TODAY = dt.date(2026, 12, 13)


def test_rule_sets():
    assert R.active().name == config.ACTIVE_RULES == "2.2"
    assert list(R.ALL) == ["1.1", "2.0", "2.1", "2.2"]
    assert R.V2_2.banks and R.V2_2.bank_capital_sell and R.V2_2.continues == "2.1" and R.V2_2.sell_only_forced
    assert R.by_version("2.1 (2026-12-15)") is R.V2_1 and R.by_version("9.9") is None
    assert R.V2_1.sell_only_forced and R.V2_1.trim_above is None and not R.V2_0.sell_only_forced
    assert (R.V2_1.buy_pct, R.V2_1.profit_buy_top, R.V2_1.momentum_bottom, R.V2_1.issuance_top) == \
        (R.V2_0.buy_pct, R.V2_0.profit_buy_top, R.V2_0.momentum_bottom, R.V2_0.issuance_top)   # same buying
    assert R.V1_1.portfolio_size == config.PORTFOLIO_SIZE and R.V1_1.keep_pct == config.KEEP_PERCENTILE
    assert R.V2_0.portfolio_size == 30 and R.V2_0.confirm_reviews == 2 and R.V2_0.keep_pct == 40.0


# --------------------------------------------------------------------------- SEC inputs
def _f(start, end, val, filed, accn, form="10-K"):
    f = {"end": end, "val": val, "form": form, "filed": filed, "accn": accn}
    if start:
        f["start"] = start
    return f


def test_cash_ebit_and_share_count_change():
    gaap = {
        "NetIncomeLoss": {"units": {"USD": [_f("2025-10-01", "2026-09-30", 50.0, "2026-11-10", "k")]}},
        "NetCashProvidedByUsedInOperatingActivities": {"units": {"USD": [
            _f("2025-10-01", "2026-09-30", 70.0, "2026-11-10", "k")]}},
        "OperatingIncomeLoss": {"units": {"USD": [_f("2025-10-01", "2026-09-30", 80.0, "2026-11-10", "k")]}},
        "Assets": {"units": {"USD": [_f(None, "2026-09-30", 1000.0, "2026-11-10", "k")]}},
        "StockholdersEquity": {"units": {"USD": [_f(None, "2026-09-30", 400.0, "2026-11-10", "k")]}},
        "LongTermDebt": {"units": {"USD": [_f(None, "2026-09-30", 200.0, "2026-11-10", "k")]}},
        "CashAndCashEquivalentsAtCarryingValue": {"units": {"USD": [_f(None, "2026-09-30", 30.0, "2026-11-10", "k")]}},
        "ShortTermInvestments": {"units": {"USD": [_f(None, "2026-09-30", 20.0, "2026-11-10", "k")]}},
    }
    dei = {"EntityCommonStockSharesOutstanding": {"units": {"shares": [
        {"end": "2025-10-20", "val": 100.0, "accn": "a1", "filed": "2025-10-30", "form": "10-K"},
        {"end": "2026-04-20", "val": 102.0, "accn": "a3", "filed": "2026-04-30", "form": "10-Q"},
        {"end": "2026-10-20", "val": 60.0, "accn": "a2", "filed": "2026-11-10", "form": "10-K"},
        {"end": "2026-10-20", "val": 44.0, "accn": "a2", "filed": "2026-11-10", "form": "10-K"},   # class B
    ]}}}
    facts = {"facts": {"us-gaap": gaap, "dei": dei}}
    m = sec.company_metrics(facts, TODAY)
    assert m["ebit_ttm"] == 80.0 and m["cash"] == 50.0
    assert (m["shares_now"], m["shares_then"]) == (104.0, 100.0)
    assert (m["shares_now_date"], m["shares_then_date"]) == ("2026-10-20", "2025-10-20")
    assert m["shares"] == 104.0 and m["shares_date"] == "2026-10-20"
    assert m["share_history"] == [["2025-10-20", 100.0], ["2026-04-20", 102.0]]
    assert sec.share_count_change({"facts": {"dei": {}}}, TODAY) is None


class FakeMarket:
    def __init__(self, mom, splits):
        self.mom, self.splits = mom, splits

    def momentum(self, ticker):
        return self.mom.get(ticker)

    def split_factor(self, ticker, d0, d1):
        return self.splits.get(ticker, 1.0)


def test_build_table_ev_and_split_adjusted_issuance():
    uni = pd.DataFrame([{"ticker": "AAA", "name": "A", "sector": "Industrials", "cik": 1},
                        {"ticker": "BBB", "name": "B", "sector": "Industrials", "cik": 2}])
    base = {"ni_ttm": 10.0, "ocf_ttm": 20.0, "assets": 100.0, "debt": 30.0, "da": 0.3, "equity": 50.0,
            "shares": 10.0, "ebit_ttm": 15.0, "cash": 10.0, "shares_now": 40.0, "shares_now_date": "2026-10-01",
            "shares_then": 10.0, "shares_then_date": "2025-10-01", "missing": []}
    metrics = {1: base, 2: dict(base, cash=500.0)}
    t = screen.build_table(uni, metrics, {"AAA": 10.0, "BBB": 10.0}, FakeMarket({"AAA": 0.2}, {"AAA": 4.0}))
    a, b = t.iloc[0], t.iloc[1]
    assert a["ev"] == pytest.approx(100 + 30 - 10) and a["ebit_ev"] == pytest.approx(15 / 120)
    assert a["share_growth"] == pytest.approx(0.0)          # a 4-for-1 split is not issuance
    assert b["share_growth"] == pytest.approx(3.0)          # no split: the count really quadrupled
    assert b["ocf_ev"] == np.inf                            # more cash than value and debt: cheapest
    assert a["mom"] == 0.2 and pd.isna(b["mom"])


# --------------------------------------------------------------------------- scoring
def ev_table(n=10, sectors=("Industrials", "Information Technology")):
    rows, i = [], 0
    for s in sectors:
        for k in range(n):
            i += 1
            rows.append({"ticker": f"T{i}", "name": f"Co {i}", "sector": s, "cik": i, "price": 10.0,
                         "ni_ttm": 10.0, "ocf_ttm": 12.0, "assets": 100.0, "debt": 5.0, "market_cap": 100.0 * (k + 1),
                         "cfa": (k + 1) / 10, "da": 0.05 * ((k * 3) % 10), "bm": 0.5,
                         "ocf_ev": 0.01 * ((k * 7) % 10 + 1), "ebit_ev": None if k == 0 else 0.02 * ((k * 3) % 10 + 1),
                         "mom": None if k == 9 else 0.1 * k, "share_growth": None if k == 8 else 0.01 * k,
                         "missing": ""})
    rows.append(dict(rows[0], ticker="BANK", cik=999, sector="Financials"))
    return pd.DataFrame(rows)


def test_score_ev_ranks_within_sector_and_gates():
    t = screen.score(ev_table(), R.V2_0)
    s = t[t.scored]
    assert len(s) == 20 and not t.loc[t.ticker == "BANK", "scored"].item()
    for sec_, grp in s.groupby("sector"):
        assert grp["composite_pct"].max() == pytest.approx(100.0)
    no_ebit = s[s.ebit_ev.isna()]
    assert (no_ebit["value_pct"] == no_ebit["ocf_ev_pct"]).all()            # cash flow alone
    both = s[s.ebit_ev.notna()]
    assert np.allclose(both["value_pct"], (both["ebit_ev_pct"] + both["ocf_ev_pct"]) / 2)
    assert not s[s.mom.isna()]["gate_mom"].any()                             # no price history, no buy
    assert s[s.share_growth.isna()]["gate_iss"].all()                       # unknown issuance passes
    ind = s[s.sector == "Industrials"]
    assert int((~ind["gate_iss"].astype(bool)).sum()) == 2                    # top 20% of 9 known
    assert int(ind["gate_cfa"].astype(bool).sum()) == 4 and int(ind["keep_cfa"].astype(bool).sum()) == 6
    for r in s.itertuples():
        assert r.buyable == (r.gate_profit and r.gate_cash and r.gate_cfa and r.gate_debt
                             and r.gate_mom and r.gate_iss)
        assert r.keepable == (r.gate_profit and r.gate_cash and r.keep_cfa and r.gate_debt)


def test_sector_targets_follow_market_value():
    t = pd.DataFrame({"sector": ["A", "B", "C", "D", "E"], "scored": [True] * 4 + [False],
                      "market_cap": [600.0, 300.0, 60.0, 40.0, 5000.0]})
    slots = portfolio.sector_targets(t, 10)
    assert sum(slots.values()) == 10 and set(slots) == {"A", "B", "C", "D"}
    assert min(slots.values()) >= 1 and slots["A"] >= slots["B"] >= slots["C"]


# --------------------------------------------------------------------------- review (rules 2.0)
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


def test_review_v2_fills_sector_slots_then_holds_longer():
    rules = R.V2_0
    state = portfolio.new_state(TODAY, rules)
    table = review_table()
    summary = portfolio.review(state, table, dt.date(2026, 12, 11), TODAY, rules)
    pos = state["positions"]
    targets = portfolio.sector_targets(table, 30)
    assert summary["buys"] == len(pos) <= 30
    counts = pd.Series([p["sector"] for p in pos]).value_counts().to_dict()
    assert all(counts.get(s, 0) <= n for s, n in targets.items())
    assert all(p["composite_pct"] >= 80 for p in pos)                     # top 20% of the sector only
    assert portfolio.nav(state) == pytest.approx(100)

    a, b, c = pos[:3]
    a["growth"], b["growth"], c["growth"] = 1.3, 0.8, 1.2
    t2 = table.copy()
    t2.loc[t2.cik.isin([a["cik"], b["cik"]]), "composite_pct"] = 30.0        # below the keep line
    t2.loc[t2.cik == c["cik"], ["keepable", "buyable", "gate_cash"]] = [False, False, False]   # fails a keep gate
    s2 = portfolio.review(state, t2, dt.date(2027, 3, 12), dt.date(2027, 3, 15), rules)
    assert s2["sells"] == 0 and s2["watch"] == 3                              # first strike: nothing sold
    s3 = portfolio.review(state, t2, dt.date(2027, 9, 14), dt.date(2027, 9, 15), rules)
    by = {p["cik"]: p for p in state["positions"]}
    assert by[a["cik"]]["status"] == "tax_hold"                               # winner under 24 months
    assert b["cik"] not in by                                                  # loser goes
    assert c["cik"] not in by                                                  # two failed gates beat the tax rule
    assert s3["sells"] == 2 and s3["tax_holds"] == 1
    sold_c = [x for x in state["closed"] if x["ticker"] == c["ticker"]]
    assert "operating cash flow covers net income" in sold_c[0]["reason"]


def test_review_v2_trims_only_long_term_winners():
    rules = R.V2_0
    state = portfolio.new_state(TODAY, rules)
    table = review_table()
    portfolio.review(state, table, dt.date(2024, 9, 13), dt.date(2024, 9, 15), rules)
    big, young = state["positions"][0], state["positions"][1]
    big["value"] = 40.0
    young["value"] = 40.0
    young["bought_on"] = "2026-09-10"
    portfolio.review(state, table, dt.date(2026, 12, 11), TODAY, rules)
    total = portfolio.nav(state)
    assert big["value"] == pytest.approx(0.10 * (total - 0.0), rel=0.2)       # trimmed to about 10%
    assert young["value"] == pytest.approx(40.0)                              # under 24 months: not trimmed
    assert any(a["action"] == "TRIM" for a in state["actions"])


# --------------------------------------------------------------------------- history pieces
def test_hist_prices_momentum_dividends_and_splits():
    idx = pd.bdate_range("2020-01-01", "2021-03-01")
    adj = pd.DataFrame({"X": np.linspace(100, 200, len(idx))}, index=idx)
    close = adj / 1.02
    splits = pd.DataFrame({"X": 0.0}, index=idx)
    splits.loc[pd.Timestamp("2020-06-01"), "X"] = 4.0
    hp = bt.HistPrices(adj, adj.copy(), close, splits)
    day = dt.date(2021, 2, 15)
    v1 = hp.adj_at("X", day - dt.timedelta(days=30))[1]
    v0 = hp.adj_at("X", day - dt.timedelta(days=365))[1]
    assert hp.momentum("X", day) == pytest.approx(v1 / v0 - 1)
    assert hp.momentum("X", dt.date(2020, 6, 1)) is None                      # less than a year of history
    assert hp.dfac_at("X", day) == pytest.approx(1.02)
    assert hp.split_factor("X", dt.date(2020, 1, 1), dt.date(2020, 12, 31)) == 4.0
    assert hp.split_factor("X", dt.date(2020, 6, 1), dt.date(2020, 12, 31)) == 1.0


class FlatPrices:
    """Adjusted price and dividend factor set by hand, by date, for the tax tests."""

    def __init__(self):
        self.adj, self.dfac = {}, {}

    @staticmethod
    def _last(series, day):
        days = [d for d in series if d <= day]
        return series[max(days)] if days else None

    def adj_at(self, ticker, day):
        return day, self._last(self.adj[ticker], day)

    def dfac_at(self, ticker, day):
        return self._last(self.dfac.get(ticker, {}), day) or 1.0


def test_tax_ledger_rupee_gains_rates_and_losses():
    fx = lambda d: 60.0 if d >= dt.date(2020, 6, 1) else 50.0             # noqa: E731
    led = bt.TaxLedger(1, fx)
    led.mirror([{"action": "BUY", "cik": 1, "ticker": "A", "date": "2020-01-01", "batch": 1,
                 "bought_on": "2020-01-01"}])
    assert led.cash == pytest.approx(0.0) and led.pos[1]["cost_inr"] == pytest.approx(5000.0)
    # Price flat in dollars, rupee weaker: a short-term rupee gain of 1,000 is taxed at 31.2%.
    led.mirror(led_actions := [{"action": "BUY", "cik": 1, "ticker": "A", "date": "2020-01-01", "batch": 1,
                                "bought_on": "2020-01-01"},
                               {"action": "SELL", "cik": 1, "ticker": "A", "date": "2020-07-01"}])
    assert led.cash == pytest.approx(100.0 - 1000 * 0.312 / 60.0)

    led2 = bt.TaxLedger(1, lambda d: 1.0)
    acts = [{"action": "BUY", "cik": 1, "ticker": "A", "date": "2020-01-01", "batch": 1, "bought_on": "2020-01-01"}]
    led2.mirror(acts)
    led2.pos[1]["value"] = 80.0
    acts.append({"action": "SELL", "cik": 1, "ticker": "A", "date": "2020-06-01"})
    led2.mirror(acts)
    assert led2.st_loss == pytest.approx(20.0) and led2.cash == pytest.approx(80.0)
    acts.append({"action": "BUY", "cik": 2, "ticker": "B", "date": "2020-06-01", "batch": 1,
                 "bought_on": "2020-06-01"})
    led2.mirror(acts)
    led2.pos[2]["value"] = 130.0                                               # cost 80, gain 50
    acts.append({"action": "SELL", "cik": 2, "ticker": "B", "date": "2022-07-01"})
    led2.mirror(acts)
    # long-term gain 50, less the 20 short-term loss carried forward, at 13%
    assert led2.cash == pytest.approx(130.0 - 30.0 * 0.13)
    assert led2.st_loss == pytest.approx(0.0)


def test_tax_ledger_taxes_dividends_and_liquidates():
    hp = FlatPrices()
    d0, d1 = dt.date(2020, 1, 1), dt.date(2020, 3, 1)
    hp.adj["A"] = {d0: 100.0, d1: 102.0}                                       # a 2% dividend, price flat
    hp.dfac["A"] = {d0: 1.0, d1: 1.02}
    led = bt.TaxLedger(1, lambda d: 1.0)
    led.mirror([{"action": "BUY", "cik": 1, "ticker": "A", "date": "2020-01-01", "batch": 1,
                 "bought_on": "2020-01-01"}])
    led.roll(hp, dt.date(2020, 3, 1))
    assert led.pos[1]["value"] == pytest.approx(100.0 * (1 + 0.02 * (1 - 0.312)))
    assert led.div_tax_inr == pytest.approx(100.0 * 0.02 * 0.312)
    assert led.liquidation_value(dt.date(2020, 3, 1)) == pytest.approx(led.nav())   # no gain over cost


def test_simulate_rules_2_end_to_end():
    from tests.test_backtest import SECTORS, synthetic_facts
    rows = [{"ticker": f"T{i}", "name": f"Company {i}", "sector": SECTORS[i % 3], "sub_industry": "",
             "cik": i, "source": "test"} for i in range(1, 31)]
    uni = pd.DataFrame(rows)

    def universe_on(day):
        df = uni.copy()
        df.attrs["members"] = 30
        return df

    facts = {i: bt.slim(synthetic_facts(i)) for i in range(1, 31)}
    idx = pd.bdate_range("2011-01-03", "2013-06-28")
    t = np.arange(len(idx))
    data = {tk: 50 + 0.02 * t * (1 + (j % 5) / 10) for j, tk in enumerate(uni["ticker"])}
    data["SPY"] = 100 + 0.03 * t
    adj = pd.DataFrame(data, index=idx)
    hp = bt.HistPrices(adj, adj.copy(), adj.copy(), None)
    reviews = [dt.date(2012, 3, 15), dt.date(2012, 9, 15), dt.date(2013, 3, 15)]
    res = bt.simulate(reviews, dt.date(2013, 6, 28), universe_on, facts, hp, R.V2_0, lambda d: 80.0)
    first = res["reviews"][0]
    assert 0 < first["buys"] <= 30 and first["with_momentum"] == 30
    assert res["curve"][0]["model"] == pytest.approx(100.0)
    assert res["curve"][-1]["after_tax"] <= res["curve"][-1]["model"] + 1e-9
    assert res["tax"]["liquidation_value"] <= res["curve"][-1]["model"] + 1e-9
    values, liquidation = bt.index_after_tax([dt.date(2012, 3, 15), dt.date(2013, 6, 28)], hp, lambda d: 80.0)
    assert values[-1] > 100 and liquidation < values[-1]


# --------------------------------------------------------------------------- live prices
def test_live_price_fetch_with_splits_and_market():
    from invest import prices as pm
    idx = pd.bdate_range("2025-11-03", "2026-12-11")
    adj = 100.0 * 1.001 ** np.arange(len(idx))
    split = np.where(idx == pd.Timestamp("2026-06-01"), 2.0, 0.0)
    calls = []

    def dl(tickers, start, actions=False):
        calls.append((list(tickers), actions))
        cols = pd.MultiIndex.from_product([["Adj Close", "Close", "Stock Splits"], tickers])
        return pd.DataFrame(np.column_stack([adj, adj, split]), index=idx, columns=cols)

    px = pm.fetch(["AAA"], dt.date(2025, 11, 1), downloader=dl, actions=True)
    assert calls == [(["AAA"], True)] and px.missing == []
    m = px.market(dt.date(2026, 12, 11))
    assert m.split_factor("AAA", dt.date(2025, 12, 1), dt.date(2026, 12, 1)) == 2.0
    assert m.split_factor("AAA", dt.date(2026, 7, 1), dt.date(2026, 12, 1)) == 1.0
    s = pd.Series(adj, index=idx)
    expected = s[:"2026-11-11"].iloc[-1] / s[:"2025-12-11"].iloc[-1] - 1
    assert m.momentum("AAA") == pytest.approx(expected)
    # the historical test reads the same history the same way
    hp = bt.HistPrices(px.adj, px.close, None, px.splits)
    assert bt.Market(hp, dt.date(2026, 12, 11)).momentum("AAA") == pytest.approx(expected)
