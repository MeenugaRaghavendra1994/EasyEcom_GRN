# Looker Studio dashboard

Steps to build the "Inward SLA & Per Day GRN Dashboard" from the BigQuery views `grn_po_summary` and `grn_per_day`.
The layout follows the attached Excel file.

## Setup

1. Go to lookerstudio.google.com and click **Create** → **Report**.
2. Click **Add data** → **BigQuery** → project `easyecom-mis-54633` → dataset `Easyecom_orders` → view `grn_po_summary` → **Add**.
3. Click **Add data** again and add view `grn_per_day`.
4. Open the `grn_po_summary` data source and click **Refresh fields** so `updated_at` is listed.
5. Add these calculated fields to `grn_po_summary` (**Add a field**):
   - `Completed POs` = `COUNT(CASE WHEN grn_status = "Completed" THEN po_id ELSE NULL END)`
   - `Pending POs` = `COUNT(CASE WHEN grn_status = "Pending" THEN po_id ELSE NULL END)`
   - `Within SLA POs` = `COUNT(CASE WHEN sla_status LIKE "%Within SLA%" THEN po_id ELSE NULL END)`
   - `Breached POs` = `COUNT(CASE WHEN sla_status LIKE "%Breached%" THEN po_id ELSE NULL END)`
   - `Within SLA Qty` = `SUM(CASE WHEN sla_status LIKE "%Within SLA%" THEN po_ordered_qty ELSE 0 END)`
   - `SLA % by Qty` = `Within SLA Qty / SUM(po_ordered_qty)`
   - `SLA % by PO` = `Within SLA POs / COUNT(po_id)`

## Page 1: Inward SLA dashboard (source: `grn_po_summary`)

6. Add a text box at the top: "INWARD MONITORING | GRN COMPLETION | SLA COMPLIANCE".
7. Add two drop-down controls: one on `po_status` (label "Status"), one on `sla_status` (label "SLA Category").
8. Add four scorecards for the first row: count of `po_id` (Total POs), sum of `po_ordered_qty` (Invoice Qty), sum of `grn_received_qty` (GRN Qty), sum of `pending_grn_qty` (Pending Qty).
9. Add four scorecards for the second row: `Completed POs`, `Pending POs`, `Breached POs`, `Within SLA POs`.
10. Add two scorecards for SLA compliance: `SLA % by Qty` (label "SLA | Qty level") and `SLA % by PO` (label "SLA | PO count level").
11. Add two tables side by side:
    - Completed GRN SLA: filter `grn_status` = Completed; row `sla_status`; metrics count of `po_id`, sum `po_ordered_qty`, sum `grn_received_qty`.
    - Pending GRN SLA: same, but filter `grn_status` = Pending; add sum `pending_grn_qty`.
12. Add the detail table at the bottom: fields `po_id`, `vendor_name`, `po_status`, `po_date`, `vehicle_arrived_date`, `grn_no`, `grn_date`, `po_ordered_qty`, `grn_received_qty`, `pending_grn_qty`, `ageing_days`, `sla_status`. Sort by `ageing_days` (descending).
13. Add a scorecard for "Last Updated": metric `updated_at`, aggregation **MAX**, type **Date & Time**.

## Page 2: Per Day Performance (source: `grn_per_day`)

14. Click **Page** → **Add a page**, name it "Per Day Performance".
15. Add scorecards at the top: sum `grn_qty` (Total GRN Qty), sum `daily_capacity` (Total Capacity), average `daily_capacity` (Avg Daily Capacity).
16. Add a time series chart: dimension `grn_date`, metrics `grn_qty` and `daily_capacity`.
17. Add a table below it: fields `grn_date`, `grn_qty`, `daily_capacity`, `remaining_capacity`, `grn_count`, `po_count`.
18. Add a scorecard for "Last Updated": metric `updated_at` (use **Refresh fields** on `grn_per_day` first), aggregation **MAX**, type **Date & Time**.

## Notes

- The workflow runs three times a day (09:00, 13:00, 18:00 IST) and replaces the rows in `grn_detailed`, so `updated_at` (Indian time, IST) always shows the last load time.
- SLA is 2 days, counted from `vehicle_arrived_date` (Inward SLA sheet, matched by `Po Number` = `po_id`) to the last GRN date. For pending POs the end date is today.
- The `sla_status` values stay the same: `Completed Within SLA`, `Completed - SLA Breached`, `Pending - Within SLA`, `Pending - SLA Breached`, `Completed - Date Missing`, `Pending - Date Missing`. A missing vehicle arrived date gives `Completed - Date Missing` or `Pending - Date Missing`.
- After the first run with the new column: in Looker Studio open **Resource → Manage added data sources**. Select `grn_po_summary` and click **Refresh fields**. Do the same for `grn_detailed` if you use the detail table. The new field `vehicle_arrived_date` then shows in the field list.
- The calculated fields (`Completed POs`, `Pending POs`, `Within SLA POs`, `Breached POs`, `Within SLA Qty`, `SLA % by Qty`, `SLA % by PO`) still work. You do not need to change them.
- `ageing_days` now means: last GRN date minus `vehicle_arrived_date` (today minus `vehicle_arrived_date` for pending POs).
- The report only has POs that have a GRN.
