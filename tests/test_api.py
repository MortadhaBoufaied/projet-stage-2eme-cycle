"""End-to-end tests of the FastAPI backend: auth, training, registry, agents, tenancy, exports."""
from __future__ import annotations

import io
import os
import time
from pathlib import Path

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from src.api.main import app
from src.api.security import auth_limiter, upload_limiter

ROOT = Path(__file__).resolve().parents[1]
ADMIN = {"email": os.environ["ADMIN_EMAIL"], "password": os.environ["ADMIN_PASSWORD"]}


def csrf(client):
    return {"X-CSRF-Token": client.cookies.get("fin_csrf")}


def login(client, creds):
    r = client.post("/api/auth/login", json=creds)
    assert r.status_code == 200, r.text
    return csrf(client)


def wait(client, job_id, timeout=240):
    end = time.time() + timeout
    while time.time() < end:
        job = client.get(f"/api/training/jobs/{job_id}").json()
        if job["status"] not in ("queued", "running"):
            return job
        time.sleep(0.5)
    raise AssertionError("training did not finish")


@pytest.fixture(autouse=True)
def _reset_limits():
    auth_limiter.reset(); upload_limiter.reset()
    yield


@pytest.fixture(scope="module")
def admin():
    with TestClient(app) as client:
        login(client, ADMIN)
        yield client


@pytest.fixture(scope="module")
def payment_csv():
    frame = pd.read_csv(ROOT / "data" / "training" / "payment_risk_train.csv").tail(8000)
    return frame.to_csv(index=False).encode()


REVENUE_STORES = None


@pytest.fixture(scope="module")
def forecast_csv():
    frame = pd.read_csv(ROOT / "data" / "training" / "revenue_forecast_train.csv")
    stores = sorted(frame["store_id"].unique())[:8]
    return frame[frame["store_id"].isin(stores)].to_csv(index=False).encode()


@pytest.fixture(scope="module")
def company_revenue_csv():
    frame = pd.read_csv(ROOT / "data" / "demo" / "revenue_company_history.csv")
    stores = sorted(frame["store_id"].unique())[:3]
    return frame[frame["store_id"].isin(stores)].to_csv(index=False).encode()


@pytest.fixture(scope="module")
def company_invoices_csv():
    frame = pd.read_csv(ROOT / "data" / "demo" / "payment_risk_company_invoices.csv", dtype={"cust_number": str})
    customers = sorted(frame["cust_number"].unique())[:6]
    return frame[frame["cust_number"].isin(customers)].to_csv(index=False).encode()


@pytest.fixture(scope="module")
def trained(admin, payment_csv, forecast_csv):
    """Train, save and activate one model per agent."""
    headers = csrf(admin)
    versions = {}
    for task, data, algos, target in (("payment_risk", payment_csv, ["Logistic Regression", "Hist Gradient Boosting"], None),
                                      ("forecast", forecast_csv, ["Ridge", "Hist Gradient Boosting"], "revenue")):
        up = admin.post("/api/training/uploads", data={"task": task}, files={"file": (f"{task}.csv", data, "text/csv")}, headers=headers)
        assert up.status_code == 201, up.text
        schema = up.json()["schema"]
        assert schema["suggested_target"] == (target or schema["suggested_target"])
        target = target or schema["suggested_target"]
        features = [f for f in schema["suggested_features"] if f != target]
        body = {"upload_id": up.json()["id"], "target": target, "features": features, "algorithms": algos}
        if task == "forecast":
            assert schema["date_column"] == "date" and schema["series_columns"] == ["store_id"]
            body.update(date_column="date", series_columns=["store_id"])
        r = admin.post("/api/training/jobs", json=body, headers=headers)
        assert r.status_code == 202, r.text
        job = wait(admin, r.json()["id"])
        assert job["status"] == "succeeded", job["message"]
        assert len(job["result"]["runs"]) == 2
        saved = admin.post(f"/api/training/jobs/{job['id']}/save", json={"run_index": job["result"]["recommended_index"], "activate": True}, headers=headers)
        assert saved.status_code == 201, saved.text
        assert saved.json()["status"] == "active"
        versions[task] = saved.json()
    return versions


@pytest.fixture(scope="module")
def company(trained):
    with TestClient(app) as client:
        r = client.post("/api/auth/signup", json={"company": "Acme SARL", "name": "Sara", "email": "sara@acme.test", "password": "GoodPassw0rd"})
        assert r.status_code == 201, r.text
        yield client


# ── Auth & security ──
def test_health():
    with TestClient(app) as client:
        assert client.get("/healthz").json() == {"status": "ok"}


def test_login_rejects_bad_password_and_locks():
    with TestClient(app) as client:
        client.post("/api/auth/signup", json={"company": "Lock Co", "name": "L", "email": "lock@co.test", "password": "GoodPassw0rd"})
        client.cookies.clear()
        for _ in range(5):
            assert client.post("/api/auth/login", json={"email": "lock@co.test", "password": "wrong-password"}).status_code == 401
        assert client.post("/api/auth/login", json={"email": "lock@co.test", "password": "GoodPassw0rd"}).status_code == 423


def test_unknown_user_gets_generic_error():
    with TestClient(app) as client:
        r = client.post("/api/auth/login", json={"email": "nobody@x.test", "password": "whatever1A"})
        assert r.status_code == 401 and r.json()["detail"] == "Invalid email or password."


def test_weak_password_rejected():
    with TestClient(app) as client:
        r = client.post("/api/auth/signup", json={"company": "Weak", "name": "W", "email": "weak@co.test", "password": "aaaaaaaaaa"})
        assert r.status_code == 422


def test_cookie_writes_require_csrf(admin):
    assert admin.post("/api/training/jobs", json={}).status_code == 403


def test_bearer_token_works_without_csrf():
    with TestClient(app) as client:
        token = client.post("/api/auth/login", json=ADMIN).json()["access_token"]
    with TestClient(app) as fresh:
        r = fresh.get("/api/admin/overview", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 200


def test_logout_revokes_token():
    with TestClient(app) as client:
        token = client.post("/api/auth/login", json=ADMIN).json()["access_token"]
        client.post("/api/auth/logout", headers=csrf(client))
    with TestClient(app) as fresh:
        assert fresh.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_security_headers():
    with TestClient(app) as client:
        r = client.get("/login")
        assert "default-src 'self'" in r.headers["content-security-policy"]
        assert r.headers["x-frame-options"] == "DENY"


def test_legacy_password_hash_still_verifies():
    import hashlib
    from src.api.security import needs_rehash, verify_password
    salt = "ab" * 16
    legacy = salt + ":" + hashlib.pbkdf2_hmac("sha256", b"OldPassw0rd", bytes.fromhex(salt), 250000).hex()
    assert verify_password("OldPassw0rd", legacy) and not verify_password("nope", legacy) and needs_rehash(legacy)


def test_unsupported_upload_type(admin):
    r = admin.post("/api/training/uploads", data={"task": "payment_risk"}, files={"file": ("x.txt", b"a,b\n1,2", "text/plain")}, headers=csrf(admin))
    assert r.status_code == 415


# ── Registry ──
def test_registry_lifecycle(admin, trained):
    versions = admin.get("/api/models", params={"task": "payment_risk"}).json()
    active = [v for v in versions if v["status"] == "active"]
    assert len(active) == 1
    detail = admin.get(f"/api/models/{active[0]['id']}").json()
    assert detail["contract"]["prediction_columns"] and len(detail["sha256"]) == 64
    assert admin.delete(f"/api/models/{active[0]['id']}", headers=csrf(admin)).status_code == 409
    assert admin.get("/api/models", params={"task": "loan"}).status_code == 404


def test_tampered_model_is_refused(admin, trained):
    from src.api.registry import model_cache
    from src.api.db import SessionLocal
    from src.api.models import ModelVersion
    with SessionLocal() as db:
        version = db.get(ModelVersion, trained["forecast"]["id"])
        path = Path(version.model_path)
    original = path.read_bytes()
    try:
        path.write_bytes(original + b"tamper")
        model_cache.clear()
        with SessionLocal() as db:
            with pytest.raises(RuntimeError, match="Integrity check failed"):
                model_cache.get(db.get(ModelVersion, trained["forecast"]["id"]))
    finally:
        path.write_bytes(original)
        model_cache.clear()


# ── Agents and analyses ──
def test_company_cannot_reach_admin_api(company):
    assert company.get("/api/admin/overview").status_code == 403
    assert company.get("/api/models").status_code == 403
    assert company.get("/api/training/jobs").status_code == 403


def test_payment_risk_analysis(company, company_invoices_csv):
    model = company.get("/api/agents/payment_risk/model").json()
    assert model["available"] and "record_type" in model["history_editor_columns"]
    template = company.get("/api/agents/payment_risk/template")
    assert template.status_code == 200 and b"record_type" in template.content
    r = company.post("/api/agents/payment_risk/run", files={"file": ("invoices.csv", company_invoices_csv, "text/csv")}, headers=csrf(company))
    assert r.status_code == 201, r.text
    analysis = r.json()
    summary = analysis["summary"]
    assert summary["total_records"] == summary["high_risk"] + summary["medium_risk"] + summary["low_risk"] > 0
    assert summary["history"]["history_used"]
    assert analysis["advice"]["headline"] and analysis["advice"]["recommendations"]
    assert summary["top_drivers"]
    rows = company.get(f"/api/analyses/{analysis['id']}/rows", params={"limit": 5, "sort": "risk_score"}).json()
    assert rows["columns"][:5] == ["client_id", "risk_tier", "risk_score", "recommended_action", "key_risk_factors"]
    scores = [r[rows["columns"].index("risk_score")] for r in rows["rows"]]
    assert scores == sorted(scores, reverse=True)
    assert "_drivers" not in rows["columns"] and len(rows["drivers"]) == len(rows["rows"])
    high = company.get(f"/api/analyses/{analysis['id']}/rows", params={"tier": ["HIGH"], "limit": 500}).json()
    assert high["total"] == summary["high_risk"]
    csv = company.get(f"/api/analyses/{analysis['id']}/export", params={"format": "csv", "tier": ["HIGH"]})
    assert len(pd.read_csv(io.BytesIO(csv.content))) == summary["high_risk"]
    xlsx = company.get(f"/api/analyses/{analysis['id']}/export", params={"format": "xlsx"})
    assert set(pd.read_excel(io.BytesIO(xlsx.content), sheet_name=None)) >= {"Results", "Summary", "Recommendations"}


def test_payment_risk_history_table(company):
    model = company.get("/api/agents/payment_risk/model").json()
    columns = model["history_editor_columns"]
    demo = pd.read_csv(ROOT / "data" / "demo" / "payment_risk_company_invoices.csv", dtype={"cust_number": str})
    customer = demo["cust_number"].iloc[0]
    rows_frame = pd.concat([demo[(demo.cust_number == customer) & (demo.record_type == "History")].tail(4),
                            demo[(demo.cust_number == customer) & (demo.record_type == "Current")].head(1)])
    rows = [{c: (None if pd.isna(v) else (v.item() if hasattr(v, "item") else v)) for c, v in rec.items() if c in columns}
            for rec in rows_frame.to_dict(orient="records")]
    r = company.post("/api/agents/payment_risk/history", json={"rows": rows}, headers=csrf(company))
    assert r.status_code == 201, r.text
    assert r.json()["summary"]["total_records"] == 1


def test_payment_risk_wrong_file_reports_missing_columns(company):
    bad = pd.DataFrame({"foo": range(5), "client_id": range(5)}).to_csv(index=False).encode()
    r = company.post("/api/agents/payment_risk/run", files={"file": ("bad.csv", bad, "text/csv")}, headers=csrf(company))
    assert r.status_code == 422


def test_forecast_analysis(company, company_revenue_csv):
    info = company.get("/api/agents/forecast/model").json()
    assert info["forecast"]["frequency"] == "daily" and info["forecast"]["target"] == "revenue"
    template = company.get("/api/agents/forecast/template").content.decode("utf-8-sig").splitlines()[0]
    assert template.split(",")[:3] == ["date", "store_id", "revenue"]
    r = company.post("/api/agents/forecast/run", files={"file": ("history.csv", company_revenue_csv, "text/csv")},
                     data={"horizon": "10"}, headers=csrf(company))
    assert r.status_code == 201, r.text
    analysis = r.json()
    summary = analysis["summary"]
    assert summary["future_periods"] == 10 * 3 and summary["planned_inputs"] == 30 and summary["assumed_inputs"] == 0
    assert summary["projected_lower"] < summary["projected_total"] < summary["projected_upper"]
    assert summary["yoy_change_pct"] is not None and len(summary["series_outlook"]) == 3
    assert analysis["advice"]["headline"]
    detail = company.get(f"/api/analyses/{analysis['id']}").json()
    assert detail["series_column"] == "store_id"
    assert any("forecast" in p for p in detail["series"]["points"])
    future = company.get(f"/api/analyses/{analysis['id']}/rows", params={"period": "future", "limit": 500}).json()
    assert future["total"] == 30
    one = company.get(f"/api/analyses/{analysis['id']}/rows", params={"store": [detail["facets"]["store_id"][0]],
                                                                       "series_col": "store_id", "period": "future"}).json()
    assert one["total"] == 10


def test_forecast_rejects_wrong_frequency(company):
    frame = pd.read_csv(ROOT / "data" / "demo" / "revenue_company_history.csv")
    frame = frame[pd.to_datetime(frame["date"]).dt.dayofweek == 0]  # weekly rows for a daily model
    r = company.post("/api/agents/forecast/run", files={"file": ("weekly.csv", frame.to_csv(index=False).encode(), "text/csv")},
                     headers=csrf(company))
    assert r.status_code == 422


def test_tenant_isolation(company):
    analyses = company.get("/api/analyses").json()["items"]
    assert analyses
    with TestClient(app) as other:
        other.post("/api/auth/signup", json={"company": "Rival", "name": "R", "email": "r@rival.test", "password": "GoodPassw0rd"})
        assert other.get("/api/analyses").json()["total"] == 0
        assert other.get(f"/api/analyses/{analyses[0]['id']}").status_code == 404
        assert other.delete(f"/api/analyses/{analyses[0]['id']}", headers=csrf(other)).status_code == 404


def test_admin_sees_all_and_can_suspend(admin, company):
    assert admin.get("/api/analyses").json()["total"] >= 1
    companies = admin.get("/api/admin/companies").json()
    acme = next(c for c in companies if c["name"] == "Acme SARL")
    assert admin.patch(f"/api/admin/companies/{acme['id']}", json={"status": "suspended"}, headers=csrf(admin)).status_code == 200
    assert company.get("/api/auth/me").status_code == 401
    admin.patch(f"/api/admin/companies/{acme['id']}", json={"status": "active"}, headers=csrf(admin))
    assert company.get("/api/auth/me").status_code == 200
    assert any(e["action"] == "analysis.payment_risk" for e in admin.get("/api/admin/audit").json())


def test_export_neutralises_formulas():
    from src.api.analyses import neutralise_formulas
    out = neutralise_formulas(pd.DataFrame({"name": ["=HYPERLINK(1)", "ok", "+cmd"], "n": [-1, 2, 3]}))
    assert out["name"].tolist() == ["'=HYPERLINK(1)", "ok", "'+cmd"] and out["n"].tolist() == [-1, 2, 3]


def test_pages_render_for_roles(company, admin):
    for path in ("/app", "/app/payment-risk", "/app/forecast", "/app/history", "/account"):
        assert company.get(path).status_code == 200
    assert company.get("/admin", follow_redirects=False).status_code == 303
    for path in ("/admin", "/admin/training", "/admin/models", "/admin/companies", "/admin/audit", "/admin/analyses"):
        assert admin.get(path).status_code == 200
    with TestClient(app) as anon:
        assert anon.get("/app", follow_redirects=False).headers["location"].startswith("/login")
