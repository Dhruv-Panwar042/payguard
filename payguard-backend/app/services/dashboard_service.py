import requests
from sqlalchemy.orm import Session

from app.models.models import Transaction, EntryType
from app.services.reconciliation_service import run_reconciliation, PROVIDER_RECORDS_URL


def build_transaction_list(db: Session, limit: int = 100) -> dict:
    """One row per transaction: PayGuard's view, the provider's view, and the verdict."""
    transactions = (
        db.query(Transaction).order_by(Transaction.id.desc()).limit(limit).all()
    )

    provider = {}
    provider_reachable = True
    try:
        response = requests.get(PROVIDER_RECORDS_URL, timeout=5)
        response.raise_for_status()
        provider = {rec["transaction_id"]: rec for rec in response.json()}
    except requests.exceptions.RequestException:
        provider_reachable = False

    issues_by_txn = {}
    if provider_reachable:
        report = run_reconciliation(db)
        for mismatch in report.get("mismatches", []):
            issues_by_txn.setdefault(mismatch["transaction_id"], []).append(mismatch["type"])

    rows = []
    for txn in transactions:
        debits = sorted(
            (e for e in txn.entries if e.entry_type == EntryType.DEBIT), key=lambda e: e.id
        )
        record = provider.get(txn.id)
        issues = issues_by_txn.get(txn.id, [])

        if not provider_reachable:
            verdict = "provider_unreachable"
        elif issues:
            verdict = issues[0]
        elif record and record["status"] == "processing":
            verdict = "in_flight"
        else:
            verdict = "matched"

        rows.append({
            "id": txn.id,
            "idempotency_key": txn.idempotency_key,
            "amount": str(debits[0].amount) if debits else "0.00",
            "status": txn.status,
            "provider_status": record["status"] if record else None,
            "provider_amount": record["amount"] if record else None,
            "reconciliation": verdict,
            "issues": issues,
            "ledger_entries": len(txn.entries),
            "created_at": txn.created_at.isoformat(),
        })

    return {
        "provider_reachable": provider_reachable,
        "summary": {
            "total": len(rows),
            "matched": sum(1 for r in rows if r["reconciliation"] == "matched"),
            "in_flight": sum(1 for r in rows if r["reconciliation"] == "in_flight"),
            "needs_attention": sum(
                1 for r in rows if r["reconciliation"] not in ("matched", "in_flight")
            ),
        },
        "transactions": rows,
    }