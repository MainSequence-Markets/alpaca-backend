---
name: ms-connectors-markets-runtime
description: Wire a connector to the authorized Markets API and durable provider storage. Use for runtime startup, model ownership, MetaTables migrations, PostgreSQL, idempotent writes and recovering interrupted sync operations.
---

# Start the Markets client and provider storage

Use `ms-markets-connectors onboard --path .` in the consuming environment.
Read `ms_markets/start_here/SKILL.md` and `ms_markets/platform/producer_boundary/SKILL.md`
under `.agents/skills/`. The following checklist also works with just the connector wheel.

## Set up each process

1. Build the client once per worker using `use_remote_backend(LazyRemoteBackend())`
   from `msm.api.remote` and `msm.client` before using any Markets row method.
   Reuse `active_remote_backend()` when already configured. In hosted mode grant
   access to the intended Markets branch. Keep any local endpoint override
   under operator control. Use one backend per process. Never choose it from
   request data. Resolve `.client` lazily for `services.transactions.MarketsTransactions`.
2. Publish accounts, assets, holdings, signals and portfolio series through Markets.
   Read them through the same API. Keep owner bindings, encrypted credentials,
   sync operations, pending publication requests, provider prices and private
   ledgers in the connector. Never give Markets access to these tables or write
   Markets tables via SQL. Record which rows survive closure and why.
3. For MetaTables use importable top-level mapped classes on one project-owned
   declarative base. List models in the provider and migration metadata. Pin the
   migration package name and table keys. Grant workers the minimum access in
   each namespace. Read `metatables/metatables-migrations/SKILL.md` for the installed
   interfaces. For a provider-owned PostgreSQL store use a versioned schema,
   migrations outside request handling, bound parameters and scoped transactions.
4. Verify schema compatibility on startup and before Jobs write. Fail readiness
   on missing or incompatible storage. Never perform hosted DDL on import. Run
   migrations in a separate Job, add fields before requiring them and retire
   obsolete fields in a later revision.

## Managed storage and authentication

For private MetaTables storage, give the migration Job and readers access
to the MetaTables branch in the selected Environment. Let the migration
provider register an application-specific namespace and declare the owning
branch's required role. Do not copy direct database credentials into the
API. Other branches and people need separate grants. A migration workload
and an API workload are distinct identities.

A read followed by a remote write spans requests. Use a generation per
binding. Guard the update by owner, account, active state and generation.
Advance it in the same `MetaTable.execute_transaction` as the operation
and fill writes. Use `GuardedStatement(..., expect_rows=1)` on the claim.
A failed guard must roll back every statement. Test a stale generation,
an ambiguous commit, recovery and revocation. Keep provider network calls
outside the transaction.

For a Production-only task use the
[hosted release checks](../ms-connectors-operate-provider/references/production.md).
Use the following staging procedure only when staging is in scope.

## Pin a staging target

A local checkout can default to a production branch while the developer also
has access to a test Environment. Before staging writes, verify the approved
`OrganizationEnvironment.uid` and `is_production=False` with the signed-in SDK.
Trace the Markets `ResourceRelease` to its `CodeRepositoryBranch`, Environment
and repository. A FastAPI release may be available without a project MCP.
Check the deployed row operations with `MarketsClient.describe_row_operations()`.

In a new process pin the verified `MARKETS_API_RELEASE_UID` **before** creating
a backend. `MARKETS_API_URL` takes precedence. Refuse an unexpected URL, an
already bound client or any mismatch in the resolved release. Keep SDK
authentication separate from target selection. Never copy session secrets
into scripts, logs or test artifacts. Use a disposable provider database.

## Coordinate two independent stores

[The recovery example](references/runtime.py) demonstrates local transactions,
a restart and an idempotent publication double. Supply an authorized reader
and implement [typed registration](../ms-connectors-register-assets/SKILL.md)
for the real request.

- Persist an operation and its owner before work. Uniquely claim each account
  and capture time. Exclude a second worker or use a lease with fencing.
- In one transaction record normalized fills, the complete frozen publication
  request and its checkpoint. Compare decimals, instrument, side and time for
  repeated fill IDs. An unequal row is a reconciliation error. Roll back the batch.
- Commit before network I/O. After an ambiguous outcome read back by stable
  account and observation time. Validate account, holdings and time before
  completing the operation. On recovery reauthorize, lock or conditionally
  update the operation, and resume the same request. Never refetch a newer
  report under the previous identity or overwrite conflicting history.
- Distinguish stale work with no staged evidence from a possibly completed
  publication. Give operators bounded recovery and an explicit unresolved state.
  Verify recovery twice. Keep failed downstream steps separate from durable capture.

Test fresh install, upgrade, competing writers, crash before and after the
remote commit, revoked access, JSON lists, precise quantities, timestamps and
constraint failures on the deployed dialect. Run the
[operations checks](../ms-connectors-operate-provider/SKILL.md) before release.
