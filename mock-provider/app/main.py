import asyncio
import hmac
import json
import os
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel
import requests

app = FastAPI(title="Mock Payment Provider")

# Base address of PayGuard. Defaults to the local backend.
PAYGUARD_URL = os.getenv("PAYGUARD_URL", "http://127.0.0.1:8000").rstrip("/")
PAYGUARD_WEBHOOK_URL = PAYGUARD_URL + "/webhooks/provider"

# File storage, used when PROVIDER_DATABASE_URL is not set (local development).
RECORDS_FILE = Path(__file__).resolve().parent.parent / "data" / "provider_records.json"


def require_admin(x_admin_token: str | None = Header(default=None)):
    """Protect write endpoints when ADMIN_TOKEN is set. Allowed freely when it is not set."""
    expected = os.getenv("ADMIN_TOKEN", "")
    if not expected:
        return
    if not x_admin_token or not hmac.compare_digest(x_admin_token.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="Missing or invalid admin token")


# ---------------------------------------------------------------- storage
def _database_url():
    url = os.getenv("PROVIDER_DATABASE_URL", "")
    if not url:
        return None
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg2://" + url[len(prefix):]
    return url


DB_URL = _database_url()
engine = None
if DB_URL:
    # Imported only when a database is configured, so file mode needs no extra packages.
    from sqlalchemy import create_engine, text

    engine = create_engine(DB_URL, pool_pre_ping=True)
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE IF NOT EXISTS provider_records ("
            "transaction_id INTEGER PRIMARY KEY, "
            "amount DOUBLE PRECISION, "
            "status TEXT NOT NULL, "
            "last_event_at TIMESTAMP)"
        ))

UPSERT_SQL = (
    "INSERT INTO provider_records (transaction_id, amount, status, last_event_at) "
    "VALUES (:transaction_id, :amount, :status, :last_event_at) "
    "ON CONFLICT (transaction_id) DO UPDATE SET "
    "amount = EXCLUDED.amount, status = EXCLUDED.status, last_event_at = EXCLUDED.last_event_at"
)


def load_records() -> dict:
    if engine is not None:
        with engine.connect() as conn:
            rows = conn.execute(text(
                "SELECT transaction_id, amount, status, last_event_at FROM provider_records"
            )).all()
        return {
            r.transaction_id: {
                "transaction_id": r.transaction_id,
                "amount": r.amount,
                "status": r.status,
                "last_event_at": r.last_event_at,
            }
            for r in rows
        }

    if not RECORDS_FILE.exists():
        return {}
    try:
        raw = json.loads(RECORDS_FILE.read_text())
    except (json.JSONDecodeError, OSError):
        return {}
    records = {}
    for key, rec in raw.items():
        rec["last_event_at"] = (
            datetime.fromisoformat(rec["last_event_at"]) if rec["last_event_at"] else None
        )
        records[int(key)] = rec
    return records


def _save_file():
    RECORDS_FILE.parent.mkdir(parents=True, exist_ok=True)
    serializable = {
        str(key): {
            **rec,
            "last_event_at": rec["last_event_at"].isoformat() if rec["last_event_at"] else None,
        }
        for key, rec in provider_records.items()
    }
    RECORDS_FILE.write_text(json.dumps(serializable, indent=2))


def persist(record: dict):
    """Save one record (database mode) or the whole set (file mode)."""
    if engine is None:
        _save_file()
        return
    with engine.begin() as conn:
        conn.execute(text(UPSERT_SQL), record)


def persist_clear():
    if engine is None:
        _save_file()
        return
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM provider_records"))


# The provider's own record of every charge it has handled (key: transaction_id)
provider_records = load_records()


# ------------------------------------------------------------ application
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
    persist(provider_records[transaction_id])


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
    # Send the shared secret so PayGuard's protected webhook endpoint accepts this call
    headers = {}
    token = os.getenv("ADMIN_TOKEN", "")
    if token:
        headers["X-Admin-Token"] = token
    try:
        requests.post(PAYGUARD_WEBHOOK_URL, json=payload, headers=headers, timeout=5)
    except requests.exceptions.RequestException as e:
        print(f"Failed to send webhook: {e}")


@app.post("/charge", dependencies=[Depends(require_admin)])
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
    persist(provider_records[request.transaction_id])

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


@app.post("/charge-out-of-order-test", dependencies=[Depends(require_admin)])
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
    persist(provider_records[request.transaction_id])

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


@app.post("/reset", dependencies=[Depends(require_admin)])
def reset_records():
    """Clears the provider's records, for starting a clean demo."""
    provider_records.clear()
    persist_clear()
    return {"message": "Provider records cleared"}


@app.get("/")
def health_check():
    return {
        "status": "Mock Payment Provider is running",
        "storage": "database" if engine is not None else "file",
    }