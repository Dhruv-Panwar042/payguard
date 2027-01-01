from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database import SessionLocal
from app.schemas.schemas import TransactionCreateRequest, TransactionResponse, WebhookPayload
from app.security import require_admin
from app.services.ledger_service import create_transaction, IdempotencyConflict
from app.services.webhook_service import process_webhook
from app.services.reconciliation_service import run_reconciliation
from app.services.investigator_evidence import gather_evidence
from app.services.investigator import InvestigatorError
from app.services.investigation_cache import investigate_cached
from app.services.dashboard_service import build_transaction_list

router = APIRouter()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


@router.post("/payments", response_model=TransactionResponse, dependencies=[Depends(require_admin)])
def make_payment(request: TransactionCreateRequest, db: Session = Depends(get_db)):
    try:
        return create_transaction(db, request)
    except IdempotencyConflict as e:
        raise HTTPException(status_code=409, detail=str(e))


@router.post("/webhooks/provider", dependencies=[Depends(require_admin)])
def receive_webhook(payload: WebhookPayload, db: Session = Depends(get_db)):
    result = process_webhook(
        db, payload.event_id, payload.transaction_id, payload.status, payload.event_timestamp
    )
    return result


@router.get("/transactions")
def list_transactions(db: Session = Depends(get_db)):
    return build_transaction_list(db)


@router.get("/reconciliation/report")
def reconciliation_report(db: Session = Depends(get_db)):
    return run_reconciliation(db)


@router.get("/investigate/{transaction_id}/evidence")
def investigation_evidence(transaction_id: int, db: Session = Depends(get_db)):
    evidence = gather_evidence(db, transaction_id)
    if "error" in evidence:
        raise HTTPException(status_code=404, detail=evidence["error"])
    return evidence


@router.post("/investigate/{transaction_id}")
def investigate_transaction(transaction_id: int, db: Session = Depends(get_db)):
    evidence = gather_evidence(db, transaction_id)
    if "error" in evidence:
        raise HTTPException(status_code=404, detail=evidence["error"])
    try:
        result, cached = investigate_cached(db, transaction_id, evidence)
    except InvestigatorError as e:
        raise HTTPException(status_code=e.status_code, detail=str(e))
    return {
        "transaction_id": transaction_id,
        "investigation": result,
        "cached": cached,
    }


@router.get("/")
def health_check():
    return {"status": "PayGuard is running"}