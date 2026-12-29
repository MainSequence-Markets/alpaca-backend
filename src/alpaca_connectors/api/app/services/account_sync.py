"""Account sync answered as an observable operation (issue #14).

A sync runs inside the request: it captures the holdings, sizes the account's target into units
and allocates the snapshot to the account's funds (ADR 0023). It is recorded as one durable
`AccountSyncOperation`, so the route answers 200 with a terminal operation and
`GET /v1/operations/{operation_uid}` answers the same operation to its owner afterwards.
"""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Mapping
from dataclasses import asdict
from typing import Any

from mainsequence_command_center import OperationError
from ms_markets_connectors.contracts.account_sync import (
    AccountSyncOperation as AccountSyncOperationResponse,
)
from ms_markets_connectors.contracts.account_sync import AccountSyncResult
from ms_markets_connectors.fastapi import account_sync as _shared_account_sync
from ms_markets_connectors.fastapi.account_sync import (
    deferred_allocation,  # noqa: F401
    operation_response,
)

from alpaca_connectors.account.credentials import (
    build_alpaca_trading_client,
    resolve_registered_alpaca_credentials,
)
from alpaca_connectors.account.ownership import AccountOwner
from alpaca_connectors.account.services import get_account_registration
from alpaca_connectors.holdings import capture_alpaca_account_holdings
from alpaca_connectors.holdings.allocation import (
    FundAllocationResult,
    account_price_reader,
    allocate_sized_target,
    size_account_target,
)
from alpaca_connectors.holdings.sizing import PortfolioRebalancePending
from alpaca_connectors.operations.account_sync import (
    StepTimes,
    fail_account_sync_operation,
    get_account_sync_operation,
    start_account_sync_operation,
    succeed_account_sync_operation,
)

from ..errors import api_http_error

logger = logging.getLogger(__name__)

SYNC_FAILED = OperationError(
    code="account_sync_failed",
    message="The account sync could not be completed.",
    retryable=True,
)


def sync_error(exc: Exception) -> OperationError:
    return _shared_account_sync.sync_error(
        exc, sync_failed=SYNC_FAILED, api_http_error=api_http_error
    )


def sync_result(
    captured: dict[str, Any],
    allocation: FundAllocationResult | None = None,
    *,
    deferred: PortfolioRebalancePending | None = None,
) -> AccountSyncResult:
    return _shared_account_sync.sync_result(
        captured, allocation, deferred=deferred, FundAllocationResult=FundAllocationResult
    )


def capture_holdings(
    account_uid: str, *, registration: Mapping[str, Any], client: Any
) -> dict[str, Any]:
    """The capture with Alpaca's reported equity, from the registration and client in hand."""
    return asdict(
        capture_alpaca_account_holdings(account_uid, registration=registration, client=client)
    )


def _now() -> dt.datetime:
    """The time a sync step starts or ends, to the microsecond: a step can take under a second."""
    return dt.datetime.now(dt.UTC)


def _log_timings(account_uid: str, status: str, times: StepTimes, alpaca: float) -> None:
    logger.info(
        "account sync %s account=%s %s alpaca_seconds=%.2f",
        status,
        account_uid,
        " ".join(
            f"{step}_seconds={(completed - started).total_seconds():.2f}"
            for step, (started, completed) in times.items()
        ),
        alpaca,
    )


def sync_account(
    account_uid: str,
    *,
    owner: AccountOwner,
    registration: Mapping[str, Any] | None = None,
) -> AccountSyncOperationResponse:
    """Capture the holdings, size the target, allocate, and answer the terminal operation.

    The registration and the keys are read once and serve the capture and the sizing's latest
    trades; ``registration`` is the one the route read for its 404, not read again. Reads that do
    not depend on each other run together (issue #46): the operation's record with the keys, and
    the account's target with the capture. A step that fails is the operation's ``failed``
    outcome at that step, not an HTTP error; only a failure to record the operation itself
    propagates. A snapshot published before a later step failed stays published.
    A verified empty set follows normal sizing and allocation. An account without a target
    or a legacy capture without a set skips both steps. So does a target whose
    portfolios without weights only wait for their first rebalance: the sync succeeds, and its
    result's ``allocation_deferred`` names them with their first rebalance (issue #48). Each
    step's own start and end are recorded on the operation's steps, and logged with the time
    spent in Alpaca in one line, when the sync ends (issue #46).
    """
    from ms_markets_connectors.services.sync import synchronize

    if registration is None:
        registration = get_account_registration(account_uid)
    return synchronize(
        account_uid,
        owner=owner,
        start=start_account_sync_operation,
        credentials_or_error=lambda: _credentials_or_error(registration),
        build_client=lambda credentials: build_alpaca_trading_client(
            credentials=credentials, paper=bool(registration["is_paper"])
        ),
        capture=lambda client: capture_holdings(
            account_uid, registration=registration, client=client
        ),
        target_or_error=lambda: _target_or_error(account_uid),
        prices=account_price_reader,
        size=size_account_target,
        allocate=allocate_sized_target,
        deferred_type=PortfolioRebalancePending,
        format_result=sync_result,
        success=succeed_account_sync_operation,
        failure=fail_account_sync_operation,
        public_error=sync_error,
        respond=operation_response,
        log_timings=_log_timings,
        now=_now,
    )


def _credentials_or_error(registration: Mapping[str, Any] | None) -> Any:
    """The account's keys, or the error that reading them raised, which the sync records as its
    capture step's failure once its operation exists."""
    try:
        if registration is None:
            raise LookupError("Alpaca account registration does not exist.")
        return resolve_registered_alpaca_credentials(registration)
    except Exception as exc:  # noqa: BLE001 - recorded as the operation's failure
        return exc


def _target_or_error(account_uid: str) -> Any:
    from alpaca_connectors.holdings.allocation import markets_refusal
    from alpaca_connectors.markets_api import account_target_positions

    return _shared_account_sync._target_or_error(
        account_uid,
        markets_refusal=markets_refusal,
        account_target_positions=account_target_positions,
    )


def get_sync_operation(
    operation_uid: str,
    *,
    owner: AccountOwner,
) -> AccountSyncOperationResponse | None:
    return _shared_account_sync.get_sync_operation(
        operation_uid, owner=owner, get_account_sync_operation=get_account_sync_operation
    )


__all__ = ["get_sync_operation", "operation_response", "sync_account", "sync_error"]
