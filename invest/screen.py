"""Quality gate and ranking (rules in invest/config.py and invest/rules.py)."""
from __future__ import annotations

import datetime as dt
import math
from typing import Any, Dict, Mapping, Optional

import numpy as np
import pandas as pd

from invest import config
from invest import rules as rules_mod

GATE_LABELS = {
    "gate_profit": "net income over the last 12 months is positive",
    "gate_cash": "operating cash flow covers net income",
    "gate_cfa": "operating cash flow / assets in the top 40% of its sector",
    "gate_debt": "debt / assets not in the worst 20% of its sector",
}

# Rules 2.0: gates to buy, and the looser gates to keep.
BUY_LABELS_2 = dict(GATE_LABELS, **{
    "gate_mom": "12-month price return (skipping the latest month) not in the bottom 30% of its sector",
    "gate_iss": "share-count growth over 12 months not in the top 20% of its sector",
})
KEEP_LABELS_2 = {
    "gate_profit": GATE_LABELS["gate_profit"],
    "gate_cash": GATE_LABELS["gate_cash"],
    "keep_cfa": "operating cash flow / assets in the top 60% of its sector",
    "gate_debt": GATE_LABELS["gate_debt"],
}

# Rules 2.2: the bank group's own checks, all against the other banks.
BANK_BUY_LABELS = {
    "gate_profit": "net income to common shareholders over the last 12 months is positive",
    "gate_capital": "marked capital not in the weakest 20% of banks",
    "gate_growth": "loan growth over 3 years not in the fastest 20% of banks",
    "gate_mom": "12-month price return (skipping the latest month) not in the bottom 30% of banks",
    "gate_iss": "share-count growth over 12 months not in the top 20% of banks",
}
BANK_KEEP_LABELS = {
    "gate_profit": BANK_BUY_LABELS["gate_profit"],
    "gate_capital": BANK_BUY_LABELS["gate_capital"],
}
BANK_COLUMNS = ("capital", "loan_growth", "capital_pct", "growth_pct", "gate_capital", "gate_growth")


def _per_ev(x: Optional[float], ev: Optional[float]) -> Optional[float]:
    if x is None or ev is None:
        return None
    if ev > 0:
        return x / ev
    return math.inf if x > 0 else None   # more cash than market value and debt together: cheapest


# Market value = cover-page share count x price on the review date. An S&P 500 company's value lies far
# inside this range; a count that implies a value outside it was filed in the wrong unit.
MIN_MARKET_VALUE, MAX_MARKET_VALUE = 1e8, 8e12


def repaired_shares(ticker: str, shares: float, m: Mapping[str, Any], price: float, market: Any) -> Optional[float]:
    """The cover-page count is as of its own date: apply ordinary splits since then (Apple, Sep 2020: a
    quarter of its value otherwise). If the value it implies is impossible (AMD's August 2012 count was
    filed in millions of shares), rescale by a power of 1,000, picking the unit closest to the company's
    other cover counts of the last three years; None if no unit fits."""
    d0 = dt.date.fromisoformat(m["shares_date"])
    sh = shares * market.split_factor(ticker, d0, market.day, real_only=True)
    if MIN_MARKET_VALUE <= price * sh <= MAX_MARKET_VALUE:
        return sh
    others = [c * market.split_factor(ticker, dt.date.fromisoformat(d), market.day, real_only=True)
              for d, c in (m.get("share_history") or [])]
    ref = float(np.median(others)) if others else None
    options = [sh / k for k in (1e6, 1e3, 1e-3, 1e-6) if MIN_MARKET_VALUE <= price * sh / k <= MAX_MARKET_VALUE]
    if not options:
        return None
    return min(options, key=lambda x: abs(math.log(x / ref))) if ref else options[0]


def build_table(universe: pd.DataFrame, metrics: Mapping[int, Dict[str, Any]],
                closes: Mapping[str, Optional[float]], market: Any = None) -> pd.DataFrame:
    """One row per company with the raw inputs and the ratios.

    `market`, when given, supplies price history: market.momentum(ticker) is the 12-month return
    skipping the latest month, and market.split_factor(ticker, d0, d1) the split ratio between two
    dates (to compare share counts across splits). Rules 1.1 needs neither."""
    rows = []
    for u in universe.itertuples(index=False):
        m = metrics.get(int(u.cik)) or {"missing": ["not fetched"]}
        price = closes.get(u.ticker)
        missing = list(m.get("missing") or [])
        if price is None or not np.isfinite(price) or price <= 0:
            missing.append("price")
            price = None
        shares = m.get("shares")
        if market is not None and shares and price and m.get("shares_date"):
            shares = repaired_shares(u.ticker, shares, m, price, market)
        mcap = price * shares if (price and shares) else None
        assets = m.get("assets")
        ocf = m.get("ocf_ttm")
        debt = m.get("debt")
        equity = m.get("equity")
        ok_assets = assets is not None and assets > 0
        da = m.get("da")
        if da is None and debt is not None and ok_assets:
            da = debt / assets
        cash = m.get("cash")
        ev = mcap + debt - (cash or 0.0) if (mcap and debt is not None) else None
        growth = None
        if market is not None and m.get("shares_now") and m.get("shares_then"):
            factor = market.split_factor(u.ticker, dt.date.fromisoformat(m["shares_then_date"]),
                                         dt.date.fromisoformat(m["shares_now_date"]))
            if factor and factor > 0:
                growth = m["shares_now"] / (m["shares_then"] * factor) - 1
        rows.append({
            "ticker": u.ticker, "name": u.name, "sector": u.sector, "cik": int(u.cik),
            "capital": m.get("capital"), "loan_growth": m.get("loan_growth"),
            "price": price, "ni_ttm": m.get("ni_ttm"), "ocf_ttm": ocf,
            "assets": assets, "debt": debt, "equity": equity, "shares": shares, "market_cap": mcap,
            "period_end": m.get("period_end"), "balance_date": m.get("balance_date"),
            "cfa": ocf / assets if (ocf is not None and ok_assets) else None,
            "da": da,
            "bm": equity / mcap if (equity is not None and mcap) else None,
            "ebit_ttm": m.get("ebit_ttm"), "cash": cash, "ev": ev,
            "ebit_ev": _per_ev(m.get("ebit_ttm"), ev), "ocf_ev": _per_ev(ocf, ev),
            "mom": market.momentum(u.ticker) if market is not None else None,
            "share_growth": growth,
            "missing": ", ".join(dict.fromkeys(missing)),
        })
    return pd.DataFrame(rows)


def score(table: pd.DataFrame, rules: Optional[rules_mod.Rules] = None) -> pd.DataFrame:
    """Adds sector percentiles, the composite rank and the gate checks for the given rule set."""
    rules = rules or rules_mod.active()
    if rules.value_measure == "ev":
        return _score_ev(table, rules)
    df = table.copy()
    df["excluded"] = df["sector"].isin(config.EXCLUDED_SECTORS) | (df["sector"] == config.BANK_GROUP)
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
    s["gate_cfa"] = s["cfa_pct"] > 100 * (1 - rules.profit_buy_top)
    s["gate_debt"] = s["debt_pct"] <= 100 * (1 - rules.debt_worst)
    s["passes"] = s[list(GATE_LABELS)].all(axis=1)
    cols = ["cfa_pct", "debt_pct", "bm_pct", "composite", "composite_pct", "passes"] + list(GATE_LABELS)
    df = df.join(s[cols])
    df["passes"] = df["passes"].fillna(False).astype(bool)
    df["buyable"] = df["passes"]
    df["keepable"] = df["passes"]
    df = df.sort_values(["scored", "composite", "cfa_pct", "ticker"],
                        ascending=[False, False, False, True], na_position="last")
    return df.reset_index(drop=True)


def _score_ev(table: pd.DataFrame, rules: rules_mod.Rules) -> pd.DataFrame:
    """Rules 2.0: value from EBIT / EV and operating cash flow / EV; ranks and zones within each sector.
    Rules 2.2 adds the bank group (config.BANK_GROUP), ranked on its own measures (_score_banks); earlier
    rule sets leave it out like the rest of Financials."""
    df = table.copy()
    for col in ("ebit_ev", "ocf_ev", "mom", "share_growth", "capital", "loan_growth"):
        if col not in df:
            df[col] = None
    is_bank = df["sector"] == config.BANK_GROUP
    df["excluded"] = df["sector"].isin(config.EXCLUDED_SECTORS) | (is_bank & (not rules.banks))
    needed = ["ni_ttm", "ocf_ttm", "cfa", "da", "ocf_ev"]
    df["scored"] = ~df["excluded"] & ~is_bank & df[needed].notna().all(axis=1)
    if rules.banks:
        df.loc[is_bank, "scored"] = (~df["excluded"] & is_bank
                                     & df[["ni_ttm", "capital", "loan_growth"]].notna().all(axis=1))[is_bank]
    s = df[df["scored"] & ~is_bank].copy()
    for col in ("ni_ttm", "ocf_ttm", "cfa", "da", "ocf_ev", "ebit_ev", "mom", "share_growth"):
        s[col] = pd.to_numeric(s[col], errors="coerce").astype(float)
    g = s.groupby("sector")
    s["cfa_pct"] = g["cfa"].rank(pct=True, method="average") * 100
    s["debt_pct"] = g["da"].rank(pct=True, method="average") * 100
    s["ocf_ev_pct"] = g["ocf_ev"].rank(pct=True, method="average") * 100
    s["ebit_ev_pct"] = g["ebit_ev"].rank(pct=True, method="average") * 100      # blank without EBIT
    s["value_pct"] = s[["ebit_ev_pct", "ocf_ev_pct"]].mean(axis=1)               # then cash flow alone
    s["composite"] = (s["cfa_pct"] + s["value_pct"]) / 2
    s["composite_pct"] = s.groupby("sector")["composite"].rank(pct=True, method="average") * 100
    s["mom_pct"] = g["mom"].rank(pct=True, method="average") * 100               # blank without history
    s["iss_pct"] = g["share_growth"].rank(pct=True, method="average") * 100      # higher = more issued
    s["gate_profit"] = s["ni_ttm"] > 0
    s["gate_cash"] = s["ocf_ttm"] >= s["ni_ttm"]
    s["gate_cfa"] = s["cfa_pct"] > 100 * (1 - rules.profit_buy_top)
    s["keep_cfa"] = s["cfa_pct"] > 100 * (1 - rules.profit_keep_top)
    s["gate_debt"] = s["debt_pct"] <= 100 * (1 - rules.debt_worst)
    mom_floor = 100 * (rules.momentum_bottom or 0.0)
    s["gate_mom"] = s["mom_pct"].notna() & (s["mom_pct"] > mom_floor)              # no history, no buy
    iss_cap = 100 * (1 - (rules.issuance_top or 0.0))
    s["gate_iss"] = s["iss_pct"].isna() | (s["iss_pct"] <= iss_cap)               # unknown counts pass
    s["buyable"] = s[list(BUY_LABELS_2)].all(axis=1)
    s["keepable"] = s[list(KEEP_LABELS_2)].all(axis=1)
    s["passes"] = s["buyable"]
    cols = ["cfa_pct", "debt_pct", "ocf_ev_pct", "ebit_ev_pct", "value_pct", "composite", "composite_pct",
            "mom_pct", "iss_pct", "passes", "buyable", "keepable", "keep_cfa"] + list(BUY_LABELS_2)
    if rules.banks:
        b = _score_banks(df[df["scored"] & is_bank], rules)
        s = pd.concat([s, b]) if len(b) else s
        cols += [c for c in ("capital_pct", "growth_pct", "gate_capital", "gate_growth") if c not in cols]
    df = df.join(s.reindex(columns=cols))
    for col in ("passes", "buyable", "keepable"):
        df[col] = df[col].fillna(False).astype(bool)
    df = df.sort_values(["scored", "composite_pct", "composite", "cfa_pct", "ticker"],
                        ascending=[False, False, False, False, True], na_position="last")
    return df.reset_index(drop=True)


def _score_banks(b: pd.DataFrame, rules: rules_mod.Rules) -> pd.DataFrame:
    """Rules 2.2: banks against banks. Rank = average of the percentile on marked capital (more is better) and
    on slow loan growth; checks: profit to common shareholders, capital not in the weakest 20%, loan growth
    not in the fastest 20%, and the usual price-trend and share-issuance checks within the group."""
    b = b.copy()
    for col in ("ni_ttm", "capital", "loan_growth", "mom", "share_growth"):
        b[col] = pd.to_numeric(b[col], errors="coerce").astype(float)
    if b.empty:
        return b
    b["capital_pct"] = b["capital"].rank(pct=True, method="average") * 100      # higher = more capital
    b["growth_pct"] = b["loan_growth"].rank(pct=True, method="average") * 100   # higher = faster growth
    slow_pct = (-b["loan_growth"]).rank(pct=True, method="average") * 100
    b["composite"] = (b["capital_pct"] + slow_pct) / 2
    b["composite_pct"] = b["composite"].rank(pct=True, method="average") * 100
    b["mom_pct"] = b["mom"].rank(pct=True, method="average") * 100
    b["iss_pct"] = b["share_growth"].rank(pct=True, method="average") * 100
    b["gate_profit"] = b["ni_ttm"] > 0
    b["gate_capital"] = b["capital_pct"] > 100 * config.BANK_CAPITAL_WORST
    b["gate_growth"] = b["growth_pct"] <= 100 * (1 - config.BANK_GROWTH_TOP)
    b["gate_mom"] = b["mom_pct"].notna() & (b["mom_pct"] > 100 * (rules.momentum_bottom or 0.0))
    b["gate_iss"] = b["iss_pct"].isna() | (b["iss_pct"] <= 100 * (1 - (rules.issuance_top or 0.0)))
    b["buyable"] = b[list(BANK_BUY_LABELS)].all(axis=1)
    b["keepable"] = b[list(BANK_KEEP_LABELS)].all(axis=1)
    b["passes"] = b["buyable"]
    for col in ("cfa_pct", "debt_pct", "ocf_ev_pct", "ebit_ev_pct", "value_pct", "keep_cfa", "gate_cash",
                "gate_cfa", "gate_debt"):
        b[col] = np.nan if col.endswith("pct") else None
    return b


def failed_checks(row: Mapping[str, Any], rules: Optional[rules_mod.Rules] = None, keep: bool = False) -> list:
    rules = rules or rules_mod.active()
    if row.get("sector") == config.BANK_GROUP:
        labels = BANK_KEEP_LABELS if keep else BANK_BUY_LABELS
    else:
        labels = GATE_LABELS if rules.value_measure == "bm" else (KEEP_LABELS_2 if keep else BUY_LABELS_2)
    return [labels[k] for k in labels if row.get(k) is False or row.get(k) == 0]
