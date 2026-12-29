---
name: ms-connectors-market-data
description: Implement or debug a provider's OHLCV bars with ms-markets-connectors. Use for PriceSource adapters, asset scope, final candle boundaries, incremental storage, and configuration-based bars Jobs.
---

# Add market data to a connector

Start with the provider's [instrument catalog](../ms-connectors-build-provider/SKILL.md).
Read [bars.py](references/bars.py) for an offline example of scope changes,
rebuilding a reader from a configuration UID, final bars and SQLite rollback
on a gap or conflicting replay.
The example uses a one-hour, always open feed. Choose the actual venue's sessions
and cadence in your implementation.

## Resolve the scope at run time

Authorize the caller for the account and configuration before opening a private
feed. Pass the stored selection to
`ms_markets_connectors.services.bars.validate_configuration_scope`. It returns
a normalized source and deduplicated UUIDs. Check ownership and eligibility
separately. The function validates the selection shape only.

| Source | Input and membership |
| --- | --- |
| `assets` | Supply a nonempty `asset_uids` list. Resolve those Markets UUIDs to instruments in a batch. |
| `account_holdings` | Omit explicit IDs. Read the account's holdings for the applicable period. |
| `portfolios` | Set `portfolio_owned=True` and omit explicit IDs. Resolve the portfolio's dated membership, including exits. Reserve `allow_legacy_portfolios` for existing legacy configurations. |

Use the registered asset identifier as the output key. Use the instrument's
`price_identifier` for the feed, even when execution uses another symbol. Fail
or report missing mappings explicitly. A missing price cannot establish a zero value.

## Read and persist

Implement `ms_markets_connectors.providers.PriceSource.bars(instruments, *, start, end)`
and bind it as `Provider(prices=..., catalog=...)` alongside existing ports.

1. Define aware UTC boundaries, a timestamp convention, frequency, feed,
   adjustment and finality rule. Normalize inclusive venue timestamps before
   filtering. A final bar must have closed by the data cutoff. Keep open time
   separately if the observation is indexed by close. Never let a valuation see
   a close before it occurred.
2. Validate returned symbol, interval, finite prices, OHLC ordering, volume
   and coverage. Page within venue limits. Stop if pagination cannot progress.
   Count distinct aligned closes in each asset's required window. Describe
   gaps using the trading calendar, including short sessions. For sparse feeds
   define what an interval without trades means before rejecting missing bars.
3. Partition by feed and profile. Within one profile persist one row per
   `(time_index, asset_identifier)` with an atomic unique key. An identical
   replay writes nothing. Reject conflicting duplicates or apply the provider's
   reviewed correction policy. Track progress per asset so a new member can
   backfill while existing members keep their history.
4. For a Markets asset-indexed updater, publish the UTC time and registered
   identifier index with the provider's declared table schema. Keep concrete
   updater and table classes at importable module scope. Serialize identifiers
   and stable profile values. Resolve credentials, clients, membership and
   dependencies from storage in each process.

## Schedule and verify

For hosted data, follow `ms_markets/assets/asset_indexed_updaters` and
`metatables/metatables-time-index-table-updates` under `.agents/skills/`.
Store the provider's table and profile separately from mutable membership.
Run the installed Markets `node_arguments` and MetaTables `rebuild_updater`
path in a fresh worker. Verify the class, table and update hash survive.
Read dependencies from their tables. Compare dated membership before, during
and after an exit. Enforce per-asset watermarks and a bounded correction window.
Handle a venue retention gap explicitly. A current holdings backfill cannot
establish historical membership. Verify an accepted Job by reading its run
and persisted rows using [the operations guide](../ms-connectors-operate-provider/SKILL.md).

Declare hosted Jobs and schedules in the provider workflow. Filter paused
configurations and deduplicate selected UUIDs before calling
`ms_markets_connectors.operations.jobs.dispatch_bars(job=..., selected=...,
active=..., start_run=...)`. Supply active IDs as canonical strings. The callback
receives one UID at a time and returns an object with `job_run_uid`. Build run
arguments with `configuration_command_args(uid)`. Inspect launched, skipped and
failed entries. A dispatcher snapshot alone does not prevent concurrent starts.

Test a partial window, an overlapping replay, an unrelated symbol, a membership
change and a fresh process rebuilding from identifiers only. Verify historical
rows survive. For pricing a strategy, also read the
[portfolio skill](../ms-connectors-portfolios/SKILL.md).
