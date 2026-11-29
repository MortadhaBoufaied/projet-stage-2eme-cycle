"""Forecasting engine for revenue, cash-flow or demand series.

Design choices, all aimed at honest multi-period forecasts:

* Works with any numeric target, any date column and any series identifiers (store, product,
  business unit…). The frequency (daily, weekly, monthly) is detected from the dates.
* Features are past values of the target (lags, rolling means), the calendar, and
  administrator-selected inputs that are *known in advance* (opening days, promotions,
  holidays, store attributes). Inputs that duplicate the target are rejected as leakage.
* Forecasts beyond the next period are made recursively: each prediction feeds the lags of
  the following periods. Models are therefore evaluated the same way: from several origins
  in the validation and test windows, the whole horizon is forecast without seeing any
  actual value inside it, and compared with a seasonal-naive baseline.
* Prediction intervals come from the empirical relative errors at each horizon step in
  that recursive validation.

Everything runs on a dense series × period matrix, so feature building and recursion are
vectorised.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Callable

import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import (ExtraTreesRegressor, GradientBoostingRegressor, HistGradientBoostingRegressor,
                              RandomForestRegressor)
from sklearn.impute import SimpleImputer
from sklearn.linear_model import Ridge
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import OneHotEncoder, StandardScaler
from xgboost import XGBRegressor

from .metrics import regression

RS = 42
ALGORITHMS = ["Ridge", "Random Forest", "Extra Trees", "Hist Gradient Boosting", "Gradient Boosting", "XGBoost"]
FREQUENCIES = {
    "D": {"label": "daily", "season": 7, "lags": [1, 2, 3, 7, 14, 21, 28, 364], "windows": [7, 28], "horizon": 28},
    "W": {"label": "weekly", "season": 52, "lags": [1, 2, 3, 4, 8, 52], "windows": [4, 13], "horizon": 8},
    "M": {"label": "monthly", "season": 12, "lags": [1, 2, 3, 6, 12], "windows": [3, 12], "horizon": 3},
}
NOT_KNOWN_IN_ADVANCE = ("customer", "inventory", "stock", "visit", "traffic", "transaction", "ordered", "footfall")
INTERVAL_LEVEL = 0.9
MAX_INTERVAL_STEPS = 400


@dataclass
class ForecastSpec:
    date_col: str
    target: str
    series_cols: list[str]
    exog: list[str]
    freq: str
    categorical_exog: list[str] = field(default_factory=list)
    numeric_exog: list[str] = field(default_factory=list)
    lags: list[int] = field(default_factory=list)
    windows: list[int] = field(default_factory=list)
    season: int = 7
    horizon: int = 28
    nonnegative: bool = True
    interval: dict[str, Any] = field(default_factory=dict)

    @property
    def calendar(self) -> list[str]:
        return {"D": ["dow", "day_of_month", "month", "week_of_year", "is_month_end"],
                "W": ["week_of_year", "month"], "M": ["month", "quarter"]}[self.freq]

    @property
    def history_features(self) -> list[str]:
        return [f"lag_{k}" for k in self.lags] + [f"rolling_mean_{w}" for w in self.windows]

    @property
    def categorical(self) -> list[str]:
        return list(self.series_cols) + list(self.categorical_exog)

    @property
    def numeric(self) -> list[str]:
        return self.history_features + self.calendar + list(self.numeric_exog)

    @property
    def features(self) -> list[str]:
        return self.categorical + self.numeric

    @property
    def required_columns(self) -> list[str]:
        return [self.date_col, *self.series_cols, self.target, *self.exog]

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "ForecastSpec":
        return cls(**{k: data[k] for k in cls.__dataclass_fields__ if k in data})


# ── Frequency and panel ───────────────────────────────────────────────
def infer_frequency(dates: pd.Series) -> str:
    unique = pd.Series(pd.to_datetime(dates, errors="coerce").dropna().unique()).sort_values()
    if len(unique) < 3:
        raise ValueError("At least three distinct dates are needed to detect the frequency.")
    step = unique.diff().dt.days.median()
    if step <= 1.5:
        return "D"
    if 5 <= step <= 9:
        return "W"
    if 26 <= step <= 33:
        return "M"
    raise ValueError(f"Unsupported date spacing (median {step:.0f} days). Use daily, weekly or monthly data.")


def _normalise_dates(dates: pd.Series, freq: str) -> pd.Series:
    dates = pd.to_datetime(dates, errors="coerce")
    if freq == "M":
        return dates.dt.to_period("M").dt.to_timestamp()
    return dates.dt.normalize()


def _offset(freq: str, anchor: pd.Timestamp):
    if freq == "D":
        return pd.offsets.Day(1)
    if freq == "W":
        return pd.offsets.Week(1, weekday=anchor.weekday())
    return pd.offsets.MonthBegin(1)


class Panel:
    """Dense series × period matrix of target values plus the long table of input rows."""

    def __init__(self, frame: pd.DataFrame, spec: ForecastSpec, extend_to: pd.Timestamp | None = None):
        self.spec = spec
        d = frame.copy()
        d["_date"] = _normalise_dates(d[spec.date_col], spec.freq)
        d = d.dropna(subset=["_date"])
        if spec.series_cols:
            d["_sid"] = d[spec.series_cols].astype(str).agg("|".join, axis=1)
        else:
            d["_sid"] = "all"
        d["_y"] = pd.to_numeric(d[spec.target], errors="coerce") if spec.target in d else np.nan
        agg = {"_y": lambda s: s.sum(min_count=1)}
        agg.update({c: "first" for c in [*spec.series_cols, *spec.exog] if c in d})
        d = d.groupby(["_sid", "_date"], as_index=False, sort=True).agg(agg)
        start, end = d["_date"].min(), d["_date"].max()
        if extend_to is not None and extend_to > end:
            end = extend_to
        self.offset = _offset(spec.freq, start)
        self.dates = pd.date_range(start, end, freq=self.offset)
        if spec.freq == "W":  # weekly data whose weekday drifts: snap to the grid
            d["_date"] = self.dates[np.clip(np.searchsorted(self.dates, d["_date"]), 0, len(self.dates) - 1)]
        self.sids = sorted(d["_sid"].unique())
        self.s_index = {s: i for i, s in enumerate(self.sids)}
        self.t_index = pd.Series(np.arange(len(self.dates)), index=self.dates)
        d["_s"] = d["_sid"].map(self.s_index).astype(int)
        d["_t"] = d["_date"].map(self.t_index).astype(int)
        self.rows = d.reset_index(drop=True)
        self.Y = np.full((len(self.sids), len(self.dates)), np.nan)
        known = self.rows["_y"].notna()
        self.Y[self.rows.loc[known, "_s"], self.rows.loc[known, "_t"]] = self.rows.loc[known, "_y"]

    def features(self, rows: pd.DataFrame, Y: np.ndarray | None = None) -> pd.DataFrame:
        """Model inputs for the given rows, using target history from Y (default: observed values)."""
        Y = self.Y if Y is None else Y
        spec = self.spec
        s, t = rows["_s"].to_numpy(), rows["_t"].to_numpy()
        out = {}
        for k in spec.lags:
            idx = t - k
            ok = idx >= 0
            values = np.full(len(rows), np.nan)
            values[ok] = Y[s[ok], idx[ok]]
            out[f"lag_{k}"] = values
        filled = np.nan_to_num(Y)
        csum = np.concatenate([np.zeros((Y.shape[0], 1)), np.cumsum(filled, axis=1)], axis=1)
        ccount = np.concatenate([np.zeros((Y.shape[0], 1)), np.cumsum(~np.isnan(Y), axis=1)], axis=1)
        for w in spec.windows:
            lo = np.clip(t - w, 0, None)
            total = csum[s, t] - csum[s, lo]
            count = ccount[s, t] - ccount[s, lo]
            with np.errstate(invalid="ignore", divide="ignore"):
                out[f"rolling_mean_{w}"] = np.where(count >= max(1, w // 2), total / np.maximum(count, 1), np.nan)
        dates = self.dates[t]
        calendar = {"dow": dates.dayofweek, "day_of_month": dates.day, "month": dates.month,
                    "week_of_year": dates.isocalendar().week.to_numpy().astype(int) if len(dates) else [],
                    "is_month_end": dates.is_month_end.astype(int), "quarter": dates.quarter}
        for name in spec.calendar:
            out[name] = np.asarray(calendar[name])
        frame = pd.DataFrame(out, index=rows.index)
        for column in spec.series_cols + spec.categorical_exog:
            frame[column] = rows[column].astype(str).to_numpy() if column in rows else "unknown"
        for column in spec.numeric_exog:
            frame[column] = pd.to_numeric(rows[column], errors="coerce").to_numpy() if column in rows else np.nan
        return frame[spec.features]


def _estimator(name: str, spec: ForecastSpec) -> Pipeline:
    cat = Pipeline([("imp", SimpleImputer(strategy="constant", fill_value="missing")),
                    ("oh", OneHotEncoder(handle_unknown="ignore", min_frequency=2, sparse_output=False))])
    num_steps = [("imp", SimpleImputer(strategy="median", keep_empty_features=True))]
    if name == "Ridge":
        num_steps.append(("scale", StandardScaler()))
    pre = ColumnTransformer([("cat", cat, spec.categorical), ("num", Pipeline(num_steps), spec.numeric)])
    models: dict[str, Callable[[], Any]] = {
        "Ridge": lambda: Ridge(alpha=1.0),
        "Random Forest": lambda: RandomForestRegressor(n_estimators=100, max_depth=16, min_samples_leaf=5, max_features=0.5,
                                                       n_jobs=-1, random_state=RS),
        "Extra Trees": lambda: ExtraTreesRegressor(n_estimators=120, max_depth=18, min_samples_leaf=3, max_features=0.6,
                                                   n_jobs=-1, random_state=RS),
        "Hist Gradient Boosting": lambda: HistGradientBoostingRegressor(max_iter=300, learning_rate=0.06, max_leaf_nodes=48,
                                                                        l2_regularization=1.0, random_state=RS),
        "Gradient Boosting": lambda: GradientBoostingRegressor(n_estimators=120, learning_rate=0.12, max_depth=4,
                                                               subsample=0.7, max_features=0.6, random_state=RS),
        "XGBoost": lambda: XGBRegressor(n_estimators=400, max_depth=6, learning_rate=0.05, subsample=0.85,
                                        colsample_bytree=0.85, n_jobs=-1, random_state=RS),
    }
    if name not in models:
        raise ValueError(f"Unsupported forecasting algorithm: {name}")
    return Pipeline([("pre", pre), ("model", models[name]())])


# ── Recursive forecasting ─────────────────────────────────────────────
def recursive_forecast(model, panel: Panel, rows: pd.DataFrame, Y: np.ndarray, step_col: str = "_t") -> np.ndarray:
    """Predict `rows` (all in the future of Y's known values) step by step, feeding predictions back.

    Rows sharing a value of `step_col` are predicted in one call; by default that is the period,
    and in back-tests it is the step since each row's origin, so all origins advance together.
    """
    Y = Y.copy()
    predictions = np.full(len(rows), np.nan)
    keys = rows[step_col].to_numpy()
    order = np.argsort(keys, kind="stable")
    sorted_keys = keys[order]
    for key in np.unique(sorted_keys):
        positions = order[sorted_keys == key]
        batch = rows.iloc[positions]
        pred = model.predict(panel.features(batch, Y))
        if panel.spec.nonnegative:
            pred = np.clip(pred, 0, None)
        predictions[positions] = pred
        Y[batch["_s"].to_numpy(), batch["_t"].to_numpy()] = pred
    return predictions


def _windows(start: int, stop: int, horizon: int, stride: int) -> list[int]:
    """Forecast origins spaced `stride` periods apart, so many different calendar days start a horizon."""
    origins, o = [], start
    while o + horizon <= stop:
        origins.append(o)
        o += max(1, stride)
    return origins or ([start] if stop > start else [])


def backtest(model, panel: Panel, start: int, stop: int) -> dict[str, Any]:
    """Recursive forecasts from several origins in [start, stop): metrics, baseline and per-step errors.

    Each origin gets its own copy of the history (actuals hidden from the origin on); copies are
    stacked as extra series so every horizon step is one vectorised prediction for all origins.
    """
    spec = panel.spec
    S = len(panel.sids)
    stride = spec.season if spec.freq == "D" else max(1, spec.horizon // 2)
    blocks, Ys = [], []
    for k, origin in enumerate(_windows(start, stop, spec.horizon, stride)):
        window = panel.rows[(panel.rows["_t"] >= origin) & (panel.rows["_t"] < min(origin + spec.horizon, stop))
                            & panel.rows["_y"].notna()].copy()
        if window.empty:
            continue
        Y = panel.Y.copy()
        Y[:, origin:] = np.nan
        window["_origin"] = origin
        window["_step"] = window["_t"] - origin
        window["_s"] = window["_s"] + len(Ys) * S
        blocks.append(window)
        Ys.append(Y)
    empty = {"metrics": {}, "naive": {}, "steps": np.array([]), "actual": np.array([]), "pred": np.array([]), "totals": np.array([])}
    if not blocks:
        return empty
    rows = pd.concat(blocks, ignore_index=True)
    Y_all = np.vstack(Ys)
    pred = recursive_forecast(model, panel, rows, Y_all, step_col="_step")
    season = spec.season
    t, origin = rows["_t"].to_numpy(), rows["_origin"].to_numpy()
    back = t - season * np.ceil((t - origin + 1) / season).astype(int)
    naive = np.full(len(rows), np.nan)
    ok_back = back >= 0
    naive[ok_back] = Y_all[rows["_s"].to_numpy()[ok_back], back[ok_back]]
    actual, steps = rows["_y"].to_numpy(), rows["_step"].to_numpy()
    sums = pd.DataFrame({"s": rows["_s"].to_numpy(), "a": actual, "p": pred}).groupby("s").sum()
    sums = sums[sums["p"] > 0]
    totals = ((sums["a"] - sums["p"]) / sums["p"]).to_numpy()
    ok = ~np.isnan(naive)
    metrics = regression(actual, pred)
    naive_metrics = regression(actual[ok], naive[ok]) if ok.any() else {}
    metrics["Bias"] = float((pred.sum() - actual.sum()) / actual.sum()) if actual.sum() else None
    if naive_metrics.get("WAPE") and metrics.get("WAPE") is not None:
        metrics["Skill vs naive"] = 1 - metrics["WAPE"] / naive_metrics["WAPE"]
    metrics["Naive WAPE"] = naive_metrics.get("WAPE")
    metrics["Origins"] = len(blocks)
    return {"metrics": metrics, "naive": naive_metrics, "steps": steps, "actual": actual, "pred": pred, "totals": totals}


def interval_from_backtest(result: dict[str, Any], horizon: int) -> dict[str, Any]:
    """Empirical relative-error quantiles per horizon step (widths never shrink with the step)."""
    actual, pred, steps = result["actual"], result["pred"], result["steps"]
    alpha = (1 - INTERVAL_LEVEL) / 2
    positive = pred[pred > 0]
    # Ignore near-zero predictions (e.g. closed days): relative errors there are meaningless.
    floor = 0.3 * float(np.median(positive)) if len(positive) else 1e-9
    usable = pred > floor
    lower, upper = [], []
    for h in range(horizon):
        mask = usable & (np.abs(steps - h) <= 3)  # pool neighbouring steps for stability
        rel = (actual[mask] - pred[mask]) / pred[mask] if mask.sum() >= 10 else np.array([-0.2, 0.2])
        lower.append(float(np.quantile(rel, alpha)))
        upper.append(float(np.quantile(rel, 1 - alpha)))
    lower = np.clip(np.minimum.accumulate(np.minimum(lower, 0)), -0.95, 0).tolist()
    upper = np.maximum.accumulate(np.maximum(upper, 0)).tolist()
    totals = result.get("totals", np.array([]))
    total = ([float(np.quantile(totals, alpha)), float(np.quantile(totals, 1 - alpha))] if len(totals) >= 10
             else [min(lower), max(upper)])
    return {"level": INTERVAL_LEVEL, "lower": lower, "upper": upper, "total": total}


# ── Schema helpers ────────────────────────────────────────────────────
def detect_date_column(frame: pd.DataFrame) -> str | None:
    for column in frame.columns:
        if str(column).strip().lower() in {"date", "ds", "period", "day", "week", "month", "posting_date"}:
            return column
    for column in frame.columns:
        if pd.api.types.is_numeric_dtype(frame[column]):
            continue
        parsed = pd.to_datetime(frame[column].dropna().astype(str).head(200), errors="coerce", format="mixed")
        if parsed.notna().mean() > 0.9:
            return column
    return None


def detect_series_columns(frame: pd.DataFrame, date_col: str | None) -> list[str]:
    if not date_col:
        return []
    keys = []
    for column in frame.columns:
        name = str(column).lower()
        if column == date_col:
            continue
        if name.endswith("_id") or name in {"store", "product", "item", "sku", "branch", "business_code", "entity"}:
            unique = frame[column].nunique()
            if 1 < unique <= 5000:
                keys.append(column)
    return keys


def not_known_in_advance(column: str) -> bool:
    name = str(column).lower()
    return any(term in name for term in NOT_KNOWN_IN_ADVANCE)


def leakage_check(frame: pd.DataFrame, target: str, columns: list[str]) -> dict[str, str]:
    """Inputs that reproduce the target on the same day cannot be known in advance."""
    removed = {}
    y = pd.to_numeric(frame[target], errors="coerce")
    for column in columns:
        if not pd.api.types.is_numeric_dtype(frame[column]):
            continue
        x = pd.to_numeric(frame[column], errors="coerce")
        ok = x.notna() & y.notna()
        if ok.sum() < 30 or x[ok].nunique() < 3:
            continue
        corr = np.corrcoef(x[ok], y[ok])[0, 1]
        if np.isfinite(corr) and abs(corr) >= 0.97:
            removed[column] = f"near-duplicate of the target (correlation {corr:+.2f}), cannot be known in advance"
    return removed


def build_spec(frame: pd.DataFrame, target: str, date_col: str, series_cols: list[str], features: list[str]) -> tuple[ForecastSpec, dict]:
    missing = [c for c in [date_col, target, *series_cols, *features] if c not in frame.columns]
    if missing:
        raise ValueError("Missing column(s): " + ", ".join(missing))
    if not pd.api.types.is_numeric_dtype(pd.to_numeric(frame[target], errors="coerce")) or pd.to_numeric(frame[target], errors="coerce").notna().sum() < 30:
        raise ValueError(f"The target '{target}' must be numeric with enough observed values.")
    freq = infer_frequency(frame[date_col])
    defaults = FREQUENCIES[freq]
    removed: dict[str, str] = {}
    exog = []
    for column in features:
        if column in {target, date_col, *series_cols}:
            continue
        if frame[column].nunique(dropna=True) <= 1:
            removed[column] = "constant"
            continue
        exog.append(column)
    leaks = leakage_check(frame, target, exog)
    removed.update(leaks)
    exog = [c for c in exog if c not in leaks]
    numeric_exog = [c for c in exog if pd.api.types.is_numeric_dtype(frame[c])]
    categorical_exog = [c for c in exog if c not in numeric_exog]
    periods = frame[date_col].nunique()
    lags = [k for k in defaults["lags"] if k < periods * 0.5] or [1]
    spec = ForecastSpec(date_col=date_col, target=target, series_cols=list(series_cols), exog=exog, freq=freq,
                        categorical_exog=categorical_exog, numeric_exog=numeric_exog, lags=lags,
                        windows=defaults["windows"], season=defaults["season"], horizon=defaults["horizon"],
                        nonnegative=bool((pd.to_numeric(frame[target], errors="coerce").dropna() >= 0).all()))
    return spec, removed


# ── Training ──────────────────────────────────────────────────────────
def train(frame: pd.DataFrame, *, target: str, date_col: str, series_cols: list[str], features: list[str],
          algorithms: list[str], progress: Callable[[float, str], None] | None = None) -> tuple[list[dict], ForecastSpec]:
    spec, removed = build_spec(frame, target, date_col, series_cols, features)
    panel = Panel(frame, spec)
    T = len(panel.dates)
    a, b = int(T * 0.70), int(T * 0.85)
    if b - a < spec.horizon or T - b < spec.horizon:
        spec.horizon = max(1, min(b - a, T - b))
    observed = panel.rows[panel.rows["_y"].notna()]
    train_rows = observed[observed["_t"] < a]
    X_all = panel.features(observed)
    runs = []
    for index, name in enumerate(algorithms):
        if progress:
            progress(index / len(algorithms) * 0.9, f"Training {name} ({index + 1}/{len(algorithms)})")
        model = _estimator(name, spec).fit(X_all.loc[train_rows.index], train_rows["_y"])
        val_rows = observed[(observed["_t"] >= a) & (observed["_t"] < b)]
        test_rows = observed[observed["_t"] >= b]
        one_step_val = regression(val_rows["_y"], model.predict(X_all.loc[val_rows.index]))
        if progress:
            progress((index + 0.5) / len(algorithms) * 0.9, f"Back-testing {name} over {spec.horizon}-period horizons")
        val = backtest(model, panel, a, b)
        test = backtest(model, panel, b, T)
        validation = {**val["metrics"], "One-step WAPE": one_step_val.get("WAPE")}
        runs.append({
            "algorithm": name, "model": model, "validation": validation, "test": test["metrics"],
            "interval": interval_from_backtest(val, spec.horizon),
            "split": {"method": "chronological, recursive multi-step back-test", "train": int(len(train_rows)),
                      "validation": int(len(val_rows)), "test": int(len(test_rows)),
                      "train_end": str(panel.dates[a - 1].date()), "validation_end": str(panel.dates[b - 1].date()),
                      "test_end": str(panel.dates[-1].date()), "horizon": spec.horizon},
            "removed_features": removed,
        })
    # The production model is refitted on every observed period (reported metrics stay out-of-sample).
    # Only the best validation run is refitted now; another run is refitted if the admin selects it.
    best = min(runs, key=lambda r: r["validation"].get("WAPE") if r["validation"].get("WAPE") is not None else 1e9)
    if progress:
        progress(0.92, f"Refitting {best['algorithm']} on the full history")
    best["model"] = _estimator(best["algorithm"], spec).fit(X_all, observed["_y"])
    for run in runs:
        run["refitted"] = run is best
    return runs, spec


def refit(frame: pd.DataFrame, spec: ForecastSpec, algorithm: str):
    """Fit `algorithm` on the full history with an existing spec (same features as at training)."""
    panel = Panel(frame, spec)
    observed = panel.rows[panel.rows["_y"].notna()]
    return _estimator(algorithm, spec).fit(panel.features(observed), observed["_y"])


# ── Inference ─────────────────────────────────────────────────────────
def validate_input(frame: pd.DataFrame, spec: ForecastSpec) -> dict[str, Any]:
    issues = []

    def issue(level, code, column, message, count=0):
        issues.append({"level": level, "code": code, "column": column, "message": message, "count": int(count)})

    missing = [c for c in spec.required_columns if c not in frame.columns]
    for column in missing:
        issue("error", "missing_column", column, f"Missing required column: {column}")
    if missing:
        return {"valid": False, "issues": issues, "rows": int(len(frame))}
    dates = pd.to_datetime(frame[spec.date_col], errors="coerce")
    if dates.isna().any():
        issue("error", "invalid_date", spec.date_col, f"{int(dates.isna().sum())} row(s) have an invalid date.", dates.isna().sum())
    y = pd.to_numeric(frame[spec.target], errors="coerce")
    bad = frame[spec.target].notna() & frame[spec.target].astype(str).str.strip().ne("") & y.isna()
    if bad.any():
        issue("error", "invalid_number", spec.target, f"{int(bad.sum())} {spec.target} value(s) are not numbers.", bad.sum())
    if spec.nonnegative and (y < 0).any():
        issue("warning", "negative_values", spec.target, f"{int((y < 0).sum())} negative {spec.target} value(s); the model was trained on non-negative values.")
    observed = int(y.notna().sum())
    if observed == 0:
        issue("error", "no_history", spec.target, f"No historical {spec.target} values were found.")
    keys = [spec.date_col, *spec.series_cols]
    duplicates = frame.duplicated(subset=keys).sum()
    if duplicates:
        issue("warning", "duplicates", spec.date_col, f"{int(duplicates)} duplicate period(s); their values are summed.", duplicates)
    try:
        freq = infer_frequency(frame.loc[y.notna(), spec.date_col])
        if freq != spec.freq:
            issue("error", "frequency", spec.date_col, f"The file is {FREQUENCIES[freq]['label']} but the model is {FREQUENCIES[spec.freq]['label']}.")
    except ValueError as exc:
        issue("error", "frequency", spec.date_col, str(exc))
    if observed:
        per_series = frame.loc[y.notna()].groupby(spec.series_cols or (lambda _: 0))[spec.date_col].nunique() if spec.series_cols else pd.Series([frame.loc[y.notna(), spec.date_col].nunique()])
        shortest = int(per_series.min())
        longest_lag = max(spec.lags)
        if shortest < 2 * spec.season:
            issue("error", "short_history", spec.date_col, f"Each series needs at least {2 * spec.season} periods of history; the shortest has {shortest}.")
        elif shortest < longest_lag:
            issue("warning", "short_history", spec.date_col, f"Provide at least {longest_lag} periods of history for full accuracy (shortest series has {shortest}); yearly patterns cannot be used.")
    for column in spec.exog:
        blank = frame[column].isna().sum()
        if blank:
            issue("warning", "missing_values", column, f"{int(blank)} missing {column} value(s); typical values are used.", blank)
    return {"valid": not any(i["level"] == "error" for i in issues), "issues": issues, "rows": int(len(frame))}


def _future_rows(panel: Panel, spec: ForecastSpec, last_observed: pd.Timestamp, horizon: int) -> pd.DataFrame:
    """Planned rows supplied by the company, completed with last season's inputs where missing."""
    first_t = int(panel.t_index[last_observed]) + 1
    wanted_t = range(first_t, min(first_t + horizon, len(panel.dates)))
    rows = panel.rows
    planned = rows[(rows["_t"] >= first_t) & (rows["_t"] < first_t + horizon)]
    have = set(zip(planned["_s"], planned["_t"]))
    extra = []
    by_key = rows.set_index(["_s", "_t"])
    for s, sid in enumerate(panel.sids):
        for t in wanted_t:
            if (s, t) in have:
                continue
            source_t = t - spec.season
            while source_t >= first_t and (s, source_t) not in have:
                source_t -= spec.season
            template = by_key.loc[(s, source_t)] if (s, source_t) in by_key.index else None
            if template is None:
                latest = rows[rows["_s"] == s]
                if latest.empty:
                    continue
                template = latest.iloc[-1]
            row = template.to_dict() if hasattr(template, "to_dict") else dict(template)
            row.update({"_s": s, "_t": t, "_sid": sid, "_date": panel.dates[t], "_y": np.nan, "_synthetic": True})
            extra.append(row)
    planned = planned.assign(_synthetic=False)
    if extra:
        planned = pd.concat([planned, pd.DataFrame(extra)], ignore_index=True)
    return planned.sort_values(["_t", "_s"]).reset_index(drop=True)


def forecast(frame: pd.DataFrame, model, spec: ForecastSpec, horizon: int) -> dict[str, Any]:
    """Fit on the uploaded history (one step ahead) and project `horizon` periods recursively."""
    y = pd.to_numeric(frame[spec.target], errors="coerce")
    last_observed = _normalise_dates(frame.loc[y.notna(), spec.date_col], spec.freq).max()
    extend_to = last_observed + _offset(spec.freq, last_observed) * horizon
    panel = Panel(frame, spec, extend_to=extend_to)
    observed = panel.rows[panel.rows["_y"].notna()].copy()
    fitted = model.predict(panel.features(observed))
    if spec.nonnegative:
        fitted = np.clip(fitted, 0, None)
    observed["_fit"] = fitted
    future = _future_rows(panel, spec, last_observed, horizon)
    Y = panel.Y.copy()
    Y[:, int(panel.t_index[last_observed]) + 1:] = np.nan
    future["_pred"] = recursive_forecast(model, panel, future, Y) if len(future) else []
    first_t = int(panel.t_index[last_observed]) + 1
    steps = (future["_t"] - first_t).clip(0, MAX_INTERVAL_STEPS).to_numpy().astype(int)
    lower = np.array(spec.interval.get("lower") or [-0.2]) if spec.interval else np.array([-0.2])
    upper = np.array(spec.interval.get("upper") or [0.2]) if spec.interval else np.array([0.2])
    lo = lower[np.minimum(steps, len(lower) - 1)]
    hi = upper[np.minimum(steps, len(upper) - 1)]
    future["_lower"] = np.clip(future["_pred"] * (1 + lo), 0 if spec.nonnegative else None, None)
    future["_upper"] = future["_pred"] * (1 + hi)
    future["_step"] = steps + 1
    return {"panel": panel, "observed": observed, "future": future, "last_observed": last_observed}
