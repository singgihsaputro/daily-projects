Payments and ledger for an e-wallet (candidate: Andi Wijaya)

Requirements: top up, pay merchant, transfer between users. Balances can never go negative; no double spending.
Latency target 2 seconds; availability 99.95%. Assumptions: one country, Rupiah only.

Estimates
- avg TPS = 5M / 86,400 = 58 TPS
- peak TPS = 10 × 58 = 580 TPS on payday
- storage = 5M × 1 KB × 365 × 10 = 18 TB for 10 years retention

API
POST /v1/payments  {idempotency_key, from_wallet, to_wallet, amount}
GET /v1/wallets/{id}/balance

Data model
PostgreSQL because we need ACID transactions across the balance row and the ledger entries.
Tables: wallets (wallet_id primary key, balance, version), ledger_entries (entry_id, payment_id, wallet_id,
debit, credit), payments (payment_id, idempotency_key unique index, status).
Every payment writes a debit and a credit entry in one transaction (double-entry), and updates balances with
SELECT ... FOR UPDATE so the balance cannot go negative.

High level
Client -> API gateway -> payment service -> PostgreSQL. A worker calls the bank for top-ups.
Payment status moves through a state machine: pending, succeeded, failed.

When the bank times out we mark the payment as unknown and a worker queries the status every minute
with retry and backoff.
Reads of balances go to the primary. Daily reconciliation compares our ledger with the bank statement.
