"""Rules 2.2: banks as their own group (29 December 2026)."""
import datetime as dt
import json

import numpy as np
import pandas as pd
import pytest

from invest import backtest as bt
from invest import config, portfolio, run, screen, sec, universe
from invest import rules as R

TODAY = dt.date(2027, 3, 15)


def inst(end, val, filed="2027-02-20", form="10-K"):
    return {"end": end, "val": val, "form": form, "filed": filed, "accn": f"a-{filed}"}


def dur(start, end, val, filed="2027-02-20", form="10-K"):
    return dict(inst(end, val, filed, form), start=start)


def bank_facts(equity=10.0, goodwill=1.0, intangibles=0.5, htm_cost=20.0, htm_fair=18.0, assets=110.0,
               loans_now=60.0, loans_then=50.0, ni=1.2, htm=True, loan_tag_switch=True):
    """A bank's facts at 31 December 2026, with loans three years earlier under the older loan tag."""
    g = {
        "Assets": {"units": {"USD": [inst("2026-12-31", assets)]}},
        "StockholdersEquity": {"units": {"USD": [inst("2026-12-31", equity)]}},
        "Goodwill": {"units": {"USD": [inst("2026-12-31", goodwill)]}},
        "IntangibleAssetsNetExcludingGoodwill": {"units": {"USD": [inst("2026-09-30", intangibles, "2026-11-01", "10-Q")]}},
        "NetIncomeLossAvailableToCommonStockholdersBasic": {"units": {"USD": [dur("2026-01-01", "2026-12-31", ni)]}},
        "FinancingReceivableExcludingAccruedInterestBeforeAllowanceForCreditLoss": {"units": {"USD": [
            inst("2026-12-31", loans_now)] + ([] if loan_tag_switch else [inst("2023-12-31", loans_then, "2024-02-20")])}},
        "Deposits": {"units": {"USD": [inst("2026-12-31", 80.0)]}},
    }
    if loan_tag_switch:
        g["LoansAndLeasesReceivableNetOfDeferredIncome"] = {"units": {"USD": [inst("2023-12-31", loans_then, "2024-02-20")]}}
    if htm:
        g["HeldToMaturitySecurities"] = {"units": {"USD": [inst("2026-12-31", htm_cost)]}}
        if htm_fair is not None:
            g["HeldToMaturitySecuritiesFairValue"] = {"units": {"USD": [inst("2026-12-31", htm_fair)]}}
    dei = {"EntityCommonStockSharesOutstanding": {"units": {"shares": [
        {"end": "2027-02-01", "val": 5.0, "accn": "c1", "filed": "2027-02-20", "form": "10-K"}]}}}
    return {"facts": {"us-gaap": g, "dei": dei}}


def test_marked_capital_and_loan_growth():
    m = sec.bank_metrics(bank_facts(), TODAY)
    # (10 - 1 - 0.5 - (20 - 18)) / (110 - 1 - 0.5)
    assert m["capital"] == pytest.approx(6.5 / 108.5)
    assert m["htm_loss"] == pytest.approx(2.0) and m["htm_basis"] == "amortised cost - fair value"
    assert m["loan_growth"] == pytest.approx((60 / 50) ** (365.25 / 1096) - 1)
    assert m["ni_ttm"] == pytest.approx(1.2) and m["missing"] == [] and m["bank"] is True
    no_book = sec.bank_metrics(bank_facts(htm=False), TODAY)            # nothing held to maturity: no loss
    assert no_book["htm_loss"] == 0.0 and no_book["capital"] == pytest.approx(8.5 / 108.5)
    unmeasured = sec.bank_metrics(bank_facts(htm_fair=None), TODAY)     # a book without its fair value
    assert unmeasured["capital"] is None and "held-to-maturity fair value" in unmeasured["missing"]
    same_tag = sec.bank_metrics(bank_facts(loan_tag_switch=False), TODAY)
    assert same_tag["loan_growth"] == pytest.approx(m["loan_growth"])
    nothing = sec.bank_metrics(bank_facts(loans_then=None, loan_tag_switch=False), TODAY)
    assert nothing["loan_growth"] is None and "loans 3 years earlier" in nothing["missing"]


def bank_table(n=13, sectors=("Industrials",), per_sector=10):
    rows = []
    for i in range(n):
        rows.append({"ticker": f"B{i}", "name": f"Bank {i}", "sector": config.BANK_GROUP, "cik": 1000 + i,
                     "price": 50.0, "market_cap": 1e10 * (1 + i % 3), "ni_ttm": 1.0 if i != 5 else -1.0,
                     "ocf_ttm": None, "cfa": None, "da": None, "ocf_ev": None, "ebit_ev": None,
                     "capital": 0.04 + 0.005 * i, "loan_growth": 0.02 + 0.01 * ((i * 7) % n),
                     "mom": 0.1 + 0.01 * i, "share_growth": 0.0, "bm": 0.8, "missing": ""})
    k = 0
    for s in sectors:
        for j in range(per_sector):
            k += 1
            rows.append({"ticker": f"N{k}", "name": f"Co {k}", "sector": s, "cik": k, "price": 20.0,
                         "market_cap": 5e11, "ni_ttm": 5.0, "ocf_ttm": 6.0 + j, "cfa": 0.05 + 0.01 * j,
                         "da": 0.2, "ocf_ev": 0.03 + 0.005 * j, "ebit_ev": 0.04 + 0.004 * j, "mom": 0.1 + 0.02 * j,
                         "share_growth": 0.0, "capital": None, "loan_growth": None, "bm": 0.3 + 0.01 * j,
                         "missing": ""})
    return pd.DataFrame(rows)


def test_bank_group_ranked_on_its_own_measures():
    t = screen.score(bank_table(), R.V2_2)
    b = t[t["sector"] == config.BANK_GROUP].set_index("ticker")
    assert b["scored"].all() and not b["excluded"].any()
    # 13 banks, ranks as percentiles (rank / 13): capital at or under 20 fails (ranks 1-2); loan growth
    # over 80 fails (ranks 11-13), as for debt and share issuance in every sector
    assert set(b.index[b["gate_capital"] == False]) == {"B0", "B1"}              # noqa: E712
    fastest = b.sort_values("loan_growth").index[-3:]
    assert set(b.index[b["gate_growth"] == False]) == set(fastest)               # noqa: E712
    assert not b.loc["B5", "gate_profit"] and not b.loc["B5", "buyable"]
    slow = (-b["loan_growth"]).rank(pct=True) * 100
    assert b["composite"].values == pytest.approx(((b["capital_pct"] + slow) / 2).values)
    assert screen.failed_checks(b.loc["B0"].to_dict(), R.V2_2)[0] == screen.BANK_BUY_LABELS["gate_capital"]
    # earlier rule sets leave the bank group out, like the rest of Financials
    old = screen.score(bank_table(), R.V2_1)
    assert old[old["sector"] == config.BANK_GROUP]["excluded"].all()
    assert not old[old["sector"] == config.BANK_GROUP]["scored"].any()
    assert (old[old["sector"] != config.BANK_GROUP]["composite_pct"].values ==
            pytest.approx(t[t["sector"] != config.BANK_GROUP]["composite_pct"].values))
    assert screen.score(bank_table(), R.V1_1).query("sector == @config.BANK_GROUP")["excluded"].all()


def test_banks_get_slots_by_market_value_and_are_bought_from_their_group():
    t = screen.score(bank_table(n=13, sectors=("Industrials", "Health Care"), per_sector=90), R.V2_2)
    targets = portfolio.sector_targets(t, 30)
    assert targets[config.BANK_GROUP] >= 1 and sum(targets.values()) == 30
    state = portfolio.new_state(TODAY, R.V2_2)
    portfolio.review(state, t, TODAY, TODAY, R.V2_2)
    banks = [p for p in state["positions"] if p["sector"] == config.BANK_GROUP]
    assert len(banks) == targets[config.BANK_GROUP] and len(state["positions"]) == 30
    zone = t[(t["sector"] == config.BANK_GROUP) & t["buyable"] & (t["composite_pct"] >= 80)]
    assert {p["ticker"] for p in banks} <= set(zone["ticker"])


def test_a_bank_whose_capital_falls_into_the_weakest_fifth_is_sold_at_the_review():
    t = screen.score(bank_table(), R.V2_2)
    assert t[(t["sector"] == config.BANK_GROUP) & t["buyable"] & (t["composite_pct"] >= 80)].shape[0] >= 1
    state = portfolio.new_state(TODAY, R.V2_2)
    portfolio.review(state, t, TODAY, TODAY, R.V2_2)
    bank = next(p for p in state["positions"] if p["sector"] == config.BANK_GROUP)
    later = bank_table()
    later.loc[later["ticker"] == bank["ticker"], "capital"] = 0.001           # its capital collapses
    keep = next(p for p in state["positions"] if p["sector"] == config.BANK_GROUP and p is not bank) \
        if sum(p["sector"] == config.BANK_GROUP for p in state["positions"]) > 1 else None
    t2 = screen.score(later, R.V2_2)
    day = dt.date(2027, 9, 15)
    portfolio.review(state, t2, day, day, R.V2_2)
    sold = [c for c in state["closed"] if c["ticker"] == bank["ticker"]]
    assert sold and sold[0]["reason"].startswith("marked capital in the weakest 20% of banks")
    others = [p for p in state["positions"] if p["sector"] != config.BANK_GROUP]
    assert others and not any(c["sector"] != config.BANK_GROUP for c in state["closed"])   # 2.1 for the rest
    # under 2.1 the same review keeps every holding
    s21 = portfolio.new_state(TODAY, R.V2_1)
    portfolio.review(s21, screen.score(bank_table(), R.V2_1), TODAY, TODAY, R.V2_1)
    assert not any(p["sector"] == config.BANK_GROUP for p in s21["positions"])


def test_bank_group_relabel_and_rules_2_2_continue_a_2_1_portfolio(tmp_path, monkeypatch):
    uni = pd.DataFrame([{"ticker": "JPM", "name": "JPMorgan Chase", "sector": "Financials",
                         "sub_industry": "Diversified Banks", "cik": 19617, "source": "x"},
                        {"ticker": "V", "name": "Visa", "sector": "Financials",
                         "sub_industry": "Transaction & Payment Processing Services", "cik": 1403161, "source": "x"}])
    out = universe.with_bank_group(uni)
    assert list(out["sector"]) == [config.BANK_GROUP, "Financials"]
    monkeypatch.setattr(run, "STATE_PATH", tmp_path / "state.json")
    saved = portfolio.new_state(TODAY, R.V2_1)
    saved["positions"] = [{"ticker": "MSFT", "cik": 789019}]
    run.write_json(run.STATE_PATH, saved)
    monkeypatch.setattr(config, "ACTIVE_RULES", "2.2")
    state, old = run.load_state(TODAY)
    assert old is None and state["rules_version"] == R.V2_2.version
    assert state["positions"] == saved["positions"]
    assert state["rules_history"][-1] == {"date": TODAY.isoformat(), "from": R.V2_1.version, "to": R.V2_2.version}
    saved["rules_version"] = R.V2_0.version                               # 2.2 does not continue 2.0
    run.write_json(run.STATE_PATH, saved)
    state, old = run.load_state(TODAY)
    assert old is not None and state["positions"] == []


def test_stored_prices_sit_on_month_ends_and_carry_forward(tmp_path):
    path = tmp_path / "p.json"
    path.write_text(json.dumps({"_about": "x", "XYZ": {"monthly": {"2023-01": 10.0, "2023-02": 12.0},
                                                       "daily": {"2023-03-09": 11.0, "2023-03-10": 0.01},
                                                       "until": "2023-03-15"}}))
    days = pd.bdate_range("2023-01-02", "2023-03-31")
    got = bt.manual_prices(days, path)["XYZ"]
    assert got.index[0] == pd.Timestamp("2023-01-31") and got.iloc[0] == 10.0
    assert got[pd.Timestamp("2023-02-27")] == 10.0 and got[pd.Timestamp("2023-02-28")] == 12.0
    assert got[pd.Timestamp("2023-03-09")] == 11.0 and got[pd.Timestamp("2023-03-13")] == 0.01
    assert got.index[-1] == pd.Timestamp("2023-03-15")
    real = bt.manual_prices(days)                                         # the stored file: SVB
    assert "SIVB" in real and real["SIVB"].iloc[-1] == 0.01
    assert bt._trace("SIVB", {}, {}) == ("SIVB", 719739, "SVB Financial Group")
