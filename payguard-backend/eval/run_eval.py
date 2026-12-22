import json
import time
import uuid
from datetime import datetime
from pathlib import Path

import requests

PAYGUARD = "http://127.0.0.1:8000"
PROVIDER = "http://127.0.0.1:8001"
REPEATS = 3
PAUSE_BETWEEN_CALLS = 8  # seconds, to stay under the Gemini free-tier rate limit


def new_payment(amount=50.0):
    r = requests.post(f"{PAYGUARD}/payments", json={
        "idempotency_key": f"eval-{uuid.uuid4()}",
        "from_account_id": 1,
        "to_account_id": 2,
        "amount": amount,
        "description": "Evaluation run",
    }, timeout=10)
    r.raise_for_status()
    return r.json()["id"]


def charge(txn_id, amount=50.0, **flags):
    body = {"transaction_id": txn_id, "amount": amount, "simulate_delay_seconds": 1, **flags}
    requests.post(f"{PROVIDER}/charge", json=body, timeout=10).raise_for_status()


def scenario_healthy():
    txn = new_payment()
    charge(txn)
    time.sleep(5)
    return txn


def scenario_dropped():
    txn = new_payment()
    charge(txn, simulate_dropped_webhook=True)
    time.sleep(5)
    return txn


def scenario_failed():
    txn = new_payment()
    requests.post(f"{PROVIDER}/charge-out-of-order-test",
                  json={"transaction_id": txn, "amount": 50.0}, timeout=10).raise_for_status()
    time.sleep(7)
    return txn


def scenario_not_charged():
    return new_payment()


def scenario_in_progress():
    txn = new_payment()
    charge(txn, simulate_delay_seconds=45)
    time.sleep(1)
    return txn


def scenario_amount_mismatch():
    txn = new_payment(amount=50.0)
    charge(txn, amount=500.0)
    time.sleep(5)
    return txn


# (name, expected root cause, should a person act?, how to build it)
SCENARIOS = [
    ("healthy", "healthy", False, scenario_healthy),
    ("dropped", "webhook_not_delivered", True, scenario_dropped),
    ("failed", "payment_failed_reversed", False, scenario_failed),
    ("not_charged", "charge_not_at_provider", True, scenario_not_charged),
    ("in_progress", "in_progress", False, scenario_in_progress),
    ("amount_mismatch", "amount_mismatch", True, scenario_amount_mismatch),
]


def check_servers():
    for name, url in (("PayGuard", PAYGUARD), ("Mock provider", PROVIDER)):
        try:
            requests.get(url + "/", timeout=5).raise_for_status()
        except requests.exceptions.RequestException:
            raise SystemExit(f"{name} is not reachable at {url}. Start it and try again.")


def main():
    check_servers()
    results = []

    for name, expected, expected_attention, build in SCENARIOS:
        for run in range(1, REPEATS + 1):
            txn = build()
            entry = {"scenario": name, "run": run, "transaction_id": txn,
                     "expected": expected, "expected_needs_attention": expected_attention}
            try:
                r = requests.post(f"{PAYGUARD}/investigate/{txn}", timeout=90)
                if r.status_code != 200:
                    entry.update(got=None, error=f"HTTP {r.status_code}: {r.text[:150]}")
                else:
                    inv = r.json()["investigation"]
                    entry.update(
                        got=inv["root_cause"],
                        confidence=inv["confidence"],
                        needs_attention=inv["needs_attention"],
                        recommended_action=inv["recommended_action"],
                    )
            except requests.exceptions.RequestException as e:
                entry.update(got=None, error=str(e)[:150])

            entry["correct"] = entry.get("got") == expected
            results.append(entry)
            mark = "OK  " if entry["correct"] else "FAIL"
            print(f"{mark} {name:16} run {run}: expected {expected}, got {entry.get('got')}"
                  + (f"  [{entry['error']}]" if "error" in entry else ""))
            time.sleep(PAUSE_BETWEEN_CALLS)

    print("\nResults by scenario")
    for name, expected, _, _ in SCENARIOS:
        rows = [r for r in results if r["scenario"] == name]
        print(f"  {name:16} {sum(r['correct'] for r in rows)}/{len(rows)}")

    answered = [r for r in results if r.get("got")]
    correct = sum(r["correct"] for r in results)
    attention_right = sum(r["needs_attention"] == r["expected_needs_attention"] for r in answered)
    print(f"\nRoot cause correct:     {correct}/{len(results)}")
    print(f"needs_attention right:  {attention_right}/{len(answered)}")
    print(f"Calls that errored:     {len(results) - len(answered)}")

    out = Path(__file__).parent / "results.json"
    out.write_text(json.dumps({"run_at": datetime.utcnow().isoformat(), "results": results}, indent=2))
    print(f"\nFull results saved to {out}")


if __name__ == "__main__":
    main()