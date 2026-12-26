"""
Settings of the Investment quality portfolio, and the fixed values of rules 1.1 (2026-12-13).

Rules 2.0 and 2.1 (live since 15 December 2026) are defined in invest/rules.py; they keep 1.1's universe,
data checks and review dates. Rule values were chosen from published research before any data was
looked at and are not tuned. Changing one is a new version of the strategy, recorded in RULES.md.
Version 1.1 measures profitability with operating cash flow instead of gross profit, because SEC
filings do not report gross profit for about a quarter of the universe (see RULES.md).
"""

RULES_VERSION = "1.1 (2026-12-13)"

# The rule set the live job uses: "1.1" (the values in this file), "2.0" or "2.1" (see invest/rules.py).
# 2.0 from 15 December 2026 (it passed the switch test fixed before the historical test, RULES.md);
# 2.1 from later that day, at the owner's request: 2.0's buying, never selling unless a stock leaves the index.
ACTIVE_RULES = "2.1"

# Universe: current S&P 500 members, minus sectors whose cash-flow and debt figures are not comparable.
EXCLUDED_SECTORS = {"Financials", "Real Estate"}

# Quality gate (every check must pass, from the latest filings).
PROFIT_TOP_FRACTION = 0.40  # operating cash flow / total assets in the top 40% of its sector
DEBT_WORST_FRACTION = 0.20  # debt / total assets not in the worst (highest) 20% of its sector

# Ranking: 50% cash profitability + 50% book-to-market, each as a percentile within its sector.
BUY_PERCENTILE = 80.0       # buy only stocks in the top 20% of the whole ranking ...
KEEP_PERCENTILE = 50.0      # ... and keep them while they stay in the top 50% and pass the gate

# Portfolio.
PORTFOLIO_SIZE = 25
MAX_PER_SECTOR = 5

# Reviews twice a year, after the main filing seasons.
REVIEW_DATES = ((3, 15), (9, 15))   # (month, day)

# India: gains on US shares are long-term only when held for MORE than 24 months.
LONG_TERM_MONTHS = 24

# Very bad events, checked weekly between reviews (SEC Form 8-K item numbers, and late-filing notices).
# A sell event sells the holding at once, whatever the rules. An alert event can be harmless (a change of
# stock exchange, a routine change of auditor), so it is shown on the site for the owner to judge.
SELL_EVENT_ITEMS = {
    "1.03": "Bankruptcy or receivership",
    "4.02": "Earlier financial statements can no longer be relied on (restatement)",
}
ALERT_EVENT_ITEMS = {
    "1.05": "Material cybersecurity incident",
    "2.04": "Debt default or accelerated repayment",
    "3.01": "Delisting notice or change of stock exchange",
    "4.01": "Change of auditor",
    "NT 10-K": "Annual report not filed on time",
    "NT 10-Q": "Quarterly report not filed on time",
}

# Data quality: fail closed instead of publishing a review built on gaps.
MAX_FILING_AGE_DAYS = 200        # latest reported period must end within this many days
MAX_FETCH_FAILURE_SHARE = 0.05   # abort a review if more than 5% of SEC or price requests fail
MIN_SCORED_SHARE = 0.70          # abort if fewer than 70% of the universe can be scored
MIN_UNIVERSE_SIZE = 480          # sanity check on the S&P 500 list
DEBT_LOOKBACK_DAYS = 400         # borrowings tagged within this window count as current evidence of debt
DEBT_FREE_MAX_NONEQUITY = 0.70   # treat "no borrowings tagged" as debt-free only if equity >= 30% of assets
PRICE_HISTORY_DAYS = 700         # rules 2.0: 12-month price trend, and share counts compared across splits
MIN_TREND_SHARE = 0.90           # rules 2.0: abort if under 90% of scored companies have a 12-month trend

# Benchmarks the model portfolio is tracked against.
BENCHMARKS = ("SPY", "QUAL")

STARTING_VALUE = 100.0

# Where the owner reads the portfolio; linked from the notes the weekly job posts as GitHub issues.
SITE_URL = "https://investment-nine-beta.vercel.app"
