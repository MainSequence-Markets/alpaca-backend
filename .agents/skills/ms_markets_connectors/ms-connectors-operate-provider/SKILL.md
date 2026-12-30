---
name: ms-connectors-operate-provider
description: Package, deploy and operate a read-only or trading connector in a Main Sequence CodeRepository. Use for API entry points, schema readiness, workflow Jobs, access grants, incident recovery and release acceptance.
---

# Operate a connector

For an authorized Production deployment, use the
[hosted release checks](references/production.md) for branch selection,
the exact image, workload authentication and account readback. Keep the
synthetic position tests below in disposable environments.

## Make the release reproducible

Use [the runtime](../ms-connectors-markets-runtime/SKILL.md) and
[API](../ms-connectors-expose-provider/SKILL.md) to assemble an importable
app with dependencies from trusted deployment configuration. Supply
`api/app/main.py` and a documented factory. Never default to a demo account,
mock client, embedded key or in-memory database when production configuration
is missing. Make liveness cheap. Verify schema, permissions and dependencies
for readiness with timeouts. Sanitize failures. Test with two authenticated
users and verify the hosted requester path separately.

Lock dependencies and export the installation manifest used by the target
runtime. Build a wheel, install it in a clean environment with no editable
provider, then run tests outside its source tree with
`python -I -m pytest -q -o pythonpath=`. In a new interpreter check each
provider, worker and shared module's `__file__` resolves inside the intended
installation. An editable install or an earlier import can load an older
build even with the expected version. Verify identity before the first write.
Run [the offline readiness exercise](references/readiness.py).

## Deploy in dependency order

1. For a hosted release obtain the branch workflow template and validate YAML
   with the platform before promotion. The authenticated
   `mainsequence code-repository update-platform-skills --path .` supplies
   `mainsequence_platform/pod_manager/code_repository_workflows`. Avoid shipping
   a guessed workflow. Keep declarative files directly under `.mainsequence/workflows/`.
2. Build the candidate image. Run an idempotent migration Job from that image.
   Deploy the API only after success, then verify the exact running revision.
   The migration Job owns schema changes. An ordinary writer must refuse a
   schema behind its required revision. Keep migrations additive while older
   workers can run. Test upgrade and rollback against disposable storage.
3. Declare Jobs and schedules in the workflow. Let a dispatcher with runner
   access start worker Jobs by configuration UID. Persist run IDs and poll
   actual runs. Configuration belongs to the provider. A JobRun holds only
   its selected identifiers. Recheck paused, owner and scope at execution.
   Apply [bars](../ms-connectors-market-data/SKILL.md) and
   [portfolio](../ms-connectors-portfolios/SKILL.md) dispatch rules separately.
4. Grant API, migration, dispatcher and worker access independently. List the
   branch, namespace, secret and Job each needs. Keep trading off for a reader.
   Never add a signing dependency or execution tool to prove deployment.

## Exercise in staging and recover

1. [Verify the staging release](../ms-connectors-markets-runtime/SKILL.md).
   Inspect the actual calendar, collateral and underlying index. A fresh
   Environment can lack all three. Provision missing dependencies only within
   scope. Apply a reviewed instrument plan and verify the resulting terms.
2. Use a dedicated test account. For a read-only venue, a synthetic short in
   Markets followed by a real public flat observation exercises closure without
   a trade. Label the fixture and keep it separate from customer accounts.
3. Restart, replay the frozen observation and assert the same set UID.
   Check the authenticated API operation status, account, time, UID and row
   count even on HTTP 200. Verify the previous short at its exact time and the
   latest zero-row set through `services.holdings.read_snapshot`. On Markets
   6.6.3 cross-check the native `GET /api/v1/account/{uid}/holdings/by-fund/`
   response for the matching `source_account_holdings_set_uid`, timestamp,
   empty residuals and no fund positions. Reopen, close again and reject
   conflicting replay. Revoke the binding and verify denial before venue I/O.
4. Clean up only test-owned resources within scope. Report local API tests
   against a live Markets release separately from hosted connector deployment,
   workload grants and requester isolation. Mark skipped checks unverified.

Measure request and venue durations, freshness, pending operation age,
conflicts, failed Jobs and dependency failures. Alert on stale captures and
stuck operations. On outage pause dispatch, recover pending operations by
stable identity, verify readback and only then resume. On a bad release restore
the compatible image and lock. Recheck readiness, migration compatibility,
caller isolation, history and scheduled work before declaring recovery.
