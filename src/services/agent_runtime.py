"""Inference for the two financial agents, independent of any UI.

Moved out of the Streamlit page so the API, tests and any future client share
one implementation of scoring, explanation and forecasting.
"""
from __future__ import annotations

from dataclasses import asdict, is_dataclass
from typing import Any

import numpy as np
import pandas as pd

from src.services.client_history_input import prepare_history_assessment
from src.services.customer_history import HISTORY_FEATURES, add_invoice_timing
from src.services.financial_forecast_runtime import financial_mode
from src.services.forecasting import FREQUENCIES, ForecastSpec, validate_input
from src.services.forecasting import forecast as engine_forecast
from src.services.metrics import regression
from src.services.model_contract import validate_for_model

FACTOR_LABELS = {
    "total_open_amount": "Invoice amount",
    "business_code": "Business unit",
    "buisness_year": "Business year",
    "business_year": "Business year",
    "invoice_currency": "Invoice currency",
    "document type": "Document type",
    "cust_payment_terms": "Customer payment terms",
    "payment_window_days": "Payment window",
    "previous_late_ratio": "Previous late-payment rate",
    "previous_late_invoice_count": "Previous late invoices",
    "recent_5_late_ratio": "Late rate on last 5 invoices",
    "average_previous_delay_days": "Average previous delay",
    "maximum_previous_delay_days": "Maximum previous delay",
    "previous_invoice_count": "Previous invoice count",
    "previous_average_invoice_amount": "Average previous invoice amount",
    "invoice_vs_customer_average": "Amount compared with customer average",
    "days_since_previous_invoice": "Days since previous invoice",
    "consecutive_previous_late_count": "Consecutive late payments",
    "customer_history_available": "Customer history available",
    "days_creation_to_posting": "Days from creation to posting",
    "posting_dayofweek": "Posting weekday",
    "posting_month": "Posting month",
    "due_dayofweek": "Due-date weekday",
    "due_day_of_month": "Due day of month",
    "due_is_month_end": "Due at month end",
    "lag_1": "Previous period value",
    "lag_7": "Value 7 periods ago",
    "lag_14": "Value 14 periods ago",
    "dow": "Day of week",
    "month": "Month",
}


def readable_name(name: str) -> str:
    key = str(name).strip().lower()
    return FACTOR_LABELS.get(key, str(name).replace("_", " ").strip().title())


def report_to_dict(report: Any) -> dict[str, Any]:
    if report is None:
        return {}
    if isinstance(report, dict):
        return report
    if hasattr(report, "dict") and callable(report.dict) and not is_dataclass(report):
        return report.dict()
    if is_dataclass(report):
        data = asdict(report)
        data["issues"] = [asdict(i) if is_dataclass(i) else i for i in getattr(report, "issues", [])]
        return data
    return {"value": str(report)}


def _baseline_value(series: pd.Series):
    numeric = pd.to_numeric(series, errors="coerce")
    if numeric.notna().mean() >= 0.8:
        return float(numeric.median())
    mode = series.astype("string").dropna().mode()
    return str(mode.iloc[0]) if not mode.empty else ""


def _display_value(value) -> str:
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return "Not available"
    if isinstance(value, (float, np.floating)):
        return f"{float(value):,.2f}"
    return str(value)


def _json_value(value):
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return None
    if isinstance(value, (np.integer,)):
        return int(value)
    if isinstance(value, (np.floating, float)):
        return float(value)
    return str(value)


# ── Payment risk ──────────────────────────────────────────────────────
def payment_risk_drivers(aligned: pd.DataFrame, model, features: list[str], probabilities: np.ndarray,
                         top_k: int = 3, min_impact: float = 0.0005) -> tuple[list[list[dict]], list[dict]]:
    """Local drivers by baseline substitution, plus their portfolio-level average.

    For each feature the value is replaced by the column's typical value and the
    change in predicted probability is measured. A positive impact means the
    record's actual value raises its risk compared with a typical invoice.
    """
    base = aligned.loc[:, features].copy()
    n = len(base)
    impacts: dict[str, np.ndarray] = {}
    for name in features:
        changed = base.copy()
        changed[name] = _baseline_value(base[name])
        try:
            impacts[name] = probabilities - model.predict_proba(changed)[:, 1]
        except Exception:
            impacts[name] = np.zeros(n)
    per_row: list[list[dict]] = []
    for pos in range(n):
        ranked = sorted(features, key=lambda f: abs(float(impacts[f][pos])), reverse=True)
        drivers = []
        for name in ranked[:top_k]:
            impact = float(impacts[name][pos])
            if abs(impact) < min_impact:
                continue
            drivers.append({
                "feature": name,
                "label": readable_name(name),
                "value": _json_value(base[name].iloc[pos]),
                "impact": round(impact, 4),
                "direction": "increases risk" if impact > 0 else "reduces risk",
            })
        per_row.append(drivers)
    portfolio = sorted(
        ({"feature": f, "label": readable_name(f), "mean_abs_impact": round(float(np.mean(np.abs(v))), 5),
          "share_increasing": round(float(np.mean(v > 0)), 3)} for f, v in impacts.items()),
        key=lambda d: d["mean_abs_impact"], reverse=True,
    )
    return per_row, portfolio


def drivers_text(drivers: list[dict]) -> str:
    if not drivers:
        return "No strong individual driver; the score comes from several weak combined factors."
    lines = []
    for number, d in enumerate(drivers, 1):
        pct = abs(d["impact"]) * 100
        size = "less than 0.1 pts" if pct < 0.1 else f"{pct:.1f} pts"
        sign = "+" if d["impact"] > 0 else "-"
        lines.append(f"{number}. {d['label']}: {_display_value(d['value'])} ({sign}{size})")
    return "\n".join(lines)


def recommended_action(tier: str, drivers: list[dict]) -> str:
    """Per-invoice mitigation step from the risk tier and its leading driver."""
    lead = next((d for d in drivers if d["direction"] == "increases risk"), None)
    reason = f" Main driver: {lead['label'].lower()}." if lead else ""
    if tier == "HIGH":
        return ("Contact the customer before the due date, confirm the payment schedule, and consider requesting a "
                "deposit or shorter terms for new orders." + reason)
    if tier == "MEDIUM":
        return "Send a reminder ahead of the due date and monitor this invoice weekly." + reason
    return "Standard collection process; no additional action needed."


def score_payment_risk(raw: pd.DataFrame, model, meta: dict, high: float = 0.65, medium: float = 0.35):
    """Return (results, validation_report, summary, portfolio_drivers, history_stats)."""
    model_features = list(meta.get("features") or [])
    history_stats = None
    raw = add_invoice_timing(raw)  # derived from the invoice's own dates, before any history handling
    uses_history = any(f in HISTORY_FEATURES for f in model_features)
    if "record_type" in raw.columns or uses_history:
        raw, history_stats = prepare_history_assessment(raw, model_features)
    aligned, report = validate_for_model(raw, model, meta)
    report_dict = report_to_dict(report)
    if not report.valid:
        return None, report_dict, None, [], history_stats
    features = model_features or list(aligned.columns)
    probabilities = model.predict_proba(aligned.loc[:, features])[:, 1]
    tiers = np.where(probabilities >= high, "HIGH", np.where(probabilities >= medium, "MEDIUM", "LOW"))
    per_row, portfolio = payment_risk_drivers(aligned, model, features, probabilities)

    result = aligned.copy()
    id_col = next((c for c in ("client_id", "cust_number", "customer_id") if c in raw.columns), None)
    ids = raw[id_col].astype(str).to_numpy() if id_col else [f"record_{i + 1}" for i in range(len(aligned))]
    result.insert(0, "client_id", ids)
    for extra in ("invoice_id", "doc_id", "name_customer", "due_in_date"):
        if extra in raw.columns and extra not in result.columns:
            result[extra] = raw[extra].to_numpy()
    result["risk_score"] = np.round(probabilities, 4)
    result["risk_tier"] = tiers
    result["key_risk_factors"] = [drivers_text(d) for d in per_row]
    result["recommended_action"] = [recommended_action(t, d) for t, d in zip(tiers, per_row)]
    result["_drivers"] = per_row
    lead = ["client_id", "risk_tier", "risk_score", "recommended_action", "key_risk_factors"]
    lead += [c for c in ("invoice_id", "doc_id", "name_customer", "due_in_date") if c in result.columns]
    result = result[lead + [c for c in result.columns if c not in lead]]

    amount_col = next((c for c in ("total_open_amount", "amount", "invoice_amount") if c in result.columns), None)
    summary: dict[str, Any] = {
        "total_records": int(len(result)),
        "average_risk": float(probabilities.mean()),
        "high_risk": int((tiers == "HIGH").sum()),
        "medium_risk": int((tiers == "MEDIUM").sum()),
        "low_risk": int((tiers == "LOW").sum()),
        "thresholds": {"high": high, "medium": medium},
    }
    if amount_col:
        amounts = pd.to_numeric(result[amount_col], errors="coerce").fillna(0)
        summary["amount_column"] = amount_col
        summary["total_amount"] = float(amounts.sum())
        summary["amount_at_high_risk"] = float(amounts[tiers == "HIGH"].sum())
        summary["expected_late_amount"] = float((amounts * probabilities).sum())
    summary["top_drivers"] = portfolio[:5]
    if history_stats:
        summary["history"] = history_stats
    return result, report_dict, summary, portfolio, history_stats


# ── Forecast ──────────────────────────────────────────────────────────
PERIOD_WORD = {"D": ("day", "days"), "W": ("week", "weeks"), "M": ("month", "months")}


def forecast_feature_label(name: str, spec: ForecastSpec) -> str:
    target = financial_mode(spec.target).lower()
    one, many = PERIOD_WORD[spec.freq]
    if name.startswith("lag_"):
        k = int(name.split("_")[1])
        return f"{target.capitalize()} {k} {one if k == 1 else many} earlier"
    if name.startswith("rolling_mean_"):
        w = int(name.rsplit("_", 1)[1])
        return f"Average {target} over the previous {w} {many}"
    return {"dow": "Day of week", "day_of_month": "Day of month", "week_of_year": "Week of year",
            "is_month_end": "Month end", "quarter": "Quarter"}.get(name, readable_name(name))


def forecast_drivers(model, panel, rows: pd.DataFrame, spec: ForecastSpec, sample: int = 3000) -> list[dict]:
    """Global sensitivity: average change in the forecast when one input is set to its typical value."""
    if rows.empty:
        return []
    rows = rows.sample(min(sample, len(rows)), random_state=42)
    data = panel.features(rows)
    base = model.predict(data)
    scale = max(float(np.mean(np.abs(base))), 1e-9)
    out = []
    for name in spec.features:
        changed = data.copy()
        changed[name] = _baseline_value(data[name])
        try:
            delta = np.abs(base - model.predict(changed))
        except Exception:
            continue
        out.append({"feature": name, "label": forecast_feature_label(name, spec),
                    "mean_abs_change": round(float(delta.mean()), 4), "relative_change": round(float(delta.mean() / scale), 4)})
    return sorted(out, key=lambda d: d["mean_abs_change"], reverse=True)


def _alert(severity, kind, period, reason, action, series=""):
    return {"severity": severity, "type": kind, "series": series, "period": period, "reason": reason,
            "recommended_action": action, "status": "OPEN"}


def forecast_alerts_v2(spec: ForecastSpec, observed: pd.DataFrame, future: pd.DataFrame, horizon: int,
                       summary: dict, expected_wape: float | None) -> list[dict]:
    mode = financial_mode(spec.target)
    one, many = PERIOD_WORD[spec.freq]
    alerts = []
    change = summary.get("projected_change_pct")
    if change is not None and change <= -0.10:
        alerts.append(_alert("HIGH" if change <= -0.20 else "MEDIUM", "Projected decline",
                             f"next {horizon} {many}", f"Total {mode.lower()} is projected {change:.1%} below the last {horizon} {many}.",
                             "Review pricing, promotions and pipeline; prepare a mitigation plan with the accountable manager."))
    yoy = summary.get("yoy_change_pct")
    if yoy is not None and yoy <= -0.10:
        alerts.append(_alert("MEDIUM", "Below last year", f"next {horizon} {many}",
                             f"Projected {mode.lower()} is {yoy:.1%} versus the same period last year.",
                             "Compare with last year's drivers (promotions, openings, competition) and adjust targets."))
    for item in summary.get("series_outlook", []):
        if item.get("change_pct") is not None and item["change_pct"] <= -0.15:
            alerts.append(_alert("MEDIUM", "Series decline", f"next {horizon} {many}",
                                 f"{item['series']}: projected {item['change_pct']:.1%} versus its last {horizon} {many}.",
                                 "Check local events, closures or competition for this unit.", item["series"]))
    if "net" in spec.target.lower() and len(future) and (future.groupby("_date")["_pred"].sum() < 0).any():
        worst = future.groupby("_date")["_pred"].sum().idxmin()
        alerts.append(_alert("CRITICAL", "Negative net cashflow", str(worst.date()),
                             "At least one projected period has negative net cashflow.",
                             "Review collection timing and deferrable outflows with the finance manager."))
    recent_cut = observed["_t"].max() - 3 * spec.season
    recent = observed[(observed["_t"] > recent_cut) & observed["is_anomaly"]]
    for sid, group in recent.groupby("_sid"):
        worst = group.loc[group["deviation_sd"].abs().idxmax()]
        pct = (worst["_y"] - worst["_fit"]) / worst["_fit"] if worst["_fit"] else None
        severe = group["deviation_sd"].abs().max() >= 6 and pct is not None and np.isfinite(pct) and abs(pct) >= 0.4
        detail = f" (largest on {worst['_date'].date()}: {pct:+.0%} vs expected)" if pct is not None and np.isfinite(pct) else ""
        alerts.append(_alert("HIGH" if severe else "MEDIUM", "Abnormal pattern",
                             f"last {3 * spec.season} {many}", f"{sid}: {len(group)} abnormal {one if len(group) == 1 else many}{detail}.",
                             "Check the source data, one-off events, closures or emerging trends.", sid))
    if expected_wape is not None and expected_wape > 0.35:
        alerts.append(_alert("INFO", "Low forecast confidence", "model", f"Expected error of this model is {expected_wape:.0%} (WAPE).",
                             "Use the projection as a rough guide only; retrain with more history or drivers."))
    order = {"CRITICAL": 0, "HIGH": 1, "MEDIUM": 2, "INFO": 3}
    return sorted(alerts, key=lambda a: order.get(a["severity"], 9))


def run_forecast(raw: pd.DataFrame, model, meta: dict, horizon: int = 30):
    """Return (results, validation_report, summary, alerts, drivers)."""
    spec = ForecastSpec.from_dict(meta.get("forecast_spec") or {})
    if not spec.target:
        raise ValueError("The active forecast model predates the current engine. Retrain and activate a new model.")
    report = validate_input(raw, spec)
    if not report["valid"]:
        return None, report, None, [], []
    out = engine_forecast(raw, model, spec, horizon)
    panel, observed, future = out["panel"], out["observed"], out["future"]
    observed["residual"] = observed["_y"] - observed["_fit"]
    spread = observed.groupby("_sid")["residual"].transform(lambda r: 1.4826 * (r - r.median()).abs().median())
    spread = spread.where(spread > 0, observed.groupby("_sid")["residual"].transform("std")).replace(0, np.nan)
    observed["deviation_sd"] = (observed["residual"] / spread).round(2).fillna(0)
    observed["is_anomaly"] = observed["deviation_sd"].abs() > 4

    def frame(rows: pd.DataFrame, future_rows: bool) -> pd.DataFrame:
        cols = {"date": rows["_date"]}
        for c in spec.series_cols:
            cols[c] = rows[c] if c in rows else rows["_sid"]
        cols[spec.target] = rows["_y"]
        cols["forecast_value"] = rows["_pred"] if future_rows else rows["_fit"]
        cols["forecast_lower"] = rows["_lower"] if future_rows else np.nan
        cols["forecast_upper"] = rows["_upper"] if future_rows else np.nan
        cols["residual"] = np.nan if future_rows else rows["residual"]
        cols["deviation_sd"] = np.nan if future_rows else rows["deviation_sd"]
        cols["is_anomaly"] = False if future_rows else rows["is_anomaly"]
        cols["is_future"] = future_rows
        cols["horizon_step"] = rows["_step"] if future_rows else np.nan
        cols["inputs_assumed"] = rows["_synthetic"].fillna(False).astype(bool) if future_rows else False
        for c in spec.exog:
            if c in rows:
                cols[c] = rows[c]
        return pd.DataFrame(cols)

    result = pd.concat([frame(observed, False), frame(future, True)], ignore_index=True)
    result["forecast_mode"] = financial_mode(spec.target)

    one, many = PERIOD_WORD[spec.freq]
    steps = len(future["_t"].unique()) if len(future) else 0
    last_t = int(observed["_t"].max())
    recent = observed[observed["_t"] > last_t - steps] if steps else observed.iloc[0:0]
    recent_total = float(recent["_y"].sum()) if len(recent) else 0.0
    projected_total = float(future["_pred"].sum()) if len(future) else 0.0
    tail = observed[observed["_t"] > last_t - 3 * spec.season]
    fit = regression(tail["_y"], tail["_fit"]) if len(tail) else {}
    summary: dict[str, Any] = {
        "target": spec.target, "forecast_mode": financial_mode(spec.target), "frequency": FREQUENCIES[spec.freq]["label"],
        "period_word": many, "series_columns": list(spec.series_cols), "horizon_days": int(steps), "horizon_periods": int(steps), "series": len(panel.sids),
        "history_start": str(observed["_date"].min().date()), "history_end": str(observed["_date"].max().date()),
        "forecast_start": str(future["_date"].min().date()) if len(future) else None,
        "forecast_end": str(future["_date"].max().date()) if len(future) else None,
        "projected_total": projected_total, "projected_daily_mean": projected_total / steps if steps else None,
        # Totals use the interval calibrated on horizon totals, not the sum of per-period bounds.
        "projected_lower": projected_total * (1 + (spec.interval.get("total") or [-0.2, 0.2])[0]) if len(future) else None,
        "projected_upper": projected_total * (1 + (spec.interval.get("total") or [-0.2, 0.2])[1]) if len(future) else None,
        "recent_total": recent_total, "recent_daily_mean": recent_total / steps if steps else None,
        "projected_change_pct": (projected_total - recent_total) / recent_total if recent_total else None,
        "WAPE": fit.get("WAPE"), "MAE": fit.get("MAE"),
        "expected_wape": (meta.get("validation_metrics") or {}).get("WAPE"),
        "planned_inputs": int((~future["_synthetic"].fillna(False).astype(bool)).sum()) if len(future) else 0,
        "assumed_inputs": int(future["_synthetic"].fillna(False).astype(bool).sum()) if len(future) else 0,
        "anomalies": int(observed.loc[observed["_t"] > last_t - 3 * spec.season, "is_anomaly"].sum()),
        "stockout_risks": 0, "interval_level": (spec.interval or {}).get("level", 0.9),
    }
    season_back = {"D": 364, "W": 52, "M": 12}[spec.freq]
    if len(future):
        back_t = (future["_t"] - season_back).to_numpy()
        ok = back_t >= 0
        last_year = panel.Y[future["_s"].to_numpy()[ok], back_t[ok]] if ok.any() else np.array([])
        if len(last_year) == len(future) and np.isfinite(last_year).all() and last_year.sum() > 0:
            summary["same_period_last_year"] = float(last_year.sum())
            summary["yoy_change_pct"] = projected_total / float(last_year.sum()) - 1
    outlook = []
    if len(future):
        proj = future.groupby("_sid")["_pred"].sum()
        rec = recent.groupby("_sid")["_y"].sum()
        for sid in proj.index:
            base = float(rec.get(sid, 0) or 0)
            outlook.append({"series": sid, "projected": float(proj[sid]), "recent": base,
                            "change_pct": (float(proj[sid]) - base) / base if base else None})
        outlook.sort(key=lambda r: (r["change_pct"] is None, r["change_pct"] if r["change_pct"] is not None else 0))
    summary["series_outlook"] = outlook
    alerts = forecast_alerts_v2(spec, observed, future, steps, summary, summary["expected_wape"])
    drivers = forecast_drivers(model, panel, observed[observed["_t"] > last_t - 8 * spec.season], spec)
    summary["alerts"] = len(alerts)
    summary["top_drivers"] = drivers[:6]
    summary["future_periods"] = int(len(future))
    return result, report, summary, alerts, drivers


def suggest_search_field(df: pd.DataFrame) -> str | None:
    """Pick the column most useful for free-text search (an identifier or name)."""
    if df is None or df.empty:
        return None
    best, best_score = None, -1
    for col in df.columns:
        if str(col).startswith("_"):
            continue
        name = str(col).lower()
        score = 100 if any(k in name for k in ("client_id", "customer_id", "customer", "client")) else \
            80 if "id" in name else 70 if "name" in name else 0
        try:
            if df[col].dtype == object:
                score += 20
        except Exception:
            pass
        if score > best_score:
            best, best_score = col, score
    return best
