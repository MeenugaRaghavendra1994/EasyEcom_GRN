-- One row per PO.
-- SLA = 2 days, counted from vehicle_arrived_date (Inward SLA sheet) to the
-- last GRN date for completed POs, or to today for pending POs.
CREATE OR REPLACE VIEW `easyecom-mis-54633.Easyecom_orders.grn_po_summary` AS
WITH ordered AS (
  SELECT po_id, SUM(po_ordered_qty) AS po_ordered_qty
  FROM (SELECT DISTINCT po_id, sku, po_ordered_qty FROM `easyecom-mis-54633.Easyecom_orders.grn_detailed`)
  GROUP BY po_id
),
grn AS (
  SELECT po_id,
    ANY_VALUE(po_ref) AS po_ref,
    ANY_VALUE(vendor_name) AS vendor_name,
    ANY_VALUE(vendor_code) AS vendor_code,
    ANY_VALUE(po_status) AS po_status,
    ANY_VALUE(po_date) AS po_date,
    MAX(vehicle_arrived_date) AS vehicle_arrived_date,
    MAX(grn_date) AS grn_date,
    ARRAY_AGG(grn_no ORDER BY grn_date DESC LIMIT 1)[OFFSET(0)] AS grn_no,
    SUM(grn_received_qty) AS grn_received_qty,
    ANY_VALUE(updated_at) AS updated_at
  FROM `easyecom-mis-54633.Easyecom_orders.grn_detailed` GROUP BY po_id
),
po AS (
  SELECT grn.po_id, grn.po_ref, grn.vendor_name, grn.vendor_code, grn.po_status, grn.po_date,
    grn.vehicle_arrived_date, grn.grn_no, grn.grn_date, ordered.po_ordered_qty, grn.grn_received_qty,
    ordered.po_ordered_qty - grn.grn_received_qty AS pending_grn_qty,
    IF(grn.grn_received_qty >= ordered.po_ordered_qty, "Completed", "Pending") AS grn_status,
    grn.updated_at
  FROM grn JOIN ordered USING (po_id)
)
SELECT *,
  DATE_DIFF(IF(grn_status = "Completed", grn_date, CURRENT_DATE()), vehicle_arrived_date, DAY) AS ageing_days,
  CASE
    WHEN vehicle_arrived_date IS NULL THEN CONCAT(grn_status, " - Date Missing")
    WHEN grn_status = "Completed" AND grn_date IS NULL THEN "Completed - Date Missing"
    WHEN grn_status = "Completed" THEN IF(DATE_DIFF(grn_date, vehicle_arrived_date, DAY) <= 2, "Completed Within SLA", "Completed - SLA Breached")
    WHEN DATE_DIFF(CURRENT_DATE(), vehicle_arrived_date, DAY) <= 2 THEN "Pending - Within SLA"
    ELSE "Pending - SLA Breached"
  END AS sla_status
FROM po
