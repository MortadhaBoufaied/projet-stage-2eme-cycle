"""Unit tests for the forecasting engine: leakage guard, recursion, intervals, planned rows."""
from pathlib import Path

import numpy as np
import pandas as pd

from src.services import forecasting as F

ROOT = Path(__file__).resolve().parents[1]


def _sample(stores=4):
    frame = pd.read_csv(ROOT / "data" / "training" / "revenue_forecast_train.csv")
    keep = sorted(frame["store_id"].unique())[:stores]
    return frame[frame["store_id"].isin(keep)].reset_index(drop=True)


def test_frequency_detection():
    days = pd.Series(pd.date_range("2024-01-01", periods=30, freq="D"))
    assert F.infer_frequency(days) == "D"
    assert F.infer_frequency(pd.Series(pd.date_range("2024-01-01", periods=30, freq="W"))) == "W"
    assert F.infer_frequency(pd.Series(pd.date_range("2024-01-01", periods=30, freq="MS"))) == "M"


def test_leaky_input_is_removed():
    frame = _sample(2)
    frame["inventory_left"] = 50000 - frame["revenue"]  # reproduces the target
    spec, removed = F.build_spec(frame, "revenue", "date", ["store_id"], ["open", "promo", "inventory_left"])
    assert "inventory_left" in removed and "inventory_left" not in spec.exog
    assert spec.freq == "D" and "lag_7" in spec.features


def test_recursive_backtest_beats_naive_and_feeds_predictions():
    frame = _sample(4)
    runs, spec = F.train(frame, target="revenue", date_col="date", series_cols=["store_id"],
                         features=["open", "promo", "state_holiday", "school_holiday"], algorithms=["Hist Gradient Boosting"])
    metrics = runs[0]["validation"]
    assert metrics["Origins"] > 1 and metrics["WAPE"] < metrics["Naive WAPE"]
    interval = runs[0]["interval"]
    assert len(interval["lower"]) == spec.horizon and all(lo <= 0 <= hi for lo, hi in zip(interval["lower"], interval["upper"]))
    assert interval["total"][0] < 0 < interval["total"][1]
    spec.interval = interval
    history = frame[frame["date"] <= "2015-05-31"]
    out = F.forecast(history, runs[0]["model"], spec, horizon=14)
    future = out["future"]
    assert len(future) == 14 * 4 and future["_synthetic"].all()  # no planned rows: inputs assumed from last season
    assert (future["_lower"] <= future["_pred"]).all() and (future["_pred"] <= future["_upper"]).all()
    closed = future[future["open"] == 0]
    assert closed["_pred"].mean() < future.loc[future["open"] == 1, "_pred"].mean() * 0.2


def test_validate_input_reports_missing_columns():
    frame = _sample(1)
    spec, _ = F.build_spec(frame, "revenue", "date", ["store_id"], ["open", "promo"])
    report = F.validate_input(frame.drop(columns=["promo"]), spec)
    assert not report["valid"] and any(i["column"] == "promo" for i in report["issues"])
    report = F.validate_input(frame.head(5), spec)
    assert not report["valid"]
