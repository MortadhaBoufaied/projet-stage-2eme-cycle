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
from src.services.customer_history import HISTORY_FEATURES
from src.services.financial_forecast_runtime import financial_mode, forecast_alerts, future_projection
from src.services.metrics import regression
from src.services.model_contract import validate_for_model
from src.services.modeling import forecast_features
from src.services.validation import validate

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
def forecast_drivers(model, frame: pd.DataFrame, features: list[str], sample: int = 2000) -> list[dict]:
    """Global sensitivity: average change in forecast when one input is set to its typical value."""
    data = frame.loc[:, features].dropna(how="all")
    if len(data) > sample:
        data = data.sample(sample, random_state=42)
    if data.empty:
        return []
    base = model.predict(data)
    scale = max(float(np.mean(np.abs(base))), 1e-9)
    out = []
    for name in features:
        changed = data.copy()
        changed[name] = _baseline_value(data[name])
        try:
            delta = np.abs(base - model.predict(changed))
        except Exception:
            continue
        out.append({"feature": name, "label": readable_name(name), "mean_abs_change": round(float(delta.mean()), 4),
                    "relative_change": round(float(delta.mean() / scale), 4)})
    return sorted(out, key=lambda d: d["mean_abs_change"], reverse=True)


def run_forecast(raw: pd.DataFrame, model, meta: dict, horizon: int = 30):
    """Return (results, validation_report, summary, alerts, drivers)."""
    data, report = validate(raw, "forecast", False)
    report_dict = report_to_dict(report)
    if not report.valid:
        return None, report_dict, None, [], []
    features = list(meta.get("features") or [])
    if not features:
        raise ValueError("The active forecast model has no saved feature contract. Retrain and activate it.")
    featured = forecast_features(data)
    missing = [f for f in features if f not in featured.columns]
    if missing:
        report_dict["valid"] = False
        report_dict.setdefault("issues", []).append({"level": "error", "code": "missing_model_features", "column": "",
                                                     "message": "Missing model input(s): " + ", ".join(missing),
                                                     "count": len(missing)})
        return None, report_dict, None, [], []
    target = str(meta.get("target") or "units_sold")
    actual_col = target if target in featured.columns else "units_sold"
    prediction = np.clip(model.predict(featured[features]), 0, None)
    result = featured.copy()
    result["forecast_value"] = prediction
    result["is_future"] = False
    result["forecast_mode"] = financial_mode(target)
    result["residual"] = pd.to_numeric(result[actual_col], errors="coerce") - prediction
    sd = max(float(result["residual"].std() or 0), 1e-9)
    result["deviation_sd"] = (result["residual"] / sd).round(2)
    # 3 standard deviations: a 2-sigma rule flags about 5% of perfectly normal periods.
    result["is_anomaly"] = result["residual"].abs() > 3 * sd
    if "inventory_level" in result.columns:
        result["stockout_risk"] = pd.to_numeric(result["inventory_level"], errors="coerce") < 2 * prediction
    else:
        result["stockout_risk"] = False

    summary: dict[str, Any] = regression(pd.to_numeric(result[actual_col], errors="coerce").fillna(0), prediction)
    summary["anomalies"] = int(result["is_anomaly"].sum())
    summary["stockout_risks"] = int(result["stockout_risk"].sum())
    future = future_projection(featured, model, meta, horizon)
    summary["future_periods"] = int(len(future))
    summary["horizon_days"] = int(horizon)
    summary["forecast_mode"] = financial_mode(target)
    summary["target"] = target
    if len(future):
        totals = future.groupby("date")["forecast_value"].sum().sort_index()
        hist_totals = result.groupby("date")["forecast_value"].sum().sort_index()
        recent = float(hist_totals.tail(len(totals)).mean()) if len(hist_totals) else 0.0
        summary["projected_total"] = float(totals.sum())
        summary["projected_daily_mean"] = float(totals.mean())
        summary["recent_daily_mean"] = recent
        summary["projected_change_pct"] = float((totals.mean() - recent) / recent) if recent else None
    combined = pd.concat([result, future], ignore_index=True, sort=False)
    # Future rows have no observed value, so they are never anomalies; NaN must not read as True.
    for flag in ("is_anomaly", "stockout_risk", "is_future"):
        if flag in combined:
            combined[flag] = combined[flag].astype("boolean").fillna(False).astype(bool)
    alerts_frame = forecast_alerts(combined, target)
    alerts = alerts_frame.to_dict(orient="records")
    summary["alerts"] = len(alerts)
    drivers = forecast_drivers(model, featured, features)
    summary["top_drivers"] = drivers[:5]
    return combined, report_dict, summary, alerts, drivers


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
