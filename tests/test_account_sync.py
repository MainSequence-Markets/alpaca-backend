"""Account sync answered as an observable operation (issue #14).

The API is called through the SDK's real local request identity. The operation rows go through
the real `alpaca_connectors.operations.account_sync` functions into an in-memory stand-in for the
MetaTable; the holdings capture, the target sizing and the allocation are replaced.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import logging
import uuid
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient
from mainsequence_command_center import ObservableOperation
from ms_markets_connectors.client import ConnectorClient
from ms_markets_connectors.contracts.account_sync import (
    AccountSyncOperation as AccountSyncOperationResponse,
)
from test_account_ownership import (  # noqa: F401 - `vouching` is a fixture used by name
    GATEWAY_UID,
    OTHER_PERSON_ID,
    PERSON,
    PERSON_ID,
    baggage,
    registration,
    vouching,
)

from alpaca_connectors.account.credentials import AlpacaCredentialsRejectedError
from alpaca_connectors.account.ownership import AccountOwner
from alpaca_connectors.api.app.main import app
from alpaca_connectors.holdings.allocation import FundAllocationResult, SizedAccountTarget
from alpaca_connectors.holdings.sizing import FundAllocationError, PortfolioRebalancePending
from alpaca_connectors.operations import account_sync
from alpaca_connectors.operations.account_sync import (
    AccountSyncOperation,
    AccountSyncOperationTable,
)

ROOT = Path(__file__).resolve().parents[1]
ACCOUNT_UID = "00000000-0000-4000-8000-000000000100"
HOLDINGS_SET_UID = "99999999-9999-4999-8999-999999999999"
SNAPSHOT_TIME = dt.datetime(2026, 11, 9, 15, 30, tzinfo=dt.timezone.utc)
KEY_VALUE = "PKSYNCTESTKEYVALUE"
CAPTURED = {
    "account_uid": ACCOUNT_UID,
    "holdings_set_uid": HOLDINGS_SET_UID,
    "time_index": SNAPSHOT_TIME,
    "holdings_rows": 3,
    "unresolved_symbols": [],
    "equity": 1_000_000.0,
}
POSITION_SET_UID = "77777777-7777-4777-8777-777777777777"
SIZED = SizedAccountTarget(
    position_set_uid=POSITION_SET_UID,
    valuation_time=SNAPSHOT_TIME,
    sized_targets=[
        {
            "target_type": "portfolio",
            "target_uid": "00000000-0000-4000-8000-000000000101",
            "positions": [],
        }
    ],
)
LINE = {
    "owner": "fund",
    "target_portfolio_uid": "00000000-0000-4000-8000-000000000101",
    "asset_uid": "00000000-0000-4000-8000-000000000102",
    "asset_identifier": "ALPACA::A",
    "target": 1200.0,
    "assigned": 1000.0,
    "delta": 200.0,
}
ALLOCATED = FundAllocationResult(
    position_set_uid=POSITION_SET_UID, allocation_applied=True, lines=[LINE]
)
SERVICE = "alpaca_connectors.api.app.services.account_sync"
# The account's target as Markets answers it; the sizing it feeds is replaced.
TARGET = {
    "position_set_uid": POSITION_SET_UID,
    "positions": [{"target_uid": "00000000-0000-4000-8000-000000000101"}],
}


class OperationRows:
    """In-memory stand-in for the account sync MetaTable."""

    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}

    def create(self, values: dict[str, Any]) -> AccountSyncOperation:
        row = dict(values)
        self.rows[str(row["uid"])] = row
        return AccountSyncOperation.model_validate(row)

    def update(self, uid: uuid.UUID | str, values: dict[str, Any]) -> AccountSyncOperation:
        row = self.rows[str(uid)]
        row.update(values)
        return AccountSyncOperation.model_validate(row)

    def get_by_uid(self, uid: uuid.UUID | str) -> AccountSyncOperation | None:
        row = self.rows.get(str(uid))
        return AccountSyncOperation.model_validate(row) if row else None


@pytest.fixture
def rows() -> OperationRows:
    store = OperationRows()
    with (
        patch.object(account_sync, "_start_engine"),
        patch.object(AccountSyncOperation, "create", side_effect=store.create),
        patch.object(AccountSyncOperation, "update", side_effect=store.update),
        patch.object(AccountSyncOperation, "get_by_uid", side_effect=store.get_by_uid),
    ):
        yield store


@pytest.fixture
def client(local_caller) -> TestClient:
    return TestClient(app, headers=local_caller.headers)


def _replaced(name: str, outcome: Any):
    """Replace one step of the sync by its answer, or by the exception it raises."""
    if isinstance(outcome, Exception):
        return patch(f"{SERVICE}.{name}", side_effect=outcome)
    return patch(f"{SERVICE}.{name}", return_value=outcome)


def _sync(
    client: TestClient,
    *,
    via_connector: bool = False,
    captured: Any = CAPTURED,
    sized: Any = None,
    allocated: Any = ALLOCATED,
    registered: Any = None,
    target: Any = TARGET,
    steps: dict[str, Any] | None = None,
    **kwargs,
):
    """Run one sync. By default the account has no target, so only the capture runs."""
    with (
        patch(
            "alpaca_connectors.api.app.routers.accounts.get_account_registration",
            return_value=registration(None) if registered is None else registered,
        ) as read_registration,
        patch(
            f"{SERVICE}.resolve_registered_alpaca_credentials", return_value="credentials"
        ) as open_keys,
        patch(f"{SERVICE}.build_alpaca_trading_client", return_value=MagicMock()),
        patch(f"{SERVICE}.account_price_reader", return_value=lambda symbols: {}) as prices,
        # The target read answers a refusal as its value; the size step raises it.
        patch(f"{SERVICE}._target_or_error", return_value=target) as read_target,
        _replaced("capture_holdings", captured) as capture_holdings,
        _replaced("size_account_target", sized) as size,
        _replaced("allocate_sized_target", allocated) as allocate,
    ):
        response = (
            ConnectorClient(client).sync_account(ACCOUNT_UID)
            if via_connector
            else client.post(f"/v1/accounts/{ACCOUNT_UID}/actions/sync", **kwargs)
        )
    if steps is not None:
        steps.update(
            size=size,
            allocate=allocate,
            read_registration=read_registration,
            open_keys=open_keys,
            prices=prices,
            read_target=read_target,
        )
    return response, capture_holdings


# ------------------------------------------------------------------------------------------------
# Success and reading it again
# ------------------------------------------------------------------------------------------------
def test_a_sync_publishes_one_snapshot_and_answers_succeeded(client, rows) -> None:
    response, capture = _sync(client)

    assert response.status_code == 200
    capture.assert_called_once()
    assert capture.call_args.args == (ACCOUNT_UID,)
    body = response.json()
    operation = AccountSyncOperationResponse.model_validate(body)
    assert isinstance(operation, ObservableOperation)
    assert (operation.action, operation.status, operation.error) == (
        "account_sync",
        "succeeded",
        None,
    )
    assert operation.request.account_uid == ACCOUNT_UID
    assert operation.result.model_dump() == {
        "account_uid": ACCOUNT_UID,
        "holdings_set_uid": HOLDINGS_SET_UID,
        "time_index": SNAPSHOT_TIME,
        "holdings_rows": 3,
        "position_set_uid": None,
        "allocation_applied": False,
        "lines": [],
        "allocation_deferred": None,
        "extra": {"unresolved_symbols": []},
    }
    # An account with no target ends after the capture, as before ADR 0023.
    assert [(step.key, step.status) for step in operation.steps] == [
        ("capture_holdings", "succeeded"),
        ("size_targets", "skipped"),
        ("allocate_funds", "skipped"),
    ]
    assert "equity" not in response.text
    assert operation.current_step is None
    assert operation.completed_at is not None
    assert list(rows.rows) == [operation.operation_uid]


def test_the_operation_is_read_again_by_its_owner(client, rows) -> None:
    synced, _ = _sync(client)
    uid = synced.json()["operation_uid"]

    again = client.get(f"/v1/operations/{uid}")

    assert again.status_code == 200
    assert again.json() == synced.json()
    assert again.headers["cache-control"] == "no-store"


def test_another_caller_and_an_unknown_uid_get_404(client, local_caller, rows) -> None:
    synced, _ = _sync(client)
    uid = synced.json()["operation_uid"]

    other = client.get(f"/v1/operations/{uid}", headers=local_caller.other_headers)
    unknown = client.get(f"/v1/operations/{uuid.uuid4()}")
    malformed = client.get("/v1/operations/not-a-uid")

    assert {other.status_code, unknown.status_code, malformed.status_code} == {404}
    assert other.json() == unknown.json()


# ------------------------------------------------------------------------------------------------
# Failures
# ------------------------------------------------------------------------------------------------
def test_a_capture_that_fails_answers_a_failed_operation(client, rows) -> None:
    response, _ = _sync(client, captured=AlpacaCredentialsRejectedError())

    assert response.status_code == 200
    operation = AccountSyncOperationResponse.model_validate(response.json())
    assert operation.status == "failed"
    assert operation.result is None
    assert operation.error.code == "alpaca_credentials_rejected"
    assert operation.error.retryable is False
    capture, size, allocate = operation.steps
    assert (capture.status, capture.message) == ("failed", operation.error.message)
    assert (size.status, allocate.status) == ("skipped", "skipped")
    assert operation.current_step == "capture_holdings"

    again = client.get(f"/v1/operations/{operation.operation_uid}")
    assert again.json() == response.json()


# ------------------------------------------------------------------------------------------------
# Sizing and allocation (ADR 0023)
# ------------------------------------------------------------------------------------------------
def test_a_sync_sizes_the_target_and_allocates_the_snapshot(client, rows) -> None:
    steps: dict[str, Any] = {}
    response, _ = _sync(client, sized=SIZED, steps=steps)

    operation = AccountSyncOperationResponse.model_validate(response.json())
    assert operation.status == "succeeded"
    assert [(step.key, step.status) for step in operation.steps] == [
        ("capture_holdings", "succeeded"),
        ("size_targets", "succeeded"),
        ("allocate_funds", "succeeded"),
    ]
    # The target is sized at the snapshot's time, with the equity of the same Alpaca read.
    steps["size"].assert_called_once()
    assert steps["size"].call_args.args == (ACCOUNT_UID,)
    assert steps["size"].call_args.kwargs["valuation_time"] == SNAPSHOT_TIME
    assert steps["size"].call_args.kwargs["equity"] == 1_000_000.0
    # The target read alongside the capture is the one sized, not read again.
    steps["read_target"].assert_called_once_with(ACCOUNT_UID)
    assert steps["size"].call_args.kwargs["target"] is TARGET
    steps["allocate"].assert_called_once_with(ACCOUNT_UID, SIZED)
    # The registration and the keys are read once: the latest trades use the same keys.
    steps["read_registration"].assert_called_once_with(ACCOUNT_UID)
    steps["open_keys"].assert_called_once()
    steps["prices"].assert_called_once_with("credentials")
    assert operation.result.position_set_uid == POSITION_SET_UID
    assert operation.result.allocation_applied is True
    assert operation.result.model_dump(mode="json")["lines"] == [LINE]


def test_a_sync_logs_each_steps_duration_and_the_alpaca_time(client, rows, caplog) -> None:
    with caplog.at_level(logging.INFO, logger=SERVICE):
        _sync(client, sized=SIZED)

    (line,) = [r.getMessage() for r in caplog.records if r.getMessage().startswith("account sync")]
    assert line.startswith(f"account sync succeeded account={ACCOUNT_UID} ")
    for name in ("capture_holdings", "size_targets", "allocate_funds", "alpaca"):
        assert f"{name}_seconds=" in line


def _clock(count: int) -> list[dt.datetime]:
    return [SNAPSHOT_TIME + dt.timedelta(seconds=7 * second) for second in range(count)]


def test_each_step_records_its_own_start_and_end(client, rows) -> None:
    times = _clock(4)
    with patch(f"{SERVICE}._now", side_effect=times):
        response, _ = _sync(client, sized=SIZED)

    operation = AccountSyncOperationResponse.model_validate(response.json())
    assert [(step.key, step.started_at, step.completed_at) for step in operation.steps] == [
        ("capture_holdings", times[0], times[1]),
        ("size_targets", times[1], times[2]),
        ("allocate_funds", times[2], times[3]),
    ]


def test_a_failed_step_records_its_own_times_and_a_skipped_one_none(client, rows) -> None:
    times = _clock(3)
    refused = FundAllocationError("target_unavailable", "Refused.")
    with patch(f"{SERVICE}._now", side_effect=times):
        response, _ = _sync(client, sized=SIZED, target=refused)

    operation = AccountSyncOperationResponse.model_validate(response.json())
    capture, size, allocate = operation.steps
    assert (capture.status, capture.started_at, capture.completed_at) == (
        "succeeded",
        times[0],
        times[1],
    )
    assert (size.status, size.started_at, size.completed_at) == ("failed", times[1], times[2])
    assert (allocate.status, allocate.started_at) == ("skipped", None)


def test_a_sync_waiting_for_a_first_rebalance_succeeds_with_its_allocation_deferred(
    client, rows
) -> None:
    """Issue #48: the holdings were captured and nothing went wrong; the allocation waits, and
    the result says for which portfolios and until when, as fields under its own code."""
    from alpaca_connectors.portfolios.rebalance_schedule import PendingFirstRebalance

    first = dt.datetime(2026, 11, 23, 21, tzinfo=dt.timezone.utc)
    waiting = PortfolioRebalancePending(
        [
            PendingFirstRebalance(
                portfolio_uid="00000000-0000-4000-8000-000000000101", first_rebalance_at=first
            )
        ]
    )
    steps: dict[str, Any] = {}
    response, _ = _sync(client, sized=waiting, steps=steps)

    operation = AccountSyncOperationResponse.model_validate(response.json())
    assert (operation.status, operation.current_step, operation.error) == ("succeeded", None, None)
    assert [(step.key, step.status) for step in operation.steps] == [
        ("capture_holdings", "succeeded"),
        ("size_targets", "skipped"),
        ("allocate_funds", "skipped"),
    ]
    assert operation.steps[1].message == account_sync.DEFERRED_MESSAGE
    steps["allocate"].assert_not_called()
    assert operation.result.holdings_set_uid == HOLDINGS_SET_UID
    assert (operation.result.position_set_uid, operation.result.allocation_applied) == (
        None,
        False,
    )
    assert response.json()["result"]["allocation_deferred"] == {
        "code": "portfolio_rebalance_pending",
        "message": (
            "The allocation waits for the first rebalance of a portfolio of the account target."
        ),
        "portfolios": [
            {
                "portfolio_uid": "00000000-0000-4000-8000-000000000101",
                "first_rebalance_at": "2026-11-23T21:00:00Z",
                "recorded": False,
            }
        ],
    }
    # Read again, it is the same operation.
    again = client.get(f"/v1/operations/{operation.operation_uid}")
    assert again.json() == response.json()


def test_a_capture_that_published_no_snapshot_allocates_nothing(client, rows) -> None:
    steps: dict[str, Any] = {}
    empty = {**CAPTURED, "holdings_set_uid": None, "holdings_rows": 0}
    response, _ = _sync(client, captured=empty, sized=SIZED, steps=steps)

    operation = AccountSyncOperationResponse.model_validate(response.json())
    assert operation.status == "succeeded"
    assert [step.status for step in operation.steps] == ["succeeded", "skipped", "skipped"]
    steps["size"].assert_not_called()
    steps["allocate"].assert_not_called()


@pytest.mark.parametrize(
    ("failure", "step", "statuses", "retryable"),
    [
        (
            {"sized": FundAllocationError("asset_price_missing", "No latest trade.")},
            "size_targets",
            ["succeeded", "failed", "skipped"],
            False,
        ),
        (
            {"sized": SIZED, "allocated": FundAllocationError("plan_changed", "Sync again.")},
            "allocate_funds",
            ["succeeded", "succeeded", "failed"],
            True,
        ),
        # The target is read alongside the capture; Markets' refusal fails the size step.
        (
            {"sized": SIZED, "target": FundAllocationError("target_unavailable", "Refused.")},
            "size_targets",
            ["succeeded", "failed", "skipped"],
            False,
        ),
    ],
)
def test_a_failure_after_the_capture_fails_at_its_step(
    client, rows, failure, step, statuses, retryable
) -> None:
    response, capture = _sync(client, **failure)

    operation = AccountSyncOperationResponse.model_validate(response.json())
    # The snapshot was published before the step failed, and it stays.
    capture.assert_called_once()
    assert capture.call_args.args == (ACCOUNT_UID,)
    assert (operation.status, operation.current_step, operation.result) == ("failed", step, None)
    assert [item.status for item in operation.steps] == statuses
    expected = failure.get("target", failure.get("allocated", failure["sized"]))
    assert operation.error.code == expected.code
    assert operation.error.retryable is retryable


def test_an_unexpected_failure_is_sanitized(client, rows) -> None:
    private = f"provider trace with {KEY_VALUE}"
    response, _ = _sync(client, captured=RuntimeError(private))

    body = response.json()
    assert body["status"] == "failed"
    assert body["error"] == {
        "code": "dependency_unavailable",
        "message": "The operation could not be completed by a required service.",
        "retryable": True,
    }
    assert KEY_VALUE not in response.text
    assert KEY_VALUE not in repr(rows.rows)


def test_an_unknown_account_is_refused_and_nothing_runs(client, rows) -> None:
    with patch(
        "alpaca_connectors.api.app.routers.accounts.get_account_registration", return_value=None
    ):
        with patch("alpaca_connectors.api.app.services.account_sync.capture_holdings") as capture:
            response = client.post(f"/v1/accounts/{ACCOUNT_UID}/actions/sync")

    assert response.status_code == 404
    assert response.json()["detail"]["code"] == "not_found"
    capture.assert_not_called()
    assert rows.rows == {}


def test_an_operation_that_cannot_be_recorded_runs_no_capture(client) -> None:
    with (
        patch.object(account_sync, "_start_engine"),
        patch.object(AccountSyncOperation, "create", side_effect=RuntimeError("store down")),
    ):
        response, capture = _sync(client)

    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "dependency_unavailable"
    capture.assert_not_called()


def test_the_log_names_the_owner_and_error_code_never_the_message(client, rows, caplog) -> None:
    caplog.set_level(logging.INFO, logger="alpaca_connectors.api.app.services.accounts")
    _sync(client, captured=RuntimeError(KEY_VALUE))

    [record] = [r for r in caplog.records if r.getMessage() == "Account sync failed."]
    assert record.account_uid == ACCOUNT_UID
    assert (record.owner_gateway_uid, record.owner_user_uid) == (record.owner_user_uid,) * 2
    assert record.error_code == "dependency_unavailable"
    assert KEY_VALUE not in repr(record.__dict__)


# ------------------------------------------------------------------------------------------------
# Owners (ADR 0019)
# ------------------------------------------------------------------------------------------------
def test_an_external_person_syncs_and_reads_back_only_their_own_account(vouching, rows) -> None:
    own = registration(PERSON)
    with patch(
        "alpaca_connectors.api.app.services.accounts.get_account_registration", return_value=own
    ):
        response, _ = _sync(vouching.client, registered=own, headers=vouching.headers(**baggage()))

    assert response.status_code == 200
    uid = response.json()["operation_uid"]
    assert (rows.rows[uid]["owner_gateway_uid"], rows.rows[uid]["owner_user_uid"]) == (
        GATEWAY_UID,
        PERSON_ID,
    )
    mine = vouching.client.get(f"/v1/operations/{uid}", headers=vouching.headers(**baggage()))
    other_person = vouching.client.get(
        f"/v1/operations/{uid}", headers=vouching.headers(**baggage(person=OTHER_PERSON_ID))
    )
    the_caller_itself = vouching.client.get(f"/v1/operations/{uid}", headers=vouching.headers())
    assert mine.status_code == 200
    assert (other_person.status_code, the_caller_itself.status_code) == (404, 404)


def test_an_external_person_is_refused_on_another_persons_account(vouching, rows) -> None:
    others = registration(AccountOwner(gateway_uid=GATEWAY_UID, user_uid=OTHER_PERSON_ID))
    with patch(
        "alpaca_connectors.api.app.services.accounts.get_account_registration",
        return_value=others,
    ):
        response, capture = _sync(
            vouching.client, registered=others, headers=vouching.headers(**baggage())
        )

    assert response.status_code == 404
    capture.assert_not_called()
    assert rows.rows == {}


# ------------------------------------------------------------------------------------------------
# Revision 0023
# ------------------------------------------------------------------------------------------------
def _revision():
    path = (
        ROOT
        / "src/alpaca_connectors/migrations/versions/alpaca_connectors"
        / "0023_add_account_sync_operations.py"
    )
    spec = importlib.util.spec_from_file_location("revision_0023", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_revision_0023_creates_the_table_the_model_declares() -> None:
    revision = _revision()
    table = AccountSyncOperationTable.__table__
    assert (revision.revision, revision.down_revision) == ("0023", "0022")
    assert revision.TABLE_NAME == table.name

    op = MagicMock()
    op.f.side_effect = lambda name: name
    with patch.object(revision, "op", op):
        revision.upgrade()
    [created] = op.create_table.call_args_list
    name, *columns = created.args
    assert name == table.name
    declared = {
        column.name: (type(column.type).__name__, getattr(column.type, "length", None))
        for column in columns
        if hasattr(column, "type")
    }
    assert declared == {
        column.name: (type(column.type).__name__, getattr(column.type, "length", None))
        for column in table.columns
    }
    nullable = {column.name: column.nullable for column in columns if hasattr(column, "type")}
    assert nullable == {column.name: column.nullable for column in table.columns}
    assert created.kwargs["info"] == table.info
    assert {(call.args[0], tuple(call.args[2])) for call in op.create_index.call_args_list} == {
        (index.name, tuple(c.name for c in index.columns)) for index in table.indexes
    }

    op = MagicMock()
    op.f.side_effect = lambda name: name
    with patch.object(revision, "op", op):
        revision.downgrade()
    op.drop_table.assert_called_once_with(table.name)
    assert len(op.drop_index.call_args_list) == len(table.indexes)


def test_packaged_client_reads_the_exact_persisted_sync(client, rows) -> None:
    connector = ConnectorClient(client)
    operation, capture = _sync(client, sized=SIZED, via_connector=True)
    assert operation.status == "succeeded"
    assert operation.result.model_dump(mode="json")["lines"] == [LINE]
    assert connector.operation(operation.operation_uid) == operation
    assert connector.wait(operation) is operation
    capture.assert_called_once()
