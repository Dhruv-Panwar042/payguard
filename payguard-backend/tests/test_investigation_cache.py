import requests

from app.services import investigator
from app.services.investigator import (
    Confidence, InvestigationResult, InvestigatorError, RootCause,
)


class FakeResponse:
    def __init__(self, records):
        self._records = records

    def raise_for_status(self):
        pass

    def json(self):
        return self._records


def make_payment(client, key="cache-key"):
    response = client.post("/payments", json={
        "idempotency_key": key,
        "from_account_id": 1,
        "to_account_id": 2,
        "amount": 50.00,
        "description": "Cache test",
    })
    return response.json()["id"]


def provider_status(monkeypatch, txn_id, status):
    records = [{"transaction_id": txn_id, "amount": 50.0, "status": status, "last_event_at": None}]
    monkeypatch.setattr(requests, "get", lambda *a, **k: FakeResponse(records))


def fake_result():
    return InvestigationResult(
        root_cause=RootCause.HEALTHY,
        needs_attention=False,
        confidence=Confidence.HIGH,
        summary="Test summary.",
        explanation="Test explanation.",
        evidence_cited=["statuses_agree: true"],
        recommended_action="No action needed.",
    )


def test_second_investigation_is_served_from_cache(client, monkeypatch):
    txn_id = make_payment(client)
    provider_status(monkeypatch, txn_id, "succeeded")

    calls = []
    monkeypatch.setattr(investigator, "investigate", lambda evidence: calls.append(1) or fake_result())

    first = client.post(f"/investigate/{txn_id}").json()
    second = client.post(f"/investigate/{txn_id}").json()

    assert len(calls) == 1
    assert first["cached"] is False
    assert second["cached"] is True
    assert first["investigation"] == second["investigation"]


def test_changed_transaction_is_investigated_again(client, monkeypatch):
    txn_id = make_payment(client)
    calls = []
    monkeypatch.setattr(investigator, "investigate", lambda evidence: calls.append(1) or fake_result())

    provider_status(monkeypatch, txn_id, "processing")
    client.post(f"/investigate/{txn_id}")

    provider_status(monkeypatch, txn_id, "succeeded")  # the state changed
    again = client.post(f"/investigate/{txn_id}").json()

    assert len(calls) == 2
    assert again["cached"] is False


def test_failed_investigation_is_not_cached(client, monkeypatch):
    txn_id = make_payment(client)
    provider_status(monkeypatch, txn_id, "succeeded")

    calls = []

    def flaky(evidence):
        calls.append(1)
        if len(calls) == 1:
            raise InvestigatorError("Gemini is overloaded. Try again shortly.", 503)
        return fake_result()

    monkeypatch.setattr(investigator, "investigate", flaky)

    assert client.post(f"/investigate/{txn_id}").status_code == 503
    retry = client.post(f"/investigate/{txn_id}")

    assert retry.status_code == 200
    assert retry.json()["cached"] is False
    assert len(calls) == 2


def test_unknown_transaction_returns_404(client):
    assert client.post("/investigate/999").status_code == 404