"""Quality gate and ranking (rules in invest/config.py)."""
from __future__ import annotations

import datetime as dt
from typing import Any, Dict, Mapping, Optional

import numpy as np
import pandas as pd

from invest import config

GATE_LABELS = {
    "gate_profit": "net income over the last 12 months is positive",
    "gate_cash": "operating cash flow covers net income",
    "gate_cfa": "operating cash flow / assets in the top 40% of its sector",
    "gate_debt": "debt / assets not in the worst 20% of its sector",
}


def build_table(universe: pd.DataFrame, metrics: Mapping[int, Dict[str, Any]],
                closes: Mapping[str, Optional[float]]) -> pd.DataFrame:
    """One row per company with the raw inputs and the three ratios."""
    rows = []
    for u in universe.itertuples(index=False):
        m = metrics.get(int(u.cik)) or {"missing": ["not fetched"]}
        price = closes.get(u.ticker)
        missing = list(m.get("missing") or [])
        if price is None or not np.isfinite(price) or price <= 0:
            missing.append("price")
            price = None
        shares = m.get("shares")
        mcap = price * shares if (price and shares) else None
        assets = m.get("assets")
        ocf = m.get("ocf_ttm")
        debt = m.get("debt")
        equity = m.get("equity")
        ok_assets = assets is not None and assets > 0
        da = m.get("da")
        if da is None and debt is not None and ok_assets:
            da = debt / assets
        rows.append({
            "ticker": u.ticker, "name": u.name, "sector": u.sector, "cik": int(u.cik),
            "price": price, "ni_ttm": m.get("ni_ttm"), "ocf_ttm": ocf,
            "assets": assets, "debt": debt, "equity": equity, "shares": shares, "market_cap": mcap,
            "period_end": m.get("period_end"), "balance_date": m.get("balance_date"),
            "cfa": ocf / assets if (ocf is not None and ok_assets) else None,
            "da": da,
            "bm": equity / mcap if (equity is not None and mcap) else None,
            "missing": ", ".join(dict.fromkeys(missing)),
        })
    return pd.DataFrame(rows)


def score(table: pd.DataFrame) -> pd.DataFrame:
    """Adds sector percentiles, the composite rank and the four gate checks."""
    df = table.copy()
    df["excluded"] = df["sector"].isin(config.EXCLUDED_SECTORS)
    needed = ["ni_ttm", "ocf_ttm", "cfa", "da", "bm"]
    df["scored"] = ~df["excluded"] & df[needed].notna().all(axis=1)
    s = df[df["scored"]].copy()
    for col in ("ni_ttm", "ocf_ttm", "cfa", "da", "bm"):
        s[col] = s[col].astype(float)
    by_sector = s.groupby("sector")
    s["cfa_pct"] = by_sector["cfa"].rank(pct=True, method="average") * 100  # higher = more cash per asset
    s["debt_pct"] = by_sector["da"].rank(pct=True, method="average") * 100   # higher = more indebted
    s["bm_pct"] = by_sector["bm"].rank(pct=True, method="average") * 100    # higher = cheaper
    s["composite"] = (s["cfa_pct"] + s["bm_pct"]) / 2
    s["composite_pct"] = s["composite"].rank(pct=True, method="average") * 100
    s["gate_profit"] = s["ni_ttm"] > 0
    s["gate_cash"] = s["ocf_ttm"] >= s["ni_ttm"]
    s["gate_cfa"] = s["cfa_pct"] > 100 * (1 - config.PROFIT_TOP_FRACTION)
    s["gate_debt"] = s["debt_pct"] <= 100 * (1 - config.DEBT_WORST_FRACTION)
    s["passes"] = s[list(GATE_LABELS)].all(axis=1)
    cols = ["cfa_pct", "debt_pct", "bm_pct", "composite", "composite_pct", "passes"] + list(GATE_LABELS)
    df = df.join(s[cols])
    df["passes"] = df["passes"].fillna(False).astype(bool)
    df = df.sort_values(["scored", "composite", "cfa_pct", "ticker"],
                        ascending=[False, False, False, True], na_position="last")
    return df.reset_index(drop=True)


def failed_checks(row: Mapping[str, Any]) -> list:
    return [GATE_LABELS[k] for k in GATE_LABELS if row.get(k) is False or row.get(k) == 0]
