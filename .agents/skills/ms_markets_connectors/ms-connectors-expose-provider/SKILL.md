---
name: ms-connectors-expose-provider
description: Expose a provider built with ms-markets-connectors through authenticated v1 FastAPI routes, discovery, optional CLI or MCP tools, and verify the wire contract with ConnectorClient. Use for provider API work and conformance testing.
---

# Serve the capabilities the provider implements

Use `ms-markets-connectors[fastapi,testing]` for the HTTP example. Keep the
provider package importable without starting a broker or opening a connection.
Use the application's existing API entry point. Keep venue logic in services.

## HTTP and identity

Read [api.py](references/api.py) for the application factory and an offline
discovery check. It takes an account service backed by the provider's registration
and operation stores. Use the [account workflow](../ms-connectors-account-sync/SKILL.md)
for those callbacks. Import shared schemas from `ms_markets_connectors.contracts`
submodules, and generic HTTP errors from `mainsequence_command_center.fastapi`.

- Mount the provider routers and call `mainsequence.server.fastapi.install_request_identity`
  once. Reuse an existing installation. Obtain the verified requester when present,
  otherwise the caller, through `mainsequence.client.User`. Apply the provider's
  access policy. Never derive an owner from body fields or unverified headers.
- For account explorers return `contracts.explorer.ExplorerCatalog` with explicit
  `AccountCapabilities` for the current release. Enable key requests and bulk
  actions only where implemented. Validate the OpenAPI document and actual
  account and holdings pages with the TypeScript companion.
- Other connectors can return `contracts.resources.CapabilityCatalogResponse` from
  `GET /v1/project-state/capabilities`. Derive features from the same summaries.
  Use `partial` for limited behavior. `Provider.capabilities()` is not this response.
  A capability flag grants no access. For collections use `fastapi.resources`
  pagination and discovery helpers with an authorized query.
- Use `ACCOUNT_SYNC_PATH` for the bodyless POST and `OPERATION_PATH` for the GET.
  The shared `fastapi.sync.sync_request` calls the account access check before
  fetching registration. Bind the read to the same owner and recheck any mutable
  registration before using credentials. Translate failures to safe HTTP errors
  without echoing arguments, broker messages or secrets.
- Use the same `AccountSyncOperation` response model for both routes. A refusal
  raises an HTTP error. In-request completion returns 200 even for a recorded
  failed operation. Only a provider with actual queuing returns 202 for a queued
  operation. Scope every operation lookup by owner and hide inaccessible records
  behind the same 404 as an absent UID.

## Client and acceptance tests

For deployment, build a concrete application from trusted environment settings
in the host entry point. Keep network work out of imports. Install safe
validation and dependency error handlers. Strip invalid input values and
exception text from responses and logs. Emit structured action, operation ID,
duration, status and trace context. Test missing dependencies and readiness
with timeouts. Never silently substitute fixture data.

Exercise the real SDK middleware with both direct and hosted identities.
Include a caller acting for another requester and a denied cross-owner lookup.
Trust gateway delegation only through an explicit allowlist. Recheck durable
bindings on revocation. Keep health, discovery and operations within the
intended authorization boundary. Verify the installed wheel and startup with
[the operations skill](../ms-connectors-operate-provider/SKILL.md).

Use `ConnectorClient` with a caller-owned authenticated session bound to the API.
In tests, mock the SDK's local identity lookup for synthetic callers, keep the
middleware active, and replace broker and Markets I/O with doubles. For Starlette
`TestClient`, pass `LocalTransport(session)` from the example to consume its
unsupported timeout argument. Keep timeouts enabled for real HTTP transports.

```python
from ms_markets_connectors.client import ConnectorClient


def exercise(session, uid):
    client = ConnectorClient(session)
    assert any(f.id == "accounts" for f in client.capabilities().features)
    op = client.sync_account(uid)
    saved_uid = op.operation_uid
    done = client.wait(op, timeout=5)
    assert done.status == "succeeded" and done.result.account_uid == str(uid)
    assert client.operation(saved_uid) == done
```

Save the operation UID before polling. On a wait timeout resume the GET using
that UID. Never automatically repeat a POST with an uncertain outcome. Test
anonymous denial, a second owner, a missing UID, and a failed capture as well as
success. Reopen the store and assert that another GET causes zero new captures.

## Optional interfaces

Use `ms_markets_connectors.cli.parsers` to bind supported groups to provider
handlers. For an Agent, explicitly select `agent_tools.schema.ProjectAgentTool`
entries. Install MCP after request identity. Allow independent reads in parallel,
sequence mutations and require exact `DELETE <uid>` confirmation for deletes.
Keep order actions and raw credentials out of tools, and key values out of the
CLI. Developer guidance stays in `.agents/skills/`, separate from runtime skills.

For a new provider with these interfaces, compare
`ms_markets_connectors.testing.surface(app, parser, tool_names)` to your own
reviewed baseline. The packaged `assert_surface` fixtures cover only the original
two providers. For HTTP alone compare OpenAPI methods and paths directly. Also
verify response schemas and behavior, which the surface snapshot cannot prove.

On a hosted release verify identity separately at the inbound and downstream
boundaries. Call the release with the SDK. Check that the verified owner can
read their operation and that the workload can access Markets and the private
ledger under its own grants. Readiness should exercise both dependencies.
Test unbound and revoked lookups. A successful signed-in local SDK call
cannot establish the workload's authorization.

When the installed version supplies them, import `assert_reader_surface` and
`assert_reader_readback` from `ms_markets_connectors.testing.reader`.
Pass the app and an explicit `additional={("GET", "/v1/...")}` allowlist to
the first. After a successful capture, call the second with the owner,
different owner and anonymous TestClients and the returned operation model.
It only issues GETs. Count venue reads to prove retrieval is side-effect free.
The helpers work without a provider name, CLI, Agent or sibling checkout.
