from datetime import datetime
from decimal import Decimal

import requests
from sqlalchemy.orm import Session

from app.models.models import Transaction, LedgerEntry, WebhookEvent, EntryType
from app.services.reconciliation_service import run_reconciliation, PROVIDER_RECORDS_URL


def gather_evidence(db: Session, transaction_id: int) -> dict:
    """Collect everything PayGuard knows about one transaction. No AI involved."""
    txn = db.query(Transaction).filter(Transaction.id == transaction_id).first()
    if not txn:
        return {"error": f"No transaction found with id {transaction_id}"}

    entries = (
        db.query(LedgerEntry)
        .filter(LedgerEntry.transaction_id == transaction_id)
        .order_by(LedgerEntry.id)
        .all()
    )
    events = (
        db.query(WebhookEvent)
        .filter(WebhookEvent.transaction_id == transaction_id)
        .order_by(WebhookEvent.received_at)
        .all()
    )

    # Ledger: every entry, plus the net effect on each account
    ledger = [
        {"entry_id": e.id, "account_id": e.account_id,
         "type": e.entry_type.value, "amount": str(e.amount)}
        for e in entries
    ]
    net = {}
    for e in entries:
        sign = Decimal(1) if e.entry_type == EntryType.CREDIT else Decimal(-1)
        net[e.account_id] = net.get(e.account_id, Decimal(0)) + sign * e.amount
    debits = sum((e.amount for e in entries if e.entry_type == EntryType.DEBIT), Decimal(0))
    credits = sum((e.amount for e in entries if e.entry_type == EntryType.CREDIT), Decimal(0))

    # What the provider says about this transaction
    provider_record = None
    provider_reachable = True
    try:
        response = requests.get(PROVIDER_RECORDS_URL, timeout=5)
        response.raise_for_status()
        for record in response.json():
            if record["transaction_id"] == transaction_id:
                provider_record = record
    except requests.exceptions.RequestException:
        provider_reachable = False

    # What reconciliation flagged for this transaction
    report = run_reconciliation(db)
    flagged = [
        m for m in report.get("mismatches", []) if m["transaction_id"] == transaction_id
    ]

    # Plain facts derived from the evidence, so the AI does not have to count
    facts = {
        "webhooks_received": len(events),
        "ledger_balanced": debits == credits,
        "ledger_entry_count": len(entries),
        "reversal_present": len(entries) > 2,
        "provider_reachable": provider_reachable,
        "provider_has_record": provider_record is not None,
        "provider_status": provider_record["status"] if provider_record else None,
        "payguard_status": txn.status,
        "statuses_agree": bool(provider_record) and provider_record["status"] == txn.status,
    }

    return {
        "transaction": {
            "id": txn.id,
            "idempotency_key": txn.idempotency_key,
            "status": txn.status,
            "description": txn.description,
            "created_at": txn.created_at.isoformat(),
            "last_webhook_event_at": (
                txn.last_webhook_event_at.isoformat() if txn.last_webhook_event_at else None
            ),
        },
        "ledger": ledger,
        "net_effect_per_account": {str(k): str(v) for k, v in net.items()},
        "webhook_events": [
            {"event_id": ev.event_id, "status": ev.status,
             "received_at": ev.received_at.isoformat()}
            for ev in events
        ],
        "provider_record": provider_record,
        "reconciliation_findings": flagged,
        "facts": facts,
        "gathered_at": datetime.utcnow().isoformat(),
    }