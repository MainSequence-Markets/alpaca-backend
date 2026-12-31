"""Requests for a person to enter Alpaca keys on the Alpaca site.

The Agent never receives Alpaca key values. When a person asks it to register an account, or to
replace an account's keys, the API stores one of these requests for that person: the requester the
platform names on the Agent's call. The Alpaca site lists the signed-in person's own pending
requests; the person types the keys there and the site submits them to the API together with the
request UID. The API accepts the submission only from that same person, while the request is
pending and unexpired, and then completes the request with the account UID the Agent reads back.

A request stores no credential value, Secret name, or Secret UID.
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import ClassVar, Literal

from ms_markets_connectors.services import key_requests as _shared_key_requests
from ms_markets_connectors.services.key_requests import (
    KEY_REQUEST_TTL,
    KeyRequestAction,
    KeyRequestStatus,
)
from ms_markets_connectors.services.keys import (
    describe_account_key_request as describe_account_key_request,
)
from ms_markets_connectors.services.keys import effective_status as effective_status
from msm.api.base import MarketsMetaTableRow
from msm.base import markets_table_args, new_markets_uid
from pydantic import ConfigDict
from sqlalchemy import DateTime, Index, String
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from alpaca_connectors.account import ALPACA_ENVIRONMENTS
from alpaca_connectors.base import ProjectBase
from alpaca_connectors.metatables import PROJECT_TABLE_APP, AlpacaMarketsMetaTableMixin
from metatables import schema_table_name

UTC = dt.timezone.utc
# How long the person has to enter the keys on the site.


def utc_now() -> dt.datetime:
    return dt.datetime.now(UTC).replace(microsecond=0)


class AccountKeyRequestTable(AlpacaMarketsMetaTableMixin, ProjectBase):
    """One request for one person to enter Alpaca keys for a new or an existing account."""

    __tablename__ = schema_table_name(PROJECT_TABLE_APP, "account_key_request")
    __markets_base_identifier__ = "AccountKeyRequest"
    __metatable_description__ = (
        "One row per request for a person to enter Alpaca API keys on the Alpaca Connectors "
        "site. Requests to register a new Alpaca brokerage account or replace a registered "
        "account's API keys, started by the Alpaca Agent for the person it serves, with their "
        "status, expiry and resulting account; key values are never stored."
    )
    __metatable_labels__ = ["brokerage", "accounts", "operations", "alpaca"]
    __table_args__ = markets_table_args(
        "AccountKeyRequest",
        Index(None, "requester_uid"),
        Index(None, "status"),
        Index(None, "expires_at"),
    )

    uid: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=new_markets_uid,
        info={
            "label": "Request UID",
            "description": "Public UUID the Alpaca Agent and the Alpaca site use for the request.",
        },
    )
    requester_uid: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        info={
            "label": "Requester UID",
            "description": (
                "Main Sequence user UID of the person the request belongs to; only this person "
                "may submit its keys."
            ),
        },
    )
    action: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        info={
            "label": "Action",
            "description": "register for a new account, or rotate to replace a registered account's keys.",
        },
    )
    account_name: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
        info={
            "label": "Account name",
            "description": "Display name requested for a new account; null when none was requested.",
        },
    )
    environment: Mapped[str] = mapped_column(
        String(8),
        nullable=False,
        info={
            "label": "Environment",
            "description": "Alpaca trading environment the keys must belong to: paper or live.",
        },
    )
    account_uid: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
        info={
            "label": "Account UID",
            "description": (
                "Main Sequence account UID: the account a rotation replaces keys for, or the "
                "account a completed registration created; null for a registration not yet "
                "completed."
            ),
        },
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        info={
            "label": "Status",
            "description": "pending, completed or cancelled; a pending request past its expiry is expired.",
        },
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        info={"label": "Created at", "description": "Time the request was created, in UTC."},
    )
    expires_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        info={
            "label": "Expires at",
            "description": "Time, in UTC, after which keys are no longer accepted for the request.",
        },
    )
    completed_at: Mapped[dt.datetime | None] = mapped_column(
        DateTime(timezone=True),
        nullable=True,
        info={
            "label": "Completed at",
            "description": (
                "Time, in UTC, the keys were accepted or the request was cancelled; null while "
                "pending."
            ),
        },
    )


class AccountKeyRequest(MarketsMetaTableRow):
    """Typed row operations for ``AccountKeyRequestTable``."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    __table__: ClassVar[type[AccountKeyRequestTable]] = AccountKeyRequestTable
    __required_tables__: ClassVar[list[type[AccountKeyRequestTable]]] = [AccountKeyRequestTable]

    requester_uid: str
    action: KeyRequestAction
    account_name: str | None
    environment: Literal["paper", "live"]
    account_uid: str | None
    status: Literal["pending", "completed", "cancelled"]
    created_at: dt.datetime
    expires_at: dt.datetime
    completed_at: dt.datetime | None


def _start_engine() -> None:
    from alpaca_connectors.runtime import start_markets_engine

    start_markets_engine()


def create_account_key_request(
    *,
    requester_uid: str,
    action: KeyRequestAction,
    environment: str,
    account_name: str | None = None,
    account_uid: str | None = None,
    now: dt.datetime | None = None,
) -> AccountKeyRequest:
    return _shared_key_requests.create_account_key_request(
        requester_uid=requester_uid,
        action=action,
        environment=environment,
        account_name=account_name,
        account_uid=account_uid,
        now=now,
        environments=ALPACA_ENVIRONMENTS,
        AccountKeyRequestType=AccountKeyRequest,
        start_engine=_start_engine,
        provider_utc_now=utc_now,
    )


def get_account_key_request(request_uid: uuid.UUID | str) -> AccountKeyRequest | None:
    return _shared_key_requests.get_account_key_request(
        request_uid, AccountKeyRequestType=AccountKeyRequest, start_engine=_start_engine
    )


def get_own_account_key_request(
    request_uid: uuid.UUID | str,
    *,
    requester_uid: str,
) -> AccountKeyRequest:
    return _shared_key_requests.get_own_account_key_request(
        request_uid,
        requester_uid=requester_uid,
        provider_get_account_key_request=get_account_key_request,
    )


def list_pending_account_key_requests(
    requester_uid: str,
    *,
    now: dt.datetime | None = None,
) -> list[AccountKeyRequest]:
    return _shared_key_requests.list_pending_account_key_requests(
        requester_uid,
        now=now,
        AccountKeyRequestType=AccountKeyRequest,
        start_engine=_start_engine,
        provider_utc_now=utc_now,
    )


def require_pending_account_key_request(
    request_uid: uuid.UUID | str,
    *,
    requester_uid: str,
    action: KeyRequestAction,
    environment: str | None = None,
    account_uid: str | None = None,
    now: dt.datetime | None = None,
) -> AccountKeyRequest:
    return _shared_key_requests.require_pending_account_key_request(
        request_uid,
        requester_uid=requester_uid,
        action=action,
        environment=environment,
        account_uid=account_uid,
        now=now,
        provider_get_own_account_key_request=get_own_account_key_request,
    )


def complete_account_key_request(
    request_uid: uuid.UUID | str,
    *,
    account_uid: str,
    now: dt.datetime | None = None,
) -> AccountKeyRequest:
    return _shared_key_requests.complete_account_key_request(
        request_uid,
        account_uid=account_uid,
        now=now,
        AccountKeyRequestType=AccountKeyRequest,
        provider_utc_now=utc_now,
    )


def cancel_account_key_request(
    request_uid: uuid.UUID | str,
    *,
    requester_uid: str,
    now: dt.datetime | None = None,
) -> AccountKeyRequest:
    return _shared_key_requests.cancel_account_key_request(
        request_uid,
        requester_uid=requester_uid,
        now=now,
        AccountKeyRequestType=AccountKeyRequest,
        provider_utc_now=utc_now,
        provider_get_own_account_key_request=get_own_account_key_request,
    )


__all__ = [
    "KEY_REQUEST_TTL",
    "AccountKeyRequest",
    "AccountKeyRequestTable",
    "KeyRequestAction",
    "KeyRequestStatus",
    "cancel_account_key_request",
    "complete_account_key_request",
    "create_account_key_request",
    "describe_account_key_request",
    "effective_status",
    "get_account_key_request",
    "get_own_account_key_request",
    "list_pending_account_key_requests",
    "require_pending_account_key_request",
]
