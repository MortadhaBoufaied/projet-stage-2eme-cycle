# Requirements Traceability

- Two financial AI agents: implemented.
- Payment behavior and history: implemented with leakage-safe historical aggregates.
- Risk probability, categories, drivers, and mitigation guidance: implemented.
- Revenue, cashflow, and demand targets: supported through the administrator-selected target contract.
- Future forecast horizon: implemented for 1 to 365 days.
- Abnormal-pattern and decline detection: implemented.
- Financial and stock alerts: implemented in the result interface.
- Human-readable summaries and recommendations: managerial summary on every analysis, per-invoice recommended action, included in Excel and JSON exports.
- Explainability: per-invoice drivers with direction (raises / lowers risk), portfolio-level drivers, forecast sensitivity, and versioned column semantics.
- Interactive demonstration: FastAPI REST API (`/api/docs`) with a role-based HTML interface (admin and company workspaces).
- Evaluated models: validation and untouched test metrics.
- Technical and experimental documentation: included in `docs/`.
