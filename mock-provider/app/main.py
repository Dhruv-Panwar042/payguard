import asyncio
import uuid
from datetime import datetime, timedelta
from fastapi import FastAPI
from pydantic import BaseModel
import requests

app = FastAPI(title="Mock Payment Provider")

PAYGUARD_WEBHOOK_URL = "http://127.0.0.1:8000/webhooks/provider"

# The provider's own record of every charge it has handled.
# Key: transaction_id. Lives in memory, so it resets when this server restarts.
provider_records = {}


class ChargeRequest(BaseModel):
    transaction_id: int
    amount: float
    simulate_duplicate_webhook: bool = False
    simulate_dropped_webhook: bool = False
    simulate_delay_seconds: int = 0


def update_record(transaction_id: int, status: str, event_timestamp: datetime):
    """Update the provider's record, but never let an older event overwrite a newer one."""
    current = provider_records.get(transaction_id)
    if current and current["last_event_at"] and event_timestamp <= current["last_event_at"]:
        return
    provider_records[transaction_id] = {
        "transaction_id": transaction_id,
        "amount": current["amount"] if current else None,
        "status": status,
        "last_event_at": event_timestamp,
    }


async def send_webhook(event_id: str, transaction_id: int, status: str, delay: int = 0,
                       event_timestamp=None, deliver: bool = True):
    if delay > 0:
        await asyncio.sleep(delay)

    ts = event_timestamp or datetime.utcnow()

    # The provider knows the outcome whether or not the webhook gets delivered
    update_record(transaction_id, status, ts)

    if not deliver:
        print(f"[chaos] Webhook for transaction {transaction_id} deliberately dropped")
        return

    payload = {
        "event_id": event_id,
        "transaction_id": transaction_id,
        "status": status,
        "event_timestamp": ts.isoformat(),
    }
    try:
        requests.post(PAYGUARD_WEBHOOK_URL, json=payload, timeout=5)
    except requests.exceptions.RequestException as e:
        print(f"Failed to send webhook: {e}")


@app.post("/charge")
async def charge(request: ChargeRequest):
    event_id = str(uuid.uuid4())
    base_delay = request.simulate_delay_seconds if request.simulate_delay_seconds else 2
    deliver = not request.simulate_dropped_webhook

    # Record the charge immediately as "processing"
    provider_records[request.transaction_id] = {
        "transaction_id": request.transaction_id,
        "amount": request.amount,
        "status": "processing",
        "last_event_at": None,
    }

    asyncio.create_task(
        send_webhook(event_id, request.transaction_id, "succeeded", delay=base_delay, deliver=deliver)
    )

    if request.simulate_duplicate_webhook:
        asyncio.create_task(
            send_webhook(event_id, request.transaction_id, "succeeded", delay=base_delay + 1, deliver=deliver)
        )

    return {
        "status": "processing",
        "event_id": event_id,
        "message": "Charge accepted, webhook will follow" if deliver
        else "Charge accepted, webhook will be dropped"
    }


@app.post("/charge-out-of-order-test")
async def charge_out_of_order_test(request: ChargeRequest):
    event_id_1 = str(uuid.uuid4())
    event_id_2 = str(uuid.uuid4())

    now = datetime.utcnow()
    earlier_event_time = now
    later_event_time = now + timedelta(seconds=5)

    provider_records[request.transaction_id] = {
        "transaction_id": request.transaction_id,
        "amount": request.amount,
        "status": "processing",
        "last_event_at": None,
    }

    # The later-timestamped event arrives first, the earlier one arrives second
    asyncio.create_task(
        send_webhook(event_id_2, request.transaction_id, "failed", delay=1, event_timestamp=later_event_time)
    )
    asyncio.create_task(
        send_webhook(event_id_1, request.transaction_id, "succeeded", delay=3, event_timestamp=earlier_event_time)
    )

    return {
        "message": "Two webhooks scheduled: later-timestamped event arrives first, earlier-timestamped event arrives second",
        "event_id_1_earlier": event_id_1,
        "event_id_2_later": event_id_2,
    }


@app.get("/records")
def get_records():
    """Lets PayGuard ask: what does the provider think happened to each charge?"""
    return list(provider_records.values())


@app.get("/")
def health_check():
    return {"status": "Mock Payment Provider is running"}