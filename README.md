# investment

A long-term quality portfolio of 25 US large caps, kept separate from the `stock-recommendation-engine` project (no shared code, data, secrets or hosting).

- **What it does:** twice a year (15 March, 15 September) it screens the S&P 500 for profitable, cash-backed, sensibly priced, not over-indebted companies and keeps a 25-stock model portfolio. Between reviews it only tracks prices, the 24-month tax dates and bankruptcy filings.
- **Website:** https://investment-nine-beta.vercel.app (Vercel project `investment`). A static page in `site/` that shows what to do now, the holdings, performance against SPY and QUAL, the full latest ranking and the closed positions.
- **Rules:** fixed in [`RULES.md`](RULES.md) and `invest/config.py`. They are not tuned.

## How it runs

`.github/workflows/weekly.yml` runs every Saturday (and on demand):

1. Rolls each holding and the benchmarks forward to the latest close (total return, split-safe).
2. Sells tax-hold positions whose 24-month date has passed, and checks each holding's new 8-K filings (item 1.03 sells; item 4.02 raises an alert).
3. When a review is due, or `force_review` is ticked: loads the S&P 500 list, SEC filings for ~400 companies and prices, scores everything and applies the rules.
4. Commits `site/data/`. The page reads these files straight from this repository on GitHub, so the update shows within minutes without a new Vercel deploy (Vercel's Hobby plan does not deploy commits made by the bot). Vercel redeploys only when the page's code changes.

A review that would rest on incomplete data (more than 5% of SEC or price requests failing, or under 70% of companies scorable) is not applied; the job fails visibly and the next Saturday retries.

## Historical test

`.github/workflows/backtest.yml` (run by hand) puts the current rules through every review since March 2012: same code, S&P 500 members on each date, and only SEC figures filed before each review. Results go to `site/data/backtest.json` and the site's "Historical test" section, with SPY, QUAL and an equal-weight portfolio of every scored company for comparison. Companies later taken over or bankrupt are mostly missing from the data, so read the model against the equal-weight universe first.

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
