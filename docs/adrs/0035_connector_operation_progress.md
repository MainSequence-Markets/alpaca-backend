# ADR 0035: Connector Operation Progress

## Status

Proposed on 2026-12-13.

## Context

The [Alpaca API](../api.md) can create a portfolio and then fail to start its first
run. Account sync can return HTTP 200 with a failed operation. Asset registration
records steps while a background task works. The response status alone cannot tell
us which part of the requested work finished.

## Decision

Expose a read-only view of the progress Alpaca can verify. Start with provided-weight
portfolio creation. Use the common `OperationProgress` type for each supported action.
Keep the existing action responses and detailed result routes unchanged.

### Evidence for each action

| Action | What Alpaca records |
| --- | --- |
| `portfolio_create` | Validation, signal and rebalance definition, weight publication, portfolio creation, then the configuration and bars commit. |
| `portfolio_update` | Confirmation that the requested weights were recorded. |
| `portfolio_run` and `bars_update` | Admission at HTTP 202, then the actual execution outcome from the recorded run. |
| `account_sync` | The start and finish of holdings capture, target sizing and allocation. Preserve deferred allocation under [ADR 0023](0023_account_sync_sizes_and_allocates_funds.md). |
| `asset_registration` | The recorded steps and outcome of the requested plan or execution. |

For `POST /v1/portfolio-configurations/provided-weights`, reuse of an account and key
can return `created: false`. Check the original request before attributing a write
to this attempt. Key reuse alone cannot prove that new weights were applied.

Keep the `run` and `run_error` fields distinct from the creation outcome. Starting
a run can fail after creation commits. A recorded observation and the first rebalance
remain separate facts under [ADR 0024](0024_portfolios_from_provided_weights.md).

### Observation and recovery

Accept an optional `operation_uid` query parameter on participating actions.
Return the latest authorized snapshot at `GET /v1/operations/{operation_uid}/progress`
with `Cache-Control: no-store`. Use JSON for the initial rollout. Keep observation
passive. A read cannot call the broker, dispatch work or repair an operation.

Use [ADR 0019](0019_account_owners_vouched_for_by_trusted_applications.md) and
[ADR 0028](0028_every_portfolio_belongs_to_one_account.md) to check the acting owner
and account. Scope asset registration to its issuer. Recheck access on every read.
Return 404 for an inaccessible attempt. Omit credentials, raw inputs, account values,
provider replies and job handles.

Claim each attempt before dispatch. Store progress durably across API processes and
advance the version when a checkpoint commits. After a lost acknowledgement or an
interrupted task, retain the guard against duplicate writes. Report `uncertain` when
the effect is unresolved. Reconcile from authoritative records outside the read path.
Preserve the startup rules in [ADR 0020](0020_dependencies_that_are_starting.md).

## Consequences

Intermediate sync steps currently held in memory need durable checkpoints. Enable
each action only when another process can recover its state and confirm its outcome.

## Validation Plan

Use test doubles to exercise key reuse with different weights, a failed first run,
a delayed rebalance, deferred allocation, a failed sync with HTTP 200 and an interrupted
registration. Verify owner isolation, recovery on another replica, zero broker calls
on reads, no duplicate writes and unchanged legacy responses.
