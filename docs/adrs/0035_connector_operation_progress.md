# ADR 0035: Connector Operation Progress

## Status

Proposed on 2026-12-13. No API or storage changes in this proposal.

## Context

A caller can wait through the entire creation of a portfolio and still have to wait for
its first run. Account sync returns a completed operation, even when a step failed.
Asset registration records steps while a background task works. The [existing API](../api.md)
answers different questions with these results. A caller needs one way to ask how far
an attempt has reached, including from another replica after a disconnect.

## Decision

Adopt **OperationProgress v1** from
[MainSequenceMarkets ADR 0068](https://github.com/mainsequence-projects/MainSequenceMarkets/blob/development/docs/ADR/0068-connector-operation-progress.md).
Use the released `msm.api.http` type and shared
[conformance examples](https://github.com/mainsequence-projects/MainSequenceMarkets/blob/development/docs/ADR/0068/operation-progress-v1.examples.json).
Keep the existing action responses and result lookups. Advertise `x-operation-progress`
only on actions that pass the contract tests. Accept the optional `?operation_uid={uuid}`
on those actions. Keep any mapping to a domain operation or JobRun private.

Serve `GET /v1/operations/{operation_uid}/progress` from durable state with
`Cache-Control: no-store`. Start with JSON only. The optional
`GET /v1/operations/{operation_uid}/events?after={version}` can later send the same full
snapshots if the authenticated path supports incremental delivery. A read or reconnect
never starts work, contacts a broker or repairs a record.

### What each action can confirm

1. **Portfolio creation first.** For
   `POST /v1/portfolio-configurations/provided-weights` report `portfolio_create`.
   In `create_provided_weights_portfolio`, record validation, definition of the signal
   and rebalance rule, publication of weights and portfolio creation, then the configuration
   and bars commit. Only advance a step when the corresponding operation confirms it.
   Account and key reuse can return `created: false`. Resolve the original intent before
   reporting success. Reuse alone says nothing about whether new observations were applied.
2. **Separate the run.** With `run=true`, keep the existing `run` or `run_error` result.
   Creation can succeed even if starting a run fails. For
   `POST /v1/portfolio-configurations/{configuration_uid}/weights` report
   `portfolio_update` against the confirmed write. Preserve the differences between
   effective dates, recorded observations and completed rebalances under
   [ADR 0024](0024_portfolios_from_provided_weights.md).
   For `POST /v1/portfolio-configurations/{configuration_uid}/actions/run` and bars runs,
   map a 202 to admission. Publish `portfolio_run` or `bars_update` completion only from
   execution evidence. Keep `GET /v1/operations/job-runs/{job_run_uid}` for the job result.
3. **Account sync.** For `POST /v1/accounts/{account_uid}/actions/sync` persist each start
   and finish of `capture_holdings`, `size_targets` and `allocate_funds` as it happens.
   Today intermediate changes can stay local until the final save. Preserve
   [ADR 0023](0023_account_sync_sizes_and_allocates_funds.md) and its deferred allocation
   result. Show skipped work honestly and never claim funds were allocated when deferred.
   Derive the outcome from the operation returned with HTTP 200. Keep the typed
   `GET /v1/operations/{operation_uid}` result unchanged.
4. **Asset registration.** Project the steps already recorded by
   `POST /v1/assets/registration/operations`. Keep its existing result route and the
   synchronous plan and execute paths. A background task can die after admission.
   Reconcile a stale claim before allowing any fresh execution.
5. **Account removal.** Extend observation only after retaining the existing confirmation,
   dependency checks and proof of removal. Observation can never confirm a deletion.

### Authority and recovery

Apply [ADR 0019](0019_account_owners_vouched_for_by_trusted_applications.md) and
[ADR 0028](0028_every_portfolio_belongs_to_one_account.md) on admission and observation.
Bind account work to the verified acting owner and account, and asset work to its verified
issuer. Recheck access on every read. Hide inaccessible attempts behind the unknown-key 404.
Keep credentials, job handles, provider replies, account values and private inputs out of progress.

Use connector-owned storage shared across replicas. Atomically claim each key and protect the
resource before dispatch. Store evidence of writes separately from an uncommitted local
transaction. If a write may have succeeded, publish `uncertain`, keep the guard and reconcile
from existing records outside the read path. No second weights publication, job dispatch or
deletion follows from a timeout. Preserve the pre-effect startup handling in
[ADR 0020](0020_dependencies_that_are_starting.md).

## Consequences

The projection adds durable checkpoints and reconciliation. The caller can display a real
milestone before the response arrives and recover it after a restart. No live market feed
or streaming dependency is required. Roll out creation first, then the other actions
independently after the shared release.

## Validation Plan

Run the common fixtures and demonstrate cross-replica reads and owner isolation. Race admission
with the same key and with a second key for unresolved work. Simulate creation followed by
a lost reply, reuse with different weights, a failed first run, a delayed rebalance, deferred
allocation, a failed sync with HTTP 200 and a dead registration task. Check one effect per
intent, truthful final states, zero provider calls on reads and unchanged legacy responses.
