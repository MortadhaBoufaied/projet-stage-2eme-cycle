"""Build the training and demo datasets shipped in data/.

Sources (real data):
  * Payment risk: HighRadius accounts-receivable invoices (data/source/highradius_invoices.csv,
    40,000 closed invoices of real customers, Dec 2018 – Feb 2020).
  * Revenue forecast: Rossmann Store Sales (Kaggle competition data, daily revenue of German
    drugstores 2013-01-01 – 2015-07-31, plus the planned calendar for 2015-08-01 – 2015-09-17),
    downloaded from a public GitHub mirror.

Every split is chronological, so the demo files contain periods the models never saw.

    python scripts/build_datasets.py            # uses cached Rossmann files or downloads them
"""
from __future__ import annotations

import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
CACHE = ROOT / "storage" / "source_cache"
ROSSMANN_MIRROR = "https://raw.githubusercontent.com/SuyashLakhotia/RossmannStoreSales/master/data/"
SEED = 2026

# Payment risk
PAYMENT_CUTOFF = pd.Timestamp("2020-02-01")   # train: posted before; demo: posted in Feb 2020
PAYMENT_AS_OF = pd.Timestamp("2020-02-29")    # what the demo company knows about past payments
PAYMENT_DEMO_CUSTOMERS = 40
PAYMENT_MAX_PRIOR_INVOICES = 400  # mid-size customers, so the demo file stays small

# Revenue forecast
TRAIN_STORES = 80
DEMO_STORES = 12
REVENUE_TRAIN_END = pd.Timestamp("2015-06-30")  # July 2015 is never seen in training
DEMO_HISTORY_START = pd.Timestamp("2014-06-01")  # >1 year so yearly lags are available
HOLIDAY_NAMES = {"0": "none", "a": "public", "b": "easter", "c": "christmas"}


def _rossmann(name: str) -> pd.DataFrame:
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / f"rossmann_{name}"
    if not path.exists():
        print(f"downloading {name} …")
        urllib.request.urlretrieve(ROSSMANN_MIRROR + name, path)
    return pd.read_csv(path, dtype={"StateHoliday": str}, low_memory=False)


def _ymd(series: pd.Series) -> pd.Series:
    raw = series.astype("string").str.replace(r"\.0$", "", regex=True)
    return pd.to_datetime(raw.where(raw.str.fullmatch(r"\d{8}")), format="%Y%m%d", errors="coerce").fillna(
        pd.to_datetime(raw, errors="coerce"))


def build_payment_risk() -> None:
    source = pd.read_csv(DATA / "source" / "highradius_invoices.csv", dtype={"cust_number": str})
    before = len(source)
    source = source.drop_duplicates().drop_duplicates(subset=["doc_id"], keep="first")
    posting = pd.to_datetime(source["posting_date"])
    train = source[posting < PAYMENT_CUTOFF]
    recent = source[posting >= PAYMENT_CUTOFF]
    (DATA / "training").mkdir(exist_ok=True)
    train.to_csv(DATA / "training" / "payment_risk_train.csv", index=False)

    prior_counts = train["cust_number"].value_counts()
    feb_counts = recent["cust_number"].value_counts()
    eligible = feb_counts[(feb_counts >= 5) & (feb_counts.index.map(prior_counts).fillna(0) <= PAYMENT_MAX_PRIOR_INVOICES)
                          & (feb_counts.index.map(prior_counts).fillna(0) >= 10)]
    customers = eligible.head(PAYMENT_DEMO_CUSTOMERS).index
    # Full ERP history of these customers as known on the as-of date: invoices paid later are still open.
    history = train[train["cust_number"].isin(customers)].copy()
    unknown = pd.to_datetime(history["clear_date"]) > PAYMENT_AS_OF
    history.loc[unknown, "clear_date"] = np.nan
    history.loc[unknown, "isOpen"] = 1
    history = history.drop(columns=["is_late"]).assign(record_type="History")
    current = recent[recent["cust_number"].isin(customers)].copy()
    truth = current[["invoice_id", "cust_number", "name_customer", "due_in_date", "clear_date", "is_late"]].copy()
    truth["delay_days"] = (pd.to_datetime(truth["clear_date"]) - _ymd(truth["due_in_date"])).dt.days
    current = current.drop(columns=["is_late", "clear_date"]).assign(record_type="Current")
    demo = pd.concat([history, current], ignore_index=True)
    demo = demo[["record_type"] + [c for c in demo.columns if c != "record_type"]]
    demo = demo.sort_values(["cust_number", "posting_date"], kind="stable")
    (DATA / "demo").mkdir(exist_ok=True)
    demo.to_csv(DATA / "demo" / "payment_risk_company_invoices.csv", index=False)
    truth.to_csv(DATA / "demo" / "payment_risk_ground_truth.csv", index=False)
    print(f"payment risk: removed {before - len(source):,} duplicate rows; train {len(train):,} rows (late rate {train['is_late'].mean():.1%}); "
          f"demo {len(history):,} history + {len(current):,} current invoices for {len(customers)} customers")


def _revenue_frame(raw: pd.DataFrame, stores: pd.DataFrame) -> pd.DataFrame:
    out = raw.merge(stores, on="Store", how="left")
    frame = pd.DataFrame({
        "date": pd.to_datetime(out["Date"]).dt.strftime("%Y-%m-%d"),
        "store_id": "store_" + out["Store"].astype(str).str.zfill(4),
        "revenue": out["Sales"] if "Sales" in out else np.nan,
        "open": out["Open"].fillna(1).astype(int),
        "promo": out["Promo"].astype(int),
        "state_holiday": out["StateHoliday"].astype(str).map(HOLIDAY_NAMES).fillna("none"),
        "school_holiday": out["SchoolHoliday"].astype(int),
        "store_type": out["StoreType"],
        "assortment": out["Assortment"].map({"a": "basic", "b": "extra", "c": "extended"}),
        "competition_distance_m": out["CompetitionDistance"],
        "promo2": out["Promo2"].astype(int),
    })
    return frame.sort_values(["store_id", "date"], kind="stable").reset_index(drop=True)


def build_revenue() -> None:
    train_raw, future_raw, stores = _rossmann("train.csv"), _rossmann("test.csv"), _rossmann("store.csv")
    train_raw["Date"] = pd.to_datetime(train_raw["Date"])
    counts = train_raw.groupby("Store").size()
    complete = set(counts[counts == counts.max()].index) & set(future_raw["Store"])
    rng = np.random.default_rng(SEED)
    chosen = sorted(rng.choice(sorted(complete), size=TRAIN_STORES, replace=False).tolist())
    demo_stores = chosen[:DEMO_STORES]

    train = _revenue_frame(train_raw[train_raw["Store"].isin(chosen) & (train_raw["Date"] <= REVENUE_TRAIN_END)], stores)
    train.to_csv(DATA / "training" / "revenue_forecast_train.csv", index=False)

    history = _revenue_frame(train_raw[train_raw["Store"].isin(demo_stores) & (train_raw["Date"] >= DEMO_HISTORY_START)], stores)
    planned = _revenue_frame(future_raw[future_raw["Store"].isin(demo_stores)], stores)
    planned["revenue"] = np.nan  # future: calendar and promotions are planned, revenue is unknown
    company = pd.concat([history, planned], ignore_index=True).sort_values(["store_id", "date"], kind="stable")
    company.to_csv(DATA / "demo" / "revenue_company_history.csv", index=False)

    # Backtest file: history up to June, July left blank; the actual July values go to the ground truth.
    backtest = company[company["date"] <= "2015-07-31"].copy()
    july = backtest["date"] >= "2015-07-01"
    backtest.loc[july, ["date", "store_id", "revenue"]].to_csv(DATA / "demo" / "revenue_july_2015_actuals.csv", index=False)
    backtest.loc[july, "revenue"] = np.nan
    backtest.to_csv(DATA / "demo" / "revenue_backtest_june_history.csv", index=False)
    print(f"revenue: train {len(train):,} rows ({TRAIN_STORES} stores, to {REVENUE_TRAIN_END.date()}); "
          f"company demo {len(history):,} history + {len(planned):,} planned rows ({DEMO_STORES} stores)")


if __name__ == "__main__":
    build_payment_risk()
    build_revenue()
