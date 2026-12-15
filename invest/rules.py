"""
The rule sets the engine can run. Each is fixed; changing one means a new version recorded in RULES.md.

1.1 ran the live portfolio from 13 to 15 December 2026. 2.0 is the long-hold set specified in the
research doc "Improving the investment engine" on 13 December 2026 and frozen before it was tested; it
passed the switch test fixed beforehand and ran the live portfolio on 15 December 2026. 2.1 keeps 2.0's
buying but sells a holding only when it leaves the S&P 500; it runs the live portfolio since 15 December
2026. config.ACTIVE_RULES chooses the one the live job uses; the historical test runs all three.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from invest import config


@dataclass(frozen=True)
class Rules:
    name: str
    version: str
    value_measure: str                # "bm": book-to-market; "ev": EBIT / EV and operating cash flow / EV
    portfolio_size: int
    max_per_sector: Optional[int]     # cap on stocks per sector (1.1)
    sector_slots: bool                # slots per sector in proportion to market value (2.0)
    sector_buy_zone: bool             # buy and keep lines measured within the sector (2.0) or overall (1.1)
    buy_pct: float                    # buy zone: rank at or above this percentile
    keep_pct: float                   # keep zone: rank at or above this percentile
    profit_buy_top: float             # cash profitability must be in this top fraction of the sector to buy
    profit_keep_top: float            # ... and in this top fraction to keep
    debt_worst: float                 # debt / assets must not be in this worst fraction of the sector
    momentum_bottom: Optional[float]  # no buys in this bottom fraction of the sector's 12-1 month return
    issuance_top: Optional[float]     # no buys in this top fraction of the sector's share-count growth
    confirm_reviews: int              # reviews in a row outside the keep zone before a sale
    fill_from_keep_zone: bool         # fill empty slots from the keep zone when the buy zone runs short (1.1)
    trim_above: Optional[float]       # trim a holding above this share of the portfolio, long-term shares only
    sell_only_forced: bool = False    # sell only when a stock leaves the S&P 500; no rank or check sales, no trims (2.1)


V1_1 = Rules(
    name="1.1", version=config.RULES_VERSION, value_measure="bm",
    portfolio_size=config.PORTFOLIO_SIZE, max_per_sector=config.MAX_PER_SECTOR, sector_slots=False,
    sector_buy_zone=False, buy_pct=config.BUY_PERCENTILE, keep_pct=config.KEEP_PERCENTILE,
    profit_buy_top=config.PROFIT_TOP_FRACTION, profit_keep_top=config.PROFIT_TOP_FRACTION,
    debt_worst=config.DEBT_WORST_FRACTION, momentum_bottom=None, issuance_top=None,
    confirm_reviews=1, fill_from_keep_zone=True, trim_above=None,
)

V2_0 = Rules(
    name="2.0", version="2.0 (2026-12-13)", value_measure="ev",
    portfolio_size=30, max_per_sector=None, sector_slots=True,
    sector_buy_zone=True, buy_pct=80.0, keep_pct=40.0,
    profit_buy_top=0.40, profit_keep_top=0.60,
    debt_worst=0.20, momentum_bottom=0.30, issuance_top=0.20,
    confirm_reviews=2, fill_from_keep_zone=False, trim_above=0.10,
)

# 2.1 (live since 15 December 2026): 2.0's buying, but a holding is sold only when it leaves the S&P 500
# (takeover, bankruptcy or removal). Chosen by the owner after the 15 December study, so the historical
# test cannot judge it on its own; it is judged on live results.
V2_1 = Rules(
    name="2.1", version="2.1 (2026-12-15)", value_measure="ev",
    portfolio_size=30, max_per_sector=None, sector_slots=True,
    sector_buy_zone=True, buy_pct=80.0, keep_pct=0.0,
    profit_buy_top=0.40, profit_keep_top=0.60,
    debt_worst=0.20, momentum_bottom=0.30, issuance_top=0.20,
    confirm_reviews=2, fill_from_keep_zone=False, trim_above=None,
    sell_only_forced=True,
)

ALL = {r.name: r for r in (V1_1, V2_0, V2_1)}


def active() -> Rules:
    return ALL[config.ACTIVE_RULES]
