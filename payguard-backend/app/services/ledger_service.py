import hashlib
from decimal import Decimal

from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from app.models.models import Transaction, LedgerEntry, EntryType
from app.schemas.schemas import TransactionCreateRequest
from app.redis_client import redis_client

IDEMPOTENCY_TTL_SECONDS = 300


class IdempotencyConflict(Exception):
    """Raised when an idempotency key is reused with a different request."""


def make_fingerprint(request: TransactionCreateRequest) -> str:
    """A short summary of what the request asks for: payer, payee and amount."""
    amount = Decimal(request.amount).quantize(Decimal("0.01"))
    raw = f"{request.from_account_id}|{request.to_account_id}|{amount}"
    return hashlib.sha256(raw.encode()).hexdigest()


def _check_same_request(existing: Transaction, fingerprint: str) -> Transaction:
    """Return the existing transaction, unless the new request differs from the original."""
    # Older transactions have no fingerprint, so there is nothing to compare against
    if existing.request_fingerprint and existing.request_fingerprint != fingerprint:
        raise IdempotencyConflict(
            f"Idempotency key '{existing.idempotency_key}' was already used "
            f"with different request details."
        )
    return existing


def create_transaction(db: Session, request: TransactionCreateRequest) -> Transaction:
    redis_key = f"idempotency:{request.idempotency_key}"
    fingerprint = make_fingerprint(request)

    # Step 1: fast pre-check in Redis
    cached_transaction_id = redis_client.get(redis_key)
    if cached_transaction_id:
        existing = db.query(Transaction).filter(
            Transaction.id == int(cached_transaction_id)
        ).first()
        if existing:
            return _check_same_request(existing, fingerprint)

    # Step 2: fallback check directly in Postgres
    existing = db.query(Transaction).filter(
        Transaction.idempotency_key == request.idempotency_key
    ).first()

    if existing:
        _check_same_request(existing, fingerprint)
        redis_client.setex(redis_key, IDEMPOTENCY_TTL_SECONDS, existing.id)
        return existing

    # Step 3: attempt to create the transaction + ledger entries
    transaction = Transaction(
        idempotency_key=request.idempotency_key,
        request_fingerprint=fingerprint,
        status="completed",
        description=request.description,
    )
    db.add(transaction)

    try:
        db.flush()

        debit_entry = LedgerEntry(
            transaction_id=transaction.id,
            account_id=request.from_account_id,
            entry_type=EntryType.DEBIT,
            amount=request.amount,
        )
        credit_entry = LedgerEntry(
            transaction_id=transaction.id,
            account_id=request.to_account_id,
            entry_type=EntryType.CREDIT,
            amount=request.amount,
        )
        db.add(debit_entry)
        db.add(credit_entry)

        db.commit()
        db.refresh(transaction)

    except IntegrityError:
        # Either a concurrent request won the race with the same key,
        # or something else is wrong. Roll back and look for the winner.
        db.rollback()

        existing = db.query(Transaction).filter(
            Transaction.idempotency_key == request.idempotency_key
        ).first()

        if existing:
            _check_same_request(existing, fingerprint)
            redis_client.setex(redis_key, IDEMPOTENCY_TTL_SECONDS, existing.id)
            return existing

        raise

    # Step 4: cache in Redis for fast future duplicate checks
    redis_client.setex(redis_key, IDEMPOTENCY_TTL_SECONDS, transaction.id)

    return transaction