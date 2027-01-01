import hashlib
import json
import os

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.models import Investigation
from app.services import investigator


def evidence_fingerprint(evidence: dict) -> str:
    """A hash of everything the investigator would see, except the time it was gathered."""
    stable = {k: v for k, v in evidence.items() if k != "gathered_at"}
    stable["_model"] = os.getenv("GEMINI_MODEL", "")
    raw = json.dumps(stable, sort_keys=True, default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


def investigate_cached(db: Session, transaction_id: int, evidence: dict):
    """Return (investigation, from_cache). Only successful answers are stored."""
    fingerprint = evidence_fingerprint(evidence)

    row = (
        db.query(Investigation)
        .filter(Investigation.transaction_id == transaction_id,
                Investigation.evidence_hash == fingerprint)
        .first()
    )
    if row:
        return row.result, True

    # Not stored yet (or the transaction changed): ask Gemini. Errors propagate and are not stored.
    result = investigator.investigate(evidence).model_dump(mode="json")

    db.add(Investigation(transaction_id=transaction_id, evidence_hash=fingerprint, result=result))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()  # a simultaneous request stored the same answer first
    return result, False