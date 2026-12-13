"""Daily closing prices from Yahoo Finance (via yfinance)."""
from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass, field
from typing import Iterable, List, Optional

import pandas as pd

logger = logging.getLogger(__name__)


@dataclass
class Prices:
    close: pd.DataFrame          # split-adjusted closes (the actual traded price on the last day)
    adj: pd.DataFrame            # split- and dividend-adjusted closes, for total-return tracking
    missing: List[str] = field(default_factory=list)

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


def _download(tickers: List[str], start: dt.date) -> pd.DataFrame:
    import yfinance as yf
    return yf.download(tickers, start=start.isoformat(), auto_adjust=False, actions=False,
                       progress=False, threads=True, group_by="column", multi_level_index=True)


def fetch(tickers: Iterable[str], start: dt.date, downloader=None) -> Prices:
    """Closes from `start` to the latest session; one retry per ticker that came back empty."""
    tickers = sorted({t for t in tickers if t})
    if not tickers:
        return Prices(pd.DataFrame(), pd.DataFrame(), [])
    dl = downloader or _download
    data = dl(tickers, start)
    close = _field(data, "Close", tickers).reindex(columns=tickers)
    adj = _field(data, "Adj Close", tickers).reindex(columns=tickers)
    missing = [t for t in tickers if close[t].dropna().empty or adj[t].dropna().empty]
    if len(missing) > 50:   # the source is down or blocking; retrying one by one would only take hours
        logger.warning("Prices missing for %d tickers; skipping retries", len(missing))
        return Prices(close.sort_index(), adj.sort_index(), missing)
    for t in list(missing):
        try:
            one = dl([t], start)
            c1 = _field(one, "Close", [t])
            a1 = _field(one, "Adj Close", [t])
        except Exception as e:  # noqa: BLE001 - keep going, the ticker stays missing
            logger.warning("Price retry failed for %s: %r", t, e)
            continue
        if t in c1 and t in a1 and not c1[t].dropna().empty and not a1[t].dropna().empty:
            close = close.drop(columns=[t]).join(c1[[t]], how="outer")
            adj = adj.drop(columns=[t]).join(a1[[t]], how="outer")
            missing.remove(t)
    return Prices(close.sort_index(), adj.sort_index(), missing)
