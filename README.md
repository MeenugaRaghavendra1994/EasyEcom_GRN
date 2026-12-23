# EasyEcom GRN

Download the EasyEcom "New GRN Detailed" report for warehouse `Orchid_Malur01` and load the rows into BigQuery.

## Run

```
python easyecom_grn_report.py
```

Defaults: start 2026-12-01 00:00:00, end today 23:59:59, warehouse `Orchid_Malur01`.
The script logs in with `EASYECOM_EMAIL` and `EASYECOM_PASSWORD` from `.env`, downloads the CSV, then replaces the rows in BigQuery table `easyecom-mis-54633.Easyecom_orders.grn_detailed` with the key file `bigquery_service_account.json`.

## BigQuery objects

- `Easyecom_orders.grn_detailed`: the report rows (all rows, 13 columns).
- `Easyecom_orders.grn_po_summary`: one row per PO, with pending quantity, ageing days and SLA status (SLA = 2 days).
- `Easyecom_orders.grn_per_day`: GRN quantity per day, with a daily capacity of 5000.

## Daily run

`.github/workflows/grn_daily.yml` runs every day at 01:30 UTC (07:00 IST), and can be started by hand.

Repository secrets needed: `EASYECOM_EMAIL`, `EASYECOM_PASSWORD`, `BIGQUERY_SERVICE_ACCOUNT` (the full service account JSON).
