"""Immutable account-holdings API."""

from __future__ import annotations

import datetime as dt
from typing import Any

from fastapi import APIRouter, Body, Depends, Query
from mainsequence_command_center import BulkActionPreflightResponse
from ms_markets_connectors.contracts.explorer import HoldingsPage
from ms_markets_connectors.contracts.resources import (
    HoldingsCaptureRequest,
    HoldingsCaptureResponse,
    ResourceCollection,
    ResourceDiscoveryResponse,
)
from ms_markets_connectors.fastapi.resources import (
    resource_discovery,
    validate_ordering,
    validate_page_window,
)

from ..errors import api_http_error, not_found
from ..identity import acting_owner
from ..services.accounts import log_account_action, require_path_account_access
from ..services.holdings import (
    capture_holdings,
    get_holdings_snapshot,
    list_holdings,
    preflight_holdings,
)

# An external person's call reaches only that person's accounts (ADR 0019).
router = APIRouter(
    prefix="/v1/accounts/{account_uid}/holdings",
    tags=["Holdings"],
    dependencies=[Depends(require_path_account_access)],
)


@router.get("", response_model=HoldingsPage)
def holdings_list(
    account_uid: str,
    limit: int = Query(default=25, ge=1, le=250),
    offset: int = Query(default=0, ge=0),
    as_of: dt.datetime | None = None,
    asset_identifier: list[str] | None = Query(default=None),
    ordering: str = "-time_index",
) -> ResourceCollection:
    validate_page_window(limit=limit, offset=offset)
    validate_ordering(ordering, allowed_fields={"time_index", "asset_identifier"})
    try:
        return list_holdings(
            account_uid,
            limit=limit,
            offset=offset,
            as_of=as_of,
            asset_identifiers=asset_identifier,
            ordering=ordering,
        )
    except Exception as exc:
        raise api_http_error(exc) from exc


def _holdings_discovery(*, latest: bool) -> ResourceDiscoveryResponse:
    return resource_discovery(
        resource_id=("alpaca-account-latest-holdings" if latest else "alpaca-account-holdings"),
        label="Latest holdings" if latest else "Account Holdings",
        item_label="holding",
        identity_fields=["time_index", "account_uid", "asset_identifier"],
        filterable_fields=["asset_identifier"],
        orderable_fields=["time_index", "asset_identifier"],
        columns=[
            {
                "id": "time_index",
                "header": "Time",
                "data_type": "datetime",
                "sortable_key": "time_index",
                "hideable": False,
            },
            {"id": "asset_identifier", "header": "Asset", "sortable_key": "asset_identifier"},
            {"id": "quantity", "header": "Quantity", "data_type": "number"},
            {"id": "direction", "header": "Direction", "data_type": "number"},
            {"id": "holdings_set_uid", "header": "Snapshot UID"},
        ],
    )


@router.get("/discovery", response_model=ResourceDiscoveryResponse)
def holdings_discovery(account_uid: str) -> ResourceDiscoveryResponse:
    del account_uid
    return _holdings_discovery(latest=False)


@router.get("/latest", response_model=HoldingsPage)
def holdings_latest_list(
    account_uid: str,
    limit: int = Query(default=25, ge=1, le=250),
    offset: int = Query(default=0, ge=0),
    asset_identifier: list[str] | None = Query(default=None),
    ordering: str = "asset_identifier",
) -> ResourceCollection:
    validate_page_window(limit=limit, offset=offset)
    validate_ordering(ordering, allowed_fields={"time_index", "asset_identifier"})
    try:
        return list_holdings(
            account_uid,
            limit=limit,
            offset=offset,
            latest_only=True,
            asset_identifiers=asset_identifier,
            ordering=ordering,
        )
    except Exception as exc:
        raise api_http_error(exc) from exc


@router.get("/latest/discovery", response_model=ResourceDiscoveryResponse)
def holdings_latest_discovery(account_uid: str) -> ResourceDiscoveryResponse:
    del account_uid
    return _holdings_discovery(latest=True)


@router.post("/actions/capture/preflight", response_model=BulkActionPreflightResponse)
def holdings_capture_preflight(account_uid: str) -> dict[str, Any]:
    try:
        return preflight_holdings(account_uid)
    except Exception as exc:
        raise api_http_error(exc) from exc


@router.post("/actions/capture", response_model=HoldingsCaptureResponse)
def holdings_capture(
    account_uid: str,
    _request: HoldingsCaptureRequest = Body(default=HoldingsCaptureRequest()),
) -> HoldingsCaptureResponse:
    try:
        result = HoldingsCaptureResponse.model_validate(capture_holdings(account_uid))
    except Exception as exc:
        raise api_http_error(exc) from exc
    log_account_action("holdings captured", owner=acting_owner(), account_uid=account_uid)
    return result


@router.get("/{holdings_set_uid}", response_model=dict[str, Any])
def holdings_get(account_uid: str, holdings_set_uid: str) -> dict[str, Any]:
    snapshot = get_holdings_snapshot(account_uid, holdings_set_uid)
    if snapshot is None:
        raise not_found("Holdings snapshot not found.")
    return snapshot
