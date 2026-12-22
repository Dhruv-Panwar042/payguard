# PayGuard

![Tests](https://github.com/Dhruv-Panwar042/payguard/actions/workflows/tests.yml/badge.svg)

A fault-tolerant payment backend that stays correct when things go wrong: retried requests, simultaneous requests, duplicate or out-of-order webhooks, and webhooks that never arrive. It keeps a double-entry ledger, reconciles itself against a payment provider, and includes an AI investigator that explains why a transaction looks wrong.

## The problem

Payment systems fail in quiet ways. A customer's app retries a request and gets charged twice. A provider sends the same notification twice. Notifications arrive in the wrong order. One never arrives, so your records say "pending" while the provider says "paid". None of these crash anything, and each one can lose or duplicate money.

PayGuard is built around those cases. Each one is reproduced on purpose using a mock provider and checked by automated tests.

## Architecture

```mermaid
flowchart LR
    C[Client] -->|payments| B[payguard-backend :8000]
    B <-->|fast idempotency check| R[(Redis)]
    B <-->|ledger, events, transactions| P[(PostgreSQL)]
    M[mock-provider :8001] -->|webhooks| B
    B -->|"GET /records"| M
    B -->|evidence for one transaction| G[Gemini API]
    G -->|structured root cause| B
```

Two separate programs talk over real HTTP, as a business and a payment company would:

- **`payguard-backend`** (FastAPI, port 8000): payments, ledger, idempotency, webhook handling, reconciliation and the investigator.
- **`mock-provider`** (FastAPI, port 8001): a stand-in for a payment company such as Stripe. It accepts charges, keeps its own records, and sends webhooks. It can duplicate, reorder or drop them on command.

PostgreSQL holds the permanent records. Redis only speeds up idempotency lookups, so losing Redis costs speed and never correctness.

## What it does

### Double-entry ledger
Every payment writes one debit and one credit in a single atomic database transaction, with amounts stored as exact decimals (`Numeric(12,2)`), never floats. A failed payment is undone by adding reversing entries, so the history is preserved and each account nets to zero.

### Idempotency
A client sends an idempotency key with each payment. PayGuard checks Redis first, then PostgreSQL, and returns the original transaction on a repeat. A unique constraint in PostgreSQL is the final safeguard. If a key is reused with a different payer, payee or amount, PayGuard returns **409 Conflict** instead of silently returning the old payment.

### Webhook handling
- **Duplicates:** each event has an `event_id` with a unique constraint, so a repeat is acknowledged and ignored.
- **Out-of-order delivery:** each event carries its own timestamp. PayGuard remembers the timestamp of the last event it applied and ignores anything older.
- **Concurrency:** the transaction row is locked while a webhook is processed, so simultaneous webhooks cannot reverse the same payment twice.

### Reconciliation
`GET /reconciliation/report` compares PayGuard's records with the provider's and flags five kinds of problem: an unbalanced ledger, a transaction the provider has never heard of, a status mismatch, an amount mismatch, and a provider charge PayGuard does not know about.

### AI investigator
`POST /investigate/{transaction_id}` gathers the evidence for one transaction (ledger entries, webhook events, the provider's record, reconciliation findings) and asks Gemini for a root cause. The answer is constrained to a fixed list of ten causes and returned as validated JSON with a confidence level, the evidence it relied on, and a recommended action. It sees only the gathered evidence, it is told to answer `unclear` rather than guess, and it is told never to suggest editing a status by hand.

## How each failure is handled

| Failure | How PayGuard handles it | Verified by |
|---|---|---|
| Client retries a payment | Same key returns the same transaction | `test_same_request_twice_returns_same_transaction` |
| Redis is wiped | PostgreSQL still catches the duplicate | `test_duplicate_is_still_caught_when_redis_is_empty` |
| Key reused with a different amount | 409 Conflict, nothing created | `test_reused_key_with_different_amount_is_rejected` |
| 20 identical payments at the same instant | 1 transaction, 2 ledger entries | `test_identical_payments_create_exactly_one_transaction` |
| Provider sends the same webhook twice | Second one ignored | `test_duplicate_webhook_is_ignored` |
| 20 identical webhooks at the same instant | 1 processed, 19 ignored | `test_identical_webhooks_are_processed_exactly_once` |
| Older webhook arrives after a newer one | Rejected as stale, status unchanged | `test_out_of_order_webhook_is_rejected_as_stale` |
| Payment fails | Reversing entries written, accounts net to zero | `test_failed_payment_reverses_the_ledger` |
| 20 failure webhooks at the same instant | Ledger reversed exactly once | `test_simultaneous_failure_webhooks_reverse_the_ledger_only_once` |
| A failure is later corrected to success | Original money movement restored | `test_corrected_failure_restores_the_ledger` |
| Webhook never arrives | Reconciliation flags a status mismatch | Evaluation scenario `dropped` |

## Evaluation of the investigator

The evaluation script (`payguard-backend/eval/run_eval.py`) creates six situations in the running system, asks the investigator to diagnose each one three times, and compares the answer with the known cause.

| Scenario | Created by | Expected root cause | Correct |
|---|---|---|---|
| healthy | Normal payment, webhook delivered | `healthy` | 3/3 |
| dropped | Provider charges, webhook dropped | `webhook_not_delivered` | 3/3 |
| failed | Payment ends in failure | `payment_failed_reversed` | 3/3 |
| not_charged | Payment never sent to the provider | `charge_not_at_provider` | 3/3 |
| in_progress | Charge still processing | `in_progress` | 3/3 |
| amount_mismatch | $50 payment, provider charged $500 | `amount_mismatch` | 3/3 |

**18 of 18 correct**, and the `needs_attention` flag was right in all 18. The saved results are in `payguard-backend/eval/results.json`.

An earlier run had 16 of 16 correct, with 2 calls lost to a Gemini `503` overload. That showed the retry logic ignored `503` errors, which is now fixed. The first run's results are kept in `results_run1.json`.

**What this does and does not show.** It is six scenarios repeated three times, so the repeats show consistency, not breadth. I also wrote the prompt and the scenarios, so this shows the investigator works on the situations it was designed for, not on failures nobody anticipated. Four of the ten causes (`status_diverged_after_webhooks