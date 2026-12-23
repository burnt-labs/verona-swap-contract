---
title: Mainnet instantiation recovers uncertain broadcasts by readback
type: module
scope: "contracts/one_way_swap/scripts/*instantiate.py"
confidence: 1.0
sources: [1]
updated: 2026-12-23
---
`instantiate.py send` makes exactly one broadcast attempt per invocation; transport errors do not trigger retransmission.
`send` accepts sync codes 0 and 19 (duplicate) or a lost reply for receipt polling; other sync codes produce `Uncertain`, not proof of non-delivery.
`wait_for` also treats expiry without an indexed receipt as uncertain; the CLI maps uncertainty to exit code 3.
Recovery uses `record --tx-hash`, which only reads chain state and verifies the committed instance before writing a record.
This is a per-invocation guarantee, not durable deduplication across workflow runs; operators must resolve uncertainty by readback before signing or sending again.
Preserve this distinction when reviewing retry/error-handling changes: a failed HTTP response or lagging index does not establish that instantiation failed.
Evidence: `send`, `wait_for`, `readback`, and `main`; offline tests cover lost replies, unproven outcomes, exit status 3, and read-only recovery.
