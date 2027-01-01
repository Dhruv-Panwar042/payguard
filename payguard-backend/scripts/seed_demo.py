import os
import sys
import time
from pathlib import Path

import requests

# Let this script import the app when run as: python scripts\seed_demo.py
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.database import SessionLocal  # noqa: E402
from app.models.models import Account  # noqa: E402

BACKEND = os.getenv("PAYGUARD_URL", "http://127.0.0.1:8000").rstrip("/")
PROVIDER = os.getenv("PROVIDER_URL", "http://127.0.0.1:8001").rstrip("/")
TOKEN = os.getenv("ADMIN_TOKEN", "")
HEADERS = {"X-Admin-Token": TOKEN} if TOKEN else {}

# (idempotency key, amount, what the provider does)
SCENARIOS = [
    ("demo-coffee-order", 4.50, "ok"),
    ("demo-laptop-purchase", 899.00, "ok"),
    ("demo-monthly-subscription", 15.00, "ok"),
    ("demo-dropped-webhook", 120.00, "dropped"),
    ("demo-failed-payment", 60.00, "failed"),
    ("demo-never-charged", 35.00, "not_charged"),
    ("demo-amount-mismatch", 50.00, "wrong_amount"),
]

EXPECTED = {
    "ok": "matched",
    "dropped": "status_mismatch",
    "failed": "matched",
    "not_charged": "missing_at_provider",
    "wrong_amount": "amount_mismatch",
}


def ensure_accounts():
    db = SessionLocal()
    try:
        ids = {a.id for a in db.query(Account).all()}
        if not ids:
            db.add_all([
                Account(name="Customer A", account_type="customer"),
                Account(name="Merchant B", account_type="merchant"),
            ])
            db.commit()
            print("Created accounts 1 and 2")
        elif not {1, 2} <= ids:
            raise SystemExit("Accounts exist but ids 1 and 2 are missing. Fix the accounts table first.")
    finally:
        db.close()


def post(url, body):
    response = requests.post(url, json=body, headers=HEADERS, timeout=15)
    response.raise_for_status()
    return response.json()


def seed_one(key, amount, mode):
    txn = post(BACKEND + "/payments", {
        "idempotency_key": key,
        "from_account_id": 1,
        "to_account_id": 2,
        "amount": amount,
        "description": key.replace("demo-", "").replace("-", " "),
    })
    txn_id = txn["id"]

    if mode == "not_charged":
        return txn_id
    if mode == "failed":
        post(PROVIDER + "/charge-out-of-order-test", {"transaction_id": txn_id, "amount": amount})
        return txn_id

    charged = 500.0 if mode == "wrong_amount" else amount
    post(PROVIDER + "/charge", {
        "transaction_id": txn_id,
        "amount": charged,
        "simulate_dropped_webhook": mode == "dropped",
        "simulate_delay_seconds": 1,
    })
    return txn_id


def list_transactions():
    response = requests.get(BACKEND + "/transactions", timeout=15)
    response.raise_for_status()
    return response.json()["transactions"]


def main():
    for name, url in (("PayGuard", BACKEND), ("Mock provider", PROVIDER)):
        try:
            requests.get(url + "/", timeout=5).raise_for_status()
        except requests.exceptions.RequestException:
            raise SystemExit(f"{name} is not reachable at {url}. Start it and try again.")

    ensure_accounts()

    existing = {t["idempotency_key"] for t in list_transactions()}
    seeded = []
    for key, amount, mode in SCENARIOS:
        if key in existing:
            print(f"skip   {key} (already exists)")
            continue
        txn_id = seed_one(key, amount, mode)
        seeded.append((key, mode))
        print(f"seeded {key} -> transaction {txn_id}")

    if seeded:
        print("\nWaiting for webhooks to arrive...")
        time.sleep(8)

    by_key = {t["idempotency_key"]: t for t in list_transactions()}
    print("\nResult")
    problems = 0
    for key, _, mode in SCENARIOS:
        row = by_key.get(key)
        actual = row["reconciliation"] if row else "missing"
        ok = actual == EXPECTED[mode]
        problems += 0 if ok else 1
        print(f"  {'OK   ' if ok else 'CHECK'} {key:28} {actual}")
    print("\nAll scenarios look right." if not problems else f"\n{problems} scenario(s) need a look.")


if __name__ == "__main__":
    try:
        main()
    except requests.exceptions.HTTPError as e:
        raise SystemExit(f"Request failed: {e.response.status_code} {e.response.text[:200]}")