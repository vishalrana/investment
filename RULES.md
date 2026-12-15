# Rules, version 2.0 (frozen 2026-12-13, live since 2026-12-15)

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
- Equal amounts at purchase. No rebalancing; at a review, a holding above 10% of the portfolio is trimmed back to 10%, from shares held more than 24 months only.
- Reviews on 15 March and 15 September (run by the first weekly job on or after the date).
- **Buy:** in the top 20% of its sector and passes all six buy checks. Open slots are filled sector by sector, the sector with the most open slots first. A slot no sector can fill goes to the best such stock in any sector; otherwise it stays in cash.
- **Keep:** ranks in the top 60% of its sector, its cash profitability is in the top 60% of its sector, and it passes checks 1, 2 and 4.
- **Sell at a review:** only after **two reviews in a row** outside the keep zone; the first puts the holding on watch. A holding in profit that is not yet held more than 24 months is then kept until the day after its 24-month mark (India taxes gains on foreign shares held more than 24 months at 12.5% instead of the slab rate), unless it failed a keep check (profit, cash, cash profitability in the top 60%, debt) at both reviews. A company that leaves the S&P 500 or moves to an excluded sector is sold at the review.
- **Between reviews:** sell on an 8-K item 1.03 (bankruptcy or receivership). Item 4.02 (financial statements can no longer be relied on) raises an alert only.
- **Not used:** stop-losses, price targets, earnings blackouts, current ratio.

## Tracking and use
The model is valued at closing prices with dividends reinvested and compared with SPY and QUAL from the first review under these rules.

The decision rule fixed before the historical test says: put real money behind the model only if, after Indian tax, it is within 0.5 points a year of SPY held throughout and its worst fall is no more than 5 points deeper. Version 2.0 trailed SPY by 1.6 points a year, so an S&P 500 index fund holds the core and this model runs on paper or with a small share. It is judged again on two years of live results, in December 2028.

## Historical test (15 March 2012 to 11 December 2026, 30 reviews)
Both rule sets ran on the same point-in-time data (`site/data/backtest-compare.json`), paying Indian tax on every sale and dividend: 31.2% on gains held 24 months or less and on dividends, 13% on longer ones, in rupees, losses carried forward. SPY held throughout pays the same dividend tax and its gains tax when sold at the end.

| | Rules 1.1 | Rules 2.0 | SPY held throughout |
| --- | --- | --- | --- |
| Return after tax, rupees | 12.4% a year | 15.2% a year | 16.8% a year |
| Return before tax, dollars | 11.0% a year | 12.3% a year | 13.5% a year |
| Worst fall | −32.1% | −35.2% | −31.8% |
| Holdings sold per year | 50% | 16% | none |
| Median holding | 1 year | 3 years | whole period |
| Sales taxed as long-term | 20% | 64% | all |

The gain over 1.1 split evenly between selection (1.4 points a year) and lower tax (1.4 points). Against SPY, 2.0's excess return before tax, −0.8% a year, cannot be told apart from zero (t = −0.5). Trading costs, the tax surcharge, new money and bankruptcy sales between reviews are not modelled, and about 13% of past index members could not be traced, which flatters both rule sets a little against SPY.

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
- **2.0 (frozen 2026-12-13, live 2026-12-15).** Replaced 1.1. The historical test of 1.1 showed three problems: the cap of 5 stocks per sector spread picks evenly across sectors (utilities, energy and materials took 39% of the slots but 19% of the companies), book-to-market favoured capital-heavy companies, and selling a quarter of the portfolio at each review turned most gains into short-term gains for Indian tax. Version 2.0 was specified in the research doc "Improving the investment engine" and frozen before its test: sector slots by market value, value measured on enterprise value, two light buy filters, 30 stocks, and sales only after two reviews in a row. It was tested once against 1.1, with Indian tax, and passed the switch test fixed beforehand (beat 1.1 after tax by at least 1 point a year: 2.8 points). The 1.1 paper portfolio (13 to 15 December 2026) was replaced by a new 2.0 portfolio and is kept in `site/data/archive/`.
- **1.1 (2026-12-13), before any review was applied.** Profitability is measured as operating cash flow ÷ assets instead of gross profit ÷ assets. The first review run found gross profit missing in the SEC filings of 105 of the 393 companies, mostly because their statements split cost of sales by product and service or have no cost-of-sales line (for example Intuit, Oracle, Thermo Fisher, Booking, Waters, Regeneron and Northrop Grumman, and most utilities, airlines and railroads). Operating cash flow is reported by almost every company. Debt reading was made sturdier (see Data checks). The cut-offs are unchanged.
- **1.1 in short:** 25 stocks, at most 5 per sector; ranking across the whole universe on cash profitability and book-to-market; buy in the top 20%, keep in the top 50%; sell at the first review outside the keep zone (tax hold for winners under 24 months).
