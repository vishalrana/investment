"""The market-fall buy alert: record close, the first close 20% below it, re-arming at a new record, the note,
and an end-to-end daily run that builds the buy list without trading."""
import datetime as dt
import json

import numpy as np
import pandas as pd

from invest import config, market, run
from invest.prices import Prices
from tests import test_run as tr


def series(values, start="2026-01-01"):
    return pd.Series(values, index=pd.bdate_range(start, periods=len(values)), dtype=float)


def feed(values, chunk=1):
    """Calls market.update day by day, as the daily job does; returns the last state and the days it started."""
    s, m, started = series(values), None, []
    for i in range(1, len(s) + 1, chunk):
        m, st = market.update(m, s.iloc[:i])
        if st:
            started.append(i - 1)
    return m, started


def test_first_close_twenty_percent_below_record_starts_one_alert():
    m, started = feed([100, 110, 120, 100, 96.1, 96, 90, 85, 95])
    assert started == [5]                          # 96 / 120 = -20.0%: on the line; 96.1 is not
    assert m["alert"]["date"] == series([0] * 6).index[5].date().isoformat()
    assert m["alert"]["record"] == 120 and m["alert"]["below_record"] == -0.2
    assert m["armed"] is False and m["record"] == 120 and m["below_record"] == round(95 / 120 - 1, 4)


def test_a_new_record_clears_the_alert_and_rearms_it():
    m, started = feed([100, 120, 90, 110, 121, 96, 96.8, 130, 104, 103])
    assert started == [2, 5, 8]                    # 90 (-25%), 96 (-20.7% of 121), 104 (-20% of 130)
    m, _ = market.update(m, series([100, 120, 90, 110, 121, 96, 96.8, 130, 104, 103, 131]))
    assert m["alert"] is None and m["armed"] is True and m["record"] == 131
    assert [f["below_record"] for f in m["past_falls"]] == [-0.25, round(96 / 121 - 1, 4), -0.2]


def test_first_run_reads_history_without_raising_old_alerts():
    history = [100, 130, 90, 95, 140, 150, 145]    # a 31% fall long since recovered
    m, st = market.update(None, series(history))
    assert st is False and m["alert"] is None and m["armed"] is True and m["record"] == 150
    assert len(m["past_falls"]) == 1


def test_first_run_during_a_fall_raises_the_alert():
    m, st = market.update(None, series([100, 150, 140, 118, 110]))
    assert st is True and m["alert"]["below_record"] == round(118 / 150 - 1, 4)
    m2, st2 = market.update(m, series([100, 150, 140, 118, 110, 105]))
    assert st2 is False and m2["alert"] == m["alert"]          # one alert per fall


def test_no_new_close_changes_nothing():
    s = series([100, 120, 95])
    m, st = market.update(None, s)
    m2, st2 = market.update(m, s)
    assert st and not st2 and m2 == m


def test_owner_note_puts_the_buy_alert_first():
    alert = {"date": "2027-03-02", "close": 5600.0, "record": 7100.0, "record_date": "2026-10-06",
             "below_record": -0.2113, "history": config.MARKET_ALERT_HISTORY,
             "buy_list": {"date": "2027-03-02", "stocks": [
                 {"ticker": "MSFT", "name": "Microsoft", "sector": "Information Technology", "rank": 97.0, "held": True},
                 {"ticker": "NUE", "name": "Nucor", "sector": "Materials", "rank": 91.0, "held": False}]}}
    info = {"started": True, "alert": alert, "close": 5600.0, "date": "2027-03-02", "record": 7100.0,
            "record_date": "2026-10-06", "below_record": -0.2113}
    title, body = run.owner_note(dt.date(2027, 3, 2), "Daily update done.", True, False, [], [], [],
                                 market_alert=info)
    assert title.startswith("Investment engine 2027-03-02: buy alert, the S&P 500 is 20% below its record")
    assert body.startswith("### Buy alert: the S&P 500 is 21.1% below its record")
    assert "- **MSFT** Microsoft, Information Technology, rank 97 (held)" in body
    assert "- **NUE** Nucor, Materials, rank 91\n" in body and "- Or **SPY**" in body
    assert "does not trade on this alert" in body
    alert["buy_list"] = None
    alert["buy_list_error"] = "SEC unavailable"
    _, body = run.owner_note(dt.date(2027, 3, 2), "Daily update done.", True, False, [], [], [], market_alert=info)
    assert "could not be built today (SEC unavailable); it is retried tomorrow" in body


def falling_index_fetch(tickers, start, downloader=None, actions=False):
    """test_run's synthetic prices, with the S&P 500 index 25% below its record over the last week."""
    px = tr.fake_fetch(tickers, start, downloader, actions)
    if config.MARKET_INDEX in px.close:
        idx = px.close[config.MARKET_INDEX].copy()
        idx.iloc[:] = np.linspace(5000.0, 7000.0, len(idx))
        idx.iloc[-5:] = 5250.0
        px.close[config.MARKET_INDEX] = idx
        px.adj[config.MARKET_INDEX] = idx
    return px


def test_daily_run_raises_the_buy_alert_with_a_buy_list_and_trades_nothing(tmp_path, monkeypatch):
    tr.use_tmp(tmp_path, monkeypatch)
    assert run.main(["--force-review"]) == 0                    # a portfolio to start from
    before = json.loads((tmp_path / "state.json").read_text())
    monkeypatch.setattr(run.price_mod, "fetch", falling_index_fetch)
    monkeypatch.setenv("NOTE_DIR", str(tmp_path / "note"))
    assert run.main([]) == 0
    state = json.loads((tmp_path / "state.json").read_text())
    m = state["market"]
    n = len(pd.bdate_range("2025-09-01", "2026-12-11"))
    record = round(5000.0 + 2000.0 * (n - 6) / (n - 1), 2)                   # the last close before the fall
    assert m["record"] == record and m["armed"] is False
    assert m["alert"]["below_record"] == round(5250.0 / record - 1, 4) and m["alert"]["close"] == 5250.0
    stocks = m["alert"]["buy_list"]["stocks"]
    assert stocks and all(set(x) == {"ticker", "name", "sector", "rank", "held"} for x in stocks)
    assert [x["rank"] for x in stocks] == sorted((x["rank"] for x in stocks), reverse=True)
    assert len(state["actions"]) == len(before["actions"])                     # nothing bought or sold
    assert [p["ticker"] for p in state["positions"]] == [p["ticker"] for p in before["positions"]]
    title = (tmp_path / "note" / "note-title.txt").read_text()
    assert "buy alert, the S&P 500 is 20% below its record" in title
    # the next day: still below the line, no second alert and no second note about it
    (tmp_path / "note" / "note-title.txt").unlink()
    assert run.main([]) == 0
    assert json.loads((tmp_path / "state.json").read_text())["market"]["alert"]["date"] == m["alert"]["date"]
    nt = tmp_path / "note" / "note-title.txt"
    assert not nt.exists() or "buy alert" not in nt.read_text()
