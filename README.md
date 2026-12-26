# investment

A long-term quality portfolio of 30 US large caps, kept separate from the `stock-recommendation-engine` project (no shared code, data, secrets or hosting).

- **What it does:** twice a year (15 March, 15 September) it screens the S&P 500 for profitable, cash-backed, sensibly priced, not over-indebted companies and keeps a 30-stock model portfolio whose sector weights follow the market. Between reviews it tracks prices, ticker changes and very bad events in each holding's 8-K filings.
- **Website:** https://investment-nine-beta.vercel.app (Vercel project `investment`). A static page in `site/` that shows what to do now, the holdings, performance against SPY and QUAL, the full latest ranking and the closed positions.
- **Rules:** version 2.1 since 15 December 2026 (version 2.0's buying; a holding is sold only when it leaves the S&P 500), fixed in [`RULES.md`](RULES.md) and `invest/rules.py` (shared settings in `invest/config.py`). They are not tuned. Versions 1.1 (13 to 15 December 2026) and 2.0 (15 December 2026) are archived in `site/data/archive/`.

## How it runs

`.github/workflows/weekly.yml` runs every Saturday (and on demand):

1. Rolls each holding and the benchmarks forward to the latest close (total return, split-safe).
2. Follows ticker changes: a holding with no price is looked up by its SEC number (CIK) in SEC's ticker list and moves to its new ticker; one with no ticker left (taken over, merged or delisted) keeps its last value until the next review sells it.
3. Sells tax-hold positions whose 24-month date has passed, and checks each holding's new 8-K filings (items 1.03 and 4.02 sell at once; items 1.05, 2.04, 3.01, 4.01 and late-filing notices raise an alert).
4. When a review is due, or `force_review` is ticked: loads the S&P 500 list, SEC filings for ~400 companies and about two years of prices with split history, scores everything and applies the rules. If the active rules differ from those the saved portfolio was built under, it starts a new portfolio with an immediate review and archives the old one; if that review fails, nothing is saved.
5. Commits `site/data/`. The page reads these files straight from this repository on GitHub, so the update shows within minutes without a new Vercel deploy (Vercel's Hobby plan does not deploy commits made by the bot). Vercel redeploys only when the page's code changes.
6. Opens a GitHub issue when something needs the owner's attention: an 8-K sale or alert, trades, a ticker or SEC-number change, a holding without a price for two runs, or a review done or not applied. GitHub emails new issues to the repository's owner (and the issue mentions them). The first run after this was set up posts one note saying that notes are on.

A review that would rest on incomplete data (more than 5% of SEC or price requests failing, or under 70% of companies scorable) is not applied; the job fails visibly and the next Saturday retries.

## Historical test

`.github/workflows/backtest.yml` (run by hand) puts all three rule sets (1.1, 2.0 and 2.1) through every review since March 2012: same code, S&P 500 members on each date (the fja05680/sp500 list, carried forward to later tickers through its rename log), only SEC figures filed before each review, Indian tax on every sale and dividend, and the weekly very-bad-event check replayed from every company's full 8-K history (SEC submissions, older pages included). Results go to `site/data/backtest-compare.json` (all rule sets, SPY after tax, the decision check and an equal-weight buy-and-hold of every company priced at the first review) and `site/data/backtest.json` (the active rules), and to the site's "Historical test" section, with SPY, QUAL and an equal-weight portfolio of every scored company for comparison. Companies later taken over or bankrupt are mostly missing from the data, so read the model against the equal-weight universe first.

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
