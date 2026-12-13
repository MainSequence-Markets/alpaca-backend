# ADR 0035: Progress Events On A Long Request

## Status

Proposed on 2026-12-13. Not implemented. It applies ms-markets ADR 0068
(`msm.api.http.progress_stream`, ms-markets 6.5.0) to this application.

The first version of this ADR, proposed earlier the same day, read progress from a separate
route, `GET /v1/operations/{operation_uid}/progress`, keyed by an `operation_uid` query
parameter, with every checkpoint stored so that any API process could answer it. ADR 0068
withdrew that shape upstream on the same day. This version replaces it, and nothing of the
first version was built.

## Context

Two actions finish inside their own request and take long enough that the person who started
them should see what is happening:

- **Account sync.** `POST /v1/accounts/{account_uid}/actions/sync` reads the Alpaca account,
  publishes its holdings, sizes the account's target and allocates the snapshot to its funds
  ([ADR 0023](0023_account_sync_sizes_and_allocates_funds.md)). It records an operation when it
  starts and answers `200` with the terminal `ObservableOperation`, also when a step failed.
  `GET /v1/operations/{operation_uid}` answers that operation again to its owner.
- **Portfolio creation from provided weights.** `POST /v1/portfolio-configurations/provided-weights`
  ([ADR 0024](0024_portfolios_from_provided_weights.md)) reads and validates its inputs, creates
  the signal definition, publishes the weights with the `Portfolio`, commits the configuration
  with its own bars configuration and, when the request asks, starts the first run. A first run
  that does not start does not fail the create: `run` and `run_error` say why. It records no
  operation. A `key` makes it repeatable
  ([issue #43](https://github.com/mainsequence-projects/alpaca-connectors/issues/43)).

Today the caller of either sees nothing until the answer arrives.

Work that outlives its request is already observable, and this ADR does not change it:

- `POST /v1/assets/registration/operations` answers `202` with an operation, read at
  `GET /v1/assets/registration/operations/{operation_uid}`;
- a portfolio run and a bars update answer `202` with a Job run, read at
  `GET /v1/operations/job-runs/{job_run_uid}`.

## Decision

### 1. Two actions stream their progress

Account sync and provided-weights portfolio creation answer the event stream of ADR 0068 to a
caller that sends the request with `Accept: text/event-stream`. Without that header they answer
exactly as today. `*/*` does not select the stream. Both list `text/event-stream` beside
`application/json` among their success responses in OpenAPI.

The routes use the helpers ms-markets ships (`accepts_progress_stream`, `progress_event`,
`result_event`, `error_event`, `progress_stream_response`) and frame no event of their own.

### 2. What each action reports

| Action | `action` | Steps | `operation_uid` |
| --- | --- | --- | --- |
| Account sync | `account_sync` | `capture_holdings`, `size_targets`, `allocate_funds`: the operation's own steps | The sync's operation |
| Provided-weights create | `portfolio_create` | `define_signal`, `publish_weights`, `commit_configuration`, then `start_first_run` when the request asks for a run | None |

- A `progress` event is sent when the action starts and each time a step starts or ends. It
  carries the whole snapshot: the steps with their status, and the running step as
  `current_step`. Account sync builds it with `OperationProgress.from_operation` from the
  operation it is running.
- The `result` event carries the body the action answers without the stream, so a caller parses
  it with the model it already uses.
- A sync step that fails is still the `result`: a failed operation, as the JSON answer is today.
  A sync that skips sizing and allocation (no target, or an allocation deferred until a first
  rebalance) shows those steps `skipped`, with the operation's own messages.
- A create whose `key` the account already used answers its `result` at once, with
  `created: false` and no progress event: it writes nothing.
- A first run that does not start shows `start_first_run` as `failed`. The `result` still
  carries the created portfolio, with `run_error`.
- Labels and messages are fixed text in the caller's product vocabulary. They never carry a key
  value, a request value, an account value, Alpaca's or Markets' own words, or a Job handle.

### 3. Refusals before the work, failures after it

The checks that run before the work stay ordinary HTTP errors, answered before any stream
starts:

- an unknown account, or one the acting owner may not reach
  ([ADR 0019](0019_account_owners_vouched_for_by_trusted_applications.md),
  [ADR 0028](0028_every_portfolio_belongs_to_one_account.md)), answers `404`;
- an inline bars account the owner may not configure, and inputs the create's read and
  validation refuse, answer as they do today;
- a dependency that is still starting before the work began answers
  [ADR 0020](0020_dependencies_that_are_starting.md)'s `503 dependency_starting`.

So the create runs its read and validation before it answers. Its stream starts with the
`define_signal` step.

Once the stream has started, its status is `200`. A failure the route would have turned into an
HTTP error ends the stream with an `error` event built by `error_event`, which sanitizes it with
`api_http_error` exactly as the JSON path does: the same status and `detail`, ADR 0020's
`dependency_starting` included. For account sync only a failure to record the operation can do
that. A create that fails deletes everything it stored, as today
([issue #37](https://github.com/mainsequence-projects/alpaca-connectors/issues/37)).

### 4. The work does not depend on the connection

The action runs to its end in the API process that started it, whether or not the caller is
still reading. The stream only reports it. A caller that goes away stops receiving events; it
does not stop the sync between two steps, or the create between its publication and its commit.
A sync's operation therefore always ends `succeeded` or `failed`, as it does today.

### 5. When the stream is lost

A stream that ends without its `result` or `error` event says nothing about the outcome:

- **Account sync.** Every progress event carries the operation's `operation_uid`. The caller
  reads `GET /v1/operations/{operation_uid}` for the outcome. The operation row is written when
  the sync starts and when it ends, as today, so a read while the sync runs answers `running`.
- **Provided-weights create.** It records no operation, so `operation_uid` is null. A caller
  that sent a `key` can send the same request again: the key answers the portfolio created with
  it (`created: false`) and writes nothing, and a first attempt that failed left nothing behind,
  so the repeat creates the portfolio. A repeat with other observations does not apply them;
  new weights go to `POST /v1/portfolio-configurations/{configuration_uid}/weights`. A caller
  that sent no key can only look for the portfolio among the account's configurations.

### 6. What does not change

- Without `Accept: text/event-stream`, both actions answer as today: the sync `200` and the
  create `201`.
- No route that answers `202` streams. Asset registration operations, portfolio runs and bars
  updates are read as before.
- `POST /v1/assets/registration/execute`, weights updates and the other short actions do not
  stream.
- The Agent's tools call neither action and do not change.
- No table, migration, stored progress or second route.

## Consequences

- The sync's intermediate steps stay in memory and reach the caller only through the stream.
  The stored operation still changes only when the sync starts and ends. The first version's
  durable checkpoints, versions and `uncertain` state are not needed.
- Any API replica serves a stream, because the stream stays on the connection that does the
  work.
- A streaming request holds its connection for the whole action, as the JSON request does now.
  ADR 0020's caller deadline (`Mainsequence-Request-Timeout-Ms`) applies unchanged.
- A streamed create answers `200`, not `201`. Its `result` says whether it created
  (`created`).
- Progress is live only when every hop passes the events on as they are written. This
  application's own middleware only sets headers and never reads a body. ADR 0068 does not
  verify the hosted path between a caller and this API. A hop that buffers delivers every event
  together at the end: the answer is still correct, only not live.

## Not Decided Here

- Streaming any other action, such as asset registration's `execute`, the bulk holdings capture
  or a weights update.
- Progress in the Agent's tools.
- How a site or the Command Center shows the events.

## Verification

Tests with test doubles, through FastAPI's test client:

1. Without the header, and with `Accept: */*`, each action answers the same status and body as
   before.
2. With the header, each action answers `text/event-stream` with `Cache-Control: no-store`:
   progress events in step order, each a valid `OperationProgress`, then one `result` that
   validates against the action's response model and equals the JSON answer for the same
   doubles.
3. Every sync progress event carries the operation's `operation_uid`. A failed step ends with a
   `result` carrying the failed operation, not an `error`. A failure to record the operation
   ends with an `error`.
4. An unknown account, an account the acting owner may not reach, invalid weights and a
   dependency starting before the work answer the ordinary HTTP error, not a stream.
5. A create that fails after the stream started ends with a sanitized `error` event carrying the
   status and `detail` the JSON path answers, and leaves nothing stored.
6. A create with a reused key answers its `result` with `created: false` and no progress event.
   A first run that does not start shows `start_first_run` failed and the result's `run_error`.
7. A caller that disconnects mid-stream does not stop the sync: its operation ends `succeeded` or
   `failed` and is read at `GET /v1/operations/{operation_uid}`.
8. No progress event carries a key value, a request value, an account value or a provider's
   words.

After the first deploy, one stream through the hosted path records whether the events arrive as
they are written or together at the end.
