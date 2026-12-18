from app.models.models import Transaction, LedgerEntry
from app.redis_client import redis_client


def payment_body(key="test-key", amount=50.00, description="Test payment"):
    return {
        "idempotency_key": key,
        "from_account_id": 1,
        "to_account_id": 2,
        "amount": amount,
        "description": description,
    }


def test_same_request_twice_returns_same_transaction(client, db):
    first = client.post("/payments", json=payment_body())
    second = client.post("/payments", json=payment_body())

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json()["id"] == second.json()["id"]

    # No duplicate rows were created
    assert db.query(Transaction).count() == 1
    assert db.query(LedgerEntry).count() == 2


def test_reused_key_with_different_amount_is_rejected(client, db):
    client.post("/payments", json=payment_body(amount=20.00))
    response = client.post("/payments", json=payment_body(amount=200.00))

    assert response.status_code == 409
    assert db.query(Transaction).count() == 1


def test_reworded_description_is_not_a_conflict(client):
    first = client.post("/payments", json=payment_body(description="Original"))
    second = client.post("/payments", json=payment_body(description="Reworded"))

    assert second.status_code == 200
    assert first.json()["id"] == second.json()["id"]


def test_duplicate_is_still_caught_when_redis_is_empty(client, db):
    first = client.post("/payments", json=payment_body())

    # Wipe the fast layer, so only the PostgreSQL check can catch the duplicate
    redis_client.flushdb()

    second = client.post("/payments", json=payment_body())

    assert second.status_code == 200
    assert first.json()["id"] == second.json()["id"]
    assert db.query(Transaction).count() == 1