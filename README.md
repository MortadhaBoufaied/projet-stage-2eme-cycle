# Finance AI — AI Agents for Financial Decision Support in ERP Systems

Two AI agents that turn ERP financial data into early warnings and clear recommendations:

- **Payment Risk Assessment Agent**: estimates the probability that each invoice is paid late, sorts invoices into LOW / MEDIUM / HIGH tiers, shows the main drivers of each score, and proposes a mitigation step.
- **Cashflow / Revenue Forecast Agent**: projects future demand, revenue or cashflow with a confidence band, detects abnormal periods, and raises alerts for declines, stock exposure and negative net cashflow.

Every analysis ends with a managerial summary (observations plus recommended actions) built from verified numbers. A local small language model can rephrase it if you configure one. The system is the AI layer on top of an ERP, not an ERP.

The backend is a **FastAPI** REST API (`/api`, documented at `/api/docs`). The interface is a server-rendered HTML app served by the same process.

## Quick start

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    Linux/macOS: . .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # then change ADMIN_PASSWORD (and JWT_SECRET in production)
uvicorn src.api.main:app --reload
```

Open http://127.0.0.1:8000. On Windows, `RUN_PROJECT.bat` does all of this; on Linux/macOS use `./run.sh`.

With Docker:

```bash
cp .env.example .env
docker compose up --build
```

All runtime data lives in the `finance_storage` volume, so it survives rebuilds.

## Using it

**Administrator** (the account from `ADMIN_EMAIL` / `ADMIN_PASSWORD`):

1. **Training & evaluation**: choose an agent and upload historical data (CSV/XLSX, at least 100 rows).
2. Review the detected column roles: pick the target, tick the features, and optionally describe columns (the descriptions are saved with the model).
3. Pick algorithms and start training. It runs in the background with a live progress bar.
4. Compare the models on the validation split, check the untouched test split, then save and activate.
5. **Model registry**: activate, archive or delete versions and inspect each one's input contract. **Companies**, **All analyses** and **Audit log** give you oversight.

`data/training/payments_risk_train.csv` is a ready-made payment-risk training set.

**Company users** create a workspace from the sign-up page, then:

1. Open an agent and download the empty template for the active model.
2. Upload a file. For payment risk you can also type a customer's history into the table instead: mark paid invoices *History* and the invoice to assess *Current*.
3. The results page shows the KPIs, the managerial summary, charts and portfolio drivers, plus a searchable, sortable, filterable table. Click a row to see why it got its score.
4. Export the filtered rows to CSV or Excel (the Excel file also has summary and recommendation sheets), or download the JSON report.

Companies only ever see their own analyses.

## Architecture

```
src/
  api/                 FastAPI application
    main.py            app factory, security headers, error handling
    settings.py        configuration from environment / .env
    db.py, models.py   SQLAlchemy (SQLite by default, DATABASE_URL for Postgres)
    security.py        password hashing, JWT, CSRF, roles, rate limiting
    registry.py        model registry (one active version per agent, SHA-256 checked)
    training.py        upload → schema → background training jobs
    analyses.py        result storage, server-side filtering, charts, exports
    routers/           auth, training, models, agents, analyses, admin, pages
    templates/, static/  HTML interface (no external CDN; strict CSP)
    cli.py             create-admin, migrate-legacy
  services/            ML and domain logic (UI-independent)
    modeling.py        training pipelines for both agents
    agent_runtime.py   scoring, explanations, forecasting, alerts
    narrative.py       managerial summaries (deterministic + optional SLM)
    ...                schema detection, validation, customer history, metrics
```

### Where data is stored

Everything is written under one folder, `DATA_ROOT` (default `./storage`):

| What | Where |
|---|---|
| Companies, users, revoked tokens, model versions, training jobs, analyses metadata, audit log | `platform.db` (SQLite, or the database in `DATABASE_URL`) |
| Trained models | `models/<task>/<version>/model.joblib`, with its SHA-256 recorded in the database |
| Training uploads | `uploads/<id>/data.pkl.gz` |
| Candidate models from a training job | `jobs/<id>/run_<n>.joblib` |
| Company results | `analyses/<company>/<analysis>/result.pkl.gz` |
| Schema detection cache | `schema/` |

Files are written atomically (temporary file, then rename). A model file is checked against its recorded hash before it is loaded, so a changed or tampered file is refused rather than unpickled.

### Security

- Passwords are hashed with PBKDF2-SHA256 (600k iterations). Hashes from the old version still verify and are upgraded at the next sign-in.
- Sessions use short-lived JWTs in an `HttpOnly`, `SameSite=Strict` cookie, with double-submit CSRF protection on writes. API clients can send `Authorization: Bearer <token>` instead. Logging out revokes the token.
- Repeated failed sign-ins lock the account for a while, and sign-in, sign-up and uploads are rate limited.
- Roles are enforced on every endpoint: admin-only training and registry, company-scoped analyses.
- Uploads are size-limited while they stream in, and only CSV/XLS/XLSX files are accepted.
- Responses carry a strict Content-Security-Policy and frame and sniffing protections, and the UI renders data with `textContent` only.
- Exports neutralise spreadsheet formulas (CSV/Excel injection).
- Sign-ins, training, model changes, analyses and exports are written to the audit log.

For production, set `JWT_SECRET`, set `COOKIE_SECURE=true` behind HTTPS, set `TRUSTED_HOSTS`, and use a strong `ADMIN_PASSWORD`. The rate limiter keeps its state in memory, so if you run several workers, put a shared limiter (e.g. Redis) or the proxy in front.

## Upgrading from the Streamlit version

```bash
python -m src.api.cli migrate-legacy --legacy-root .
```

This imports users and companies from `data/platform.db` (existing passwords keep working), models from `artifacts/models/`, and saved analyses from `artifacts/workspaces/`. The legacy files are only read, never modified.

## Experimental protocol

- **Payment risk**: 70/15/15 split, chronological when reliable posting dates exist, stratified otherwise. Customer-history features use only outcomes known before each invoice date. The model is chosen on validation (composite of PR-AUC, ROC-AUC, F1, recall, precision, balanced accuracy and MCC). Test metrics are reported separately.
- **Forecast**: chronological 70/15/15 split with lag and calendar features, selected on validation WAPE, RMSE, MAE and R².
- **Explainability**: per-record drivers come from baseline substitution: each input is replaced by its typical value and the change in predicted probability is measured. Portfolio drivers are the average of these per-record effects, and forecast sensitivity is measured the same way.

See `docs/` for the full technical and experimental report.

## Optional local SLM

```bash
ollama pull qwen2.5:1.5b
# .env: SLM_ENDPOINT=http://127.0.0.1:11434/api/generate
```

The SLM only rephrases summaries and suggests schema roles. It never changes predictions or metrics, and without it the deterministic summaries are used.

## Tests

```bash
pip install -r requirements-dev.txt
pytest
```

`tests/test_api.py` covers the API end to end: auth, CSRF, lockout, token revocation, training jobs, the registry, model integrity, both agents, filtering and exports, tenant isolation and company suspension.

## Limitations

The agents provide decision support, not automatic financial decisions, so a responsible employee should review consequential actions. Drivers describe the model's sensitivity, not causation. Forecast bands come from historical residuals and are not guaranteed intervals.
