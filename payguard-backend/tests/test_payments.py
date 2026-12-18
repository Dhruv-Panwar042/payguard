from app.models.models import LedgerEntry, EntryType


def payment_body(key="test-key", amount=50.00):
    return {
        "idempotency_key": key,
        "from_account_id": 1,
        "to_account_id": 2,
        "amount": amount,
        "description": "Test payment",
    }


def test_health_check(client):
    response = client.get("/")
    assert response.status_code == 200
    assert response.json() == {"status": "PayGuard is running"}


def test_payment_creates_balanced_ledger_entries(client, db):
    response = client.post("/payments", json=payment_body(amount=50.00))
    assert response.status_code == 200

    transaction_id = response.json()["id"]
    entries = db.query(LedgerEntry).filter(LedgerEntry.transaction_id == transaction_id).all()

    assert len(entries) == 2
    types = {entry.entry_type for entry in entries}
    assert types == {EntryType.DEBIT, EntryType.CREDIT}
    assert all(entry.amount == 50 for entry in entries)