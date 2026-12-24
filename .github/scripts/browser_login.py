"""Log in to EasyEcom with a headless browser and pass the cookie to later steps.

The EasyEcom site shows a human check to server addresses such as GitHub's.
A real browser passes the check. This script fills the login form in the
browser, then writes EASYECOM_COOKIE and EASYECOM_XSRF_TOKEN to GITHUB_ENV
for the report script.
"""

import os
import sys
import time
from urllib.parse import unquote

from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

BASE = "https://app.easyecom.io"
LOGIN_PAGE = BASE + "/V2/account/auth/login"


def main():
    email = os.environ["EASYECOM_EMAIL"]
    password = os.environ["EASYECOM_PASSWORD"]

    # A normal desktop browser is less likely to get the human check.
    # The workflow runs this script under a virtual display (headful).
    headless = os.environ.get("BROWSER_HEADFUL", "") != "1"

    with sync_playwright() as p:
        browser = p.chromium.launch(
            channel="chromium",
            headless=headless,
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
        )
        context = browser.new_context(
            viewport={"width": 1366, "height": 768},
            locale="en-IN",
            timezone_id="Asia/Kolkata",
        )
        context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
        )
        page = context.new_page()

        # The human check page finishes by itself. If it does not, load the page again.
        for attempt in range(1, 4):
            print(f"Browser login: opening login page (try {attempt}) ...")
            page.goto(LOGIN_PAGE, wait_until="domcontentloaded")
            try:
                page.wait_for_selector("#email", timeout=30000)
                break
            except PlaywrightTimeout:
                print("Browser login: the login form did not load yet. Page:", page.url, "title:", repr(page.title()))
        else:
            text = page.inner_text("body")[:300] if page.query_selector("body") else ""
            if "choose all" in text.lower() or "confirm you are human" in page.title().lower():
                print("Browser login: EasyEcom showed a picture puzzle (CAPTCHA) to this network. "
                      "A machine cannot solve it. The GitHub runner address is blocked by the EasyEcom firewall.\n"
                      "Fix: run the job from your office network (self-hosted runner or local task).", file=sys.stderr)
            else:
                print("Browser login: the login form did not load. The human check blocked the page.", file=sys.stderr)
            print("Page text:\n" + text, file=sys.stderr)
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

        # The site may show a company choice page first. Wait for the dashboard.
        deadline = time.time() + 30
        while time.time() < deadline and "/V2/Dashboards" not in page.url:
            page.wait_for_timeout(1000)
        if "/V2/Dashboards" not in page.url:
            print("Browser login: the dashboard did not open. Page:", page.url)
            for el in page.query_selector_all("a, button"):
                text = el.evaluate("e => (e.innerText || '').trim().slice(0, 60) + ' | ' + (e.getAttribute('href') || '')")
                print("  element:", text)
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
