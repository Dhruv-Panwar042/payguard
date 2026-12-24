import requests


class FakeResponse:
    def __init__(self, records):
        self._records = records

    def raise_for_status(self):
        pass

    def json(self):
        return self._records


def make_payment(client, key="dash-key", amount=50.00):
    response = client.post("/payments", json={
        "idempotency_key": key,
        "from_account_id": 1,
        "to_account_id": 2,
        "amount": amount,
        "description": "Dashboard test",
    })
    return response.json()["id"]


def provider_returns(monkeypatch, records):
    monkeypatch.setattr(requests, "get", lambda *args, **kwargs: FakeResponse(records))


def test_dashboard_page_is_served(client):
    response = client.get("/dashboard")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert "PayGuard" in response.text


def test_transactions_list_when_provider_is_down(client, monkeypatch):
    make_payment(client)

    def down(*args, **kwargs):
        raise requests.exceptions.ConnectionError("provider down")

    monkeypatch.setattr(requests, "get", down)

    data = client.get("/transactions").json()
    assert data["provider_reachable"] is False
    assert data["summary"]["total"] == 1
    assert data["transactions"][0]["reconciliation"] == "provider_unreachable"


def test_transaction_matches_when_both_sides_agree(client, monkeypatch):
    txn_id = make_payment(client)
    client.post("/webhooks/provider", json={
        "event_id": "dash-evt-1",
        "transaction_id": txn_id,
        "status": "succeeded",
        "event_timestamp": "2026-01-01T10:00:00",
    })
    provider_returns(monkeypatch, [
        {"transaction_id": txn_id, "amount": 50.0, "status": "succeeded", "last_event_at": None}
    ])

    data = client.get("/transactions").json()
    assert data["summary"] == {"total": 1, "matched": 1, "in_flight": 0, "needs_attention": 0}
    assert data["transactions"][0]["reconciliation"] == "matched"


def test_dropped_webhook_shows_as_status_mismatch(client, monkeypatch):
    txn_id = make_payment(client)
    provider_returns(monkeypatch, [
        {"transaction_id": txn_id, "amount": 50.0, "status": "succeeded", "last_event_at": None}
    ])

    data = client.get("/transactions").json()
    assert data["transactions"][0]["reconciliation"] == "status_mismatch"
    assert data["summary"]["needs_attention"] == 1