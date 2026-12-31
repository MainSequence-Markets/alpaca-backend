"""Durable records of account syncs (issue #14).

`POST /v1/accounts/{account_uid}/actions/sync` reads the Alpaca account with its stored keys,
publishes one `AccountHoldingsSet` into ms-markets, sizes the account's target and allocates the
snapshot to the account's funds (ADR 0023). Each call is one row here, in the shape of
`mainsequence_command_center.ObservableOperation`, so `GET /v1/operations/{operation_uid}` can answer it again,
from any API process, to the owner it ran for. The owner is the acting owner of ADR 0019. A row
holds identifiers, counts and a public error, never a key value.
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any, ClassVar

from mainsequence_command_center import OperationError, OperationStatus, OperationStep
from ms_markets_connectors.contracts.account_sync import ACCOUNT_SYNC_ACTION
from ms_markets_connectors.operations import sync_records as _shared_sync_records
from ms_markets_connectors.operations.sync_records import StepTimes
from ms_markets_connectors.services.sync import (
    ALLOCATE_STEP,
    CAPTURE_STEP,
    DEFERRED_MESSAGE,
    NO_TARGET_MESSAGE,
    SIZE_STEP,
)
from msm.api.base import MarketsMetaTableRow
from msm.base import markets_table_args, new_markets_uid
from pydantic import ConfigDict
from sqlalchemy import JSON, DateTime, Index, String
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from alpaca_connectors.account.ownership import AccountOwner
from alpaca_connectors.base import ProjectBase
from alpaca_connectors.metatables import PROJECT_TABLE_APP, AlpacaMarketsMetaTableMixin
from metatables import schema_table_name

ACCOUNT_SYNC_STEPS: tuple[tuple[str, str], ...] = (
    (CAPTURE_STEP, "Read the Alpaca account and publish its holdings"),
    (SIZE_STEP, "Size the account's target into units"),
    (ALLOCATE_STEP, "Allocate the holdings to the account's funds"),
)
UTC = dt.timezone.utc

# Each step's start and end, by step key, as the sync measured them.


def utc_now() -> dt.datetime:
    return dt.datetime.now(UTC).replace(microsecond=0)


class AccountSyncOperationTable(AlpacaMarketsMetaTableMixin, ProjectBase):
    """One durable record of one account sync."""

    __tablename__ = schema_table_name(PROJECT_TABLE_APP, "account_sync_operation")
    __markets_base_identifier__ = "AccountSyncOperation"
    __metatable_description__ = (
        "One row per account sync. An application asked the Alpaca Connectors API to read an "
        "Alpaca account with its stored keys and publish its holdings into Main Sequence "
        "Markets: whose sync it was, its steps, the published holdings snapshot or a sanitized "
        "error, and timestamps, so the application can read the outcome again."
    )
    __metatable_labels__ = ["equities", "holdings", "operations", "alpaca"]
    __table_args__ = markets_table_args(
        "AccountSyncOperation",
        Index(None, "owner_gateway_uid", "owner_user_uid"),
        Index(None, "account_uid"),
        Index(None, "created_at"),
    )

    uid: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=new_markets_uid,
        info={
            "label": "Operation UID",
            "description": "Public UUID the application reads the sync back with.",
        },
    )
    owner_gateway_uid: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        info={
            "label": "Owner gateway UID",
            "description": (
                "Who the sync ran for, first half (ADR 0019): the Main Sequence user's own UID, "
                "or for an external person the UID of the gateway application that vouched for "
                "them."
            ),
        },
    )
    owner_user_uid: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        info={
            "label": "Owner user UID",
            "description": (
                "Who the sync ran for, second half (ADR 0019): the Main Sequence user's UID, or "
                "the external person's identifier at that gateway. Only this owner reads the "
                "sync back."
            ),
        },
    )
    account_uid: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        info={
            "label": "Account UID",
            "description": "UID of the Main Sequence Markets account that was synced.",
        },
    )
    action: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        info={
            "label": "Action",
            "description": "Always account_sync.",
        },
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        info={
            "label": "Status",
            "description": "Sync state: running, succeeded or failed.",
        },
    )
    current_step: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
        info={
            "label": "Current step",
            "description": (
                "Key of the step now running or of the step that failed; null after success."
            ),
        },
    )
    steps: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON,
        nullable=False,
        info={
            "label": "Steps",
            "description": (
                "JSON list of the sync's steps in order, each with its key, label, status, "
                "message and UTC start and end times."
            ),
        },
    )
    request: Mapped[dict[str, Any]] = mapped_column(
        JSON,
        nullable=False,
        info={
            "label": "Request",
            "description": "JSON object naming the synced account UID; never a key value.",
        },
    )
    result: Mapped[dict[str, Any] | None] = mapped_column(
        JSON,
        nullable=True,
        info={
            "label": "Result",
            "description": (
                "JSON object with the account UID, the published holdings snapshot UID, its "
                "time, its row count and Alpaca-specific extras; null unless the sync succeeded."
            ),
        },
    )
    error: Mapped[dict[str, Any] | None] = mapped_column(
        JSON,
        nullable=True,
        info={
            "label": "Error",
            "description": (
                "JSON object with the public error code, message and whether a retry may succeed; "
                "null unless the sync failed."
            ),
        },
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        info={"label": "Created at", "description": "Time, in UTC, the API accepted the sync."},
    )
    started_at: Mapped[dt.datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        info={"label": "Started at", "description": "Time, in UTC, the sync started running."},
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        info={
            "label": "Updated at",
            "description": "Time, in UTC, the sync or one of its steps last changed state.",
        },
    )
    completed_at: Mapped[dt.datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        info={
            "label": "Completed at",
            "description": "Time, in UTC, the sync succeeded or failed; null while running.",
        },
    )


class AccountSyncOperation(MarketsMetaTableRow):
    """Typed row operations for ``AccountSyncOperationTable``."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    __table__: ClassVar[type[AccountSyncOperationTable]] = AccountSyncOperationTable
    __required_tables__: ClassVar[list[type[AccountSyncOperationTable]]] = [
        AccountSyncOperationTable
    ]

    owner_gateway_uid: str
    owner_user_uid: str
    account_uid: str
    action: str
    status: OperationStatus
    current_step: str | None
    steps: list[OperationStep]
    request: dict[str, Any]
    result: dict[str, Any] | None
    error: OperationError | None
    created_at: dt.datetime
    started_at: dt.datetime | None
    updated_at: dt.datetime
    completed_at: dt.datetime | None

    @property
    def owner(self) -> AccountOwner:
        return AccountOwner(gateway_uid=self.owner_gateway_uid, user_uid=self.owner_user_uid)


def _start_engine() -> None:
    from alpaca_connectors.runtime import start_markets_engine

    start_markets_engine()


def start_account_sync_operation(
    *,
    account_uid: str,
    owner: AccountOwner,
) -> AccountSyncOperation:
    return _shared_sync_records.start_account_sync_operation(
        account_uid=account_uid,
        owner=owner,
        account_sync_steps=ACCOUNT_SYNC_STEPS,
        AccountSyncOperationType=AccountSyncOperation,
        start_engine=_start_engine,
        provider_utc_now=utc_now,
    )


def succeed_account_sync_operation(
    operation: AccountSyncOperation,
    *,
    result: dict[str, Any],
    skipped: tuple[str, ...] = (),
    skipped_message: str = NO_TARGET_MESSAGE,
    times: StepTimes | None = None,
) -> AccountSyncOperation:
    return _shared_sync_records.succeed_account_sync_operation(
        operation,
        result=result,
        skipped=skipped,
        skipped_message=skipped_message,
        times=times,
        AccountSyncOperationType=AccountSyncOperation,
        provider_utc_now=utc_now,
    )


def fail_account_sync_operation(
    operation: AccountSyncOperation,
    *,
    error: OperationError,
    step: str | None = None,
    times: StepTimes | None = None,
) -> AccountSyncOperation:
    return _shared_sync_records.fail_account_sync_operation(
        operation,
        error=error,
        step=step,
        times=times,
        AccountSyncOperationType=AccountSyncOperation,
        provider_utc_now=utc_now,
    )


def get_account_sync_operation(operation_uid: uuid.UUID | str) -> AccountSyncOperation | None:
    return _shared_sync_records.get_account_sync_operation(
        operation_uid, AccountSyncOperationType=AccountSyncOperation, start_engine=_start_engine
    )


def project_operation_models() -> list[type[AccountSyncOperationTable]]:
    return [AccountSyncOperationTable]


__all__ = [
    "ACCOUNT_SYNC_ACTION",
    "ACCOUNT_SYNC_STEPS",
    "ALLOCATE_STEP",
    "CAPTURE_STEP",
    "DEFERRED_MESSAGE",
    "NO_TARGET_MESSAGE",
    "SIZE_STEP",
    "AccountSyncOperation",
    "AccountSyncOperationTable",
    "StepTimes",
    "fail_account_sync_operation",
    "get_account_sync_operation",
    "project_operation_models",
    "start_account_sync_operation",
    "succeed_account_sync_operation",
]
