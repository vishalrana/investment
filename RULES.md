# Rules, version 1.0 (frozen 2026-12-13)

Chosen from published research before any data was looked at. Not tuned, and not changed after results exist. A change is a new version with its reason recorded here.

## Universe
Current S&P 500 members (one row per company), excluding **Financials** and **Real Estate**, where gross profit has no meaning.

## Quality check (all four, from the latest SEC filings)
1. Net income over the last 12 months is positive.
2. Operating cash flow over the last 12 months is at least as large as net income.
3. Gross profit ÷ total assets is in the **top 40%** of its GICS sector.
4. Debt ÷ total assets is **not in the worst 20%** of its sector. Debt = borrowings plus finance leases; operating lease liabilities are left out.

Filings whose latest period ended more than 200 days ago count as missing. A company with missing data is not scored; a holding with a data gap is kept until the next review.

## Ranking
Composite = average of two sector percentiles: gross profit ÷ assets (higher is better) and book-to-market (higher is cheaper). Companies are then ranked by composite across the whole scored universe (percentile 100 = best).

## Portfolio and reviews
- 25 stocks, equal amounts at purchase, at most 5 per sector. No rebalancing of existing holdings.
- Reviews on 15 March and 15 September (run by the first weekly job on or after the date).
- **Buy:** passes the check and ranks in the top 20%. If fewer than needed, the next-best passing stocks ranked in the top 50% fill the rest; otherwise the slot stays in cash.
- **Keep:** passes the check and ranks in the top 50%.
- **Sell at a review:** fails the check → sell. Ranks below the top 50% → sell, unless it is in profit and not yet held more than 24 months; then hold until the day after the 24-month mark (India taxes gains on foreign shares held more than 24 months at 12.5% instead of the slab rate).
- **Between reviews:** sell on an 8-K item 1.03 (bankruptcy or receivership). Item 4.02 (financial statements can no longer be relied on) raises an alert only.
- **Not used:** stop-losses, price targets, earnings blackouts, momentum, current ratio.

## Tracking
The model is valued at closing prices with dividends reinvested and compared with SPY and QUAL from the first review. Judge it over at least 3 years.

## Basis
- Novy-Marx (2013), gross profitability predicts returns as well as book-to-market; strongest quality measure for large caps and long-only investors; combines well with value.
- Ball, Gerakos, Linnainmaa & Nikolaev (2016), cash-based profitability beats accrual-based profitability.
- Novy-Marx & Medhat (2025), other quality and defensive strategies work through their tilt to profitability.
- Campbell, Hilscher & Szilagyi (2008), distressed companies earn low returns.
- Novy-Marx & Velikov (2016), a buy/hold spread is the most effective way to cut trading costs.
- MSCI quality indexes: ROE, leverage and earnings stability; reviewed twice a year with buffers.
