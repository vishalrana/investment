# investment

A long-term quality portfolio of 30 US large caps, kept separate from the `stock-recommendation-engine` project (no shared code, data, secrets or hosting).

- **What it does:** twice a year (15 March, 15 September) it screens the S&P 500 for profitable, cash-backed, sensibly priced, not over-indebted companies (banks on capital and slow loan growth) and keeps a 30-stock model portfolio whose sector weights follow the market. Every morning between reviews it tracks prices, ticker changes, each holding's SEC filings, the S&P 500 list and (for banks) the FDIC's failed banks, and raises a buy alert (never a sale) when the S&P 500 first closes 20% below its record.
- **Website:** https://investment-nine-beta.vercel.app (Vercel project `investment`). A static page in `site/`, titled after the model, Quality Hold (rules 2.2 in the code), that leads with one line on whether anything needs doing today, then the to-do list (only when there is something to do), the holdings, sales (once there are any), performance against SPY with a short summary of the historical test, and the rules in brief. It shows only the live rules; earlier rule sets stay in the data files and `RULES.md`. Every ticker opens its TradingView chart and every company name its TradingView overview, with the listing exchange (NYSE or NASDAQ) taken from SEC's `company_tickers_exchange.json` into `site/data/exchanges.json` by the daily job.
- **Rules:** version 2.2 since 29 December 2026: version 2.1 (version 2.0's buying; a holding is sold only when it leaves the S&P 500) plus banks as a group of their own, which met the pass mark fixed before its test. Fixed in [`RULES.md`](RULES.md) and `invest/rules.py` (shared settings in `invest/config.py`). They are not tuned. Versions 1.1 (13 to 15 December 2026) and 2.0 (15 December 2026) are archived in `site/data/archive/`.

## How it runs

`.github/workflows/weekly.yml` ("Daily update") runs every day at 03:35 UTC, about 09:05 India time, after EDGAR's US filing day has closed (and on demand):

1. Rolls each holding and the benchmarks forward to the latest close (total return, split-safe), and books the sales the last run decided at the close since.
2. Follows ticker changes: a holding with no price for 2 trading days is looked up by its SEC number (CIK) in SEC's ticker list and moves to its new ticker; one with no ticker left (taken over, merged or delisted) keeps its last value until it is sold.
3. Runs the daily check (`portfolio.daily_check`): each holding's new SEC filings (item 4.02 sells; item 1.03 sells only when its text shows the company's own bankruptcy, `sec.bankruptcy_kind`; other items and late-filing notices raise an alert), the S&P 500 list, the FDIC's failed banks for a bank held, and an annual report missing after its grace period. The last three sell from 13 January 2027 and only report until then. It also flags big price falls, dividend cuts and missing prices.
4. When a review is due, or `force_review` is ticked: loads the S&P 500 list, SEC filings for ~400 companies and about two years of prices with split history, scores everything and applies the rules. If the active rules differ from those the saved portfolio was built under, it starts a new portfolio with an immediate review and archives the old one; if that review fails, nothing is saved.
5. Commits `site/data/`. The page reads these files straight from this repository on GitHub, so the update shows within minutes without a new Vercel deploy (Vercel's Hobby plan does not deploy commits made by the bot). Vercel redeploys only when the page's code changes.
6. Opens a GitHub issue, at most one a day, when something needs the owner's attention: a sale decided or booked, a dry-run sale, an 8-K alert or price flag, trades, a ticker or SEC-number change, a holding without a price, a review done or not applied, or the market-fall buy alert (`market_check`: the first close of the S&P 500 20% or more below its record, with the stocks passing every buy check that day; never a trade). GitHub emails new issues to the repository's owner (and the issue mentions them). The first run after this was set up posts one note saying that notes are on.

A review that would rest on incomplete data (more than 5% of SEC or price requests failing, or under 70% of companies scorable) is not applied; the job fails visibly and the next day's run retries.

## Historical test

`.github/workflows/backtest.yml` (run by hand) puts the rule sets 1.1, 2.0, 2.1 and 2.2 (2.1 with banks) through every review since March 2012: same code, S&P 500 members on each date (the fja05680/sp500 list, carried forward to later tickers through its rename log), only SEC figures filed before each review, Indian tax on every sale and dividend, and the daily check replayed on every trading day from every company's full SEC filing history (submissions, older pages included; the text of every item 1.03 filing). 1.1, 2.0 and 2.1 also run with the old weekly check, to show the difference. SVB, which Yahoo no longer prices, comes from `invest/data/manual_prices.json`. Results go to `site/data/backtest-compare.json` (all rule sets, SPY after tax, the decision checks, the banks' pass mark, the text check of the 15 item 1.03 filings read by hand and an equal-weight buy-and-hold of every company priced at the first review) and `site/data/backtest.json` (the active rules), and to the site's "Historical test" section, with SPY, QUAL and an equal-weight portfolio of every scored company for comparison. Companies later taken over or bankrupt are mostly missing from the data, so read the model against the equal-weight universe first.

`.github/workflows/export-data.yml` (run by hand) saves everything the historical test downloads (S&P 500 lists, SEC company facts and 8-K histories, prices from 2009, style funds and Fama-French factors) to the `backtest-data` branch, so studies can rerun the test offline with `invest.backtest.load_inputs` and `evaluate`.

`.github/workflows/apply-patch.yml` (run by hand) applies code patches uploaded to `patches/` through the GitHub website, runs the tests and commits the result.

## Secrets (GitHub → Settings → Secrets and variables → Actions)

| Secret | Purpose |
|---|---|
| `SEC_USER_AGENT` | Name and contact email that SEC requires on automated requests |

## Local run

```bash
python -m pip install -r requirements.txt
python -m pytest -q
SEC_USER_AGENT="Your Name you@example.com" python -m invest.run --force-review
```

## Data sources

- S&P 500 members, GICS sectors and CIKs: Wikipedia's list (fallback: the `datasets/s-and-p-500-companies` CSV).
- Fundamentals: SEC EDGAR companyfacts (XBRL from 10-K/10-Q filings).
- Prices: Yahoo Finance via `yfinance`.

Model portfolio for personal research. Not investment advice.
