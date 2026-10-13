"""Prepare the local ERPNext from compose.yml for the export adapter (development only).

Idempotent: runs the setup wizard if needed (company "Expense Demo", USD), creates the
liability account the adapter credits, and generates an API key/secret for Administrator.
The credentials go to var/erpnext/credentials.json (gitignored) and are never printed.

    python docker/erpnext/bootstrap.py            # ERPNext at http://localhost:18080
"""

import json
import sys
from pathlib import Path

import httpx2

URL = sys.argv[1] if len(sys.argv) > 1 else "http://localhost:18080"
COMPANY, ABBR = "Expense Demo", "ED"
LIABILITY = f"Expense Claims Payable - {ABBR}"
OUTPUT = Path("var/erpnext/credentials.json")
# Throwaway local default from compose.yml; never use these anywhere real.
ADMIN_USER, ADMIN_PASSWORD = "Administrator", "admin"


def call(client: httpx2.Client, method: str, path: str, **kwargs: object) -> dict[str, object]:
    response = client.request(method, URL + path, **kwargs)  # type: ignore[arg-type]
    if response.status_code >= 400:
        raise SystemExit(f"{method} {path}: HTTP {response.status_code}")
    body: dict[str, object] = response.json()
    return body


def main() -> None:
    with httpx2.Client(timeout=300) as client:
        call(client, "POST", "/api/method/login", json={"usr": ADMIN_USER, "pwd": ADMIN_PASSWORD})

        companies = call(client, "GET", "/api/resource/Company")["data"]
        if not companies:
            args = {
                "language": "English",
                "country": "United States",
                "timezone": "America/New_York",
                "currency": "USD",
                "full_name": "Expense Admin",
                "email": "admin@example.com",
                "company_name": COMPANY,
                "company_abbr": ABBR,
                "chart_of_accounts": "Standard",
                "fy_start_date": "2026-01-01",
                "fy_end_date": "2026-12-31",
                "setup_demo": 0,
            }
            call(
                client,
                "POST",
                "/api/method/frappe.desk.page.setup_wizard.setup_wizard.setup_complete",
                json={"args": json.dumps(args)},
            )
            print(f"setup wizard done: company {COMPANY}")
        else:
            print("setup already complete")

        existing = call(
            client,
            "GET",
            "/api/resource/Account",
            params={"filters": json.dumps([["name", "=", LIABILITY]])},
        )["data"]
        if not existing:
            call(
                client,
                "POST",
                "/api/resource/Account",
                json={
                    "account_name": "Expense Claims Payable",
                    "parent_account": f"Current Liabilities - {ABBR}",
                    "company": COMPANY,
                    "root_type": "Liability",
                    "is_group": 0,
                },
            )
            print(f"created account {LIABILITY}")
        else:
            print(f"account {LIABILITY} exists")

        if OUTPUT.exists():
            print(f"credentials already in {OUTPUT}")
            return
        secret = call(
            client,
            "POST",
            "/api/method/frappe.core.doctype.user.user.generate_keys",
            json={"user": ADMIN_USER},
        )["message"]["api_secret"]  # type: ignore[index]
        user = call(client, "GET", f"/api/resource/User/{ADMIN_USER}")["data"]
        OUTPUT.parent.mkdir(parents=True, exist_ok=True)
        OUTPUT.write_text(
            json.dumps(
                {
                    "ERPNEXT_URL": URL,
                    "ERPNEXT_API_KEY": user["api_key"],  # type: ignore[index]
                    "ERPNEXT_API_SECRET": secret,
                    "ERPNEXT_COMPANY": COMPANY,
                    "ERPNEXT_CREDIT_ACCOUNT": LIABILITY,
                    "ERPNEXT_COST_CENTER": f"Main - {ABBR}",
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        print(f"API key generated; credentials written to {OUTPUT}")


if __name__ == "__main__":
    main()
