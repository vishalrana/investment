"""
Settings of the Investment quality portfolio, and the fixed values of rules 1.1 (2026-12-13).

Rules 2.0, 2.1 (live since 15 December 2026) and 2.2 (2.1 plus banks, 29 December 2026) are defined in
invest/rules.py; they keep 1.1's universe, data checks and review dates. Rule values were chosen from published research before any data was
looked at and are not tuned. Changing one is a new version of the strategy, recorded in RULES.md.
Version 1.1 measures profitability with operating cash flow instead of gross profit, because SEC
filings do not report gross profit for about a quarter of the universe (see RULES.md).
"""

RULES_VERSION = "1.1 (2026-12-13)"

# The rule set the live job uses: "1.1" (the values in this file), "2.0", "2.1" or "2.2" (see invest/rules.py).
# 2.0 from 15 December 2026 (it passed the switch test fixed before the historical test, RULES.md);
# 2.1 from later that day, at the owner's request: 2.0's buying, never selling unless a stock leaves the index.
# 2.2 from 29 December 2026, at the owner's request: 2.1 plus banks; its historical test met the pass mark
# fixed before it ran. It continues the 2.1 portfolio; banks can be bought from the review of 15 March 2027.
ACTIVE_RULES = "2.2"

# Universe: current S&P 500 members, minus sectors whose cash-flow and debt figures are not comparable.
EXCLUDED_SECTORS = {"Financials", "Real Estate"}

# Banks (rules 2.2): the GICS sub-industries Diversified Banks and Regional Banks become their own group,
# "Banks", ranked only against each other on bank measures. Earlier rule sets exclude the group. For past
# index members, which have no GICS label here, a commercial-bank or savings-institution SIC code stands in.
BANK_GROUP = "Banks"
BANK_SUB_INDUSTRIES = {"Diversified Banks", "Regional Banks"}
BANK_SICS = {6021, 6022, 6029, 6035, 6036}
BANK_CAPITAL_WORST = 0.20   # marked capital must not be in the weakest 20% of banks (to buy; to keep, in 2.2)
BANK_GROWTH_TOP = 0.20      # loan growth over BANK_LOAN_YEARS must not be in the fastest 20% of banks
BANK_LOAN_YEARS = 3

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

# Very bad events, checked every day between reviews (SEC Form 8-K item numbers, and late-filing notices).
# A sell event sells the holding at the next close, whatever the rules (item 1.03 only on the filing's text).
# An alert event can be harmless (a change of stock exchange, a routine change of auditor), so it is shown on
# the site for the owner to judge.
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

# Daily check (from 29 December 2026; weekly before). Every morning, India time, after EDGAR closes for the
# US day: new filings, the S&P 500 list and, for a bank, the FDIC's failed-bank list. A sale it decides is
# booked at the next US close. Item 1.03 sells only when the filing's text shows the company itself filing
# for bankruptcy (or saying it will), or, for a bank, its bank being put into receivership.
BANKRUPTCY_SELL_KINDS = {"own", "notice", "bank_closed"}
BANKRUPTCY_KINDS = {
    "own": "the company filed for bankruptcy",
    "notice": "the company says it will file for bankruptcy",
    "bank_closed": "the company's bank was put into receivership",
    "subsidiary": "a subsidiary filed for bankruptcy, not the company",
    "plan": "a court confirmed a plan to leave bankruptcy",
    "unrelated": "the filing reports no bankruptcy (item number mislabelled)",
    "unclear": "the filing's text could not be classified",
    "unread": "the filing's text could not be read",
}
# The sale rules added with the daily check (leaving the S&P 500 between reviews, a failed bank, an annual
# report missing at the end of its grace period) only report what they would sell until this date: the
# two-week dry run of the test plan. The rules live before it (8-K items 1.03 and 4.02) keep selling.
DAILY_SELL_FROM = "2027-01-13"
REMOVAL_CONFIRM_RUNS = 2      # absent from the S&P 500 list on this many daily runs in a row
NT_10K_GRACE_DAYS = 15        # SEC rule 12b-25: a late annual report gets 15 more days
PENDING_MAX_RUNS = 5          # a sale still without a newer close after this many runs is booked at the last price
PRICE_FALL_FLAG = -0.25       # flag a fall of 25% or more against SPY ...
PRICE_FALL_DAYS = 5           # ... over 5 trading days
DIVIDEND_CUT_FLAG = 0.5       # flag a dividend below half the usual one
DIVIDEND_LATE_FACTOR = 1.6    # ... or no dividend for 1.6 times the usual gap
FDIC_FAILURES_URL = "https://api.fdic.gov/banks/failures"
FDIC_INSTITUTIONS_URL = "https://api.fdic.gov/banks/institutions"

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

# Market-fall buy alert (30 December 2026, at the owner's request). Every daily run reads the S&P 500 index
# with the holdings' prices. The first close 20% or more below the index's record close raises a buy alert for
# money the owner has set aside: a GitHub issue and a Buy item on the site listing the stocks that pass every
# buy check that day, with SPY as the simple alternative. The model portfolio does not trade on it and nothing
# is sold. The alert stays on until the index makes a new record close, which also re-arms it.
MARKET_INDEX = "^GSPC"
MARKET_INDEX_NAME = "S&P 500"
MARKET_FALL_LINE = -0.20
MARKET_HISTORY_START = "1985-01-01"   # the first run reads the index from here to find its record close
MARKET_ALERT_HISTORY = (
    "The S&P 500 first closed 20% below a record 12 times from 1928 to 2022. A year later it was higher in 9 of "
    "them (median +23% with dividends), and over the next three years it returned a median of 14% a year; but "
    "4 times (1929, 1973, 2001 and 2008) it first fell another 34% to 81%. So it has been a good time to invest "
    "money you have set aside and can leave alone for three years or more.")

STARTING_VALUE = 100.0

# Where the owner reads the portfolio; linked from the notes the weekly job posts as GitHub issues.
SITE_URL = "https://investment-nine-beta.vercel.app"
