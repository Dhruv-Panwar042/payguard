from pydantic import BaseModel
from decimal import Decimal
from datetime import datetime


class TransactionCreateRequest(BaseModel):
    idempotency_key: str
    from_account_id: int
    to_account_id: int
    amount: Decimal
    description: str | None = None


class TransactionResponse(BaseModel):
    id: int
    idempotency_key: str
    status: str
    description: str | None
    created_at: datetime

    class Config:
        from_attributes = True

class WebhookPayload(BaseModel):
    event_id: str
    transaction_id: int
    status: str
    event_timestamp: datetime