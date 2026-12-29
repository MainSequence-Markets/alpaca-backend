"""Order execution on a registered account (ADR 0016).

The contract the Hunch backend targets: submit a batch of market orders keyed by the caller's
``batch_id``, sync or cancel it, and list what was recorded. Every route needs a verified caller
like the rest of the API; whose account an order may be placed on is the calling application's
decision, as it is for the holdings capture. A call for an external person reaches only that
person's accounts (ADR 0019).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, Query
from mainsequence_command_center import BulkActionPreflightResponse
from ms_markets_connectors.contracts.resources import (
    OrderBatchActionRequest,
    OrderBatchResponse,
    ResourceCollection,
)
from ms_markets_connectors.fastapi.resources import validate_page_window

from ..errors import api_http_error
from ..identity import acting_owner
from ..schemas import OrderBatchSubmitRequest
from ..services.accounts import log_account_action, require_path_account_access
from ..services.orders import (
    cancel_orders,
    list_orders,
    preflight_orders,
    submit_orders,
    sync_orders,
)

router = APIRouter(
    prefix="/v1/accounts/{account_uid}/orders",
    tags=["Execution"],
    dependencies=[Depends(require_path_account_access)],
)


@router.get(
    "",
    response_model=ResourceCollection,
    summary="Recorded orders",
    description=(
        "The orders recorded for the account as of their last sync, newest batch first; "
        "`batch_id` narrows the list to one batch. Reads the ledger only."
    ),
)
def orders_list(
    account_uid: str,
    batch_id: str | None = Query(default=None, min_length=1, max_length=255),
    limit: int = Query(default=25, ge=1, le=250),
    offset: int = Query(default=0, ge=0),
) -> ResourceCollection:
    validate_page_window(limit=limit, offset=offset)
    try:
        return list_orders(account_uid, batch_id=batch_id, limit=limit, offset=offset)
    except Exception as exc:
        raise api_http_error(exc) from exc


@router.post(
    "/actions/submit/preflight",
    response_model=BulkActionPreflightResponse,
    summary="Pre-trade checks",
    description=(
        "Run every pre-trade check of a submission without placing an order: the request, the "
        "registration and the Alpaca account, each asset (registered here, known, tradable, "
        "fractionable for a fraction), the market hours and the buying power. Call it at the "
        "start of an operation; submit does not repeat it."
    ),
)
def orders_submit_preflight(
    account_uid: str, request: OrderBatchSubmitRequest = Body(...)
) -> dict[str, Any]:
    try:
        return preflight_orders(account_uid, request)
    except Exception as exc:
        raise api_http_error(exc) from exc


@router.post(
    "/actions/submit",
    response_model=OrderBatchResponse,
    summary="Submit a batch of market orders",
    description=(
        "Place the batch on the account with its stored credentials. Submit refuses the batch "
        "(409 with the failed `checks`) only for what protects its orders and the ledger: the "
        "request, an inactive registration, another account's batch, and an asset unknown at "
        "Alpaca or not registered here. It does not repeat the preflight: Alpaca refuses each "
        "order it won't take (`rejected` with Alpaca's reason), and queues a day order placed "
        "while the market is closed. Idempotent on `client_order_id`."
    ),
)
def orders_submit(
    account_uid: str, request: OrderBatchSubmitRequest = Body(...)
) -> OrderBatchResponse:
    try:
        result = OrderBatchResponse.model_validate(submit_orders(account_uid, request))
    except Exception as exc:
        raise api_http_error(exc) from exc
    log_account_action("orders submitted", owner=acting_owner(), account_uid=account_uid)
    return result


@router.post(
    "/actions/sync",
    response_model=OrderBatchResponse,
    summary="Sync a batch",
    description="Re-read the batch's orders from Alpaca, record fills and publish holdings.",
)
def orders_sync(
    account_uid: str, request: OrderBatchActionRequest = Body(...)
) -> OrderBatchResponse:
    try:
        return OrderBatchResponse.model_validate(sync_orders(account_uid, request.batch_id))
    except Exception as exc:
        raise api_http_error(exc) from exc


@router.post(
    "/actions/cancel",
    response_model=OrderBatchResponse,
    summary="Cancel a batch",
    description="Ask Alpaca to cancel every open order of the batch and record the states.",
)
def orders_cancel(
    account_uid: str, request: OrderBatchActionRequest = Body(...)
) -> OrderBatchResponse:
    try:
        return OrderBatchResponse.model_validate(cancel_orders(account_uid, request.batch_id))
    except Exception as exc:
        raise api_http_error(exc) from exc
