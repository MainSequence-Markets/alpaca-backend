---
name: ms-connectors-register-assets
description: Plan, validate and register venue assets, typed derivatives and holdings with ms-markets-connectors. Use when mapping a native universe to Markets UIDs, resolving instrument terms and calendars, or publishing short and flat positions.
---

# Register instruments before account publication

Begin with [the catalog](../ms-connectors-build-provider/SKILL.md) and
[the Markets runtime](../ms-connectors-markets-runtime/SKILL.md).
Read the installed `ms_markets/assets/asset_model_extension` and
`ms_markets/calendars/calendar_workflow` skills for model details.

## Separate planning from application

1. Authorize the operator and freeze a dated universe. Keep network, venue,
   market family, native ID, canonical identifier, pricing key, trading symbol
   and Markets UID distinct. For index-based IDs preserve the full native
   ordering, including excluded rows. Detect conflicting mappings across runs.
2. Batch-read existing rows by identifier using `services.markets` and the
   appropriate `msm.api` models. Resolve currency, underlying, calendar, quote
   and margin dependencies first. The plan reports new, unchanged, conflicting,
   unresolved and ineligible rows. Planning writes nothing. Reject incomplete
   holdings instead of publishing a subset.
3. Re-read before applying an approved plan. Resolve unchanged rows without a
   write. Guard concurrent creation and refuse an incompatible existing asset.
   Use authorized typed operations, for example `msm.api.derivatives.Future.upsert`
   with validated `FutureUpsert` data, only when supported on the configured
   backend. Read back the contract and UID. Never silently change settlement
   terms or fabricate IDs. Persist the verified mapping. Expose bounded progress
   via `services.registration.run_registration` for asynchronous operations.
4. For perpetuals explicitly resolve underlying index, registered trading calendar,
   contract size and unit, quote unit, settlement asset, margin asset, method,
   model and null expiry. Do not infer collateral from the display symbol or
   turn reported equity into a cash holding. Separate delisted and tradeable assets.
   Check the trading calendar by stored UID and source. Resolve collateral and
   the underlying index in the target Environment. A similarly named currency
   registered for another venue may represent a different instrument. Never
   reuse another Environment's UID pins. For limited rollouts disclose the
   precise contract allowlist and reject complete reports containing unknown
   nonzero positions before publishing any subset.

## Publish and verify

[Run the typed example](references/registration.py) with the installed Markets
package. Verify the authorized account binding before every publication.
Use the venue's UTC timestamp and compare instrument identity, direction
and decimal quantities after storage. Fail if precision changes.

- **Open positions.** Map each signed size to a positive quantity and a direction.
  Omit zero rows. Use `AccountRegistrationRequest` with `overwrite=False` and
  `MarketsTransactions.register_account`. Verify the receipt against the account,
  time, expected asset UIDs and the exact snapshot.
- **No open positions.** Only a complete, validated observation can close a
  position. Reject missing, truncated or unmapped positions. On Markets 6.6.3
  registration requires a nonempty list. Under an exclusive account claim,
  call `ms_markets_connectors.services.holdings.publish_flat(account_uid, at)`
  for a connector-owned account. It creates an `AccountHoldingsSet` without
  rows, reconciles by account and timestamp and returns the verified UID.
  Never invent cash, zero-quantity positions or a placeholder asset. If the
  release does not support this operation, report publication as unresolved.
- **Readback.** Use `read_snapshot(account_uid, at)` from the same module.
  It selects a set, then reads rows at that exact time with asset details.
  A missing set returns `None`. A flat set has a UID and `holdings == []`.
  Omit `at` for current state. On Markets 6.6.3, an undated
  `AccountHoldingsSnapshots.get` selects the latest position row and can
  return the previous short after a close. Check a set-aware consumer too.

Reconcile an uncertain response before retrying. Reject different holdings
at the same instant, including a flat/open mismatch. Finish with
[account sync](../ms-connectors-account-sync/SKILL.md).
