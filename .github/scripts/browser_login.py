"""Log in to EasyEcom with a headless browser and pass the cookie to later steps.

The EasyEcom site shows a human check to server addresses such as GitHub's.
A real browser passes the check. This script fills the login form in the
browser, then writes EASYECOM_COOKIE and EASYECOM_XSRF_TOKEN to GITHUB_ENV
for the report script.
"""

import os
import sys
from urllib.parse import unquote

from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

BASE = "https://app.easyecom.io"
LOGIN_PAGE = BASE + "/V2/account/auth/login"


def main():
    email = os.environ["EASYECOM_EMAIL"]
    password = os.environ["EASYECOM_PASSWORD"]

    with sync_playwright() as p:
        browser = p.chromium.launch(args=["--disable-blink-features=AutomationControlled"])
        context = browser.new_context()
        page = context.new_page()

        print("Browser login: opening login page ...")
        page.goto(LOGIN_PAGE, wait_until="domcontentloaded")
        try:
            page.wait_for_selector("#email", timeout=60000)
        except PlaywrightTimeout:
            print("Browser login: the login form did not load. The human check blocked the page.", file=sys.stderr)
            sys.exit(1)

        print("Browser login: sending email ...")
        page.fill("#email", email)
        page.click("#continueLogin")
        try:
            page.wait_for_selector("#password", timeout=30000)
        except PlaywrightTimeout:
            print("Browser login: the password field did not load. Check the email address.", file=sys.stderr)
            sys.exit(1)

        print("Browser login: sending password ...")
        page.fill("#password", password)
        page.click("#continueLogin")
        try:
            page.wait_for_url(lambda url: "/account/auth/login" not in url, timeout=60000)
        except PlaywrightTimeout:
            text = page.inner_text("body")[:300]
            print("Browser login failed. The site stayed on the login page. Server said:\n" + text, file=sys.stderr)
            sys.exit(1)

        if "2fa" in page.url.lower():
            print("Browser login: 2FA is turned on for this account. The daily workflow cannot enter the code sent to email. "
                  "Turn off 2FA, or run easyecom_grn_report.py by hand and enter the code.", file=sys.stderr)
            sys.exit(1)
        print("Browser login: signed in, page:", page.url)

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
