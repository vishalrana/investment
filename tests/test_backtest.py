"""The historical test's own pieces, on synthetic data (no network)."""
import datetime as dt

import numpy as np
import pandas as pd
import pytest

from invest import backtest as bt
from invest import config, sec


@pytest.fixture(autouse=True)
def rules_1_1(monkeypatch):
    """These tests describe rules 1.1, whichever set the live job runs."""
    monkeypatch.setattr(config, "ACTIVE_RULES", "1.1")

SECTORS = ["Industrials", "Information Technology", "Health Care"]


def test_review_dates_and_fridays():
    assert bt.review_dates(2012, dt.date(2013, 3, 14)) == [dt.date(2012, 3, 15), dt.date(2012, 9, 15)]
    fr = bt.fridays(dt.date(2012, 3, 15), dt.date(2012, 4, 13))
    assert fr[0] == dt.date(2012, 3, 16) and fr[-1] == dt.date(2012, 4, 13)
    assert all(d.weekday() == 4 for d in fr)


def test_members_on_uses_history_then_hands_over():
    hist = pd.DataFrame({"date": [dt.date(2012, 1, 3), dt.date(2012, 6, 1)],
                         "tickers": [["AAA", "BBB"], ["AAA", "CCC"]]})
    assert bt.members_on(hist, dt.date(2012, 3, 15)) == ["AAA", "BBB"]
    assert bt.members_on(hist, dt.date(2012, 6, 20)) == ["AAA", "CCC"]
    assert bt.members_on(hist, dt.date(2012, 9, 15)) is None      # beyond the history: use the current list
    assert bt.members_on(hist, dt.date(2011, 9, 15)) is None


def test_unsplit_closes_restores_prices_of_the_time():
    idx = pd.to_datetime(["2020-01-02", "2020-01-03", "2020-01-06", "2020-01-07"])
    close = pd.DataFrame({"X": [100.0, 105.0, 105.0, 110.0]}, index=idx)     # Yahoo: earlier days already halved
    splits = pd.DataFrame({"X": [0.0, 0.0, 2.0, 0.0]}, index=idx)          # 2-for-1 effective 6 Jan
    raw = bt.unsplit_closes(close, splits)
    assert list(raw["X"]) == [200.0, 210.0, 105.0, 110.0]


def test_as_of_hides_later_filings():
    facts = {"facts": {"us-gaap": {"NetIncomeLoss": {"units": {"USD": [
        {"start": "2011-01-01", "end": "2011-12-31", "val": 10, "form": "10-K", "filed": "2012-02-15", "accn": "a"},
        {"start": "2011-01-01", "end": "2011-12-31", "val": 7, "form": "10-K/A", "filed": "2012-06-01", "accn": "b"},
    ]}}}, "dei": {}}}
    early = bt.as_of(facts, dt.date(2012, 3, 15))
    late = bt.as_of(facts, dt.date(2012, 7, 1))
    assert sec.ttm(early["facts"]["us-gaap"], sec.NET_INCOME_TAGS, dt.date(2012, 3, 15)).value == 10
    assert sec.ttm(late["facts"]["us-gaap"], sec.NET_INCOME_TAGS, dt.date(2012, 7, 1)).value == 7   # restatement


def test_sic_sector():
    assert bt.sic_sector(1311) == "Energy"
    assert bt.sic_sector(2834) == "Health Care"
    assert bt.sic_sector(7372) == "Information Technology"
    assert bt.sic_sector(6022) == "Financials"
    assert bt.sic_sector(6798) == "Real Estate"
    assert bt.sic_sector(4911) == "Utilities"
    assert bt.sic_sector(5812) == "Consumer Discretionary"
    assert bt.sic_sector(None) == "Unknown"


def test_stats_on_known_series():
    days = pd.date_range("2015-01-02", periods=261, freq="W-FRI")
    spy = 100 * np.cumprod(np.r_[1.0, 1 + 0.002 + 0.01 * np.sin(np.arange(260))])
    model = 100 * np.cumprod(np.r_[1.0, 1 + 2 * (0.002 + 0.01 * np.sin(np.arange(260)))])
    curve = [{"date": d.date().isoformat(), "model": float(m), "SPY": float(s)} for d, m, s in zip(days, model, spy)]
    s = bt.stats(curve, "model")
    assert s["beta"] == pytest.approx(2.0, abs=1e-6)
    assert s["alpha_annual"] == pytest.approx(0.0, abs=1e-6)
    assert s["max_drawdown"] <= 0
    flat = [{"date": d.date().isoformat(), "model": 100 * 1.001 ** i, "SPY": 100.0 + i} for i, d in enumerate(days)]
    assert bt.stats(flat, "model")["cagr"] == pytest.approx(1.001 ** 52.18 - 1, rel=1e-2)
    years = bt.calendar_years(curve, ["model", "SPY"])
    assert years[0]["year"] == 2015 and years[0]["partial"] and years[-1]["partial"]


# ---------------------------------------------------------------------------- end to end
def _d(y, m, d):
    return f"{y:04d}-{m:02d}-{d:02d}"


def synthetic_facts(i):
    k = i % 10
    ni = 50.0 if k != 0 else -5.0
    gaap = {t: {"units": {"USD": []}} for t in ("NetIncomeLoss", "NetCashProvidedByUsedInOperatingActivities",
                                               "Assets", "StockholdersEquity", "LongTermDebt")}
    dei = {"EntityCommonStockSharesOutstanding": {"units": {"shares": []}}}
    for y in (2010, 2011, 2012):
        for start, end, filed, form, scale in ((_d(y, 1, 1), _d(y, 12, 31), _d(y + 1, 2, 15), "10-K", 1.0),
                                               (_d(y, 1, 1), _d(y, 6, 30), _d(y, 8, 1), "10-Q", 0.5)):
            accn = f"{i}-{filed}"
            gaap["NetIncomeLoss"]["units"]["USD"].append(
                {"start": start, "end": end, "val": ni * scale, "form": form, "filed": filed, "accn": accn})
            ocf = (60.0 + 3 * k + i % 3) if k != 1 else 20.0
            gaap["NetCashProvidedByUsedInOperatingActivities"]["units"]["USD"].append(
                {"start": start, "end": end, "val": ocf * scale, "form": form, "filed": filed, "accn": accn})
            for tag, val in (("Assets", 1000.0), ("StockholdersEquity", 300.0 + 20 * (i % 7)), ("LongTermDebt", 20.0 * k)):
                gaap[tag]["units"]["USD"].append({"end": end, "val": val, "form": form, "filed": filed, "accn": accn})
            dei["EntityCommonStockSharesOutstanding"]["units"]["shares"].append(
                {"end": filed, "val": 10.0, "form": form, "filed": filed, "accn": accn})
    return {"facts": {"us-gaap": gaap, "dei": dei}}


def synthetic_prices(tickers):
    idx = pd.bdate_range("2011-06-01", "2013-06-28")
    t = np.arange(len(idx))
    data = {tk: 50 + 0.02 * t * (1 + (j % 5) / 10) for j, tk in enumerate(tickers)}
    data["SPY"] = 100 + 0.03 * t
    data["QUAL"] = pd.Series(50 + 0.02 * t, index=idx).where(idx >= pd.Timestamp("2012-07-18")).values
    adj = pd.DataFrame(data, index=idx)
    return bt.HistPrices(adj, adj.copy())


def test_simulate_end_to_end():
    rows = [{"ticker": f"T{i}", "name": f"Company {i}", "sector": SECTORS[i % 3], "sub_industry": "",
             "cik": i, "source": "test"} for i in range(1, 31)]
    uni = pd.DataFrame(rows)

    def universe_on(day):
        df = uni.copy()
        df.attrs["members"] = 31
        return df

    facts = {i: bt.slim(synthetic_facts(i)) for i in range(1, 31)}
    hp = synthetic_prices(list(uni["ticker"]))
    reviews = [dt.date(2012, 3, 15), dt.date(2012, 9, 15), dt.date(2013, 3, 15)]
    res = bt.simulate(reviews, dt.date(2013, 6, 28), universe_on, facts, hp)
    assert [r["date"] for r in res["reviews"]] == [d.isoformat() for d in reviews]
    first = res["reviews"][0]
    assert first["members"] == 31 and first["traced"] == 30 and first["scored"] == 30
    assert 0 < first["buys"] <= 25 and len(first["holdings"]) == first["buys"]
    assert res["curve"][0]["model"] == pytest.approx(100.0)
    assert res["curve"][-1]["model"] > 100.0 and res["curve"][-1]["EW"] > 100.0
    bt.add_benchmarks(res["curve"], hp)
    assert res["curve"][0]["SPY"] == pytest.approx(100.0)
    assert res["curve"][0]["QUAL"] is None and res["curve"][-1]["QUAL"] is not None
    s = bt.stats(res["curve"], "model")
    assert s["total_return"] > 0 and "beta" in s


def synthetic_inputs():
    rows = [{"ticker": f"T{i}", "name": f"Company {i}", "sector": SECTORS[i % 3], "sub_industry": "",
             "cik": i, "source": "test"} for i in range(1, 31)]
    current = pd.DataFrame(rows)
    idx = pd.bdate_range("2011-01-03", "2013-06-28")
    t = np.arange(len(idx))
    data = {tk: 50 + 0.02 * t * (1 + (j % 5) / 10) for j, tk in enumerate(current["ticker"])}
    data["SPY"] = 100 + 0.03 * t
    data["QUAL"] = pd.Series(50 + 0.02 * t, index=idx).where(idx >= pd.Timestamp("2012-07-18")).values
    data["INR=X"] = 50 + 0.001 * t
    data["^IRX"] = np.full(len(idx), 1.5)
    adj = pd.DataFrame(data, index=idx)
    splits = pd.DataFrame(0.0, index=idx, columns=adj.columns)
    history = pd.DataFrame({"date": [dt.date(2012, 1, 3), dt.date(2013, 6, 1)],
                            "tickers": [sorted(current["ticker"]), sorted(current["ticker"])]})
    return {"today": dt.date(2013, 6, 28), "current": current, "history": history, "secmap": {"OLD": (99, "Old Co")},
            "sectors": {i: SECTORS[i % 3] for i in range(1, 31)},
            "facts": {i: bt.slim(synthetic_facts(i)) for i in range(1, 31)},
            "close": adj.copy(), "adj": adj, "splits": splits, "factors": {"f.zip": b"PK-data"}}


def test_saved_inputs_reproduce_the_test(tmp_path):
    import json
    from invest.run import _clean
    data = synthetic_inputs()
    live, compare = bt.evaluate(data, dt.date(2013, 6, 28))
    assert set(compare["rules"]) == {"1.1", "2.0", "2.1", "2.2"} and compare["reviews_count"] == 3
    assert set(compare["weekly_check"]) == {"1.1", "2.0", "2.1"} and "decision_2_2" in compare
    assert compare["daily_check"]["known"] == 0 and not compare["daily_check"]["text_check_passes"]
    bt.save_inputs(data, tmp_path / "cache")
    back = bt.load_inputs(tmp_path / "cache")
    assert back["secmap"] == data["secmap"] and back["sectors"] == data["sectors"] and back["facts"] == data["facts"]
    assert back["factors"] == {"f.zip": b"PK-data"} and list(back["history"]["date"]) == list(data["history"]["date"])
    pd.testing.assert_frame_equal(back["adj"], data["adj"], check_freq=False)
    live2, compare2 = bt.evaluate(back, dt.date(2013, 6, 28))

    def rounded(x):            # prices come back from CSV within 1e-14, which daily compounding can show
        if isinstance(x, float):
            return float(f"{x:.9g}")
        if isinstance(x, dict):
            return {k: rounded(v) for k, v in x.items()}
        if isinstance(x, list):
            return [rounded(v) for v in x]
        return x
    dump = lambda x: json.dumps(rounded(_clean(x)), sort_keys=True)
    assert dump(compare2) == dump(compare) and dump(live2) == dump(live)
