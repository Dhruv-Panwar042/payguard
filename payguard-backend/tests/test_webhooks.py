from app.models.models import Transaction, LedgerEntry, WebhookEvent, EntryType


def make_payment(client, key="webhook-key", amount=50.00):
    response = client.post("/payments", json={
        "idempotency_key": key,
        "from_account_id": 1,
        "to_account_id": 2,
        "amount": amount,
        "description": "Webhook test",
    })
    return response.json()["id"]


def webhook_body(event_id, transaction_id, status, timestamp):
    return {
        "event_id": event_id,
        "transaction_id": transaction_id,
        "status": status,
        "event_timestamp": timestamp,
    }


def net_effect(db, transaction_id, account_id):
    """Credits minus debits for one account within one transaction."""
    entries = (
        db.query(LedgerEntry)
        .filter(LedgerEntry.transaction_id == transaction_id,
                LedgerEntry.account_id == account_id)
        .all()
    )
    credits = sum(e.amount for e in entries if e.entry_type == EntryType.CREDIT)
    debits = sum(e.amount for e in entries if e.entry_type == EntryType.DEBIT)
    return credits - debits


def test_duplicate_webhook_is_ignored(client, db):
    txn_id = make_payment(client)
    body = webhook_body("evt-1", txn_id, "succeeded", "2026-01-01T10:00:00")

    first = client.post("/webhooks/provider", json=body)
    second = client.post("/webhooks/provider", json=body)

    assert first.json()["result"] == "processed"
    assert second.json()["result"] == "duplicate_ignored"
    assert db.query(WebhookEvent).count() == 1
    assert db.query(Transaction).filter(Transaction.id == txn_id).one().status == "succeeded"


def test_out_of_order_webhook_is_rejected_as_stale(client, db):
    txn_id = make_payment(client)

    # The newer event arrives first...
    newer = webhook_body("evt-newer", txn_id, "failed", "2026-01-01T10:00:05")
    # ...then the older event arrives late
    older = webhook_body("evt-older", txn_id, "succeeded", "2026-01-01T10:00:00")

    client.post("/webhooks/provider", json=newer)
    late = client.post("/webhooks/provider", json=older)

    assert late.json()["result"] == "stale_ignored"
    assert db.query(Transaction).filter(Transaction.id == txn_id).one().status == "failed"
    # Both events are logged for audit, but only one changed the status
    assert db.query(WebhookEvent).count() == 2
    # The stale event must not have touched the ledger: original pair plus one reversal pair
    assert db.query(LedgerEntry).filter(LedgerEntry.transaction_id == txn_id).count() == 4


def test_failed_payment_reverses_the_ledger(client, db):
    txn_id = make_payment(client, amount=50.00)

    response = client.post("/webhooks/provider",
                           json=webhook_body("evt-fail", txn_id, "failed", "2026-01-01T10:00:00"))

    assert response.json()["ledger_action"] == "reversed"
    assert db.query(LedgerEntry).filter(LedgerEntry.transaction_id == txn_id).count() == 4

    # Money must net to zero for both accounts, and the history is kept
    assert net_effect(db, txn_id, 1) == 0
    assert net_effect(db, txn_id, 2) == 0


def test_corrected_failure_restores_the_ledger(client, db):
    txn_id = make_payment(client, amount=50.00)

    client.post("/webhooks/provider",
                json=webhook_body("evt-a", txn_id, "failed", "2026-01-01T10:00:00"))
    response = client.post("/webhooks/provider",
                           json=webhook_body("evt-b", txn_id, "succeeded", "2026-01-01T10:00:10"))

    assert response.json()["ledger_action"] == "restored"
    assert db.query(Transaction).filter(Transaction.id == txn_id).one().status == "succeeded"
    assert db.query(LedgerEntry).filter(LedgerEntry.transaction_id == txn_id).count() == 6
    # Money has moved again: account 1 paid out, account 2 received
    assert net_effect(db, txn_id, 1) == -50
    assert net_effect(db, txn_id, 2) == 50


def test_webhook_for_unknown_transaction_is_an_error(client, db):
    response = client.post("/webhooks/provider",
                           json=webhook_body("evt-x", 999, "succeeded", "2026-01-01T10:00:00"))

    assert response.json()["result"] == "error"
    assert db.query(WebhookEvent).count() == 0