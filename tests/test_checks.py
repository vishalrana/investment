"""Engine checks of 26 December 2026: owner notes, ticker changes and new SEC numbers, holdings that stop
trading, and the historical test's replay of very bad events."""
import datetime as dt
import json

import numpy as np
import pandas as pd
import pytest

from invest import backtest as bt
from invest import config, portfolio, run, sec
from invest import prices as price_mod
from invest import rules as R
from invest.prices import Prices
from tests.test_backtest import SECTORS, synthetic_facts
from tests.test_hold import review_table

TODAY = dt.date(2026, 12, 26)


def prices_of(series):
    idx = pd.to_datetime(sorted({d for s in series.values() for d in s}))
    adj = pd.DataFrame({t: pd.Series(list(s.values()), index=pd.to_datetime(list(s.keys())))
                        for t, s in series.items()}).reindex(idx)
    return Prices(close=adj.copy(), adj=adj, missing=[])


# ----------------------------------------------------------------------------
# SEC filing history and ticker list
# ----------------------------------------------------------------------------
class PagedSec:
    """Submissions with a recent block and two older pages, one of them before the period asked for."""

    def __init__(self):
        self.asked = []

    def submissions(self, cik):
        return {"cik": str(cik), "filings": {
            "recent": {"form": ["8-K", "4", "8-K", "NT 10-Q"],
                       "filingDate": ["2020-05-01", "2020-04-01", "2019-11-05", "2019-08-14"],
                       "items": ["4.02,9.01", "", "2.02", ""],
                       "accessionNumber": ["r1", "r2", "r3", "r4"]},
            "files": [{"name": "CIK0000000007-submissions-001.json", "filingFrom": "2014-01-01", "filingTo": "2019-06-30"},
                      {"name": "CIK0000000007-submissions-002.json", "filingFrom": "2001-01-01", "filingTo": "2011-12-31"}]}}

    def get_json(self, url):
        self.asked.append(url)
        assert url.endswith("-001.json"), "pages that end before the period are not read"
        return {"form": ["8-K", "8-K/A", "8-K", "8-K"],
                "filingDate": ["2016-02-01", "2016-02-20", "2013-07-01", "2012-12-30"],
                "items": ["1.03", "4.02", "5.02", "4.01"],
                "accessionNumber": ["o1", "o2", "o3", "r1"]}


def test_event_history_reads_older_pages_and_keeps_event_items():
    client = PagedSec()
    got = sec.event_history(client, 7, dt.date(2013, 1, 1))
    assert [(g["date"], g["accn"], g["items"]) for g in got] == [
        ("2016-02-01", "o1", ["1.03"]), ("2016-02-20", "o2", ["4.02"]),
        ("2019-08-14", "r4", ["NT 10-Q"]), ("2020-05-01", "r1", ["4.02"])]   # 5.02 and 2.02 are not events
    assert len(client.asked) == 1 and all(g["url"].startswith("https://www.sec.gov/Archives/") for g in got)
    only_sells = sec.event_history(client, 7, dt.date(2013, 1, 1), keep=config.SELL_EVENT_ITEMS)
    assert [g["accn"] for g in only_sells] == ["o1", "o2", "r1"]


def test_ticker_map_spells_tickers_as_yahoo_does():
    listing = {"0": {"cik_str": 1067983, "ticker": "BRK.B", "title": "Berkshire"},
               "1": {"cik_str": 1067983, "ticker": "BRK.A", "title": "Berkshire"},
               "2": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple"}, "3": {"ticker": "BAD"}}
    assert sec.ticker_map(listing) == {1067983: ["BRK-B", "BRK-A"], 320193: ["AAPL"]}


# ----------------------------------------------------------------------------
# Weekly listing check
# ----------------------------------------------------------------------------
class ListingSec:
    def __init__(self, listing):
        self.listing = listing

    def get_json(self, url):
        assert url == sec.TICKERS_URL
        return self.listing


def held_state(ticker="OLD", cik=7):
    state = portfolio.new_state(TODAY, R.V2_1)
    state["inception_date"] = "2026-12-11"
    state["cash"] = 0.0
    state["positions"] = [{"ticker": ticker, "cik": cik, "name": "Seven Corp", "sector": "Industrials",
                           "value": 10.0, "growth": 1.0, "price_date": "2026-12-11", "bought_on": "2026-12-11",
                           "status": "hold", "note": None, "last_close": 50.0}]
    state["benchmarks"] = {"SPY": {"value": 100.0, "price_date": "2026-12-18"}}
    return state


def test_ticker_change_is_followed_through_the_sec_number(monkeypatch):
    state = held_state()
    px = prices_of({"SPY": {"2026-12-18": 500.0}})                           # nothing for OLD any more
    monkeypatch.setattr(price_mod, "fetch", lambda tickers, start, **k: prices_of(
        {"NEW": {"2026-12-10": 49.0, "2026-12-11": 50.0, "2026-12-18": 55.0}}))
    warnings, tell = run.check_listings(state, ListingSec({"0": {"cik_str": 7, "ticker": "NEW"}}), px, TODAY)
    p = state["positions"][0]
    assert p["ticker"] == "NEW" and p["value"] == pytest.approx(11.0) and p["price_date"] == "2026-12-18"
    assert "no_price_since" not in p and not warnings and not tell
    assert state["actions"][-1]["action"] == "TICKER" and state["actions"][-1]["old_ticker"] == "OLD"


def test_company_with_no_ticker_left_keeps_its_value_and_is_told_once():
    state = held_state()
    px = prices_of({"SPY": {"2026-12-18": 500.0}})
    client = ListingSec({"0": {"cik_str": 320193, "ticker": "AAPL"}})
    _, tell = run.check_listings(state, client, px, TODAY)
    p = state["positions"][0]
    assert p["value"] == 10.0 and p["listing"] == "gone" and p["no_price_since"] == "2026-12-11"
    assert p["note"].startswith(run.NO_PRICE_NOTE) and "taken over" in p["note"]
    assert [t["ticker"] for t in tell] == ["OLD"]
    _, tell2 = run.check_listings(state, client, px, TODAY + dt.timedelta(days=7))
    assert tell2 == [] and p["no_price_runs"] == 2                         # told once
    trading = prices_of({"OLD": {"2027-01-08": 51.0}, "SPY": {"2027-01-08": 505.0}})
    run.check_listings(state, client, trading, TODAY + dt.timedelta(days=14))
    assert "no_price_since" not in p and p["note"] is None                # prices are back: cleared


def test_listed_company_without_a_price_is_told_after_two_weeks():
    state = held_state()
    px = prices_of({"SPY": {"2026-12-18": 500.0}})
    client = ListingSec({"0": {"cik_str": 7, "ticker": "OLD"}})            # still listed: a price glitch
    assert run.check_listings(state, client, px, TODAY)[1] == []
    assert [t["ticker"] for t in run.check_listings(state, client, px, TODAY)[1]] == ["OLD"]
    assert state["positions"][0]["listing"] == "listed"


def test_review_keeps_a_holding_under_a_new_sec_number():
    rules = R.V2_1
    state = portfolio.new_state(TODAY, rules)
    table = review_table()
    table["name"] = [f"Company{i} Inc" for i in range(len(table))]
    portfolio.review(state, table, dt.date(2026, 12, 11), TODAY, rules)
    a, b = state["positions"][:2]
    t2 = table.copy()
    t2.loc[t2.cik == a["cik"], "cik"] = 9001                                  # new holding company, same ticker and name
    t2.loc[t2.cik == b["cik"], ["cik", "name"]] = [9002, "Unrelated Ltd"]     # ticker reused by another company
    portfolio.review(state, t2, dt.date(2027, 3, 12), dt.date(2027, 3, 15), rules)
    held = {p["ticker"]: p["cik"] for p in state["positions"]}
    assert held[a["ticker"]] == 9001
    assert [(c["ticker"], c["reason"]) for c in state["closed"]] == [(b["ticker"], "left the S&P 500")]
    assert [x["action"] for x in state["actions"]].count("CIK") == 1


# ----------------------------------------------------------------------------
# Note for the owner
# ----------------------------------------------------------------------------
def test_owner_note_says_what_needs_attention(tmp_path, monkeypatch):
    assert run.owner_note(TODAY, "Weekly update done.", True, False, [], [], []) is None
    alerts = [{"date": "2026-12-22", "ticker": "BK", "item": "1.03", "what": "Bankruptcy or receivership",
               "accn": "a1", "url": "https://www.sec.gov/x", "action": "sold"},
              {"date": "2026-12-23", "ticker": "AU", "item": "4.01", "what": "Change of auditor",
               "accn": "a2", "url": None, "action": "check"}]
    actions = [{"date": "2026-12-26", "action": "SELL", "ticker": "BK", "name": "Bank Co", "ret": -0.4,
                "reason": "8-K item 1.03: Bankruptcy or receivership (filed 2026-12-22)"},
               {"date": "2026-12-26", "action": "TICKER", "ticker": "NEW", "name": "Seven Corp",
                "reason": "ticker changed from OLD to NEW (the company's ticker in SEC's list)"}]
    no_price = [{"ticker": "GONE", "name": "Gone Co", "note": "No price since 2026-12-11."}]
    title, body = run.owner_note(TODAY, "Weekly update done.", True, False, alerts, actions, no_price)
    assert title == ("Investment engine 2026-12-26: 1 sale on an 8-K, 1 8-K alert to check, "
                     "1 ticker or SEC number change, no price for 1 holding")
    assert "**Sold BK**" in body and "**Check AU**" in body and "decide whether it still belongs" in body
    assert "### Trades" not in body                      # the 8-K sale is listed once, under 8-K filings
    assert "ticker changed from OLD to NEW" in body and "No price since 2026-12-11." in body
    assert body.rstrip().endswith(config.SITE_URL)
    failed = run.owner_note(TODAY, "Review not applied.", False, False, [], [], [])
    assert failed[0].endswith("review not applied")
    monkeypatch.setenv("NOTE_DIR", str(tmp_path / "note"))
    run.post_note((title, body))
    assert (tmp_path / "note" / "note-title.txt").read_text().strip() == title
    assert (tmp_path / "note" / "note-body.md").read_text() == body


def test_review_run_leaves_a_note(tmp_path, monkeypatch):
    from tests.test_run import use_tmp
    use_tmp(tmp_path, monkeypatch)
    monkeypatch.setenv("NOTE_DIR", str(tmp_path / "note"))
    assert run.main(["--force-review"]) == 0
    state = json.loads((tmp_path / "state.json").read_text())
    title = (tmp_path / "note" / "note-title.txt").read_text().strip()
    assert title.startswith("Investment engine ") and f"review done ({run._plural(len(state['positions']), 'buy')}, 0 sells)" in title
    assert state["notes_since"] == dt.datetime.now(dt.timezone.utc).date().isoformat()
    (tmp_path / "note" / "note-title.txt").unlink()
    assert run.main([]) == 0                              # a quiet week: no note
    assert not (tmp_path / "note" / "note-title.txt").exists()


def test_first_run_with_notes_says_they_are_on(tmp_path, monkeypatch):
    from tests.test_run import use_tmp
    use_tmp(tmp_path, monkeypatch)
    assert run.main(["--force-review"]) == 0              # no NOTE_DIR: nothing posted, nothing marked
    assert "notes_since" not in json.loads((tmp_path / "state.json").read_text())
    monkeypatch.setenv("NOTE_DIR", str(tmp_path / "note"))
    assert run.main([]) == 0                              # a quiet week, but notes were never on
    assert (tmp_path / "note" / "note-title.txt").read_text().strip().endswith("notes to the owner are on")
    (tmp_path / "note" / "note-title.txt").unlink()
    assert run.main([]) == 0
    assert not (tmp_path / "note" / "note-title.txt").exists()


# ----------------------------------------------------------------------------
# Historical test: very bad events between reviews
# ----------------------------------------------------------------------------
def test_simulate_sells_on_a_very_bad_event_between_reviews():
    rows = [{"ticker": f"T{i}", "name": f"Company {i}", "sector": SECTORS[i % 3], "sub_industry": "",
             "cik": i, "source": "test"} for i in range(1, 31)]
    uni = pd.DataFrame(rows)

    def universe_on(day):
        df = uni.copy()
        df.attrs["members"] = 30
        return df

    facts = {i: bt.slim(synthetic_facts(i)) for i in range(1, 31)}
    idx = pd.bdate_range("2010-06-01", "2013-06-28")               # a year of prices before the first review
    t = np.arange(len(idx))
    data = {tk: 50 + 0.02 * t * (1 + (j % 5) / 10) for j, tk in enumerate(uni["ticker"])}
    data["SPY"] = 100 + 0.03 * t
    adj = pd.DataFrame(data, index=idx)
    hp = bt.HistPrices(adj, adj.copy(), adj.copy(), pd.DataFrame(0.0, index=idx, columns=adj.columns))
    reviews = [dt.date(2012, 3, 15), dt.date(2012, 9, 15), dt.date(2013, 3, 15)]
    end = dt.date(2013, 6, 28)
    base = bt.simulate(reviews, end, universe_on, facts, hp, R.V2_1)
    assert base["closed"] == [] and len(base["reviews"][0]["holdings"]) >= 2
    first = base["reviews"][0]["holdings"]
    hit, early = int(first[0][1:]), int(first[1][1:])
    events = {hit: [{"date": "2012-06-01", "items": ["4.02"], "accn": "x1", "url": None}],
              early: [{"date": "2012-01-10", "items": ["1.03"], "accn": "x2", "url": None}]}   # before the purchase
    res = bt.simulate(reviews, end, universe_on, facts, hp, R.V2_1, events=events)
    assert [(c["ticker"], c["sold_on"]) for c in res["closed"]] == [(f"T{hit}", "2012-06-01")]
    assert res["closed"][0]["reason"].startswith("8-K item 4.02")
    assert f"T{early}" in res["reviews"][-1]["holdings"]
    # bought back at the next review, it is not sold again for the same filing
    assert f"T{hit}" in res["reviews"][1]["holdings"] and f"T{hit}" in res["reviews"][-1]["holdings"]
    assert len(res["closed"]) == 1
    assert res["curve"][-1]["after_tax"] < res["curve"][-1]["model"]     # the ledger mirrored the sale


def test_saved_inputs_keep_the_event_history(tmp_path):
    from tests.test_backtest import synthetic_inputs
    data = synthetic_inputs()
    data["events"] = {1: [{"date": "2012-06-01", "items": ["4.02"], "accn": "x1", "url": None}]}
    data["events_meta"] = {"since": "2012-03-15", "companies": 30, "read": 30, "unread": []}
    live, compare = bt.evaluate(data, dt.date(2013, 6, 28))
    assert compare["events"]["modelled"] is True and compare["events"]["read"] == 30
    bt.save_inputs(data, tmp_path / "cache")
    back = bt.load_inputs(tmp_path / "cache")
    assert back["events"] == data["events"] and back["events_meta"] == data["events_meta"]
    assert json.dumps(bt.evaluate(back, dt.date(2013, 6, 28))[1]["rules"]["2.1"]["trades"], default=str) == \
        json.dumps(compare["rules"]["2.1"]["trades"], default=str)


# ----------------------------------------------------------------------------
# Membership history: the rebuilt point-in-time list, carried forward through its rename log
# ----------------------------------------------------------------------------
CHANGES = """date,action,ticker,company,reason,related,note,source
2015-01-05,add,BB,Beta,rename,AA,,
2015-01-05,remove,AA,Alpha,rename,BB,,
2016-06-01,remove,XX,Gone Co,acquired,QQ,,
2016-06-01,add,QQ,Quick,replacement,XX,,
2020-03-02,add,CC,Gamma,rename,BB,,
2020-03-02,remove,BB,Beta,rename,CC,,
"""
HISTORY = '''date,tickers
2012-01-03,"AA,XX,BRK.B"
2016-01-04,"BB,XX,BRK.B"
2016-06-01,"BB,QQ,BRK.B"
2021-01-04,"CC,QQ,BRK.B"
'''


def test_point_in_time_tickers_are_carried_to_the_later_ticker():
    later = bt.later_ticker_map(CHANGES)
    assert later("AA", dt.date(2012, 1, 3)) == "CC" and later("BB", dt.date(2016, 1, 4)) == "CC"
    assert later("CC", dt.date(2021, 1, 4)) == "CC" and later("XX", dt.date(2012, 1, 3)) == "XX"
    assert later("AA", dt.date(2015, 1, 5)) == "AA"        # a rename on the row's own date is already applied
    hist = bt.parse_history(HISTORY, later)
    assert [r for r in hist["tickers"]] == [["BRK-B", "CC", "XX"], ["BRK-B", "CC", "XX"],
                                            ["BRK-B", "CC", "QQ"], ["BRK-B", "CC", "QQ"]]
    assert bt.parse_history(HISTORY)["tickers"].iat[0] == ["AA", "BRK-B", "XX"]


class FakeResponse:
    def __init__(self, text, status=200):
        self.text, self.status_code, self.content = text, status, text.encode()


class FakeSession:
    def __init__(self, pages):
        self.pages = pages

    def get(self, url, timeout=None):
        return FakeResponse(self.pages[url]) if url in self.pages else FakeResponse("", 404)


def test_load_history_prefers_the_rebuilt_list_and_falls_back_to_the_pinned_one(monkeypatch):
    big = HISTORY + "\n" * 200_000                  # the loader expects a file of realistic size
    log = CHANGES + "\n" * 20_000
    hist, source = bt.load_history(FakeSession({bt.HISTORY_URL: big, bt.RENAMES_URL: log, bt.OLD_HISTORY_URL: big}))
    assert source == "rebuilt" and hist["tickers"].iat[0] == ["BRK-B", "CC", "XX"]
    hist, source = bt.load_history(FakeSession({bt.OLD_HISTORY_URL: big}))
    assert source == "pinned" and hist["tickers"].iat[0] == ["AA", "BRK-B", "XX"]
    with pytest.raises(RuntimeError):
        bt.load_history(FakeSession({}))


def test_saved_inputs_keep_the_history_source(tmp_path):
    from tests.test_backtest import synthetic_inputs
    data = synthetic_inputs()
    data["history_source"] = "rebuilt"
    live, compare = bt.evaluate(data, dt.date(2013, 6, 28))
    assert compare["history_source"] == bt.HISTORY_SOURCES["rebuilt"]
    bt.save_inputs(data, tmp_path / "cache")
    assert bt.load_inputs(tmp_path / "cache")["history_source"] == "rebuilt"
    del data["history_source"]                      # inputs exported before the rebuild
    assert bt.evaluate(data, dt.date(2013, 6, 28))[1]["history_source"] == bt.HISTORY_SOURCES["pinned"]
