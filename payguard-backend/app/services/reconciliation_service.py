import os
from datetime import datetime
from decimal import Decimal

import requests
from dotenv import load_dotenv
from sqlalchemy.orm import Session

from app.models.models import Transaction, EntryType

load_dotenv()

# Base address of the payment provider. Defaults to the local mock provider.
PROVIDER_URL = os.getenv("PROVIDER_URL", "http://127.0.0.1:8001").rstrip("/")
PROVIDER_RECORDS_URL = PROVIDER_URL + "/records"


def run_reconciliation(db: Session) -> dict:
    # Fetch the provider's version of events
    try:
        response = requests.get(PROVIDER_RECORDS_URL, timeout=5)
        response.raise_for_status()
    except requests.exceptions.RequestException as e:
        return {"error": f"Could not reach the provider: {e}"}

    provider = {record["transaction_id"]: record for record in response.json()}

    transactions = db.query(Transaction).all()
    mismatches = []
    in_flight = 0

    for txn in transactions:
        debit_total = sum(
            (e.amount for e in txn.entries if e.entry_type == EntryType.DEBIT), Decimal("0")
        )
        credit_total = sum(
            (e.amount for e in txn.entries if e.entry_type == EntryType.CREDIT), Decimal("0")
        )

        # Check 1: does PayGuard's own ledger balance?
        if debit_total != credit_total:
            mismatches.append({
                "transaction_id": txn.id,
                "type": "ledger_imbalance",
                "detail": f"Debits total {debit_total} but credits total {credit_total}",
            })

        record = provider.get(txn.id)

        # Check 2: does the provider know about this transaction at all?
        if record is None:
            mismatches.append({
                "transaction_id": txn.id,
                "type": "missing_at_provider",
                "detail": f"PayGuard status is '{txn.status}' but the provider has no record",
            })
            continue

        # Still being processed: not a mismatch yet
        if record["status"] == "processing":
            in_flight += 1
            continue

        # Check 3: do the two sides agree on the outcome?
        if record["status"] != txn.status:
            mismatches.append({
                "transaction_id": txn.id,
                "type": "status_mismatch",
                "detail": f"PayGuard says '{txn.status}' but the provider says '{record['status']}'",
            })

        # Check 4: do the two sides agree on the amount?
        # Compare against the ORIGINAL debit, since reversals add extra entries.
        original_debits = sorted(
            (e for e in txn.entries if e.entry_type == EntryType.DEBIT), key=lambda e: e.id
        )
        charged_amount = original_debits[0].amount if original_debits else Decimal("0")
        if record["amount"] is not None and Decimal(str(record["amount"])) != charged_amount:
            mismatches.append({
                "transaction_id": txn.id,
                "type": "amount_mismatch",
                "detail": f"PayGuard ledger shows {charged_amount} but the provider shows {record['amount']}",
            })

    # Check 5: does the provider know about anything PayGuard doesn't?
    payguard_ids = {txn.id for txn in transactions}
    for provider_id in provider:
        if provider_id not in payguard_ids:
            mismatches.append({
                "transaction_id": provider_id,
                "type": "missing_in_payguard",
                "detail": "The provider has a record but PayGuard has no such transaction",
            })

    return {
        "checked_at": datetime.utcnow().isoformat(),
        "transactions_checked": len(transactions),
        "in_flight": in_flight,
        "mismatch_count": len(mismatches),
        "mismatches": mismatches,
    }