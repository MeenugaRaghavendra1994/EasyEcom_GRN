"""Download the EasyEcom New GRN Detailed report.

Flow:
  1. Login with email and password (or use an existing EASYECOM_COOKIE).
  2. Find the warehouse id for the warehouse name.
  3. API 1 starts the report job and returns a job (report) ID.
  4. API 2 lists the jobs; the job with that ID has a download link for the CSV.
  5. The CSV is downloaded from the link.
  6. The report rows are stored in BigQuery (table created when missing).

Defaults: start = 2026-12-01 00:00:00, end = today 23:59:59,
warehouse = Orchid_Malur01.

Credentials (environment variables, or a .env file next to this script):
  EASYECOM_EMAIL       EasyEcom login email
  EASYECOM_PASSWORD    EasyEcom login password
  EASYECOM_COOKIE      Optional: skip login and use this cookie header value
  EASYECOM_XSRF_TOKEN  Optional: XSRF-TOKEN value when EASYECOM_COOKIE is used

Example:
  python easyecom_grn_report.py
"""

import argparse
import base64
import csv
import json
import os
import sys
import time
from datetime import datetime, timezone

import requests
from google.cloud import bigquery

BASE = "https://app.easyecom.io"
LOGIN_PAGE = BASE + "/V2/account/auth/login"
LOGIN_URL = BASE + "/auth/loginEmailPassword"
ACCOUNTS_URL = BASE + "/selectUserFromEmailLogin/"
TWOFA_URL = BASE + "/2fa/validate"
QUEUE_URL = BASE + "/jobs/NewGRNDetailed-report-job-queue"
EXPORT_URL = BASE + "/easyecom_laravel/public/index.php/Jobs/exportJobs"
WAREHOUSES_URL = BASE + "/getCompanies?types=1,5,6,7"
DEFAULT_START = "2026-12-01 00:00:00"
DEFAULT_WAREHOUSE = "Orchid_Malur01"
BQ_KEY_FILE = "bigquery_service_account.json"
BQ_DATASET = "Easyecom_orders"
BQ_TABLE = "grn_detailed"
BQ_LOCATION = "asia-south1"

# BigQuery column: (report CSV column, BigQuery type)
REPORT_COLUMNS = {
    "po_id": ("PO Id", "STRING"),
    "po_ref": ("PO Ref", "STRING"),
    "vendor_name": ("Vendor Name", "STRING"),
    "vendor_code": ("Vendor Code", "STRING"),
    "po_status": ("PO Status", "STRING"),
    "po_date": ("PO Date", "DATE"),
    "grn_no": ("GRN No", "STRING"),
    "grn_date": ("GRN Date", "DATE"),
    "sku": ("SKU", "STRING"),
    "product_name": ("Product Name", "STRING"),
    "category": ("Category", "STRING"),
    "po_ordered_qty": ("PO Ordered Quantity", "INTEGER"),
    "grn_received_qty": ("GRN Received Quantity", "INTEGER"),
}

DEFAULT_HEADERS = {
    "accept": "application/json, text/plain, */*",
    "accept-language": "en-GB,en-US;q=0.9,en;q=0.8",
    "priority": "u=1, i",
    "referer": "https://app.easyecom.io/V2/reports/reports-HomePage",
    "sec-ch-ua": '"Chromium";v="159", "Google Chrome";v="159", "Not-A.Brand";v="24"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Windows"',
    "sec-fetch-dest": "empty",
    "sec-fetch-mode": "cors",
    "sec-fetch-site": "same-origin",
    "upgrade-insecure-requests": "1",
    "user-agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36"
    ),
}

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


def build_headers(cookie="", xsrf=""):
    headers = dict(DEFAULT_HEADERS)
    if cookie:
        headers["cookie"] = cookie
    if xsrf:
        headers["x-xsrf-token"] = xsrf
    return headers


def b64(text):
    return base64.b64encode(text.encode()).decode()


def login(session, email, password, cid=""):
    """Log in and return the headers to use for the API calls."""
    headers = build_headers()
    headers["origin"] = BASE
    headers["referer"] = LOGIN_PAGE

    print("Login: opening login page ...")
    session.get(LOGIN_PAGE, headers=headers, timeout=30)

    print("Login: sending email and password ...")
    response = session.post(
        LOGIN_URL,
        headers=headers,
        json={"email": b64(email), "password": b64(password)},
        timeout=60,
    )
    try:
        data = response.json()
    except ValueError:
        print("Login failed. Server said:\n" + response.text[:500], file=sys.stderr)
        sys.exit(1)

    if response.status_code != 200 or "message" in data and str(data.get("message")).lower() not in ("success", "ok"):
        print("Login failed. Server said:\n" + json.dumps(data, indent=2)[:1500], file=sys.stderr)
        sys.exit(1)

    body = data.get("data") or data
    login_email = body.get("email") or email

    if body.get("twoFactorRequired"):
        code = input("Enter the 2FA / OTP code sent to your email: ").strip()
        twofa = session.post(
            TWOFA_URL,
            headers=headers,
            json={"code": code, "context": "login", "email": login_email},
            timeout=60,
        )
        twofa.raise_for_status()
        body = twofa.json().get("data") or {}
        login_email = body.get("email") or login_email

    print("Login: reading the account list ...")
    accounts_response = session.get(ACCOUNTS_URL + login_email, headers=headers, timeout=60)
    accounts_response.raise_for_status()
    companies = accounts_response.json()

    choices = []
    for company in companies if isinstance(companies, list) else []:
        for child in company.get("child", []):
            choices.append(child)
    if not choices:
        print("Login: no account found for this email:\n" + accounts_response.text[:800], file=sys.stderr)
        sys.exit(1)

    target = None
    if cid:
        target = next((c for c in choices if str(c.get("cid")) == str(cid)), None)
    if target is None:
        target = next((c for c in choices if c.get("verified") == 1 and c.get("active") == 1), choices[0])

    company = target.get("parentCompanyName") or target.get("companyName") or ""
    print(f"Login: signing in to '{company}' / '{target.get('locationName')}' (cid {target.get('cid')}) ...")
    sign_in_link = target.get("signInLink")
    if not sign_in_link:
        print("Login: the account has no sign-in link. It may need email verification.", file=sys.stderr)
        sys.exit(1)
    session.get(sign_in_link, headers=headers, timeout=60)

    print("Login: cookies after sign-in:", sorted(session.cookies.keys()))
    if not session.cookies.get("PHPSESSID"):
        print("Login: no PHPSESSID cookie after sign-in. Login did not complete.", file=sys.stderr)
        sys.exit(1)
    return build_headers()


def resolve_warehouse(session, headers, name):
    """Return the c_id of the warehouse whose name is `name`."""
    response = session.get(WAREHOUSES_URL, headers=headers, timeout=60)
    response.raise_for_status()
    try:
        items = response.json()
    except ValueError:
        print("Warehouse list did not return JSON. First 500 characters:\n" + response.text[:500], file=sys.stderr)
        sys.exit(1)
    if isinstance(items, dict):
        items = items.get("data") or []

    for item in items:
        if str(item.get("companyname", "")).strip().lower() == name.strip().lower():
            return item.get("c_id")

    names = ", ".join(str(item.get("companyname")) for item in items) or "none"
    print(f"Warehouse '{name}' not found. Available warehouses: {names}", file=sys.stderr)
    sys.exit(1)


def find_value(data, keys):
    """Search nested JSON for the first key in `keys` with a non-empty value."""
    if isinstance(data, dict):
        for key in keys:
            value = data.get(key)
            if isinstance(value, (int, float)) or (isinstance(value, str) and value.strip()):
                return value
        for value in data.values():
            found = find_value(value, keys)
            if found is not None:
                return found
    elif isinstance(data, list):
        for item in data:
            found = find_value(item, keys)
            if found is not None:
                return found
    return None


def request_report_job(session, headers, start, end, cids):
    """Call API 1. Returns the job (report) ID."""
    params = {
        "dateRange[start]": start,
        "dateRange[end]": end,
        "selected_cids": cids,
    }
    response = session.get(QUEUE_URL, headers=headers, params=params, timeout=60)
    response.raise_for_status()
    try:
        data = response.json()
    except ValueError:
        print("API 1 did not return JSON. First 500 characters:\n" + response.text[:500], file=sys.stderr)
        sys.exit(1)

    job_id = find_value(data, ("data", "job_id", "jobId", "report_id", "reportId", "id"))
    if job_id is None:
        print("No job ID found in API 1 response:\n" + json.dumps(data, indent=2)[:1500], file=sys.stderr)
        sys.exit(1)
    return job_id


def find_job(session, headers, job_id):
    """Call API 2 and return the job entry whose id matches `job_id`."""
    response = session.get(EXPORT_URL, headers=headers, timeout=60)
    response.raise_for_status()
    try:
        jobs = json.loads(response.text)
    except ValueError:
        print("API 2 did not return JSON. First 500 characters:\n" + response.text[:500], file=sys.stderr)
        sys.exit(1)

    if isinstance(jobs, dict):
        jobs = jobs.get("data") or [jobs]
    for job in jobs:
        if str(job.get("id")) == str(job_id):
            return job
    return None


def wait_for_link(session, headers, job_id, interval, attempts):
    job = None
    for _ in range(attempts):
        job = find_job(session, headers, job_id)
        if job is None:
            print(f"Job {job_id} not found in API 2 list yet. Waiting {interval}s ...")
        else:
            status = str(job.get("status_name") or "")
            if any(word in status.lower() for word in FAIL_WORDS):
                print("Report job failed:\n" + json.dumps(job, indent=2)[:1500], file=sys.stderr)
                sys.exit(1)
            link = job.get("downloadLink")
            if link:
                return job, link
            print(f"Job {job_id} status: {status or 'unknown'}. Waiting {interval}s ...")
        time.sleep(interval)
    print(f"No download link for job {job_id} after {attempts} checks.\n" + json.dumps(job, indent=2)[:1500], file=sys.stderr)
    sys.exit(1)


def download_file(session, headers, link, out_path):
    print("Downloading report file ...")
    response = session.get(link, headers=headers, timeout=600)
    response.raise_for_status()
    folder = os.path.dirname(os.path.abspath(out_path))
    os.makedirs(folder, exist_ok=True)
    with open(out_path, "wb") as handle:
        handle.write(response.content)
    return out_path


def read_report_rows(csv_path):
    """Read the report CSV and return all rows with only the columns for BigQuery."""
    rows = []
    with open(csv_path, newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            item = {}
            for name, (column, kind) in REPORT_COLUMNS.items():
                value = (row.get(column) or "").strip() or None
                if value is not None and kind == "INTEGER":
                    value = int(value)
                item[name] = value
            rows.append(item)
    return rows


def load_to_bigquery(client, rows, table_id):
    """Create the dataset and table when missing, then replace the table rows."""
    dataset = bigquery.Dataset(table_id.rsplit(".", 1)[0])
    dataset.location = BQ_LOCATION
    client.create_dataset(dataset, exists_ok=True)

    updated_at = datetime.now(timezone.utc).isoformat()
    for row in rows:
        row["updated_at"] = updated_at

    schema = [bigquery.SchemaField(name, kind) for name, (_, kind) in REPORT_COLUMNS.items()]
    schema.append(bigquery.SchemaField("updated_at", "TIMESTAMP"))
    client.create_table(bigquery.Table(table_id, schema=schema), exists_ok=True)

    # The report holds the full date range, so the table is replaced.
    # A load job is used because BigQuery DML needs billing on this project.
    job_config = bigquery.LoadJobConfig(write_disposition="WRITE_TRUNCATE", schema=schema)
    client.load_table_from_json(rows, table_id, job_config=job_config).result()


def main():
    load_dotenv()
    parser = argparse.ArgumentParser(description="Download the EasyEcom New GRN Detailed report.")
    today_end = datetime.now().strftime("%Y-%m-%d 23:59:59")
    parser.add_argument("--start", default=DEFAULT_START, help=f"Start date (default: {DEFAULT_START})")
    parser.add_argument("--end", default=today_end, help="End date (default: today 23:59:59)")
    parser.add_argument("--warehouse", default=DEFAULT_WAREHOUSE,
                        help=f"Warehouse name (default: {DEFAULT_WAREHOUSE})")
    parser.add_argument("--cid", default="", help="Account (company) id to sign in to, when the email has more than one")
    parser.add_argument("--out", default="grn_detailed_report.csv", help="Output file path")
    parser.add_argument("--poll-interval", type=int, default=10, help="Seconds between checks")
    parser.add_argument("--poll-attempts", type=int, default=60, help="Maximum number of checks")
    args = parser.parse_args()

    cookie = os.environ.get("EASYECOM_COOKIE", "").strip()
    xsrf = os.environ.get("EASYECOM_XSRF_TOKEN", "").strip()
    email = os.environ.get("EASYECOM_EMAIL", "").strip()
    password = os.environ.get("EASYECOM_PASSWORD", "")

    with requests.Session() as session:
        if cookie:
            print("Using cookie from EASYECOM_COOKIE (login skipped).")
            headers = build_headers(cookie, xsrf)
        else:
            if not email or not password:
                print("Set EASYECOM_EMAIL and EASYECOM_PASSWORD (or EASYECOM_COOKIE) in the environment or in .env.",
                      file=sys.stderr)
                sys.exit(1)
            headers = login(session, email, password, args.cid)

        cids = str(resolve_warehouse(session, headers, args.warehouse))
        print(f"Warehouse: {args.warehouse} (id {cids})")
        print(f"Date range: {args.start} to {args.end}")
        print("API 1: requesting report job ...")
        job_id = request_report_job(session, headers, args.start, args.end, cids)
        print(f"Job ID: {job_id}")

        job, link = wait_for_link(session, headers, job_id, args.poll_interval, args.poll_attempts)
        print(f"Job status: {job.get('status_name')}")

        out_path = download_file(session, headers, link, args.out)
        print(f"Saved: {os.path.abspath(out_path)}")

    rows = read_report_rows(out_path)
    client = bigquery.Client.from_service_account_json(BQ_KEY_FILE)
    table_id = f"{client.project}.{BQ_DATASET}.{BQ_TABLE}"
    load_to_bigquery(client, rows, table_id)
    print(f"BigQuery: {len(rows)} rows stored in {table_id}")


if __name__ == "__main__":
    main()
