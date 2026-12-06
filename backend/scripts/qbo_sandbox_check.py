"""Connect a real Intuit sandbox company to a local PartTrail, before the web screens exist.

    python scripts/qbo_sandbox_check.py --site http://demo.localhost:8000 --email you@example.com

It signs in through the API (asking for your password and authenticator code), prints the
Intuit sign-in link, and finishes the connection with the address your browser lands on.
See docs/quickbooks-sandbox-test.md.
"""

from __future__ import annotations

import argparse
import getpass
import sys

import httpx


def ask_code(prompt: str = "6-digit code from your authenticator app: ") -> str:
    return input(prompt).strip()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--site", required=True, help="e.g. http://demo.localhost:8000")
    parser.add_argument("--email", required=True)
    args = parser.parse_args()

    with httpx.Client(base_url=args.site, timeout=30) as http:
        r = http.post(
            "/api/auth/login",
            json={"email": args.email, "password": getpass.getpass("Password: ")},
        )
        if r.status_code != 200:
            print("Sign-in failed:", r.json().get("detail"))
            return 1
        state, csrf = r.json()["status"], r.json()["csrf_token"]

        if state == "mfa_setup_required":
            setup = http.post("/api/auth/2fa/setup", headers={"X-CSRF-Token": csrf}).json()
            print("\nAdd this key to your authenticator app (Google Authenticator, Authy, ...):")
            print("   ", setup["secret"])
            r = http.post(
                "/api/auth/2fa/enable",
                json={"code": ask_code()},
                headers={"X-CSRF-Token": csrf},
            )
        elif state == "mfa_required":
            r = http.post(
                "/api/auth/login/verify",
                json={"code": ask_code()},
                headers={"X-CSRF-Token": csrf},
            )
        if r.status_code != 200:
            print("2FA failed:", r.json().get("detail"))
            return 1
        csrf = r.json()["csrf_token"]

        r = http.post("/api/integrations/quickbooks/connect", headers={"X-CSRF-Token": csrf})
        if r.status_code != 200:
            print("Could not start connecting:", r.json().get("detail"))
            return 1
        print("\n1. Open this link in your browser and approve the sandbox company:\n")
        print("   ", r.json()["authorize_url"])
        print(
            "\n2. Your browser ends on a page saying 'Please sign in'. That's expected:\n"
            "   copy the full address from the address bar and paste it here."
        )
        finish_url = input("\nAddress: ").strip()
        r = http.get(finish_url, follow_redirects=False)
        print("\nResult:", r.headers.get("location", r.text))

        status = http.get("/api/integrations/quickbooks").json()
        print("Status:", status["status"], "|", status.get("company_name") or "")
        return 0 if status["status"] == "connected" else 1


if __name__ == "__main__":
    sys.exit(main())
