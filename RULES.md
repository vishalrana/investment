# Rules, version 2.1 (live since 2026-12-15)

Version 2.1 buys exactly as version 2.0 (frozen 2026-12-13) but sells a holding only when the company leaves the S&P 500. Everything below applies to both unless marked.

Chosen from published research before any data was looked at. Not tuned, and not changed after results exist. A change is a new version with its reason recorded under Changes. The values live in `invest/rules.py` (`V2_0`); `invest/config.py` holds the shared settings and version 1.1.

## Universe
Current S&P 500 members (one row per company), excluding **Financials** and **Real Estate**, whose cash-flow and debt figures are not comparable with other companies'.

## Buy checks (all six, from the latest SEC filings and prices)
1. Net income over the last 12 months is positive.
2. Operating cash flow over the last 12 months is at least as large as net income.
3. Operating cash flow ÷ total assets is in the **top 40%** of its GICS sector.
4. Debt ÷ total assets is **not in the worst 20%** of its sector. Debt = borrowings plus finance leases; operating lease liabilities are left out.
5. Price return over 12 months, skipping the latest month (total return, 365 to 30 days before the price date), is **not in the bottom 30%** of its sector. A company without a year of prices cannot be bought.
6. Share count growth over 12 months is **not in the top 20%** of its sector. Counts come from the cover pages of SEC filings, all share classes together, adjusted for splits. A company without a count from a year earlier passes.

## Data checks
- Filings whose latest period ended more than 200 days ago count as missing. A company with missing data is not scored; a holding with a data gap is kept until the next review.
- When the latest balance sheet has no borrowing line tagged, debt is read from the most recent earlier balance sheet within 400 days (with that date's total assets). A company that has tagged no borrowings for more than 400 days counts as debt-free only if equity is at least 30% of assets; otherwise its debt is unknown and it is not scored.
- A review is not applied if more than 5% of SEC or price requests fail, if under 70% of the universe can be scored, or if under 90% of the scored companies have a 12-month price trend. The next weekly run retries.

## Ranking (within each sector)
- Cash profitability = sector percentile of operating cash flow ÷ assets.
- Value = average of the sector percentiles of EBIT ÷ enterprise value and operating cash flow ÷ enterprise value (cash flow ÷ EV alone when a company reports no operating income). Enterprise value = market value + debt − cash and short-term investments; a company whose cash exceeds its market value and debt counts as the cheapest.
- Composite = average of cash profitability and value, ranked within the sector (percentile 100 = best). Book-to-market is no longer used.

## Portfolio and reviews
- **30 stocks.** Each sector gets slots in proportion to the market value of its scored companies, at least one each (largest remainders take the leftover slots).
- Equal amounts at purchase. No rebalancing and, in 2.1, no trimming. (2.0: at a review, a holding above 10% of the portfolio is trimmed back to 10%, from shares held more than 24 months only.)
- Reviews on 15 March and 15 September (run by the first weekly job on or after the date).
- **Buy:** in the top 20% of its sector and passes all six buy checks. Open slots are filled sector by sector, the sector with the most open slots first. A slot no sector can fill goes to the best such stock in any sector; otherwise it stays in cash.
- **Keep (2.1):** every holding, whatever its rank, checks, sector label or size.
- **Keep (2.0):** ranks in the top 60% of its sector, its cash profitability is in the top 60% of its sector, and it passes checks 1, 2 and 4.
- **Sell at a review (2.1):** only a company that has left the S&P 500 (takeover, bankruptcy or removal); between reviews, a very bad event (below) sells at once. The money fills the empty slot at that review.
- **Sell at a review (2.0):** only after **two reviews in a row** outside the keep zone; the first puts the holding on watch. A holding in profit that is not yet held more than 24 months is then kept until the day after its 24-month mark (India taxes gains on foreign shares held more than 24 months at 12.5% instead of the slab rate), unless it failed a keep check (profit, cash, cash profitability in the top 60%, debt) at both reviews. A company that leaves the S&P 500 or moves to an excluded sector is sold at the review.
- **Between reviews (very bad events):** sell at once on an 8-K item 1.03 (bankruptcy or receivership) or item 4.02 (earlier financial statements can no longer be relied on: a restatement). Flagged for the owner to judge, without selling, because each can be harmless: item 1.05 (material cybersecurity incident), 2.04 (debt default or accelerated repayment), 3.01 (delisting notice or change of stock exchange), 4.01 (change of auditor), and a late annual or quarterly report (form NT 10-K or NT 10-Q).
- **Changed tickers and new SEC numbers:** a holding with no price is looked up each week by its SEC number (CIK) in SEC's ticker list. If its ticker changed, it keeps its place under the new ticker. If it has no ticker left (taken over, merged or delisted), it keeps its last value (for a cash takeover, about the price paid) until the next review sells it as a company that left the S&P 500. At a review, a holding whose SEC number is gone but whose ticker and name are in the index under a new number (a new holding company, as Disney in 2019) is the same company and is kept.
- **Not used:** stop-losses, price targets, earnings blackouts, current ratio.

## Tracking and use
The model is valued at closing prices with dividends reinvested and compared with SPY and QUAL from the first review under these rules. Every 8-K sale or alert, trade, ticker or SEC-number change, holding without a price, and review done or not applied is posted as an issue in the GitHub repository, which GitHub emails to the owner.

The decision rule fixed before the historical test says: put real money behind the model only if, after Indian tax, it is within 0.5 points a year of SPY held throughout and its worst fall is no more than 5 points deeper. Version 2.0 trailed SPY by 1.6 points a year, so an S&P 500 index fund holds the core and this model runs on paper or with a small share. It is judged again on two years of live results, in December 2028.

## Historical test (15 March 2012 to 24 December 2026, 30 reviews)
All three rule sets ran on the same point-in-time data (`site/data/backtest-compare.json`), paying Indian tax on every sale and dividend: 31.2% on gains held 24 months or less and on dividends, 13% on longer ones, in rupees, losses carried forward. SPY held throughout pays the same dividend tax and its gains tax when sold at the end. Very bad events between reviews are replayed from every company's full 8-K history.

| | Rules 1.1 | Rules 2.0 | Rules 2.1 (chosen after the test) | SPY held throughout |
| --- | --- | --- | --- | --- |
| Return after tax, rupees | 13.6% a year | 14.5% a year | 18.3% a year | 17.0% a year |
| Return before tax, dollars | 12.4% a year | 11.9% a year | 15.3% a year | 13.7% a year |
| Worst fall | −31.1% | −32.8% | −28.0% | −31.8% |
| Holdings sold per year | 51% | 16% | 4 sales in 15 years | none |
| Median holding of sold stocks | 1 year | 2.5 years | 9.3 years | whole period |
| Sales taxed as long-term | 20% | 65% | all | all |

Run of 26 December 2026. The S&P 500 members on each date come from the membership list as rebuilt in December 2026 (tickers as they traded, missing members restored, dates checked against S&P's announcements), carried forward to each company's later ticker; the 8-K histories of all 490 companies were read, with 45 bankruptcy or restatement filings since 2012, one of them by a holding (PG&E's bankruptcy in January 2019, under 1.1). Earlier runs, on the list as it was before its rebuild and prices to 11 December 2026: 12.9% (1.1), 14.4% (2.0) and 18.2% (2.1) after tax; first published as 12.4% (1.1) and 15.2% (2.0), before the market-value fix of 15 December 2026 (see Changes).

2.0 passed the switch test on the data of 15 December 2026 (1.5 points a year better than 1.1 after tax), and the portfolio switched that day. On this run its lead is 0.9 points a year, under the 1-point bar: newer prices took it to 1.2 points and the rebuilt list to 0.9, so the switch test is not met on today's data. It failed the real-money test either way (2.5 points a year behind SPY). Before tax, 2.0 earned less than 1.1 (11.9% against 12.4% a year): its whole gain is lower tax. Against SPY, 2.0's alpha before tax, −1.3% a year, cannot be told apart from zero (t = −0.9).

2.1 was chosen after this test, so the test cannot judge it. Most of its lead over SPY comes from gaps in the early data: about 12% of past index members, and 29% at the first review, could not be traced to SEC filings and prices, mostly companies later taken over or bankrupt, and holding the 2012 picks for good gains most from that. Buying every one of the 353 companies with prices at the first review and never selling earned 14.7% a year before tax, against 13.7% for SPY, with no stock picking. In the deep test of 16 December 2026, from 20 start dates between 2012 and 2021 it beat SPY after tax 6 times (median 0.4 points a year behind) and beat 2.0 18 times; two stocks, KLA and Eli Lilly, carry its lead from 2012. It is judged on two years of live results (December 2028). Trading costs, the tax surcharge and new money are not modelled.

## Basis
- Ball, Gerakos, Linnainmaa & Nikolaev (2016), cash-based profitability beats accrual-based profitability.
- Foerster, Tsagarelis & Wang (2017), cash-flow measures predict returns better than income-statement profit measures.
- Lev & Srivastava (2022) and Arnott et al. (2021), why book-to-market stopped working.
- Gray & Vogel (2012), enterprise multiples were the best of the common value measures; EBIT ÷ EV did slightly better than EBITDA ÷ EV in the authors' later work.
- Asness, Moskowitz & Pedersen (2013), value and 12-month price trends combine better than either alone; Israel & Moskowitz (2013), momentum holds among large companies.
- Pontiff & Woodgate (2008), share issuance predicts lower returns.
- Novy-Marx & Velikov (2016), a buy/hold spread is the most effective way to cut trading costs.
- Campbell, Hilscher & Szilagyi (2008), distressed companies earn low returns.

## Changes
- **Engine checks (2026-12-26, no change to buying or selling).** Built what the earlier versions left out: (1) the owner is told of every alert, sale, trade, review and data problem through a GitHub issue (before, alerts showed only on the website); (2) ticker changes are followed through the SEC number every week, and a holding that stops trading is marked and kept at its last value until the next review (before, its value froze without a word until the review); (3) a holding that keeps its ticker and name under a new SEC number is no longer mistaken for one that left the index; (4) the historical test now replays the very-bad-event sales from every company's full 8-K history (before, it left them out): one sale in 15 years, under 1.1 (PG&E, January 2019), none under 2.0 or 2.1; (5) the historical test reads the S&P 500 membership list as rebuilt in December 2026 (its old file name disappeared on 24 December), carried forward to later tickers through the list's rename log, with the old list pinned as a fallback. On the rebuilt list 2.0 leads 1.1 by 0.9 points a year after tax, under the 1-point switch bar it met on 15 December (1.5 points); 2.1 is at 18.3% a year after tax. New money, which the 2.0 specification sends to the emptiest sector slots first, is still not built: the model is a paper portfolio and gets none.
- **Very bad events (2026-12-16, before 2.1's first run).** At the owner's request: a restatement (8-K item 4.02) now sells at once, like a bankruptcy filing, instead of raising an alert. New alerts, which never sell on their own: items 1.05, 2.04, 3.01 and 4.01, and late-filing notices (NT 10-K, NT 10-Q). The historical test does not model these sales.
- **2.1 (2026-12-15, live the same day).** At the owner's request, after the full historical test: 2.0's buying unchanged; a holding is sold only when the company leaves the S&P 500 (and, as before, on a bankruptcy filing between reviews); no sales on rank or checks, no tax holds, no trims. Chosen after seeing the test, so it is judged on live results, not on the test. The 2.0 paper portfolio (15 December 2026) is archived in `site/data/archive/` and a new 2.1 portfolio is built by the next run.
- **Market-value fix (2026-12-15).** A company's market value is its latest cover-page share count times the review-day price. The count is now adjusted for stock splits after its own date (ordinary ratios only, not the odd factors Yahoo lists for spin-offs), and a count whose implied value is impossible for an S&P 500 company (under $0.1 billion or over $8 trillion) is rescaled by a power of 1,000, choosing the unit closest to the company's other counts of the last three years, or dropped if none fits. In the historical test this changed 34 of about 9,300 company figures (for example AMD in September 2012, filed in millions of shares, and Apple after its 4-for-1 split in 2020); 2.0's after-tax return moved from 15.2% to 14.4% a year and 1.1's from 12.4% to 12.9%. The live portfolio of 15 December 2026 was unchanged.
- **2.0 (frozen 2026-12-13, live 2026-12-15).** Replaced 1.1. The historical test of 1.1 showed three problems: the cap of 5 stocks per sector spread picks evenly across sectors (utilities, energy and materials took 39% of the slots but 19% of the companies), book-to-market favoured capital-heavy companies, and selling a quarter of the portfolio at each review turned most gains into short-term gains for Indian tax. Version 2.0 was specified in the research doc "Improving the investment engine" and frozen before its test: sector slots by market value, value measured on enterprise value, two light buy filters, 30 stocks, and sales only after two reviews in a row. It was tested once against 1.1, with Indian tax, and passed the switch test fixed beforehand (beat 1.1 after tax by at least 1 point a year: 2.8 points). The 1.1 paper portfolio (13 to 15 December 2026) was replaced by a new 2.0 portfolio and is kept in `site/data/archive/`.
- **1.1 (2026-12-13), before any review was applied.** Profitability is measured as operating cash flow ÷ assets instead of gross profit ÷ assets. The first review run found gross profit missing in the SEC filings of 105 of the 393 companies, mostly because their statements split cost of sales by product and service or have no cost-of-sales line (for example Intuit, Oracle, Thermo Fisher, Booking, Waters, Regeneron and Northrop Grumman, and most utilities, airlines and railroads). Operating cash flow is reported by almost every company. Debt reading was made sturdier (see Data checks). The cut-offs are unchanged.
- **1.1 in short:** 25 stocks, at most 5 per sector; ranking across the whole universe on cash profitability and book-to-market; buy in the top 20%, keep in the top 50%; sell at the first review outside the keep zone (tax hold for winners under 24 months).
