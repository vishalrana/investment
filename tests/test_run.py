"""End-to-end run with the network replaced by synthetic data."""
import datetime as dt
import json

import pandas as pd

from invest import run, universe
from invest import prices as price_mod
from invest.prices import Prices

SECTORS = ["Industrials", "Information Technology", "Health Care", "Financials"]


def fake_universe(session=None):
    rows = []
    for i in range(1, 41):
        rows.append({"ticker": f"T{i}", "name": f"Company {i}", "sector": SECTORS[i % 4],
                     "sub_industry": "x", "cik": i, "source": "test"})
    return pd.DataFrame(rows)


def q(start, end, val, form="10-Q", filed="2026-11-01"):
    return {"start": start, "end": end, "val": val, "form": form, "filed": filed, "accn": f"a-{filed}"}


def inst(end, val, filed="2026-11-01"):
    return {"end": end, "val": val, "form": "10-Q", "filed": filed, "accn": f"a-{filed}"}


def fake_facts(cik):
    k = cik % 10
    ni = 50.0 if k != 0 else -5.0
    return {"facts": {
        "us-gaap": {
            "NetIncomeLoss": {"units": {"USD": [q("2025-10-01", "2026-09-30", ni, "10-K")]}},
            "NetCashProvidedByUsedInOperatingActivities": {"units": {"USD": [
                q("2025-10-01", "2026-09-30", 70.0 if k != 1 else 20.0, "10-K")]}},
            "GrossProfit": {"units": {"USD": [q("2025-10-01", "2026-09-30", 20.0 * (k + 1), "10-K")]}},
            "Assets": {"units": {"USD": [inst("2026-09-30", 1000.0)]}},
            "LongTermDebt": {"units": {"USD": [inst("2026-09-30", 30.0 * k)]}},
            "StockholdersEquity": {"units": {"USD": [inst("2026-09-30", 100.0 + 37 * (cik % 7))]}},
        },
        "dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": [
            {"end": "2026-10-20", "val": 10.0, "accn": "c1", "filed": "2026-11-01", "form": "10-K"}]}}},
    }}


class FakeSec:
    def __init__(self, *a, **k):
        pass

    def company_facts(self, cik):
        return fake_facts(cik)

    def submissions(self, cik):
        return {"cik": str(cik), "filings": {"recent": {"form": [], "filingDate": [], "items": [], "accessionNumber": []}}}


def fake_fetch(tickers, start, downloader=None):
    dates = pd.to_datetime(["2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"])
    data = {}
    for t in sorted(set(tickers)):
        base = 100.0 + (sum(map(ord, t)) % 50)
        data[t] = [base * (1 + 0.01 * i) for i in range(len(dates))]
    df = pd.DataFrame(data, index=dates)
    return Prices(close=df, adj=df.copy(), missing=[])


def test_full_run_creates_portfolio_and_site_data(tmp_path, monkeypatch):
    monkeypatch.setattr(run, "STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(run, "REVIEW_PATH", tmp_path / "review-latest.json")
    monkeypatch.setattr(run, "ARCHIVE_DIR", tmp_path / "reviews")
    monkeypatch.setattr(universe, "load_sp500", fake_universe)
    monkeypatch.setattr(price_mod, "fetch", fake_fetch)
    monkeypatch.setattr(run.sec, "SecClient", FakeSec)
    monkeypatch.setattr(run.config, "MAX_FILING_AGE_DAYS", 100000)   # synthetic filings never go stale

    assert run.main(["--force-review"]) == 0
    state = json.loads((tmp_path / "state.json").read_text())
    review = json.loads((tmp_path / "review-latest.json").read_text())
    assert state["last_review"]["universe"] == 40
    assert state["last_review"]["excluded_sector"] == 10
    assert state["inception_date"] == "2026-12-11"
    assert 0 < len(state["positions"]) <= 25
    assert all(p["sector"] != "Financials" for p in state["positions"])
    assert set(state["benchmarks"]) == {"SPY", "QUAL"}
    assert state["history"][-1]["portfolio"] == 100.0
    assert review["ranking"] and all("composite_pct" in r for r in review["ranking"])
    assert state["status"]["ok"] is True
    # second run, no review due: nothing breaks, nothing trades
    n_actions = len(state["actions"])
    assert run.main([]) == 0
    state2 = json.loads((tmp_path / "state.json").read_text())
    assert len(state2["actions"]) == n_actions


def test_failed_review_leaves_portfolio_untouched(tmp_path, monkeypatch):
    monkeypatch.setattr(run, "STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(run, "REVIEW_PATH", tmp_path / "review-latest.json")
    monkeypatch.setattr(run, "ARCHIVE_DIR", tmp_path / "reviews")
    monkeypatch.setattr(run.sec, "SecClient", FakeSec)

    def broken(session=None):
        raise RuntimeError("list unavailable")

    monkeypatch.setattr(universe, "load_sp500", broken)
    assert run.main(["--force-review"]) == 2
    state = json.loads((tmp_path / "state.json").read_text())
    assert state["positions"] == [] and state["cash"] == 100.0
    assert state["status"]["ok"] is False and "not applied" in state["status"]["message"]
    assert not (tmp_path / "review-latest.json").exists()
