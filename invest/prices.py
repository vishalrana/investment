"""Daily closing prices from Yahoo Finance (via yfinance), and the price history the rules read."""
from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

BATCH = 100   # tickers per download call


@dataclass
class Prices:
    close: pd.DataFrame          # split-adjusted closes (the actual traded price on the last day)
    adj: pd.DataFrame            # split- and dividend-adjusted closes, for total-return tracking
    missing: List[str] = field(default_factory=list)
    splits: pd.DataFrame = field(default_factory=pd.DataFrame)   # split ratios on their dates (actions=True)
    dividends: pd.DataFrame = field(default_factory=pd.DataFrame)  # cash per share on ex-dates (actions=True)

    def last_date(self, ticker: str) -> Optional[dt.date]:
        s = self.adj.get(ticker)
        if s is None or s.dropna().empty:
            return None
        return s.dropna().index[-1].date()

    def last_close(self, ticker: str) -> Optional[float]:
        s = self.close.get(ticker)
        if s is None or s.dropna().empty:
            return None
        return float(s.dropna().iloc[-1])

    def adj_on_or_before(self, ticker: str, day: dt.date) -> Optional[float]:
        s = self.adj.get(ticker)
        if s is None:
            return None
        s = s.dropna()
        s = s[s.index.date <= day]
        return None if s.empty else float(s.iloc[-1])

    def last_adj(self, ticker: str) -> Optional[float]:
        s = self.adj.get(ticker)
        if s is None or s.dropna().empty:
            return None
        return float(s.dropna().iloc[-1])

    def market(self, day: dt.date) -> "Market":
        """The price history seen from `day`, as screen.build_table reads it (rules 2.0)."""
        return Market(HistPrices(self.adj, self.close, None, self.splits), day)


def _field(data: pd.DataFrame, name: str, tickers: List[str]) -> pd.DataFrame:
    if data is None or data.empty:
        return pd.DataFrame(columns=tickers, dtype=float)
    if isinstance(data.columns, pd.MultiIndex):
        level0 = data.columns.get_level_values(0)
        if name in level0:
            out = data[name]
        else:  # grouped by ticker
            out = data.xs(name, axis=1, level=1)
    else:
        out = data[[name]].rename(columns={name: tickers[0]})
    out = out.copy()
    out.index = pd.to_datetime(out.index).tz_localize(None) if getattr(out.index, "tz", None) else pd.to_datetime(out.index)
    return out.astype(float)


def _splits(data: pd.DataFrame, tickers: List[str], name: str = "Stock Splits") -> pd.DataFrame:
    try:
        return _field(data, name, tickers).reindex(columns=tickers)
    except KeyError:   # no split (or dividend) column came back: none in the window
        return pd.DataFrame(columns=tickers, dtype=float)


def _download(tickers: List[str], start: dt.date, actions: bool = False) -> pd.DataFrame:
    import yfinance as yf
    return yf.download(tickers, start=start.isoformat(), auto_adjust=False, actions=actions,
                       progress=False, threads=True, group_by="column", multi_level_index=True)


def _join(frames: List[pd.DataFrame], tickers: List[str]) -> pd.DataFrame:
    frames = [f for f in frames if f is not None and not f.empty]
    if not frames:
        return pd.DataFrame(columns=tickers, dtype=float)
    out = pd.concat(frames, axis=1)
    out = out.loc[:, ~out.columns.duplicated()]
    return out.reindex(columns=tickers).sort_index()


def fetch(tickers: Iterable[str], start: dt.date, downloader=None, actions: bool = False) -> Prices:
    """Closes from `start` to the latest session, in batches; one retry per ticker that came back empty.
    With actions=True the split ratios come too (rules 2.0 compares share counts across splits), and the
    dividends (the daily check flags a dividend stopped or cut)."""
    tickers = sorted({t for t in tickers if t})
    if not tickers:
        return Prices(pd.DataFrame(), pd.DataFrame(), [])
    dl = downloader or _download

    def get(batch: List[str]) -> pd.DataFrame:
        return dl(batch, start, actions=True) if actions else dl(batch, start)

    closes, adjs, splits, divs = [], [], [], []
    for i in range(0, len(tickers), BATCH):
        batch = tickers[i:i + BATCH]
        data = get(batch)
        closes.append(_field(data, "Close", batch).reindex(columns=batch))
        adjs.append(_field(data, "Adj Close", batch).reindex(columns=batch))
        if actions:
            splits.append(_splits(data, batch))
            divs.append(_splits(data, batch, "Dividends"))
    close, adj = _join(closes, tickers), _join(adjs, tickers)
    split = _join(splits, tickers) if actions else pd.DataFrame()
    div = _join(divs, tickers) if actions else pd.DataFrame()
    missing = [t for t in tickers if close[t].dropna().empty or adj[t].dropna().empty]
    if len(missing) > 50:   # the source is down or blocking; retrying one by one would only take hours
        logger.warning("Prices missing for %d tickers; skipping retries", len(missing))
        return Prices(close, adj, missing, split, div)
    for t in list(missing):
        try:
            one = get([t])
            c1 = _field(one, "Close", [t])
            a1 = _field(one, "Adj Close", [t])
            s1 = _splits(one, [t]) if actions else None
            d1 = _splits(one, [t], "Dividends") if actions else None
        except Exception as e:  # noqa: BLE001 - keep going, the ticker stays missing
            logger.warning("Price retry failed for %s: %r", t, e)
            continue
        if t in c1 and t in a1 and not c1[t].dropna().empty and not a1[t].dropna().empty:
            close = close.drop(columns=[t]).join(c1[[t]], how="outer").reindex(columns=tickers)
            adj = adj.drop(columns=[t]).join(a1[[t]], how="outer").reindex(columns=tickers)
            if s1 is not None and t in s1:
                split = split.drop(columns=[t]).join(s1[[t]], how="outer").reindex(columns=tickers)
            if d1 is not None and t in d1:
                div = div.drop(columns=[t]).join(d1[[t]], how="outer").reindex(columns=tickers)
            missing.remove(t)
    return Prices(close.sort_index(), adj.sort_index(), missing, split.sort_index() if actions else split,
                  div.sort_index() if actions else div)


# ----------------------------------------------------------------------------
# Price history (shared by the live review and the historical test)
# ----------------------------------------------------------------------------
def real_split(ratio: float) -> bool:
    """True for ordinary split ratios (2, 3, 3/2, 5/4, 1/8 ...); False for the odd factors Yahoo lists for
    spin-offs (1.158, 2.376 ...), which change the price history but not the share count."""
    if not ratio or ratio <= 0:
        return False
    for x in (ratio, 1.0 / ratio):
        for q in (1, 2, 3, 4):
            v = x * q
            if round(v) >= 1 and abs(v - round(v)) < 0.005 * v:
                return True
    return False


class HistPrices:
    """Daily history with fast 'last value on or before a day' lookups.

    adj: split- and dividend-adjusted closes (total return); raw: closes as traded at the time (market
    value); close: split-adjusted closes, so adj / close isolates dividends; splits: split ratios."""

    def __init__(self, adj: pd.DataFrame, raw: pd.DataFrame, close: Optional[pd.DataFrame] = None,
                 splits: Optional[pd.DataFrame] = None):
        self._adj = {t: self._arrays(adj[t]) for t in adj.columns}
        self._raw = {t: self._arrays(raw[t]) for t in raw.columns}
        self._dfac: Dict[str, Tuple[np.ndarray, np.ndarray]] = {}
        if close is not None:
            fac = adj / close.reindex(index=adj.index, columns=adj.columns)
            self._dfac = {t: self._arrays(fac[t]) for t in fac.columns}
        self._splits: Dict[str, List[Tuple[dt.date, float]]] = {}
        if splits is not None:
            for t in splits.columns:
                s = splits[t].dropna()
                s = s[s > 0]
                if len(s):
                    self._splits[t] = [(pd.Timestamp(d).date(), float(v)) for d, v in s.items()]

    @staticmethod
    def _arrays(s: pd.Series) -> Tuple[np.ndarray, np.ndarray]:
        s = s.dropna()
        s = s[s > 0]
        return pd.to_datetime(s.index).values.astype("datetime64[D]"), s.values.astype(float)

    @staticmethod
    def _at(table: Dict[str, Tuple[np.ndarray, np.ndarray]], ticker: str,
            day: dt.date) -> Tuple[Optional[dt.date], Optional[float]]:
        a = table.get(ticker)
        if a is None or not len(a[0]):
            return None, None
        i = int(np.searchsorted(a[0], np.datetime64(day, "D"), side="right")) - 1
        if i < 0:
            return None, None
        return a[0][i].astype(object), float(a[1][i])

    def adj_at(self, ticker: str, day: dt.date):
        return self._at(self._adj, ticker, day)

    def raw_at(self, ticker: str, day: dt.date):
        return self._at(self._raw, ticker, day)

    def first_date(self, ticker: str) -> Optional[dt.date]:
        a = self._adj.get(ticker)
        return a[0][0].astype(object) if a is not None and len(a[0]) else None

    def dfac_at(self, ticker: str, day: dt.date) -> float:
        """Adjusted close / close: grows by (1 + dividend yield) on each ex-dividend day."""
        return self._at(self._dfac, ticker, day)[1] or 1.0

    def split_factor(self, ticker: str, d0: dt.date, d1: dt.date, real_only: bool = False) -> float:
        """Product of split ratios effective after d0 and on or before d1. With real_only, only ordinary
        split ratios count, not the odd factors Yahoo lists for spin-offs (they change no share count)."""
        f = 1.0
        for d, r in self._splits.get(ticker, []):
            if d0 < d <= d1 and (not real_only or real_split(r)):
                f *= r
        return f

    def momentum(self, ticker: str, day: dt.date) -> Optional[float]:
        """Total return from 12 months to 1 month before `day` (the month before is skipped)."""
        a, b = day - dt.timedelta(days=365), day - dt.timedelta(days=30)
        d0, v0 = self.adj_at(ticker, a)
        d1, v1 = self.adj_at(ticker, b)
        if d0 is None or d1 is None or (a - d0).days > 10 or (b - d1).days > 10 or not v0:
            return None
        return v1 / v0 - 1.0


class Market:
    """Price history seen from one review day, in the shape screen.build_table expects."""

    def __init__(self, hp: HistPrices, day: dt.date):
        self.hp, self.day = hp, day

    def momentum(self, ticker: str) -> Optional[float]:
        return self.hp.momentum(ticker, self.day)

    def split_factor(self, ticker: str, d0: dt.date, d1: dt.date, real_only: bool = False) -> float:
        return self.hp.split_factor(ticker, d0, min(d1, self.day), real_only)
