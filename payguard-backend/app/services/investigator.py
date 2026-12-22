import json
import os
import time
from enum import Enum

from dotenv import load_dotenv
from google import genai
from google.genai import types
from pydantic import BaseModel

load_dotenv()


class RootCause(str, Enum):
    HEALTHY = "healthy"
    IN_PROGRESS = "in_progress"
    PAYMENT_FAILED_REVERSED = "payment_failed_reversed"
    WEBHOOK_NOT_DELIVERED = "webhook_not_delivered"
    CHARGE_NOT_AT_PROVIDER = "charge_not_at_provider"
    STATUS_DIVERGED_AFTER_WEBHOOKS = "status_diverged_after_webhooks"
    AMOUNT_MISMATCH = "amount_mismatch"
    LEDGER_IMBALANCE = "ledger_imbalance"
    PROVIDER_UNREACHABLE = "provider_unreachable"
    UNCLEAR = "unclear"


class Confidence(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class InvestigationResult(BaseModel):
    root_cause: RootCause
    needs_attention: bool
    confidence: Confidence
    summary: str
    explanation: str
    evidence_cited: list[str]
    recommended_action: str


class InvestigatorError(Exception):
    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code


SYSTEM_PROMPT = """You are an investigator for PayGuard, a payment processing system.
You receive evidence about ONE transaction and must decide the most likely root cause.

HOW THE SYSTEM WORKS
- PayGuard creates a transaction with status "completed" and writes a balanced pair of ledger entries (one debit, one credit). "completed" means: created, but no provider webhook has been applied yet.
- A payment provider processes the charge and sends webhooks. A webhook sets the status to "succeeded" or "failed".
- When a transaction becomes "failed", PayGuard adds a reversing debit and credit, so a failed payment has 4 ledger entries and nets to zero for each account. That is correct behaviour, not an error.
- Duplicate webhooks are rejected and out-of-order (older) webhooks are ignored, so they never appear in the evidence.
- The provider keeps its own record of each charge. Reconciliation compares PayGuard's status and amount with the provider's.
- Provider status "processing" means the charge is still in flight.

ROOT CAUSES (choose exactly one)
- healthy: PayGuard and the provider agree, the ledger balances, nothing is wrong.
- in_progress: the provider status is "processing", so the result is not final yet.
- payment_failed_reversed: the payment failed, the reversal is present, and both sides agree. Expected, no action needed.
- webhook_not_delivered: the provider has a final status but PayGuard received no webhook, so PayGuard is stuck on "completed".
- charge_not_at_provider: the provider has no record of this transaction at all.
- status_diverged_after_webhooks: PayGuard received webhooks but its status still differs from the provider's.
- amount_mismatch: the amounts differ between the ledger and the provider.
- ledger_imbalance: debits and credits do not match inside PayGuard.
- provider_unreachable: the provider could not be contacted, so no comparison is possible.
- unclear: the evidence does not support a confident conclusion.

RULES
- Use ONLY the evidence given. Never invent facts, times or values.
- If the evidence is insufficient or contradictory, choose "unclear" and lower the confidence.
- A webhook may simply be late. If the provider's last_event_at is only seconds before gathered_at, say the webhook may still be in transit and lower the confidence.
- In evidence_cited, quote specific fields and values from the evidence (for example "webhooks_received: 0").
- needs_attention is true only if a person should act.
- Keep the summary to one sentence and the explanation to a short paragraph.
- Never recommend manually editing a transaction's status or ledger entries. For a missing webhook, recommend replaying the provider's event through PayGuard's webhook endpoint, so ordering, deduplication and ledger rules still apply.
"""


def investigate(evidence: dict) -> InvestigationResult:
    api_key = os.getenv("GEMINI_API_KEY")
    model = os.getenv("GEMINI_MODEL")
    if not api_key or not model:
        raise InvestigatorError("Gemini is not configured. Set GEMINI_API_KEY and GEMINI_MODEL.", 503)

    # The client is created here, not at import time, so the app and tests still
    # load on machines that have no API key.
    client = genai.Client(api_key=api_key)

    config = types.GenerateContentConfig(
        system_instruction=SYSTEM_PROMPT,
        response_mime_type="application/json",
        response_schema=InvestigationResult,
        temperature=0.1,
    )
    prompt = "Evidence:\n" + json.dumps(evidence, indent=2, default=str)

    for attempt in range(4):
        try:
            response = client.models.generate_content(model=model, contents=prompt, config=config)
            return InvestigationResult.model_validate_json(response.text)
        except Exception as e:
            message = str(e)
            rate_limited = "429" in message or "RESOURCE_EXHAUSTED" in message
            overloaded = "503" in message or "UNAVAILABLE" in message
            if (rate_limited or overloaded) and attempt < 3:
                time.sleep(5 * (attempt + 1))
                continue
            if rate_limited:
                raise InvestigatorError("Gemini rate limit reached. Try again shortly.", 429)
            if overloaded:
                raise InvestigatorError("Gemini is overloaded. Try again shortly.", 503)
            raise InvestigatorError(f"Investigation failed: {message}", 502)