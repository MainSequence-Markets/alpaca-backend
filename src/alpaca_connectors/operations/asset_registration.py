"""Durable step status for asset-registration operations.

Each row is one submitted plan or execution request. The ordered ``steps`` document is updated at
the same boundaries used by the API orchestration service, allowing browser clients to poll a stable
operation UID without coupling the storage layer to FastAPI.
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any, ClassVar

from mainsequence_command_center import OperationError, OperationStatus, OperationStep
from mainsequence_command_center import OperationStepStatus as StepStatus
from ms_markets_connectors.operations import registration_records as _shared_registration_records
from ms_markets_connectors.operations.registration_records import OperationAction
from msm.api.base import MarketsMetaTableRow
from msm.base import markets_table_args, new_markets_uid
from pydantic import ConfigDict
from sqlalchemy import JSON, DateTime, Index, String
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from alpaca_connectors.base import ProjectBase
from alpaca_connectors.metatables import PROJECT_TABLE_APP, AlpacaMarketsMetaTableMixin
from metatables import schema_table_name

UTC = dt.timezone.utc

_COMMON_STEPS: tuple[tuple[str, str], ...] = (
    ("prepare_scope", "Prepare registration scope"),
    ("resolve_account", "Resolve registered Alpaca account"),
    ("load_alpaca_assets", "Load Alpaca asset catalog"),
    ("resolve_alpaca_identities", "Resolve Alpaca asset identities"),
    ("enrich_openfigi_details", "Enrich optional OpenFIGI details"),
    ("check_existing_assets", "Check existing Main Sequence assets"),
)
_FINAL_STEPS: dict[OperationAction, tuple[tuple[str, str], ...]] = {
    "plan": (("finalize_plan", "Finalize registration plan"),),
    "execute": (
        ("register_assets", "Register missing assets"),
        ("finalize_result", "Finalize registration result"),
    ),
}


def utc_now() -> dt.datetime:
    return dt.datetime.now(UTC).replace(microsecond=0)


def registration_steps(action: OperationAction) -> list[dict[str, Any]]:
    return [
        OperationStep(key=key, label=label).model_dump(mode="json")
        for key, label in (*_COMMON_STEPS, *_FINAL_STEPS[action])
    ]


class AssetRegistrationOperationTable(AlpacaMarketsMetaTableMixin, ProjectBase):
    """One durable status record for one asset-registration plan or execution request."""

    __tablename__ = schema_table_name(PROJECT_TABLE_APP, "asset_registration_operation")
    __markets_base_identifier__ = "AssetRegistrationOperation"
    __metatable_description__ = (
        "One row per asset registration request. Progress and outcome of requests to plan or "
        "register US stocks and exchange-traded funds from Alpaca as Main Sequence assets: who "
        "asked, each step's state, the result or a sanitized error, and timestamps, recorded by "
        "the Alpaca Connectors API while the request runs so that clients can follow it."
    )
    __metatable_labels__ = ["equities", "reference-data", "operations", "alpaca"]
    __table_args__ = markets_table_args(
        "AssetRegistrationOperation",
        Index(None, "owner_uid"),
        Index(None, "status"),
        Index(None, "created_at"),
    )

    uid: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=new_markets_uid,
        info={
            "label": "Operation UID",
            "description": "Public UUID clients poll to follow the request.",
        },
    )
    owner_uid: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
        info={
            "label": "Owner UID",
            "description": (
                "Main Sequence user UID of the person who submitted the request; null only for a "
                "local development call made without a signed-in user."
            ),
        },
    )
    action: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        info={
            "label": "Action",
            "description": (
                "plan to preview the registration without writing, or execute to register the "
                "missing assets."
            ),
        },
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        info={
            "label": "Status",
            "description": "Request state: queued, running, succeeded or failed.",
        },
    )
    current_step: Mapped[str | None] = mapped_column(
        String(64),
        nullable=True,
        info={
            "label": "Current step",
            "description": (
                "Key of the step now running or of the step that failed, such as "
                "load_alpaca_assets; null while queued, between steps and after success."
            ),
        },
    )
    steps: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON,
        nullable=False,
        info={
            "label": "Steps",
            "description": (
                "JSON list of the request's steps in order, each with its key, label, status "
                "(pending, running, succeeded, failed or skipped), message and UTC start and end "
                "times."
            ),
        },
    )
    request: Mapped[dict[str, Any]] = mapped_column(
        JSON,
        nullable=False,
        info={
            "label": "Request",
            "description": (
                "JSON object with the validated registration inputs, such as the account UID and "
                "ticker symbols; it never holds credential values."
            ),
        },
    )
    result: Mapped[dict[str, Any] | None] = mapped_column(
        JSON,
        nullable=True,
        info={
            "label": "Result",
            "description": (
                "JSON plan or registration result returned to the client; null until the request "
                "succeeds."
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
                "null unless the request failed."
            ),
        },
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        info={
            "label": "Created at",
            "description": "Time, in UTC, the API accepted the request.",
        },
    )
    started_at: Mapped[dt.datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        info={
            "label": "Started at",
            "description": "Time, in UTC, the request started running; null while queued.",
        },
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        info={
            "label": "Updated at",
            "description": "Time, in UTC, the request or one of its steps last changed state.",
        },
    )
    completed_at: Mapped[dt.datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        info={
            "label": "Completed at",
            "description": (
                "Time, in UTC, the request succeeded or failed; null while queued or running."
            ),
        },
    )


class AssetRegistrationOperation(MarketsMetaTableRow):
    """Typed row operations for ``AssetRegistrationOperationTable``."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    __table__: ClassVar[type[AssetRegistrationOperationTable]] = AssetRegistrationOperationTable
    __required_tables__: ClassVar[list[type[AssetRegistrationOperationTable]]] = [
        AssetRegistrationOperationTable
    ]

    owner_uid: str | None
    action: OperationAction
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


def create_asset_registration_operation(
    *,
    action: OperationAction,
    request: dict[str, Any],
    owner_uid: str | None,
) -> AssetRegistrationOperation:
    from alpaca_connectors.runtime import start_markets_engine

    return _shared_registration_records.create_asset_registration_operation(
        action=action,
        request=request,
        owner_uid=owner_uid,
        start_markets_engine=start_markets_engine,
        AssetRegistrationOperationType=AssetRegistrationOperation,
        AssetRegistrationOperationTableType=AssetRegistrationOperationTable,
        provider_registration_steps=registration_steps,
        provider_utc_now=utc_now,
    )


def get_asset_registration_operation(
    operation_uid: uuid.UUID | str,
) -> AssetRegistrationOperation | None:
    from alpaca_connectors.runtime import start_markets_engine

    return _shared_registration_records.get_asset_registration_operation(
        operation_uid,
        start_markets_engine=start_markets_engine,
        AssetRegistrationOperationType=AssetRegistrationOperation,
    )


def set_asset_registration_step(
    operation: AssetRegistrationOperation,
    *,
    step_key: str,
    status: StepStatus,
    message: str | None = None,
) -> AssetRegistrationOperation:
    return _shared_registration_records.set_asset_registration_step(
        operation,
        step_key=step_key,
        status=status,
        message=message,
        AssetRegistrationOperationType=AssetRegistrationOperation,
        provider_utc_now=utc_now,
    )


def complete_asset_registration_operation(
    operation: AssetRegistrationOperation,
    *,
    result: dict[str, Any],
) -> AssetRegistrationOperation:
    return _shared_registration_records.complete_asset_registration_operation(
        operation,
        result=result,
        AssetRegistrationOperationType=AssetRegistrationOperation,
        provider_utc_now=utc_now,
    )


def fail_asset_registration_operation(
    operation: AssetRegistrationOperation,
    *,
    step_key: str,
    error: dict[str, Any],
) -> AssetRegistrationOperation:
    return _shared_registration_records.fail_asset_registration_operation(
        operation,
        step_key=step_key,
        error=error,
        AssetRegistrationOperationType=AssetRegistrationOperation,
        provider_utc_now=utc_now,
    )


def project_operation_models() -> list[type[AssetRegistrationOperationTable]]:
    return [AssetRegistrationOperationTable]


__all__ = [
    "AssetRegistrationOperation",
    "AssetRegistrationOperationTable",
    "OperationAction",
    "OperationStatus",
    "StepStatus",
    "complete_asset_registration_operation",
    "create_asset_registration_operation",
    "fail_asset_registration_operation",
    "get_asset_registration_operation",
    "project_operation_models",
    "registration_steps",
    "set_asset_registration_step",
]
