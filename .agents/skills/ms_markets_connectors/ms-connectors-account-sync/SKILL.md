---
name: ms-connectors-account-sync
description: Implement provider-side account registration, holdings capture and owner-scoped account sync operations with ms-markets-connectors. Use when connecting venue snapshots to Markets, recording sync results, sizing targets or diagnosing allocation failures.
---

# Connect an account reader to a durable operation

Start with an authorized [provider reader](../ms-connectors-build-provider/SKILL.md).
All short module paths below start at `ms_markets_connectors`.

## Registration and ownership

Follow [the runtime](../ms-connectors-markets-runtime/SKILL.md) and
[registration](../ms-connectors-register-assets/SKILL.md) for a deployed reader.
Persist the verified owner pair, canonical account UID, source, environment
and external identifier in one durable binding. Only an authorized enrollment
policy can establish it. Knowing an address alone grants no permission.
Reject remapping on replay. Revoke explicitly, preflight dependencies before
deletion and check access on operation readback after revocation. Test restart
without injecting an account map. For secret-backed readers protect credentials
at rest, rotate only after checking the same external identity, and test removal.
Keep trading secrets out of address-only services.

1. Keep the provider's registration separate from Markets' account. Record the
   verified `services.ownership.AccountOwner` pair using `column_values()`.
   Use `AccountOwner.main_sequence_user(uid)` for a direct user. Only a trusted
   provider policy can authorize a gateway acting for an external person.
2. Instantiate `OwnerPolicy(owned_by_another=..., without_owner=...)` with
   exception types the application can safely translate. Check for a missing
   registration yourself. `require_account_owner(row, owner)` allows a missing
   row to pass for the caller to handle. Reject missing or inaccessible accounts
   **before** resolving secrets, calling a venue or starting an operation.
3. For registration, `services.registration.register_snapshot` calls
   `check_owner(existing, owner)` before `resolve()` when owner is supplied.
   Pass `policy.require_owner_may_register`, a real in-use check for external
   claims and a conflict exception factory. Resolve to an object with `positions`.
   Empty positions use `upsert_empty(**account_values)`. Otherwise
   `register(account=..., holdings=..., holdings_date=...)` must return an
   object with `.account`. Convert these inputs to a Markets request in the
   provider callback. `MarketsTransactions.register_account` takes one mapping.
4. Bind `services.transactions.MarketsTransactions(get_authorized_client)` at
   the service boundary. Use `services.markets` for bounded row access. Keep
   encrypted keys, operations and concrete stores in the provider. A read-only
   local test can inject a fake publisher. Never fabricate a Markets UID for
   data that was only read locally.

## Implement sync

Use [capture.py](references/capture.py) as a runnable example of
`services.sync.synchronize`. It persists operations in temporary SQLite and
simulates a reader without a target. Adapt its callbacks to the provider.
Authorize **before** entering `synchronize`. It starts the operation and resolves
credentials concurrently. Capture and target lookup are another concurrent pair.
Open connections inside callbacks, never share a thread-bound database handle.

- `credentials_or_error()` and `target_or_error()` return the exception object on
  a lookup failure. Raising there bypasses the intended attribution of the failure
  to its step. Map public errors to stable codes and safe messages.
- `capture(client)` returns a mapping with `account_uid`, `holdings_set_uid`
  (required, nullable), aware `time_index`, `holdings_rows` and optional `equity`.
  Report a holdings set only after successful publication. Persist it independently
  of subsequent sizing and allocation.
- With a holdings set, the workflow calls `prices(credentials)` to get a callable
  even when the target is absent. Defer venue I/O until that callable is used.
  `size(uid, valuation_time=..., equity=..., price_reader=..., target=...)`
  returns sized targets or `None`. Allocate only when sized. Bind
  `account_target_positions` and `allocate_account_virtual_funds` to the configured
  Markets client. Provider pricing and quantity conventions belong in sizing.
- Only a pending first rebalance should raise the exception selected by
  `deferred_type`. Translate it in `format_result` to `allocation_deferred`
  with code `portfolio_rebalance_pending`, a safe message and affected portfolios.
  Return `contracts.account_sync.AccountSyncResult` in every success case.
- Save the operation at start, then persist its terminal state before returning.
  Persist the owner pair alongside the record and revalidate stored JSON with
  `AccountSyncOperation.model_validate_json`. Use `operations.steps.finished_steps`
  to record the measured steps. Pass the original times and skip reasons through.

## Prove the transitions

Before calling Markets stage the exact normalized request. Check the returned
account, observation time, holdings set and positions. Distinguish initial
account provisioning via `upsert_empty` from publishing a later close.
For a [published flat set](../ms-connectors-register-assets/SKILL.md) persist
the new UID with `holdings_rows=0`. Reserve a null UID for no publication.
When using `services.account_holdings.capture_account_holdings`, opt in with
`publish_flat=services.holdings.publish_flat` only after validating the full
report under the account claim. Pass the same publisher on
RegisterAccountPorts for initial registration. Use overwrite=False on
nonempty publications so a concurrent write cannot change a closed set.
The default retains local-only empty captures.
Never turn an unavailable report into a close. A read-only provider skips
allocation even when a verified set exists. A workflow with targets should
exercise sizing on the flat set under its own policy.

Use a separate authorized Markets client to verify hosted sync. Match
the saved operation against both the exact and latest set for an isolated
account with no intervening writes. Where available, compare
`GET /api/v1/account/{uid}/holdings/by-fund/` by `account_uid`,
`source_account_holdings_set_uid` and `holdings_date`. A fresh flat test
account must have empty `funds` and `residuals`. Revoke access and verify
that both the saved operation and a new sync are inaccessible. See the
[Production checks](../ms-connectors-operate-provider/references/production.md).

On replay require the same UID. For older local-only results, require a
fresh venue observation before claiming a published state. When a terminal
write fails, reconcile by operation UID and saved request.
Simulate a crash after a fill and after publication.
Verify that recovery uses stored evidence once and never repeats a capture.
Exercise the installed `ms_markets/accounts/target_sizing` workflow only when
targets are supported.

| Condition | Expected outcome |
| --- | --- |
| Access denied or registration missing | Refusal, no operation or broker call |
| Capture without publication or target | Success, sizing and allocation marked skipped |
| First rebalance pending | Success with deferred allocation and preserved snapshot |
| Sized target | Allocation once, preserve position set, lines and applied flag |
| Sizing or allocation fails | Failed operation at that step, earlier publication remains |
| Reopen store | Same owner can read the same operation, another owner cannot |

Expose these outcomes using the [provider API skill](../ms-connectors-expose-provider/SKILL.md).
