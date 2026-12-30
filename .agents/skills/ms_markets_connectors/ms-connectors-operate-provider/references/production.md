# Verify a hosted, read-only release in Production

Use this path when deployment to Production is authorized. Keep all remote
calls in that Environment. An isolated package or migration test can run
offline. Keep synthetic open/close sequences in disposable tests.

## Establish the target and artifact

1. Read the authenticated Environment and `CodeRepositoryBranch` using the
   Main Sequence SDK. Match the repository UID, exact branch and Environment
   UID. Require `is_production=True` and the Environment's required branch.
   Verify the active Git remote and that the push will fast-forward. Scope
   the workflow to `environments: [production]` when it is exclusive to that
   role. Preserve existing file names, keys and other applicable declarations.
   Removing a declaration or excluding its current Environment can delete it.
2. Resolve the committed `requirements.txt` into a fresh environment using
   the same Python version as the target image. Run the exact release files
   with the repository root and `src` importable. The hosted runtime supplies
   those paths. The project itself need not be installed. Verify dependency
   imports against the public or approved private index even if an editable
   install has the same version. Never rely on a workstation wheel path.
3. Resolve the Environment's own Markets calendar, collateral and underlying
   index. Verify terms and native ordinals before applying an approved plan.
   A matching ticker on another venue does not establish collateral identity.
   Do not copy asset UIDs between Environments.
4. Fetch the branch workflow template. Validate the final direct child YAML
   with the backend. Require both validity and applicability. Capture the
   exact pushed SHA and use `include=workflow_runs` on that branch to find
   its run. A new push may take time to appear. Do not push another commit
   to poll for progress.

## Prove the workload

For managed tables, declare the API, migration Job and any enrollment Job
that writes bindings as readers of the MetaTables branch. Give the API and
enrollment Job reader access to the Markets branch when they use it.
Omit public ingress, requester delegation and MCP unless independently
required. Workloads authenticate with their own platform identities.

Verify the deployed policies. Use `ResourceRelease.filter_admin` scoped to
the verified branch for metadata. `by_uid` alone can return a call handle
with no branch UID. Reject a missing UID before querying a branch. Match
the API and Job workload UIDs to `get_access().bindings` on each dependency
branch and check the policy and workflow source. For enrollment inspect the
Job's direct and computed access, including inherited rights. Never assume
that an empty list of explicit runners means nobody can run the Job.

Use the workflow execution graph to prepare one image, run a migration Job
from it and deploy only after that Job succeeds. A Job declaration alone
does not run it. Follow the workflow step's actual JobRun and DeploymentRun
UIDs. A desired revision can exist before an active one. Verify the SHA,
terminal status, running revision and workload identities. A cold start or
a queued Job is not evidence that the request failed. Check bounded logs
for that owner only. A Job can still show `PENDING` after its code has
written data. Its final application log can precede terminal status by
minutes. Never resubmit solely because the status has not advanced.
Check that the run succeeded and compare its commit and runtime image
to the release before proceeding.
Never copy secrets or raw venue payloads into a report.

Check the active workload's branch and delegation flag. For a service using
its own identity require `acts_for_requester=False` and no token overrides.
Prove anonymous requests are denied, then use an authenticated caller. Keep
the inbound sync trace ID and follow it into each dependency. Filter by
Environment, resource UID, trace and a short time range. Check successful
outbound spans and matching downstream requests. A gateway and its service
can both log a request. Count unique calls separately from log lines.
The logs may omit principal UIDs. Report the workload settings and trace
evidence separately from any direct evidence of the downstream principal.

## Allow for a cold start

When the API scales to zero, use an authenticated GET to check readiness
before a write. Allow time for the API and its dependencies to start. For
example, on the tested SDK the caller used
`release.request("GET", "/v1/project-state/readiness", ready_timeout=300, timeout=240)`.
Choose budgets that fit the caller's deadline. A gateway 499 can appear
before the application is ready. Correlate the SDK response, runtime startup,
request trace and saved operation before deciding whether a write happened.
Never retry a sync just because a client disconnected.

## Prove the account path

- Use a dedicated test identity and an authorized account. For an address-only
  reader, check a fresh unused address using public reads. Confirm the
  registered account is new. Never seed fictitious positions in Production.
- Use `ResourceRelease.by_uid(uid).request(...)` for authenticated calls.
  Let the SDK acquire access and wait for cold starts. Verify readiness
  actually reads private storage and Markets. Check an unbound account is
  refused before the first capture. A missing operation should be hidden too.
- Bind the verified owner through an operator-only channel. Restrict its runner
  policy. Confirm that the Job uses the expected commit and has settled.
  Neither the caller nor the sync request may choose the owner or venue address.
- Send one sync without automatic POST retries. Check the operation's status,
  read it again as its owner, and compare the saved result to the Markets
  set by account, UTC time, set UID and rows. Check the latest set separately.
  For a flat account require zero holdings and a real set UID. Recheck using
  the native holdings-by-fund response from a separate SDK process. When a
  response is lost, inspect pending work and reconcile before attempting recovery.
- Revoke the binding and verify access denial. Retire only the dedicated test
  account within the authorized scope. Report the exact scope of the test,
  including whether delegated requests or nonempty holdings were exercised.
