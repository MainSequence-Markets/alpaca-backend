---
name: ms-connectors-portfolios
description: Implement account-owned analytical portfolios in a provider using ms-markets-connectors. Use for application-supplied weights, signal publication, portfolio configuration and pricing, scheduled portfolio Jobs, and safe retirement.
---

# Connect application weights to Markets

Install `ms-markets-connectors[portfolios]` for the Markets portfolio engine.
The [offline example](references/portfolio.py) uses a publication double and
a fake Markets client. It exercises ownership, signal validation, dispatch
and a tick with one successful run and one failure. It also checks retirement
without a deployment. Short paths below are under
`ms_markets_connectors`.

## Bind the configuration

- Load the account registration, signal definition and portfolio configuration
  from provider storage. Verify the [acting owner](../ms-connectors-account-sync/SKILL.md)
  and compare account UIDs even when one person owns both accounts. Reject
  missing rows before calling `OwnerPolicy.require_account_owner`.
- Persist stable configuration UID, Markets portfolio UID, portfolio unique
  identifier and signal UID separately. Preserve prior IDs on replay. The
  application owns the account relationship. The analytical engine consumes
  signals and prices independently of brokerage fills and cash.
- Implement `providers.PortfolioPolicy` with `calendar`, `annualization` and
  `build_configuration(configuration_uid)`. Bind the actual valuation instrument,
  quote currency, [price profile](../ms-connectors-market-data/SKILL.md), maximum
  staleness and rebalance clock. State the provider's session and annualization
  conventions. For derivatives distinguish exposure from settled value. Use the
  Markets strategy's instrument terms and lifecycle models for quantity steps,
  multipliers, funding and settlement. Do not silently substitute cash equities.
- Keep the provider's rebalance state and event ledger private. For hosted
  runs, declare importable module-level table classes on the Markets contract
  bases and your application's base. Rebuild runtime dependencies from identifiers.

## Validate, publish and run

1. Pass a sequence of `{"observed_at": aware_time, "weights": {identifier: number}}`
   to `services.weights.normalize_observations`. It sorts by UTC and rejects
   duplicate instants, missing zones, booleans and nonfinite numbers. Check
   registered assets, account eligibility and strategy limits yourself. Preserve
   zero weights. Never renormalize an input to hide an invalid exposure.
2. Publish the entire validated map via
   `services.series.publish_signal_weights(signal_uid, rows, description=...)`.
   Use the authorized application identity. Markets checks signal management
   and refuses conflicting history. Propagate permission failures and handle
   `SignalWeightsRefused`. Prevent a replay from launching a second initial run.
3. For scheduled work call `operations.jobs.dispatch_portfolios` with a list
   of due configurations and a set of active configuration UID strings.
   `preflight_many` returns a mapping keyed by string UID with an object
   exposing `allowed` and `blockers` (a list of strings), or an exception, for each candidate.
   `start_run(job, allowed_uids)` returns a pair with the JobRun UID first.
   Submit one tick using `configuration_command_args(*allowed_uids)`. Report
   skipped and failed configurations separately. The workflow owns the schedule.
4. In the Job, construct `services.series.PortfolioRunEntry` for each configuration.
   Supply the engine configuration, portfolio unique identifier and registered
   calendar UID. A display name like `24/7` is insufficient for a hosted run.
   Pass them to `run_portfolios(entries, rebalance_output_table=..., event_ledger_output_table=...)`.
   Each answer in input order is a `PortfolioRunAnswer` or an exception. Check
   the UID and unique identifier on successful answers before saving results. Record
   the actual published row counts and first rebalance per successful run.
   Read history via `portfolio_values` and `portfolio_weights_as_of`. Published
   series stay in Markets.

## Verify valuation before release

Use `ms_markets/portfolios/portfolio_workflow` in the onboarded skills.
Exercise a real engine run against disposable storage. Use a registered
calendar UID, typed instrument terms and prices available at the rebalance
instant. Test stale and missing marks separately from missing trade candles.
For perpetuals reconcile funding, variation margin, quantity rounding and
contract multipliers against an independent fixture. An exposure can remain
open with zero settled value. Read back published weights and values through
Markets and verify that private rebalance and event rows stay in provider
storage. Verify two identical ticks publish no duplicate history.

## Retire safely

Retirement preserves history. Bind `services.transactions.MarketsTransactions`
to a supplier of the authorized Markets client. Call `retire_portfolios` with
portfolio UIDs. Keep local state for any UID missing, refused or still in an
account target. Change the local configuration only on confirmed retirement.
Resume an interrupted update using the same identities. Do not clear an account
target automatically. For a separately authorized permanent deletion, check
references, remove private dependents with `services.series.delete_private_series`
in dependency order and delete the registry row only when unreferenced.
Keep signals still followed by other configurations.
