"""Managerial summaries for agent results.

A deterministic writer always produces the summary from verified numbers. When
SLM_ENDPOINT is configured (an Ollama-compatible /api/generate endpoint), the
local model may rephrase it; its output is accepted only if it keeps the
required structure, and the numbers shown in the UI always come from the
deterministic evidence, never from the model.
"""
from __future__ import annotations

import json
import os
import urllib.request
from typing import Any

NOTICE = "Decision support only. A responsible employee should validate consequential actions."


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100:.1f}%"


def _money(value: float | None) -> str:
    return "n/a" if value is None else f"{value:,.0f}"


def payment_risk_narrative(summary: dict[str, Any]) -> dict[str, Any]:
    total = summary.get("total_records", 0) or 0
    high, medium = summary.get("high_risk", 0), summary.get("medium_risk", 0)
    share_high = high / total if total else 0
    drivers = [d["label"] for d in summary.get("top_drivers", [])[:3]]
    observations = [
        f"{high} of {total} invoices ({_pct(share_high)}) are high risk and {medium} are medium risk.",
        f"The average probability of late payment is {_pct(summary.get('average_risk'))}.",
    ]
    if "total_amount" in summary:
        observations.append(
            f"{_money(summary.get('amount_at_high_risk'))} of {_money(summary.get('total_amount'))} in open amount "
            f"sits on high-risk invoices; the probability-weighted amount expected to be late is "
            f"{_money(summary.get('expected_late_amount'))}.")
    if drivers:
        observations.append("Across the portfolio, scores are driven mainly by: " + ", ".join(drivers) + ".")
    actions = []
    if high:
        actions.append("Prioritise collection calls for high-risk invoices, starting with the largest amounts.")
        actions.append("Review credit terms (deposit, shorter terms or credit hold) for customers with repeated high-risk invoices.")
    if medium:
        actions.append("Schedule automated reminders for medium-risk invoices before their due dates.")
    if summary.get("history") and not summary["history"].get("model_uses_history"):
        actions.append("Retrain the payment-risk model with customer history so past behaviour influences scores.")
    if not actions:
        actions.append("No elevated risk detected; keep the standard collection process and re-assess next cycle.")
    level = "elevated" if share_high >= 0.2 else "moderate" if share_high >= 0.05 or medium else "low"
    return {
        "generator": "deterministic",
        "headline": f"Payment risk is {level}: {high} high-risk invoice(s) out of {total}.",
        "executive_summary": " ".join(observations[:2]),
        "observations": observations,
        "recommendations": actions,
        "human_review_notice": NOTICE,
    }


def forecast_narrative(summary: dict[str, Any], alerts: list[dict[str, Any]]) -> dict[str, Any]:
    mode = summary.get("forecast_mode", "Revenue")
    many = summary.get("period_word", "days")
    horizon = summary.get("horizon_periods") or summary.get("horizon_days", 0)
    change = summary.get("projected_change_pct")
    yoy = summary.get("yoy_change_pct")
    expected = summary.get("expected_wape")
    observations = []
    if summary.get("projected_total") is not None:
        band = ""
        if summary.get("projected_lower") is not None:
            band = (f" (likely range {_money(summary['projected_lower'])} – {_money(summary['projected_upper'])}, "
                    f"{int(summary.get('interval_level', 0.9) * 100)}% interval)")
        observations.append(f"Projected {mode.lower()} for the next {horizon} {many}: {_money(summary['projected_total'])}{band}.")
    if change is not None:
        direction = "up" if change > 0.02 else "down" if change < -0.02 else "flat"
        observations.append(f"That is {direction} {_pct(abs(change))} versus the last {horizon} {many}" +
                            (f", and {'+' if yoy >= 0 else '−'}{_pct(abs(yoy))} versus the same period last year." if yoy is not None else "."))
    outlook = [o for o in summary.get("series_outlook", []) if o.get("change_pct") is not None]
    if len(outlook) > 1:
        weakest, strongest = outlook[0], outlook[-1]
        observations.append(f"Weakest outlook: {weakest['series']} ({weakest['change_pct']:+.1%}); strongest: "
                            f"{strongest['series']} ({strongest['change_pct']:+.1%}).")
    if expected is not None:
        quality = "high" if expected <= 0.15 else "moderate" if expected <= 0.3 else "low"
        observations.append(f"Expected accuracy is {quality}: the model's error on held-out {summary.get('frequency', '')} "
                            f"periods was {_pct(expected)} (WAPE), measured over full multi-period horizons.")
    if summary.get("assumed_inputs"):
        observations.append(f"{summary['assumed_inputs']} future period(s) had no planned inputs (e.g. promotions, openings); "
                            "last season's pattern was assumed. Upload planned rows to sharpen the forecast.")
    drivers = [d["label"] for d in summary.get("top_drivers", [])[:3]]
    if drivers:
        observations.append("The forecast is most sensitive to: " + ", ".join(drivers) + ".")
    actions = []
    if change is not None and change <= -0.10:
        actions.append("Prepare a mitigation plan for the projected decline: review promotions, pricing and opening hours.")
    declining = [o["series"] for o in outlook if o["change_pct"] <= -0.15]
    if declining:
        actions.append("Investigate the units with the weakest outlook first: " + ", ".join(declining[:5]) + ".")
    if summary.get("anomalies"):
        actions.append(f"Review the {summary['anomalies']} recent abnormal period(s) for data errors or one-off events.")
    if change is not None and change > 0.10:
        actions.append("Plan staffing, stock and cash for the projected increase.")
    if expected is not None and expected > 0.3:
        actions.append("Treat projections with caution; retrain with longer history or more planned drivers.")
    if not actions:
        actions.append("No alert triggered; compare actuals with the forecast weekly and re-run when new data arrives.")
    critical = [a for a in alerts if a.get("severity") in {"CRITICAL", "HIGH"}]
    if critical:
        headline = f"{len(critical)} high-priority alert(s) on the {mode.lower()} outlook."
    elif change is not None:
        headline = f"{mode} outlook: {'+' if change >= 0 else '−'}{_pct(abs(change))} over the next {horizon} {many}."
    else:
        headline = f"{mode} outlook for the next {horizon} {many}."
    return {
        "generator": "deterministic",
        "headline": headline,
        "executive_summary": " ".join(observations[:2]),
        "observations": observations,
        "recommendations": actions,
        "human_review_notice": NOTICE,
    }


def _slm_rephrase(task: str, narrative: dict[str, Any], evidence: dict[str, Any]) -> dict[str, Any]:
    endpoint = os.getenv("SLM_ENDPOINT", "").strip()
    if not endpoint:
        return narrative
    prompt = {
        "instruction": ("Rewrite this financial decision-support summary in clear professional English for a finance "
                        "manager. Keep every number exactly as given, add no new facts, return JSON with keys "
                        "headline, executive_summary, observations (list), recommendations (list)."),
        "task": task, "draft": {k: narrative[k] for k in ("headline", "executive_summary", "observations", "recommendations")},
        "evidence": evidence,
    }
    body = {"model": os.getenv("SLM_MODEL", "qwen2.5:1.5b"), "stream": False, "format": "json",
            "prompt": json.dumps(prompt, default=str)}
    try:
        req = urllib.request.Request(endpoint, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
        raw = json.loads(urllib.request.urlopen(req, timeout=25).read())
        out = json.loads(raw.get("response", "{}"))
        if not (isinstance(out.get("observations"), list) and isinstance(out.get("recommendations"), list)
                and isinstance(out.get("headline"), str)):
            return narrative
        return {**narrative, **{k: out[k] for k in ("headline", "executive_summary", "observations", "recommendations") if k in out},
                "generator": "local SLM (rephrased from verified evidence)"}
    except Exception:
        return narrative


def narrate(task: str, summary: dict[str, Any], alerts: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    base = payment_risk_narrative(summary) if task == "payment_risk" else forecast_narrative(summary, alerts or [])
    return _slm_rephrase(task, base, summary)
