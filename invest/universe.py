"""Current S&P 500 members with their GICS sector and SEC CIK."""
from __future__ import annotations

import io
import logging
from typing import Optional

import pandas as pd
import requests

from invest import config

logger = logging.getLogger(__name__)

WIKIPEDIA_URL = "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"
DATASET_URL = "https://raw.githubusercontent.com/datasets/s-and-p-500-companies/main/data/constituents.csv"
HEADERS = {"User-Agent": "investment-quality-portfolio/1.0 (personal research)"}


def _normalise(raw: pd.DataFrame, source: str) -> pd.DataFrame:
    cols = {c.lower().strip(): c for c in raw.columns}

    def col(*names: str) -> str:
        for n in names:
            if n in cols:
                return cols[n]
        raise KeyError(f"{source}: none of {names} in {list(raw.columns)}")

    df = pd.DataFrame({
        "ticker": raw[col("symbol")].astype(str).str.strip().str.upper().str.replace(".", "-", regex=False),
        "name": raw[col("security", "name")].astype(str).str.strip(),
        "sector": raw[col("gics sector", "sector")].astype(str).str.strip(),
        "sub_industry": raw[col("gics sub-industry", "gics sub industry")].astype(str).str.strip(),
        "cik": pd.to_numeric(raw[col("cik")], errors="coerce"),
    })
    df = df.dropna(subset=["cik"])
    df["cik"] = df["cik"].astype(int)
    df["source"] = source
    return df


def _from_wikipedia(session: requests.Session) -> pd.DataFrame:
    r = session.get(WIKIPEDIA_URL, headers=HEADERS, timeout=30)
    r.raise_for_status()
    tables = pd.read_html(io.StringIO(r.text), attrs={"id": "constituents"})
    return _normalise(tables[0], "wikipedia")


def _from_dataset(session: requests.Session) -> pd.DataFrame:
    r = session.get(DATASET_URL, headers=HEADERS, timeout=30)
    r.raise_for_status()
    return _normalise(pd.read_csv(io.StringIO(r.text)), "datasets/s-and-p-500-companies")


def load_sp500(session: Optional[requests.Session] = None) -> pd.DataFrame:
    """One row per company (share classes merged on CIK, first-listed ticker kept)."""
    session = session or requests.Session()
    errors = []
    for loader in (_from_wikipedia, _from_dataset):
        try:
            df = loader(session)
        except Exception as e:  # try the next source
            errors.append(f"{loader.__name__}: {e!r}")
            continue
        if len(df) < config.MIN_UNIVERSE_SIZE or df["sector"].eq("").any():
            errors.append(f"{loader.__name__}: implausible list ({len(df)} rows)")
            continue
        companies = df.drop_duplicates(subset="cik", keep="first").reset_index(drop=True)
        logger.info("S&P 500 from %s: %d tickers, %d companies", df["source"].iat[0], len(df), len(companies))
        return companies
    raise RuntimeError("Could not load the S&P 500 list: " + "; ".join(errors))


def with_bank_group(uni: pd.DataFrame) -> pd.DataFrame:
    """Rules 2.2: banks (GICS Diversified Banks and Regional Banks) become their own group."""
    out = uni.copy()
    if "sub_industry" in out:
        out.loc[out["sub_industry"].isin(config.BANK_SUB_INDUSTRIES), "sector"] = config.BANK_GROUP
    return out
