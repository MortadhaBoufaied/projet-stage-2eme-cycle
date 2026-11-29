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
cp .env.example .env                  # set ADMIN_EMAIL / ADMIN_PASSWORD (and JWT_SECRET in production)
python -m src.api.cli seed-demo       # trains both agents on the bundled real data (~3 min, once)
uvicorn src.api.main:app --reload
```

Open http://127.0.0.1:8000. On Windows, double-click `RUN_PROJECT.bat`; on Linux/macOS run `./run.sh`. Both do all of the above, and they skip training when models are already active.

Docker: `cp .env.example .env && docker compose up --build`, then `docker compose exec app python -m src.api.cli seed-demo`.

### Accounts

| Role | Login | Where it comes from |
|---|---|---|
| Administrator | `ADMIN_EMAIL` / `ADMIN_PASSWORD` | `.env`; created at startup, and its password is re-synced if you change it |
| Company "Atlas Distribution" | `finance@atlas.demo` / `AtlasDemo2026` | `DEMO_COMPANIES` in `.env`; already has one analysis per agent |
| Company "Carthage Retail" | `cfo@carthage.demo` / `CarthageDemo2026` | `DEMO_COMPANIES`; empty workspace, so you can try uploads |

Companies can also sign up from the login page.

### Try the agents as a company

1. Sign in as `cfo@carthage.demo`.
2. **Payment risk agent**: upload `data/demo/payment_risk_company_invoices.csv` (650 open invoices from Feb 2020, plus customer history). You can compare the result with `data/demo/payment_risk_ground_truth.csv`.
3. **Forecast agent**: upload `data/demo/revenue_company_history.csv` (12 stores; the file also contains the planned promotions and opening days for the next weeks). For a check against reality, upload `data/demo/revenue_backtest_june_history.csv` with a 31-day horizon and compare with `data/demo/revenue_july_2015_actuals.csv`.

### Administrator

**Training & evaluation** takes you through five steps: upload → review column roles (for forecasts: date column, series identifiers, inputs known in advance) → choose algorithms → background training with live progress → compare on validation, check the untouched test window, then save and activate. The **Model registry**, **Companies**, **All analyses** and **Audit log** pages give you oversight.

## Data and measured results

All training and demo data are real, and the splits are chronological (see `data/README.md`).

| Agent | Data | Best model | Held-out test | Simple baseline | Unseen demo period |
|---|---|---|---|---|---|
| Payment risk | HighRadius AR invoices, 36,799 (2019 – Jan 2020) | Random Forest, calibrated | PR-AUC **0.80**, ROC-AUC **0.84** | customer's past late rate: PR-AUC 0.70 | Feb 2020, 650 invoices: ROC-AUC **0.90**, predicted late rate 46.5% vs actual 47.5%; 93% of HIGH invoices were paid late vs 10% of LOW |
| Revenue forecast | Rossmann, 80 stores × 911 days | Extra Trees / XGBoost | WAPE **9 %** over 28-day recursive horizons | seasonal naive: WAPE 31 % | July 2015, 12 stores: WAPE **8.7 %**, monthly total within 0.4 % |

## Database choice

**SQLite** is the default and the recommended option here. The application runs on one server, with one process writing at a time, and SQLite in WAL mode handles concurrent readers well with nothing to install or administer. The file is `storage/platform.db`, so backing up the `storage/` folder captures users, models and analyses together. Large objects (models, result tables) stay on disk; the database holds metadata, ownership, integrity hashes and the audit log. To run several app servers, switch to **PostgreSQL** with `DATABASE_URL`. The code uses SQLAlchemy, so no other change is needed.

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

- **Payment risk**: invoices are split 70/15/15 by posting date. Customer-history features use only outcomes cleared before each invoice's date. Invoice-timing features (payment window, weekday and month of the posting and due dates) are known at issue time. Probabilities are isotonic-calibrated, with no class re-weighting, so "expected late amount" is meaningful. Models are selected on validation (PR-AUC, ROC-AUC, MCC, F1, Brier) and compared with the rule "customer's past late rate". Test metrics are reported separately.
- **Forecast**: a generic engine for any target, date column and series identifiers, at daily, weekly or monthly frequency. Its features are past values of the target (lags, rolling means), the calendar, and only the inputs the admin marks as known in advance. Inputs that reproduce the target are rejected as leakage. Evaluation is a *recursive multi-period back-test*: from many origins in the validation and test windows, the whole horizon is forecast without seeing any actual value inside it, and the result is compared with a seasonal-naive baseline. Prediction intervals (90%) come from the back-test errors at each horizon step, with a separate interval for horizon totals. The selected model is then refitted on the full history.
- **Explainability**: per-record drivers come from baseline substitution, i.e. the change in prediction when an input is set to its typical value. Portfolio drivers and forecast sensitivity aggregate those changes.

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

`tests/test_api.py` covers the API end to end (auth, CSRF, lockout, token revocation, training jobs, registry, model integrity, both agents, filtering and exports, tenant isolation, suspension). `tests/test_forecasting_engine.py` covers the forecasting engine (leakage guard, recursion, intervals, planned inputs).

## Limitations

The agents provide decision support, not automatic financial decisions, so a responsible employee should review consequential actions. Drivers describe the model's sensitivity, not causation. Forecast bands come from historical residuals and are not guaranteed intervals.
