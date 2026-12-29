"""The listing-exchange file behind the site's TradingView links."""
import datetime as dt
import json

import pandas as pd

from invest import run, sec

TODAY = dt.date(2026, 12, 30)

LISTING = {"fields": ["cik", "name", "ticker", "exchange"],
           "data": [[789019, "MICROSOFT CORP", "MSFT", "Nasdaq"],
                    [14693, "BROWN FORMAN CORP", "BF-B", "NYSE"],
                    [14693, "BROWN FORMAN CORP", "BF.A", "NYSE"],
                    [1374310, "Cboe Global Markets, Inc.", "CBOE", "CBOE"],
                    [1, "Some Company", "XYZ", None],
                    [2, "Short row"]]}


class ExchangeSec:
    def __init__(self, listing=LISTING, fail=False):
        self.listing, self.fail, self.calls = listing, fail, 0

    def get_json(self, url):
        assert url == sec.EXCHANGES_URL
        self.calls += 1
        if self.fail:
            raise sec.FetchError("down")
        return self.listing


def test_exchange_map_keeps_nyse_and_nasdaq_in_yahoo_spelling():
    m = sec.exchange_map(LISTING)
    assert m == {"MSFT": "NASDAQ", "BF-B": "NYSE", "BF-A": "NYSE"}
    assert sec.exchange_map(None) == {} and sec.exchange_map({"fields": ["cik"], "data": []}) == {}


def test_write_exchanges_writes_only_what_the_site_shows_and_only_on_change(tmp_path, monkeypatch):
    path = tmp_path / "exchanges.json"
    monkeypatch.setattr(run, "EXCHANGES_PATH", path)
    client = ExchangeSec()
    assert run.write_exchanges(client, ["MSFT", "BF-B", "CBOE", "NOPE"], TODAY)
    saved = json.loads(path.read_text())
    assert saved["exchanges"] == {"BF-B": "NYSE", "MSFT": "NASDAQ"} and saved["updated"] == "2026-12-30"
    before = path.read_text()
    assert not run.write_exchanges(client, ["BF-B", "MSFT"], TODAY + dt.timedelta(days=1))   # same list
    assert path.read_text() == before


def test_write_exchanges_keeps_the_old_file_when_sec_fails(tmp_path, monkeypatch):
    path = tmp_path / "exchanges.json"
    monkeypatch.setattr(run, "EXCHANGES_PATH", path)
    path.write_text(json.dumps({"exchanges": {"MSFT": "NASDAQ"}}))
    assert not run.write_exchanges(ExchangeSec(fail=True), ["MSFT"], TODAY)
    assert not run.write_exchanges(ExchangeSec(listing={}), ["MSFT"], TODAY)
    assert json.loads(path.read_text()) == {"exchanges": {"MSFT": "NASDAQ"}}


def test_shown_tickers_covers_the_index_holdings_closed_and_actions():
    state = {"positions": [{"ticker": "MU"}], "closed": [{"ticker": "GME"}],
             "actions": [{"ticker": "MSFT"}, {"action": "NOTE"}]}
    uni = pd.DataFrame({"ticker": ["AAPL", "MU"]})
    assert run.shown_tickers(state, uni) == ["AAPL", "GME", "MSFT", "MU"]
    assert run.shown_tickers(state, None) == ["GME", "MSFT", "MU"]
