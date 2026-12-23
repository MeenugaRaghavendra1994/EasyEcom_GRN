"""Log in to EasyEcom with a headless browser and pass the cookie to later steps.

The EasyEcom site shows a human check to server addresses such as GitHub's.
A real browser passes the check. This script logs in inside the browser, then
writes EASYECOM_COOKIE and EASYECOM_XSRF_TOKEN to GITHUB_ENV for the report script.
"""

import base64
import json
import os
import sys
import time
from urllib.parse import unquote

from playwright.sync_api import sync_playwright

BASE = "https://app.easyecom.io"
LOGIN_PAGE = BASE + "/V2/account/auth/login"
LOGIN_ATTEMPTS = 3

POST_JS = """async ([path, body]) => {
  const r = await fetch(path, {
    method: 'POST',
    headers: {'content-type': 'application/json', 'accept': 'application/json'},
    credentials: 'same-origin',
    body: JSON.stringify(body)
  });
  return await r.text();
}"""

GET_JS = """async (path) => {
  const r = await fetch(path, {headers: {'accept': 'application/json'}, credentials: 'same-origin'});
  return await r.text();
}"""


def b64(text):
    return base64.b64encode(text.encode()).decode()


def wait_for_login_page(page, seconds=30):
    """Wait until the human check page is gone and the login page is shown."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        if "human verification" not in page.title().lower():
            time.sleep(1)
            return
        page.wait_for_timeout(1000)
    print("Browser login: the human check did not finish in time.", file=sys.stderr)
    sys.exit(1)


def main():
    email = os.environ["EASYECOM_EMAIL"]
    password = os.environ["EASYECOM_PASSWORD"]

    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--disable-blink-features=AutomationControlled"])
        context = browser.new_context()
        page = context.new_page()

        print("Browser login: opening login page ...")
        page.goto(LOGIN_PAGE, wait_until="domcontentloaded")
        wait_for_login_page(page)

        data = None
        text = ""
        for attempt in range(1, LOGIN_ATTEMPTS + 1):
            print(f"Browser login: sending email and password (try {attempt}) ...")
            text = page.evaluate(POST_JS, ["/auth/loginEmailPassword", {"email": b64(email), "password": b64(password)}])
            try:
                data = json.loads(text)
                break
            except ValueError:
                print("Browser login: the site showed the human check again.")
                if attempt < LOGIN_ATTEMPTS:
                    page.goto(LOGIN_PAGE, wait_until="domcontentloaded")
                    wait_for_login_page(page)
        if data is None:
            print("Browser login failed. Server said:\n" + text[:500], file=sys.stderr)
            sys.exit(1)

        if "message" in data and str(data.get("message")).lower() not in ("success", "ok"):
            print("Browser login failed. Server said:\n" + json.dumps(data, indent=2)[:1500], file=sys.stderr)
            sys.exit(1)

        body = data.get("data") or data
        if body.get("twoFactorRequired"):
            print("Browser login: 2FA is turned on for this account. The daily workflow cannot enter the code sent to email. "
                  "Turn off 2FA, or run easyecom_grn_report.py by hand and enter the code.", file=sys.stderr)
            sys.exit(1)

        print("Browser login: reading the account list ...")
        accounts_text = page.evaluate(GET_JS, "/selectUserFromEmailLogin/" + email)
        try:
            accounts = json.loads(accounts_text)
        except ValueError:
            print("Browser login: account list did not return JSON. Server said:\n" + accounts_text[:500], file=sys.stderr)
            sys.exit(1)
        choices = []
        for company in accounts if isinstance(accounts, list) else []:
            for child in company.get("child", []):
                choices.append(child)
        if not choices:
            print("Browser login: no account found.", file=sys.stderr)
            sys.exit(1)

        target = next((c for c in choices if c.get("verified") == 1 and c.get("active") == 1), choices[0])
        company = target.get("parentCompanyName") or target.get("companyName") or ""
        sign_in_link = target.get("signInLink")
        if not sign_in_link:
            print("Browser login: the account has no sign-in link. It may need email verification.", file=sys.stderr)
            sys.exit(1)
        print(f"Browser login: signing in to '{company}' (cid {target.get('cid')}) ...")
        page.evaluate(GET_JS, sign_in_link)

        cookies = context.cookies()
        browser.close()

    names = sorted(c["name"] for c in cookies)
    print("Browser login: cookies:", names)
    if "PHPSESSID" not in names:
        print("Browser login: no PHPSESSID cookie. Login did not complete.", file=sys.stderr)
        sys.exit(1)

    cookie = "; ".join(f"{c['name']}={c['value']}" for c in cookies)
    xsrf = unquote(next((c["value"] for c in cookies if c["name"] == "XSRF-TOKEN"), ""))

    with open(os.environ["GITHUB_ENV"], "a", encoding="utf-8") as env_file:
        env_file.write(f"EASYECOM_COOKIE={cookie}\n")
        env_file.write(f"EASYECOM_XSRF_TOKEN={xsrf}\n")


if __name__ == "__main__":
    main()
