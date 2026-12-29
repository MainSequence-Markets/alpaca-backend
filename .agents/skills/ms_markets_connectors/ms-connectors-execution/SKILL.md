---
name: ms-connectors-execution
description: Design and test a provider's authorized order service with ms-markets-connectors. Use for venue order mapping, preflight, durable reservation, reconciliation after lost acknowledgements and fill-ledger replay. Keep tests offline with a fake venue.
---

# Preserve order identity through retries

Use [replay.py](references/replay.py) to exercise submission uncertainty with a
fake venue. There is no live order path in the example. For a report importer
use [ExecutionHistory](../ms-connectors-build-provider/SKILL.md) alone. Adding
a simulation never authorizes or advertises live execution.

## Select the provider boundary

Only the provider's authorized execution service may interact with an order
venue and write its ledger. Recheck account ownership, entitlement, instrument
eligibility and provider-specific limits before loading credentials. Keep order
actions out of Agent tools. Test without keys, signing or external calls.

Implement `ms_markets_connectors.providers.ExecutionVenue` for lookup, submit
and cancel. Resolve by the registered account UID and client order ID. Separate
native trading symbols from price identifiers. Keep historical fill imports
independent. `ms_markets_connectors.contracts.orders.OrderBatchSubmitRequest` accepts only positive
market/day legs. If the venue lacks these semantics, refuse them or design a
separate reviewed contract. Never translate them silently into another order type.

## Prepare and reserve a batch

The functions below live in `ms_markets_connectors.services.execution`.

1. Preflight every leg. Check positive finite quantity, increments, symbol,
   side and all economic terms with venue precision. Reject empty batches and
   duplicate client IDs within a batch. `verify_batch` compares ID sets only.
   Validate account, batch ownership and complete terms before the first send.
2. Persist each immutable intent. For a new order generate
   `order_identity(account_uid, client_order_id)`. Preserve stored historical UIDs.
   Use `verify_intent` to compare a requested record with prior and normalized
   remote records. Also check provider fields outside this helper, including
   limits, flags and any native time-in-force semantics.
3. For Markets storage use `MarketsOrderReservations.claim_batch` for a fresh
   create-only manager. Persist the immutable order rows built by `order_rows`
   through the provider's authorized ledger. Read back `reserved_orders` for
   the account and all requested client IDs. Use `verify_reservation` to check
   the full set, UIDs and batch before placement. Do not send on partial writes,
   collisions or uncertain ownership.
4. Only the worker that acquired a fresh, exclusive claim may send. Persist a
   pending record **before** the venue call. The shared checks alone do not
   serialize competing workers. Do not enable concurrent submission without
   a durable exclusive claim. Never use a new batch ID to bypass a reservation.

## Persist and verify venue-specific evidence

On the Markets backend, bind the claimed manager and immutable order rows to
the provider's authorized ledger. Use `msm.api.execution.OrderManager.create_batch`
and verify the returned rows before sending. Write state, events and trades
to the provider's own tables through `msm.time_index.execution.write_execution`.
Check per-item refusals. Persist a reversible association to any venue-native
client ID. Reconcile partial and multiple fills, a cancel racing a fill,
mixed leg results, and a failed post-fill holdings capture separately.
Never use an order retry to repair a failed holdings capture. A read-only
provider has no order submission path, signing configuration or order tools.

## Recover after submission

Use `reconcile(requested, prior, remote, translate=...)`. The remote adapter
must provide the **original** quantity as `qty` and map the venue's ID,
client order ID, symbol, order type and side consistently. Validate all required
fields for the venue. Treat a lookup failure separately from an absent result.

| Evidence | Decision |
| --- | --- |
| Changed terms under the same ID | Refuse before any submission. |
| Known remote order | Translate and persist its state. Keep the existing order UID. |
| Remote state loses fills or reopens a terminal order | Retain stronger prior evidence. |
| Pending claim, no acknowledgement and lookup misses | Surface `order_outcome_unknown`. Reconcile later using the same identity. |
| Lookup misses after acceptance or a fill | Preserve the prior record. A miss cannot authorize another send. |
| No matching record | `None` alone grants no permission. Require fresh exclusive ownership. A prior definitive rejection can also yield `None` and needs explicit provider retry policy. |

A timeout after sending leaves delivery uncertain. Query again without
resubmission. After a response, open a write transaction and read the reservation
and latest ledger state again. Another worker may have recorded a newer fill
while this lookup was in flight. Reconcile against that row, then commit the
state change and fill records together. Deduplicate fills by stable venue
identity and account. Use `batch_status` and `new_fills` for reporting and
post-fill capture decisions. The latter uses a tolerance. Persist actual fills
at venue precision independently of that flag.

Test replay after restarting the store, changed terms, partial reservation,
lost acknowledgement, stale lookup and a second worker. Assert the venue's
submit count as well as the final status.
