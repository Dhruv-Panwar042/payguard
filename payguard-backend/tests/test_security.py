def body(key="sec-key"):
    return {
        "idempotency_key": key,
        "from_account_id": 1,
        "to_account_id": 2,
        "amount": 10.00,
        "description": "Security test",
    }


def webhook(txn_id):
    return {
        "event_id": "sec-evt",
        "transaction_id": txn_id,
        "status": "succeeded",
        "event_timestamp": "2026-01-01T10:00:00",
    }


def test_writes_are_open_when_no_token_is_configured(client):
    assert client.post("/payments", json=body()).status_code == 200


def test_payment_requires_token_when_configured(client, monkeypatch):
    monkeypatch.setenv("ADMIN_TOKEN", "secret")

    assert client.post("/payments", json=body()).status_code == 401
    wrong = client.post("/payments", json=body(), headers={"X-Admin-Token": "wrong"})
    assert wrong.status_code == 401
    right = client.post("/payments", json=body(), headers={"X-Admin-Token": "secret"})
    assert right.status_code == 200


def test_webhook_requires_token_when_configured(client, monkeypatch):
    txn_id = client.post("/payments", json=body("sec-key-2")).json()["id"]  # created before the token is set
    monkeypatch.setenv("ADMIN_TOKEN", "secret")

    assert client.post("/webhooks/provider", json=webhook(txn_id)).status_code == 401
    ok = client.post("/webhooks/provider", json=webhook(txn_id), headers={"X-Admin-Token": "secret"})
    assert ok.status_code == 200
    assert ok.json()["result"] == "processed"


def test_pages_stay_open_when_token_is_configured(client, monkeypatch):
    monkeypatch.setenv("ADMIN_TOKEN", "secret")

    assert client.get("/").status_code == 200
    assert client.get("/dashboard").status_code == 200