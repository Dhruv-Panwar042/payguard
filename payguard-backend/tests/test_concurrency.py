import threading
from concurrent.futures import ThreadPoolExecutor

from fastapi.testclient import TestClient

from app.main import app
from app.models.models import Transaction, LedgerEntry, WebhookEvent

N = 20  # how many requests fire at the same instant


def fire_together(path, bodies):
    """Send every body to `path` at the same moment and return all the responses."""
    barrier = threading.Barrier(len(bodies))

    def send(body):
        client = TestClient(app)  # each thread gets its own client
        barrier.wait(timeout=15)  # nobody starts until everybody is ready
        return client.post(path, json=body)

    with ThreadPoolExecutor(max_workers=len(bodies)) as pool:
        return list(pool.map(send, bodies))


def payment_body(key, amount=50.00):
    return {
        "idempotency_key": key,
        "from_account_id": 1,
        "to_account_id": 2,
        "amount": amount,
        "description": "Concurrency test",
    }


def test_identical_payments_create_exactly_one_transaction(db):
    responses = fire_together("/payments", [payment_body("race-1")] * N)

    assert all(r.status_code == 200 for r in responses)
    assert len({r.json()["id"] for r in responses}) == 1
    assert db.query(Transaction).count() == 1
    assert db.query(LedgerEntry).count() == 2
    print(f"\n{N} identical simultaneous payments -> 1 transaction, 2 ledger entries")


def test_same_key_with_different_amounts_still_creates_one_transaction(db):
    bodies = [payment_body("race-2", amount=20.00 if i % 2 == 0 else 200.00) for i in range(N)]
    responses = fire_together("/payments", bodies)

    statuses = {r.status_code for r in responses}
    assert statuses <= {200, 409}
    assert len({r.json()["id"] for r in responses if r.status_code == 200}) == 1
    assert db.query(Transaction).count() == 1
    assert db.query(LedgerEntry).count() == 2


def test_identical_webhooks_are_processed_exactly_once(client, db):
    txn_id = client.post("/payments", json=payment_body("race-3")).json()["id"]
    body = {"event_id": "evt-same", "transaction_id": txn_id,
            "status": "succeeded", "event_timestamp": "2026-01-01T10:00:00"}

    responses = fire_together("/webhooks/provider", [body] * N)
    results = [r.json()["result"] for r in responses]

    assert results.count("processed") == 1
    assert results.count("duplicate_ignored") == N - 1
    assert db.query(WebhookEvent).count() == 1
    print(f"\n{N} identical simultaneous webhooks -> 1 processed, {N - 1} ignored")


def test_simultaneous_failure_webhooks_reverse_the_ledger_only_once(client, db):
    txn_id = client.post("/payments", json=payment_body("race-4")).json()["id"]
    bodies = [
        {"event_id": f"evt-{i}", "transaction_id": txn_id,
         "status": "failed", "event_timestamp": f"2026-01-01T10:00:{i:02d}"}
        for i in range(N)
    ]

    responses = fire_together("/webhooks/provider", bodies)

    reversals = sum(1 for r in responses if r.json().get("ledger_action") == "reversed")
    assert reversals == 1
    # Original pair plus exactly one reversing pair
    assert db.query(LedgerEntry).filter(LedgerEntry.transaction_id == txn_id).count() == 4
    assert db.query(WebhookEvent).count() == N