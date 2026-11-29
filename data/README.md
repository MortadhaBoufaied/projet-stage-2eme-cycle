# Data

All files are derived from **real data** by `scripts/build_datasets.py`, with chronological splits: the demo files contain periods the models never saw during training.

## Payment risk: HighRadius accounts-receivable invoices

`source/highradius_invoices.csv` is a real B2B accounts-receivable extract: 40,000 closed invoices of about 1,400 customers, posted Dec 2018 – Feb 2020, with `posting_date`, `due_in_date`, `clear_date`, amount, payment terms and currency. `is_late` = cleared after the due date (42% of invoices). 842 duplicated rows are removed.

| File | Content |
|---|---|
| `training/payment_risk_train.csv` | 36,799 invoices posted before 2020-02-01 |
| `demo/payment_risk_company_invoices.csv` | One company's ledger for 40 customers as known on 2020-02-29: 8,575 earlier invoices (`record_type=History`; clear dates after the as-of date blanked) and 650 February invoices to assess (`record_type=Current`, outcome removed) |
| `demo/payment_risk_ground_truth.csv` | What actually happened to those 650 invoices (`is_late`, `clear_date`, `delay_days`), for checking the agent |

## Revenue forecast: Rossmann Store Sales

Daily revenue of German drugstores from the Rossmann Store Sales competition (Kaggle, 2015), obtained from a public GitHub mirror (`SuyashLakhotia/RossmannStoreSales`). It is intended for research and educational use. Columns: `open`, `promo`, `state_holiday`, `school_holiday` (all planned in advance), and store attributes (`store_type`, `assortment`, `competition_distance_m`, `promo2`). Customer counts are left out because they are not known in advance.

| File | Content |
|---|---|
| `training/revenue_forecast_train.csv` | 80 randomly chosen stores × 911 days (2013-01-01 – 2015-06-30) |
| `demo/revenue_company_history.csv` | 12 of those stores, 2014-06-01 – 2015-07-31 (July 2015 never seen in training), plus 48 **planned** future days (2015-08-01 – 2015-09-17) with opening days and promotions filled and `revenue` empty |
| `demo/revenue_backtest_june_history.csv` | Same stores with history to June 2015 and July rows planned (revenue empty) |
| `demo/revenue_july_2015_actuals.csv` | Actual July 2015 revenue, to compare with the forecast from the back-test file |

Rebuild everything with `python scripts/build_datasets.py` (the Rossmann files are downloaded to `storage/source_cache/` on first use).
