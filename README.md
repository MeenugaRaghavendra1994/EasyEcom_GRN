# EasyEcom GRN

Download the EasyEcom GRN Details report for warehouse `Orchid_Malur01` with the EasyEcom API and load the rows into BigQuery.

## Run

```
python easyecom_grn_report.py
```

Defaults: start `2026-12-01`, end today, warehouse `Orchid_Malur01`.

The script uses the EasyEcom API (`https://api.easyecom.io`):

1. Use the saved JWT token in `.easyecom_token.json` when it is still valid (more than 10 minutes left).
   Only when the token is missing or near expiry, call `POST /access/token` with the `x-api-key` header and email, password, `location_key` in the body, then save the new token.
2. `POST /reports/queue` with report type `GRN_DETAILS_REPORT` and the dates.
3. `GET /reports/download?reportId=...` until the report is `COMPLETED`.
4. Download the CSV file from the link.
5. Read the `Inward SLA` tab of the Google Sheet as CSV. Match `Po Number` with the report `po_id` and take the vehicle arrived date column.
6. Replace the rows in BigQuery table `easyecom-mis-54633.Easyecom_orders.grn_detailed` with the key file `bigquery_service_account.json`.

Environment variables (in `.env` locally, or in GitHub secrets):

- `EASYECOM_API_KEY`: EasyEcom `x-api-key` (Account Settings > Change credentials).
- `EASYECOM_EMAIL`: EasyEcom login email. Needed only for a new token.
- `EASYECOM_PASSWORD`: EasyEcom login password. Needed only for a new token.
- `EASYECOM_LOCATION_KEY`: Seller ID (location key) of the login location. Needed only for a new token.
- `INWARD_SLA_SHEET_URL` (optional): CSV link of the Inward SLA tab. Default is the export link of tab `gid=1221415919` in the report Google Sheet.

The Google Sheet must be open to the link: **Share → General access → Anyone with the link → Viewer**. Without this, Google returns the login page and the script stops with a clear message.

## BigQuery objects

- `Easyecom_orders.grn_detailed`: the report rows (all rows, 13 columns, plus `vehicle_arrived_date` from the Inward SLA sheet and `updated_at` = load time in Indian time (IST)). The API report has no vendor code and no category, so `vendor_code` and `category` are empty.
- `Easyecom_orders.grn_po_summary`: one row per PO, with vehicle arrived date, pending quantity, ageing days and SLA status. SLA = 2 days, counted from `vehicle_arrived_date` to the last GRN date (today for pending POs). The view SQL is in `sql/grn_po_summary.sql`.
- `Easyecom_orders.grn_per_day`: GRN quantity per day, with a daily capacity of 5000.

## Looker Studio

See [LOOKER_STUDIO.md](LOOKER_STUDIO.md) for the steps to build the Looker Studio dashboard from the views.

## GitHub Actions

`.github/workflows/grn_daily.yml` runs every day at 09:00, 13:00 and 18:00 IST (03:30, 07:30 and 12:30 UTC), and can also be started by hand from the Actions tab.
On each run the script reads the Inward SLA sheet again, so changes in the sheet show up in the dashboard.
The workflow keeps `.easyecom_token.json` between runs with an Actions cache, so the token is refreshed only when it is expired.

Repository secrets needed: `EASYECOM_EMAIL`, `EASYECOM_PASSWORD`, `EASYECOM_API_KEY`, `EASYECOM_LOCATION_KEY`, `BIGQUERY_SERVICE_ACCOUNT` (the full service account JSON).
