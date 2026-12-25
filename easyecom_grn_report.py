"""Download the EasyEcom GRN Details report with the EasyEcom API.

Flow:
  1. Use the saved JWT token from .easyecom_token.json when it is still valid.
     Call POST https://api.easyecom.io/access/token only when the token is
     missing or near expiry (x-api-key header, email, password, location_key
     in the body), then save the new token.
  2. Start the report: POST https://api.easyecom.io/reports/queue with the
     GRN_DETAILS_REPORT report type and the date range.
  3. Poll GET https://api.easyecom.io/reports/download?reportId=... until
     the report is COMPLETED and has a download link.
  4. Download the CSV file.
  5. Read the "Inward SLA" tab of the Google Sheet as CSV and get the
     Vehicle Arrived Date for each PO Number.
  6. Store all rows in BigQuery (table created when missing). Each row
     gets vehicle_arrived_date.

Defaults: start = 2026-12-01, end = today, warehouse = Orchid_Malur01.

Environment variables (or a .env file next to this script):
  EASYECOM_API_KEY       EasyEcom x-api-key (Account Settings > Change credentials)
  EASYECOM_EMAIL         EasyEcom login email (only needed for a new token)
  EASYECOM_PASSWORD      EasyEcom login password (only needed for a new token)
  EASYECOM_LOCATION_KEY  Seller ID (location key) of the login location (only needed for a new token)
  INWARD_SLA_SHEET_URL   CSV link of the Inward SLA tab (optional; default is the report sheet)

Example:
  python easyecom_grn_report.py
"""

import argparse
import base64
import csv
import io
import json
import os
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone

import requests
from google.cloud import bigquery

API = "https://api.easyecom.io"
TOKEN_URL = API + "/access/token"
QUEUE_URL = API + "/reports/queue"
DOWNLOAD_URL = API + "/reports/download"
REPORT_TYPE = "GRN_DETAILS_REPORT"
TOKEN_FILE = ".easyecom_token.json"
TOKEN_MARGIN_MINUTES = 10
DEFAULT_START = "2026-12-01"
DEFAULT_WAREHOUSE = "Orchid_Malur01"
BQ_KEY_FILE = "bigquery_service_account.json"
BQ_DATASET = "Easyecom_orders"
BQ_TABLE = "grn_detailed"
BQ_LOCATION = "asia-south1"
# Indian Standard Time (UTC + 5:30). updated_at is stored in this time.
IST = timezone(timedelta(hours=5, minutes=30))

# Inward SLA tab of the Google Sheet (gid = tab id).
SHEET_ID = "1A_GFzpEfkY1mxbMNe_CzGlPhlc5n21e-uk1YdXNCDuY"
SHEET_GID = "1221415919"
SHEET_URL = f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/export?format=csv&gid={SHEET_GID}"
SHEET_URL_ENV = "INWARD_SLA_SHEET_URL"

# BigQuery column: (report CSV column, BigQuery type)
# The API report has no vendor code and no category column.
REPORT_COLUMNS = {
    "po_id": ("poNo", "STRING"),
    "po_ref": ("poRef", "STRING"),
    "vendor_name": ("vendorName", "STRING"),
    "vendor_code": (None, "STRING"),
    "po_status": ("poStatus", "STRING"),
    "po_date": ("poDate", "DATE"),
    "grn_no": ("grnNo", "STRING"),
    "grn_date": ("grnDetailsDate", "DATE"),
    "sku": ("sku", "STRING"),
    "product_name": ("productName", "STRING"),
    "category": (None, "STRING"),
    "po_ordered_qty": ("poQty", "INTEGER"),
    "grn_received_qty": ("receivedQty", "INTEGER"),
    "vehicle_arrived_date": (None, "DATE"),
}

# Date formats used in the Inward SLA sheet.
DATE_FORMATS = (
    "%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y", "%Y/%m/%d",
    "%d-%m-%y", "%d/%m/%y", "%d-%b-%Y", "%d-%b-%y",
    "%d %b %Y", "%d %B %Y", "%d %b %y", "%b %d, %Y", "%b %d %Y",
)

FAIL_WORDS = ("fail", "error", "cancel")


def load_dotenv(path=".env"):
    """Load simple KEY=VALUE lines into os.environ (existing values win)."""
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
            os.environ.setdefault(key, value)


def stop(message):
    print(message, file=sys.stderr)
    sys.exit(1)


def token_expiry(token):
    """Return the expiry time (UTC) from the JWT payload, or None."""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        exp = json.loads(base64.urlsafe_b64decode(payload))["exp"]
        return datetime.fromtimestamp(exp, timezone.utc)
    except (IndexError, ValueError, KeyError):
        return None


def read_saved_token(path=TOKEN_FILE):
    """Return the saved JWT token, or None when there is no saved token."""
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as handle:
            token = (json.load(handle) or {}).get("jwt_token")
    except (OSError, ValueError):
        return None
    return token or None


def save_token(token, path=TOKEN_FILE):
    expiry = token_expiry(token)
    data = {"jwt_token": token, "expires_at": expiry.isoformat() if expiry else None}
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle)


def token_is_valid(token):
    """True when the token has more than TOKEN_MARGIN_MINUTES left."""
    expiry = token_expiry(token) if token else None
    if not expiry:
        return False
    return expiry - datetime.now(timezone.utc) > timedelta(minutes=TOKEN_MARGIN_MINUTES)


def get_jwt_token(session, api_key, email, password, location_key):
    """Call the Authorization API and return a fresh JWT token."""
    print("Authorization: getting a new JWT token ...")
    response = session.post(
        TOKEN_URL,
        headers={"x-api-key": api_key},
        json={"email": email, "password": password, "location_key": location_key},
        timeout=60,
    )
    if response.status_code != 200:
        stop(f"Authorization failed (HTTP {response.status_code}). Server said:\n{response.text[:800]}")
    try:
        data = response.json().get("data") or {}
    except ValueError:
        stop("Authorization did not return JSON. First 800 characters:\n" + response.text[:800])
    token = (data.get("token") or {}).get("jwt_token")
    if not token:
        stop("Authorization did not return a JWT token. Response:\n" + json.dumps(data)[:800])
    expires_in = (data.get("token") or {}).get("expires_in")
    if expires_in:
        print(f"Authorization: token is valid for {int(expires_in) // 3600} hours.")
    print(f"Authorization: signed in as {data.get('userName', '')} ({data.get('companyname', '')}).")
    return token


def request_report(session, headers, start, end):
    """Queue the GRN report and return the report id."""
    print(f"Queue report: {REPORT_TYPE} from {start} to {end} ...")
    response = session.post(
        QUEUE_URL,
        headers=headers,
        json={"reportType": REPORT_TYPE, "params": {"startDate": start, "endDate": end}},
        timeout=60,
    )
    if response.status_code != 200:
        stop(f"Queue report failed (HTTP {response.status_code}). Server said:\n{response.text[:800]}")
    try:
        report_id = ((response.json() or {}).get("data") or {}).get("reportId")
    except ValueError:
        stop("Queue report did not return JSON. First 800 characters:\n" + response.text[:800])
    if not report_id:
        stop("No report id in the queue response:\n" + response.text[:800])
    return report_id


def wait_for_download_link(session, headers, report_id, interval, attempts):
    """Check the report status until it is COMPLETED. Return the download link."""
    for _ in range(attempts):
        response = session.get(
            DOWNLOAD_URL,
            headers=headers,
            params={"reportId": report_id},
            timeout=60,
        )
        if response.status_code != 200:
            stop(f"Report status check failed (HTTP {response.status_code}). Server said:\n{response.text[:800]}")
        try:
            data = (response.json() or {}).get("data") or {}
        except ValueError:
            stop("Report status check did not return JSON. First 800 characters:\n" + response.text[:800])

        status = str(data.get("reportStatus") or "")
        link = data.get("downloadUrl")
        if any(word in status.lower() for word in FAIL_WORDS):
            stop(f"Report job failed. Status: {status}")
        if link and status.upper() == "COMPLETED":
            return status, link
        print(f"Report {report_id} status: {status or 'unknown'}. Waiting {interval}s ...")
        time.sleep(interval)

    stop(f"No download link for report {report_id} after {attempts} checks.")


def download_file(session, link, out_path):
    print("Downloading report file ...")
    response = session.get(link, timeout=600)
    response.raise_for_status()
    folder = os.path.dirname(os.path.abspath(out_path))
    os.makedirs(folder, exist_ok=True)
    with open(out_path, "wb") as handle:
        handle.write(response.content)
    return out_path


def clean_value(value, kind):
    value = (value or "").strip()
    if not value:
        return None
    if kind == "INTEGER":
        return int(float(value))
    if kind == "DATE":
        return value[:10]
    return value


def normalize_po(value):
    """Return a clean PO id so the report po_id and the sheet Po Number match."""
    text = str(value or "").strip().strip('"').strip("'").upper()
    if re.fullmatch(r"\d+\.0+", text):
        text = text.split(".")[0]
    return re.sub(r"\s+", "", text)


def parse_sheet_date(value):
    """Return a date (YYYY-MM-DD) from a sheet date cell, or None."""
    text = str(value or "").strip().strip('"').strip("'")
    if not text or text.lower() in ("-", "na", "n/a", "nil", "none", "nan"):
        return None
    # Google Sheets can give a date as a day number (serial date).
    if re.fullmatch(r"\d{5}(\.\d+)?", text):
        serial = float(text)
        if 20000 <= serial <= 80000:
            return (date(1899, 12, 30) + timedelta(days=int(serial))).isoformat()
    # ddmmyyyy
    if re.fullmatch(r"\d{8}", text):
        try:
            return date(int(text[4:]), int(text[2:4]), int(text[:2])).isoformat()
        except ValueError:
            pass
    first = re.split(r"[ T]", text, maxsplit=1)[0]
    for part in (first, text):
        for fmt in DATE_FORMATS:
            try:
                return datetime.strptime(part, fmt).date().isoformat()
            except ValueError:
                continue
    return None


def find_sheet_columns(headers):
    """Return the PO Number column and the vehicle arrived date column."""
    simple = {name: re.sub(r"[^a-z0-9]", "", (name or "").lower()) for name in headers if name}
    po_column = None
    for name, key in simple.items():
        if key in ("ponumber", "pono", "poid", "po"):
            po_column = name
            break
    if not po_column:
        for name, key in simple.items():
            if "po" in key and "number" in key:
                po_column = name
                break
    vehicle_column = None
    for name, key in simple.items():
        if "vehicle" in key and "date" in key:
            vehicle_column = name
            break
    if not vehicle_column:
        for name, key in simple.items():
            if "vehicle" in key and ("arriv" in key or "reach" in key):
                vehicle_column = name
                break
    if not vehicle_column:
        for name, key in simple.items():
            if "vehicle" in key:
                vehicle_column = name
                break
    return po_column, vehicle_column


def fetch_sheet_csv(url):
    """Download the Inward SLA tab as CSV text."""
    print("Inward SLA sheet: downloading ...")
    response = requests.get(url, timeout=120)
    if response.status_code in (401, 403):
        stop(f"Cannot read the Inward SLA sheet: Google refused access (HTTP {response.status_code}).\n"
             "In the sheet click Share > General access > Anyone with the link > Viewer.\n"
             f"Or publish the tab as CSV and set {SHEET_URL_ENV}.")
    if response.status_code != 200:
        stop(f"Cannot download the Inward SLA sheet (HTTP {response.status_code}).")
    text = response.content.decode("utf-8-sig", errors="replace")
    start = text.lstrip()[:300].lower()
    if start.startswith("<!doctype") or start.startswith("<html") or "<html" in start:
        stop("Cannot read the Inward SLA sheet: Google returned the login page.\n"
             "In the sheet click Share > General access > Anyone with the link > Viewer.\n"
             f"Or publish the tab as CSV and set {SHEET_URL_ENV}.")
    return text


def read_vehicle_dates(csv_text):
    """Read the sheet CSV and return {PO id: vehicle arrived date}."""
    reader = csv.DictReader(io.StringIO(csv_text))
    headers = reader.fieldnames or []
    po_column, vehicle_column = find_sheet_columns(headers)
    if not po_column or not vehicle_column:
        stop("Cannot find the PO Number and vehicle date columns in the Inward SLA sheet.\n"
             "Columns found: " + ", ".join(h for h in headers if h))
    dates = {}
    rows = 0
    bad_dates = 0
    for row in reader:
        rows += 1
        po_id = normalize_po(row.get(po_column))
        if not po_id:
            continue
        raw_date = (row.get(vehicle_column) or "").strip()
        arrived = parse_sheet_date(raw_date)
        if raw_date and not arrived:
            bad_dates += 1
            continue
        if arrived and (po_id not in dates or arrived > dates[po_id]):
            dates[po_id] = arrived
    print(f"Inward SLA sheet: {rows} rows, {len(dates)} POs with a vehicle arrived date "
          f"(columns: '{po_column}' and '{vehicle_column}').")
    if bad_dates:
        print(f"Inward SLA sheet: {bad_dates} rows have a vehicle date that could not be read.")
    if not dates:
        stop("No vehicle arrived dates found in the Inward SLA sheet.")
    return dates


def read_report_rows(csv_path, warehouse):
    """Read the report CSV and return all rows for the warehouse."""
    rows = []
    warehouses = set()
    with open(csv_path, newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            location = (row.get("warehouseLocation") or "").strip()
            warehouses.add(location)
            if warehouse and location.lower() != warehouse.strip().lower():
                continue
            item = {}
            for name, (column, kind) in REPORT_COLUMNS.items():
                item[name] = clean_value(row.get(column), kind) if column else None
            rows.append(item)
    if not rows:
        names = ", ".join(sorted(warehouses)) or "none"
        stop(f"No rows for warehouse '{warehouse}'. Warehouses in the report: {names}")
    return rows


def load_to_bigquery(client, rows, table_id):
    """Create the dataset and table when missing, then replace the table rows."""
    dataset = bigquery.Dataset(table_id.rsplit(".", 1)[0])
    dataset.location = BQ_LOCATION
    client.create_dataset(dataset, exists_ok=True)

    updated_at = datetime.now(IST).replace(tzinfo=None).isoformat(timespec="seconds")
    for row in rows:
        row["updated_at"] = updated_at

    schema = [bigquery.SchemaField(name, kind) for name, (_, kind) in REPORT_COLUMNS.items()]
    schema.append(bigquery.SchemaField("updated_at", "DATETIME"))
    client.create_table(bigquery.Table(table_id, schema=schema), exists_ok=True)

    # The report holds the full date range, so the table is replaced.
    # A load job is used because BigQuery DML needs billing on this project.
    job_config = bigquery.LoadJobConfig(write_disposition="WRITE_TRUNCATE", schema=schema)
    client.load_table_from_json(rows, table_id, job_config=job_config).result()


def main():
    load_dotenv()
    today = datetime.now().strftime("%Y-%m-%d")
    parser = argparse.ArgumentParser(description="Download the EasyEcom GRN Details report with the API.")
    parser.add_argument("--start", default=DEFAULT_START, help=f"Start date YYYY-MM-DD (default: {DEFAULT_START})")
    parser.add_argument("--end", default=today, help="End date YYYY-MM-DD (default: today)")
    parser.add_argument("--warehouse", default=DEFAULT_WAREHOUSE,
                        help=f"Warehouse name (default: {DEFAULT_WAREHOUSE}). Use '' to keep all warehouses.")
    parser.add_argument("--out", default="grn_detailed_report.csv", help="Output file path")
    parser.add_argument("--sheet-url", default=os.environ.get(SHEET_URL_ENV, SHEET_URL),
                        help=f"CSV link of the Inward SLA tab (default: env {SHEET_URL_ENV} or the report sheet)")
    parser.add_argument("--poll-interval", type=int, default=10, help="Seconds between status checks")
    parser.add_argument("--poll-attempts", type=int, default=60, help="Maximum number of status checks")
    args = parser.parse_args()

    api_key = os.environ.get("EASYECOM_API_KEY", "").strip()
    if not api_key:
        stop("Missing environment variable: EASYECOM_API_KEY")

    with requests.Session() as session:
        token = read_saved_token()
        if token_is_valid(token):
            hours_left = (token_expiry(token) - datetime.now(timezone.utc)).total_seconds() / 3600
            print(f"Authorization: using the saved JWT token ({hours_left:.1f} hours left). No refresh needed.")
        else:
            email = os.environ.get("EASYECOM_EMAIL", "").strip()
            password = os.environ.get("EASYECOM_PASSWORD", "")
            location_key = os.environ.get("EASYECOM_LOCATION_KEY", "").strip()
            missing = [name for name, value in (
                ("EASYECOM_EMAIL", email),
                ("EASYECOM_PASSWORD", password),
                ("EASYECOM_LOCATION_KEY", location_key),
            ) if not value]
            if missing:
                stop("The saved token is missing or expired, and these variables are not set: " + ", ".join(missing))
            token = get_jwt_token(session, api_key, email, password, location_key)
            save_token(token)
            print("Authorization: new token saved to " + TOKEN_FILE)

        headers = {"x-api-key": api_key, "Authorization": "Bearer " + token}

        report_id = request_report(session, headers, args.start, args.end)
        print(f"Report id: {report_id}")

        status, link = wait_for_download_link(session, headers, report_id, args.poll_interval, args.poll_attempts)
        print(f"Report status: {status}")

        out_path = download_file(session, link, args.out)
        print(f"Saved: {os.path.abspath(out_path)}")

    rows = read_report_rows(out_path, args.warehouse)
    print(f"Rows for warehouse '{args.warehouse}': {len(rows)}")

    vehicle_dates = read_vehicle_dates(fetch_sheet_csv(args.sheet_url))
    matched = 0
    for row in rows:
        arrived = vehicle_dates.get(normalize_po(row.get("po_id")))
        row["vehicle_arrived_date"] = arrived
        if arrived:
            matched += 1
    print(f"Vehicle arrived date matched for {matched} of {len(rows)} report rows.")
    if matched == 0:
        print("Warning: no PO id matched the sheet. Check the Po Number column.")

    client = bigquery.Client.from_service_account_json(BQ_KEY_FILE)
    table_id = f"{client.project}.{BQ_DATASET}.{BQ_TABLE}"
    load_to_bigquery(client, rows, table_id)
    print(f"BigQuery: {len(rows)} rows stored in {table_id}")


if __name__ == "__main__":
    main()
