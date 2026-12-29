"""End-to-end run with the network replaced by synthetic data."""
import datetime as dt
import json

import numpy as np
import pandas as pd

from invest import portfolio, run, universe
from invest import rules as R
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
                q("2025-10-01", "2026-09-30", 55.0 + 6.0 * k + cik % 3 if k != 1 else 20.0, "10-K")]}},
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


def fake_fetch(tickers, start, downloader=None, actions=False):
    """Daily closes from September 2025, so rules 2.0 can read a 12-month trend; each ticker drifts
    at its own rate."""
    dates = pd.bdate_range("2025-09-01", "2026-12-11")
    t = np.arange(len(dates))
    data = {}
    for tk in sorted(set(tickers)):
        h = sum(map(ord, tk))
        data[tk] = (100.0 + h % 50) * np.exp(((h * 7) % 11 - 5) / 4000.0 * t)
    df = pd.DataFrame(data, index=dates)
    splits = pd.DataFrame(0.0, index=dates, columns=df.columns) if actions else pd.DataFrame()
    return Prices(close=df, adj=df.copy(), missing=[], splits=splits)


def use_tmp(tmp_path, monkeypatch, universe_fn=None):
    monkeypatch.setattr(run, "STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(run, "REVIEW_PATH", tmp_path / "review-latest.json")
    monkeypatch.setattr(run, "ARCHIVE_DIR", tmp_path / "reviews")
    monkeypatch.setattr(run, "STATE_ARCHIVE_DIR", tmp_path / "archive")
    monkeypatch.setattr(run, "EXCHANGES_PATH", tmp_path / "exchanges.json")
    monkeypatch.setattr(universe, "load_sp500", universe_fn or fake_universe)
    monkeypatch.setattr(price_mod, "fetch", fake_fetch)
    monkeypatch.setattr(run.sec, "SecClient", FakeSec)
    monkeypatch.setattr(run.config, "MAX_FILING_AGE_DAYS", 100000)   # synthetic filings never go stale


def test_full_run_creates_portfolio_and_site_data(tmp_path, monkeypatch):
    use_tmp(tmp_path, monkeypatch)

    assert run.main(["--force-review"]) == 0
    state = json.loads((tmp_path / "state.json").read_text())
    review = json.loads((tmp_path / "review-latest.json").read_text())
    assert state["last_review"]["universe"] == 40
    assert state["last_review"]["excluded_sector"] == 10
    assert state["inception_date"] == "2026-12-11"
    assert 0 < len(state["positions"]) <= 30
    assert state["rules_version"] == R.active().version and state["portfolio_size"] == 30
    assert all(p["sector"] != "Financials" for p in state["positions"])
    assert set(state["benchmarks"]) == {"SPY", "QUAL"}
    assert state["history"][-1]["portfolio"] == 100.0
    assert review["ranking"] and all("composite_pct" in r and "mom" in r for r in review["ranking"])
    assert sum(x["slots"] for x in review["sectors"]) == 30
    assert review["coverage"]["with_trend"] == review["coverage"]["scored"] > 0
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


def test_switch_from_other_rules_archives_old_portfolio(tmp_path, monkeypatch):
    use_tmp(tmp_path, monkeypatch)
    old = portfolio.new_state(dt.date(2026, 12, 13), R.V1_1)
    old["inception_date"], old["next_review_due"] = "2026-12-11", "2027-03-15"
    (tmp_path / "state.json").write_text(json.dumps(old))

    assert run.main([]) == 0          # no review due under the old dates: the switch forces one
    today = dt.datetime.now(dt.timezone.utc).date().isoformat()
    state = json.loads((tmp_path / "state.json").read_text())
    assert state["rules_version"] == R.active().version and state["positions"]
    assert state["previous"] == {"rules_version": R.V1_1.version, "inception_date": "2026-12-11",
                                 "until": today, "file": f"data/archive/state-rules-1.1-until-{today}.json"}
    assert json.loads((tmp_path / "archive" / f"state-rules-1.1-until-{today}.json").read_text()) == old
    assert state["status"]["message"].startswith(f"Switched to rules {R.active().name}")


def test_failed_switch_keeps_saved_portfolio(tmp_path, monkeypatch):
    def broken(session=None):
        raise RuntimeError("list unavailable")

    use_tmp(tmp_path, monkeypatch, broken)
    old = portfolio.new_state(dt.date(2026, 12, 13), R.V1_1)
    (tmp_path / "state.json").write_text(json.dumps(old))
    before = (tmp_path / "state.json").read_text()
    assert run.main([]) == 2
    assert (tmp_path / "state.json").read_text() == before
    assert not (tmp_path / "archive").exists()
