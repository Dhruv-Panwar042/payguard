from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError
from app.models.models import WebhookEvent, Transaction, LedgerEntry, EntryType


def _original_entries(db: Session, transaction_id: int):
    """The first two ledger entries of a transaction are its original debit and credit."""
    return (
        db.query(LedgerEntry)
        .filter(LedgerEntry.transaction_id == transaction_id)
        .order_by(LedgerEntry.id)
        .limit(2)
        .all()
    )


def _post_reversal(db: Session, transaction_id: int):
    """Undo the money movement by adding the opposite entry for each original one."""
    for entry in _original_entries(db, transaction_id):
        opposite = EntryType.CREDIT if entry.entry_type == EntryType.DEBIT else EntryType.DEBIT
        db.add(LedgerEntry(
            transaction_id=transaction_id,
            account_id=entry.account_id,
            entry_type=opposite,
            amount=entry.amount,
        ))


def _repost_original(db: Session, transaction_id: int):
    """Re-apply the original money movement (used if a failed payment is later corrected)."""
    for entry in _original_entries(db, transaction_id):
        db.add(LedgerEntry(
            transaction_id=transaction_id,
            account_id=entry.account_id,
            entry_type=entry.entry_type,
            amount=entry.amount,
        ))


def process_webhook(db: Session, event_id: str, transaction_id: int, status: str, event_timestamp) -> dict:
    # Lock this transaction's row so two webhooks cannot change it at the same moment
    transaction = (
        db.query(Transaction)
        .filter(Transaction.id == transaction_id)
        .with_for_update()
        .first()
    )

    if not transaction:
        return {
            "result": "error",
            "event_id": event_id,
            "message": f"No transaction found with id {transaction_id}"
        }

    # Log the event. A repeated event_id is rejected by the database's unique constraint.
    db.add(WebhookEvent(
        event_id=event_id,
        transaction_id=transaction_id,
        status=status,
    ))
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        return {
            "result": "duplicate_ignored",
            "event_id": event_id,
            "message": "This webhook event was already processed. No action taken."
        }

    # Ordering guard: ignore events older than the last one we applied
    if transaction.last_webhook_event_at and event_timestamp <= transaction.last_webhook_event_at:
        db.commit()  # keep the audit record of the event, but change nothing else
        return {
            "result": "stale_ignored",
            "event_id": event_id,
            "message": (
                f"This webhook (timestamped {event_timestamp}) is older than or equal to "
                f"the last applied update ({transaction.last_webhook_event_at}). Ignored to "
                f"prevent out-of-order overwrite."
            )
        }

    old_status = transaction.status
    transaction.status = status
    transaction.last_webhook_event_at = event_timestamp

    ledger_action = "none"
    if status == "failed" and old_status != "failed":
        _post_reversal(db, transaction_id)
        ledger_action = "reversed"
    elif old_status == "failed" and status != "failed":
        _repost_original(db, transaction_id)
        ledger_action = "restored"

    # Event log, status change and ledger entries are saved together or not at all
    db.commit()

    return {
        "result": "processed",
        "event_id": event_id,
        "ledger_action": ledger_action,
        "message": f"Webhook processed, transaction {transaction_id} updated to '{status}'"
    }