"""The market-fall buy alert (config.MARKET_*): the S&P 500's record close, and the first close 20% or more
below it. Pure bookkeeping on index closes; the daily job (run.daily) feeds it and builds the buy list."""
from __future__ import annotations

from typing import Any, Dict, Optional, Tuple

import pandas as pd

from invest import config


def update(saved: Optional[Dict[str, Any]], closes: pd.Series,
           line: float = config.MARKET_FALL_LINE) -> Tuple[Dict[str, Any], bool]:
    """Walks the index closes not seen before and returns the new market state and whether a buy alert starts
    with them. A close at or above the record is a new record: it ends an alert and re-arms the next one. The
    first close at or below the line (record x (1 + line)) while armed starts an alert and disarms until the
    next record. On the first run (nothing saved) the history only sets the record and arms or disarms; an alert
    starts then only if the fall that crossed the line is still going on, with no record since."""
    m: Dict[str, Any] = dict(saved or {})
    s = pd.to_numeric(pd.Series(closes), errors="coerce").dropna()
    s = s[s > 0]
    if s.empty:
        return m, False
    s.index = pd.to_datetime(s.index)
    s = s[~s.index.duplicated(keep="last")].sort_index()
    first = not m.get("record")
    before = (m.get("alert") or {}).get("date")
    seen = m.get("date")
    record = float(m.get("record") or 0.0)
    record_date = m.get("record_date")
    armed = bool(m.get("armed", True))
    alert = m.get("alert")
    falls = list(m.get("past_falls") or [])
    for ts, close in s.items():
        day = ts.date().isoformat()
        if seen and day <= seen:
            continue
        close = float(close)
        if close >= record:
            record, record_date, armed, alert = close, day, True, None
            continue
        below = close / record - 1.0
        if armed and below <= line + 1e-12:
            armed = False
            alert = {"date": day, "close": round(close, 2), "record": round(record, 2),
                     "record_date": record_date, "below_record": round(below, 4)}
            falls.append({"date": day, "below_record": round(below, 4)})
    last_close = float(s.iloc[-1])
    m.update({
        "index": config.MARKET_INDEX_NAME, "symbol": config.MARKET_INDEX,
        "date": s.index[-1].date().isoformat(), "close": round(last_close, 2),
        "record": round(record, 2), "record_date": record_date,
        "below_record": round(last_close / record - 1.0, 4), "line": line,
        "armed": armed, "alert": alert, "past_falls": falls[-20:],
    })
    started = alert is not None and (first or alert.get("date") != before)
    return m, started
