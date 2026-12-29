---
name: ms-connectors-build-provider
description: Build or extend a broker or exchange adapter using ms-markets-connectors. Use for capability selection, instrument resolution, statement ingestion, account readers and replay-safe fill imports. For calling an existing API use ConnectorClient directly.
---

# Build a provider from its data

## Choose the deliverable

For a new checkout preview `ms-markets-connectors onboard --path . --dry-run --json`
then run it without `--dry-run`. This refreshes four library-owned namespaces.
Start with `.agents/skills/ms_markets/start_here/SKILL.md`, then use
`ms_markets/platform/producer_boundary`, `metatables/metatables-migrations`
and `mainsequence/application_surfaces/api_surfaces` under that same skills root.
Use `ms-markets-connectors skills sync` to refresh only the connector guidance.

A fixture importer may stop at the standalone example. A deployed reader also
needs [durable storage](../ms-connectors-markets-runtime/SKILL.md),
[instrument registration](../ms-connectors-register-assets/SKILL.md), authorized
account enrollment, real Markets readback and [release checks](../ms-connectors-operate-provider/SKILL.md).
Keep the venue read-only. Publishing to Markets is a separate authorized operation.

Use an allowlisted venue host and exact read operations. Set connection and
response deadlines, response size bounds, rate limits and bounded retries with
backoff for transient read failures. Reject redirects to unknown hosts. Freeze
the end of a read window, overlap page boundaries, deduplicate native IDs,
handle equal timestamps and stop on lack of progress. Record retention gaps
and advance a durable cursor only after the rows commit. Test timeout, rate
limit, malformed response, overlapping pages and a partial history. Never
claim a complete history when the venue cannot prove coverage.

For inclusive millisecond windows, use the following loop only if the venue
returns the earliest available rows first. A newest-first endpoint needs
the opposite direction. Count every market toward the venue limit.

```python
for _ in range(max_pages):
    rows = fetch(start=cursor, end=frozen_end)
    if len(rows) > limit or any(not cursor <= r.time <= frozen_end for r in rows):
        raise ValueError("Invalid page")
    stage([r for r in rows if supported(r)])  # Check duplicates across pages.
    if len(rows) < limit:
        break
    boundary = max(r.time for r in rows)
    if boundary == cursor:
        raise ValueError("Cannot page past tied records")
    cursor = boundary  # Next page includes ties on the boundary.
else:
    raise ValueError("Page budget exhausted")
```

Abort the staging transaction on either error. Test a full mixed page
with only one supported fill and a full page at a single timestamp.

Use Python 3.13 and the consuming project's installed `ms-markets-connectors`.
Put venue I/O, native schemas, credentials, storage and policies in the consuming
package. For a new provider, start with a synthetic record for each supported
input. For an existing one, preserve its public identifiers and stored import paths.

## Decide which interfaces exist

Import `Provider` and the following structural protocols from
`ms_markets_connectors.providers`. One object may satisfy several protocols.
An existing service can also use the shared workflows directly.

| Constructor argument | Implement when the venue supplies |
| --- | --- |
| `catalog` (required) | `InstrumentCatalog.resolve(identifiers)` returning a mapping keyed by requested identifier |
| `accounts` | `AccountReader.snapshot(account_uid)` returning a dated mapping of balances and positions |
| `history` | `ExecutionHistory.fills(account_uid)` yielding mappings with `account_uid` and `fill_id` |
| `prices` | `PriceSource.bars(instruments, *, start, end)` with the venue's coverage and finality rules |
| `portfolios` | `PortfolioPolicy` with `calendar`, `annualization` and `build_configuration(configuration_uid)` |
| `execution` | `ExecutionVenue.lookup`, `submit` and `cancel` for an explicitly authorized order service |

Omit unsupported ports. A reader of historical fills needs no execution port.
`Provider.capabilities()` lists the supplied ports. The API catalog, account
authorization and each instrument's eligibility are separate decisions.

## Normalize at the venue boundary

- Resolve a batch once. Use durable native IDs, scoped to the venue and market
  family. A display ticker can change or name several instruments. Handle unknown
  identifiers explicitly before publishing a complete snapshot.
- Map to `Instrument(identifier, native_id, price_identifier=..., trading_identifier=...,
  currency=..., unit=..., calendar=...)`. Leave unsupported uses unset. Define the
  actual quantity unit, settlement currency and time zone. Preserve signed sizes,
  zeros and native decimal precision until the receiving contract requires conversion.
- Bind a registered account UID to its authorized external account before reading.
  Validate the source account on the report. Avoid silently tagging unrelated fills
  with the requested UID. Convert venue timestamps to aware UTC times.
- `provider.import_history(uid, insert_once=...)` calls `insert_once(uid, fill_id, row)`
  for each valid row. Return true only for a new insert. Enforce uniqueness in storage,
  including any market discriminator needed to make the native fill ID stable.
  Compare the normalized time, asset, quantity, price, side and other economic
  terms on a repeated ID. Only exact economic replays return false. Refuse or
  quarantine a changed row. Use a transaction for all-or-none imports.

Run [the offline statement example](references/statement.py) with the project's
Python. Replace the fake records with the venue's documented shapes. Exercise a
replay after reopening the store, a second account using the same fill ID,
a mismatched account, and the absence of unsupported features.

For registration or a durable sync use [account sync](../ms-connectors-account-sync/SKILL.md).
For HTTP discovery and client tests use [exposing the provider](../ms-connectors-expose-provider/SKILL.md).
