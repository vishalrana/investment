"""
Entry point for the weekly GitHub Actions job.

    python -m invest.run              # weekly update; runs the review when one is due
    python -m invest.run --force-review

Every run: roll prices forward, execute tax-hold sells that reached their date, check 8-K events.
When a review is due (15 March / 15 September, or forced): fetch the S&P 500, SEC filings and
prices, score everything and apply the rules. A review that would rest on incomplete data is not
applied (exit code 2) and is retried by the next run.
"""
from __future__ import annotations

import copy
import datetime as dt
import json
import logging
import math
import os
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List

import numpy as np
import pandas as pd

from invest import config, portfolio, prices as price_mod, screen, sec, universe

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "site" / "data"
STATE_PATH = DATA / "state.json"
REVIEW_PATH = DATA / "review-latest.json"
ARCHIVE_DIR = DATA / "reviews"

logger = logging.getLogger("invest")


class ReviewAborted(RuntimeError):
    pass


# ----------------------------------------------------------------------------
# JSON helpers
# ----------------------------------------------------------------------------
def _clean(o: Any) -> Any:
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, (np.bool_,)):
        return bool(o)
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating, float)):
        f = float(o)
        return None if math.isnan(f) or math.isinf(f) else f
    if isinstance(o, (dt.date, dt.datetime, pd.Timestamp)):
        return o.isoformat()[:10]
    return o


def write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(_clean(obj), indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def load_state(today: dt.date) -> Dict[str, Any]:
    if STATE_PATH.exists():
        return json.loads(STATE_PATH.read_text(encoding="utf-8"))
    return portfolio.new_state(today)


# ----------------------------------------------------------------------------
# Review data
# ----------------------------------------------------------------------------
def fetch_metrics(client: sec.SecClient, ciks: List[int], today: dt.date):
    """SEC metrics per CIK, and the CIKs whose requests kept failing."""
    metrics: Dict[int, Dict] = {}
    failed: List[int] = []

    def one(cik: int):
        try:
            return cik, sec.company_metrics(client.company_facts(cik), today), None
        except sec.FetchError as e:
            return cik, None, e

    with ThreadPoolExecutor(max_workers=4) as pool:
        for fut in as_completed([pool.submit(one, c) for c in ciks]):
            cik, m, err = fut.result()
            if err is not None:
                logger.warning("SEC fetch failed for CIK %s: %s", cik, err)
                failed.append(cik)
            else:
                metrics[cik] = m
    return metrics, failed


def log_coverage(table: pd.DataFrame, metrics: Dict[int, Dict]) -> None:
    """Why companies could not be scored, so gaps can be diagnosed from the job log."""
    active = table[~table["excluded"]]
    gaps = active[~active["scored"]]
    if gaps.empty:
        return
    reasons = Counter(r for m in gaps["missing"] for r in (m.split(", ") if m else ["(no reason recorded)"]))
    logger.info("Scored %d of %d companies. Missing items: %s", len(active) - len(gaps), len(active),
                dict(reasons.most_common()))
    logger.info("Not scored, by sector: %s", gaps["sector"].value_counts().to_dict())
    for r in gaps.itertuples(index=False):
        notes = (metrics.get(int(r.cik)) or {}).get("notes") or {}
        extra = "; ".join(f"{k}: {v}" for k, v in notes.items())
        logger.info("  not scored %s (%s): %s%s", r.ticker, r.sector, r.missing or "(no reason recorded)",
                    f" [{extra}]" if extra else "")


def run_review(state: Dict[str, Any], client: sec.SecClient, today: dt.date) -> Dict[str, Any]:
    uni = universe.load_sp500()
    active = uni[~uni["sector"].isin(config.EXCLUDED_SECTORS)]
    held_tickers = [p["ticker"] for p in state["positions"]]
    tickers = list(uni["ticker"]) + held_tickers + list(config.BENCHMARKS)
    start = today - dt.timedelta(days=21)
    if state.get("price_date"):
        start = min(start, dt.date.fromisoformat(state["price_date"]) - dt.timedelta(days=10))
    px = price_mod.fetch(tickers, start)
    universe_missing = [t for t in px.missing if t in set(active["ticker"])]
    if len(universe_missing) > config.MAX_FETCH_FAILURE_SHARE * len(active):
        raise ReviewAborted(f"Prices missing for {len(universe_missing)} of {len(active)} stocks "
                            f"(e.g. {', '.join(universe_missing[:8])}).")
    bench_dates = [px.last_date(b) for b in config.BENCHMARKS if px.last_date(b)]
    if not bench_dates:
        raise ReviewAborted("No benchmark prices (SPY/QUAL).")
    price_date = max(bench_dates)

    metrics, failed = fetch_metrics(client, [int(c) for c in active["cik"]], today)
    if len(failed) > config.MAX_FETCH_FAILURE_SHARE * len(active):
        raise ReviewAborted(f"SEC requests failed for {len(failed)} of {len(active)} companies.")

    closes = {t: px.last_close(t) for t in uni["ticker"]}
    table = screen.score(screen.build_table(uni, metrics, closes))
    log_coverage(table, metrics)
    scored_share = table["scored"].sum() / max(1, (~table["excluded"]).sum())
    if scored_share < config.MIN_SCORED_SHARE:
        raise ReviewAborted(f"Only {scored_share:.0%} of the universe could be scored.")

    portfolio.update_values(state, px)
    summary = portfolio.review(state, table, price_date, today)
    if state["inception_date"]:
        portfolio.start_benchmarks(state, px, price_date)
    state["price_date"] = state.get("price_date") or price_date.isoformat()

    keep_cols = ["ticker", "name", "sector", "price", "composite_pct", "cfa_pct", "bm_pct", "debt_pct",
                 "cfa", "da", "bm", "ni_ttm", "ocf_ttm", "period_end", "balance_date", "passes",
                 "gate_profit", "gate_cash", "gate_cfa", "gate_debt"]
    scored = table[table["scored"]][keep_cols].to_dict(orient="records")
    unscored = table[~table["scored"] & ~table["excluded"]][["ticker", "name", "sector", "missing"]]
    details = dict(summary)
    details.update({
        "rules_version": config.RULES_VERSION,
        "ranking": scored,
        "unscored": unscored.to_dict(orient="records"),
        "sources": {"universe": str(uni["source"].iat[0]), "filings": "SEC EDGAR companyfacts",
                    "prices": "Yahoo Finance via yfinance"},
    })
    write_json(REVIEW_PATH, details)
    write_json(ARCHIVE_DIR / f"review-{today.isoformat()}.json", details)
    return summary


# ----------------------------------------------------------------------------
# Weekly update
# ----------------------------------------------------------------------------
def weekly(state: Dict[str, Any], client: sec.SecClient, today: dt.date) -> List[str]:
    warnings: List[str] = []
    tickers = [p["ticker"] for p in state["positions"]] + list(state["benchmarks"])
    if tickers:
        dates = [dt.date.fromisoformat(p["price_date"]) for p in state["positions"]] + \
                [dt.date.fromisoformat(b["price_date"]) for b in state["benchmarks"].values()]
        try:
            px = price_mod.fetch(tickers, min(dates) - dt.timedelta(days=10))
            warnings += portfolio.update_values(state, px)
        except Exception as e:  # noqa: BLE001 - keep last week's values; try again next week
            warnings.append(f"Price update failed: {e!r}")
    portfolio.scheduled_sells(state, today)

    events: Dict[str, List[Dict[str, Any]]] = {}
    for p in state["positions"]:
        try:
            subs = client.submissions(int(p["cik"]))
            events[p["ticker"]] = sec.recent_8k_items(subs, dt.date.fromisoformat(p["bought_on"]))
        except sec.FetchError as e:
            warnings.append(f"8-K check failed for {p['ticker']}: {e}")
    portfolio.apply_events(state, events, today)
    return warnings


def main(argv: List[str]) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    today = dt.datetime.now(dt.timezone.utc).date()
    force = "--force-review" in argv or os.environ.get("FORCE_REVIEW", "").strip().lower() == "true"
    state = load_state(today)
    client = sec.SecClient()
    code = 0

    warnings = weekly(state, client, today)
    due = state.get("next_review_due") and today >= dt.date.fromisoformat(state["next_review_due"])
    message = "Weekly update done."
    if force or due:
        backup = copy.deepcopy(state)
        try:
            summary = run_review(state, client, today)
            message = (f"Review done on {summary['date']}: {summary['buys']} buys, {summary['sells']} sells, "
                       f"{summary['tax_holds']} tax holds.")
        except Exception as e:  # noqa: BLE001 - a failed review leaves the portfolio exactly as it was
            logger.exception("Review not applied")
            state.clear()
            state.update(backup)
            reason = str(e) if isinstance(e, ReviewAborted) else f"unexpected error ({e!r})."
            message = f"Review not applied on {today.isoformat()}: {reason} It will be retried next week."
            code = 2
    portfolio.record_history(state)
    state["last_run"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    state["status"] = {"ok": code == 0, "message": message, "warnings": warnings[-20:]}
    state["actions"] = state["actions"][-400:]
    write_json(STATE_PATH, state)
    logger.info(message)
    for w in warnings:
        logger.warning(w)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
