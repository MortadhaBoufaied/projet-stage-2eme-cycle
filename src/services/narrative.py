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
    mode = summary.get("forecast_mode", "Demand")
    change = summary.get("projected_change_pct")
    wape = summary.get("WAPE")
    observations = []
    if change is not None:
        direction = "increase" if change > 0.02 else "decline" if change < -0.02 else "remain stable"
        verb = "remain stable" if direction == "remain stable" else f"{direction} by {_pct(abs(change))}"
        observations.append(
            f"{mode} is projected to {verb} over the next {summary.get('horizon_days', 0)} days compared with the "
            f"recent daily average.")
    if wape is not None:
        quality = "good" if wape <= 0.2 else "acceptable" if wape <= 0.35 else "weak"
        observations.append(f"Fit on the uploaded history is {quality} (WAPE {_pct(wape)}).")
    observations.append(f"{summary.get('anomalies', 0)} abnormal period(s) and {summary.get('stockout_risks', 0)} "
                        f"stock-exposure signal(s) were detected.")
    drivers = [d["label"] for d in summary.get("top_drivers", [])[:3]]
    if drivers:
        observations.append("The forecast is most sensitive to: " + ", ".join(drivers) + ".")
    actions = []
    critical = [a for a in alerts if a.get("severity") in {"CRITICAL", "HIGH"}]
    if change is not None and change < -0.1:
        actions.append("Prepare a mitigation plan for the projected decline: review pricing, promotions and pipeline.")
    if summary.get("stockout_risks"):
        actions.append("Review replenishment for items flagged with stock exposure.")
    if summary.get("anomalies"):
        actions.append("Investigate abnormal periods for data errors, one-off events or emerging trends.")
    if wape is not None and wape > 0.35:
        actions.append("Treat projections with caution; retrain with longer history or additional drivers.")
    if not actions:
        actions.append("No alert triggered; keep monitoring actuals against the forecast weekly.")
    headline = (f"{len(critical)} high-priority alert(s) need attention." if critical
                else f"{mode} outlook: no high-priority alerts.")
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
