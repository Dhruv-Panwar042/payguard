from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.schemas.schemas import TransactionCreateRequest, TransactionResponse, WebhookPayload
from app.services.ledger_service import create_transaction, IdempotencyConflict
from app.services.webhook_service import process_webhook
from app.services.reconciliation_service import run_reconciliation

router = APIRouter()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@router.post("/payments", response_model=TransactionResponse)
def make_payment(request: TransactionCreateRequest, db: Session = Depends(get_db)):
    try:
        return create_transaction(db, request)
    except IdempotencyConflict as e:
        raise HTTPException(status_code=409, detail=str(e))


@router.post("/webhooks/provider")
def receive_webhook(payload: WebhookPayload, db: Session = Depends(get_db)):
    result = process_webhook(
        db, payload.event_id, payload.transaction_id, payload.status, payload.event_timestamp
    )
    return result


@router.get("/reconciliation/report")
def reconciliation_report(db: Session = Depends(get_db)):
    return run_reconciliation(db)


@router.get("/")
def health_check():
    return {"status": "PayGuard is running"}