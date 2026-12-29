"""Alpaca order execution for authorised applications (ADR 0016).

Submit, sync and cancel market-order batches on a registered account with that account's stored
credentials, exactly as the holdings capture does, and keep the ms-markets execution ledger
(ms-markets ADR 0064): one ``OrderManager`` row per batch, keyed by the caller's ``batch_id``, with
one Markets ``Order`` row per order, reserved before placement; and,
in this application's instances, one ``OrdersTS`` state row per order and one ``TradesTS`` row per
filled order, written by ``write_execution`` in one transaction. No order event is recorded: the
state row carries the order's status. After fills, a holdings snapshot is published through the
existing capture.

The preflight and submit do not repeat each other (ADR 0016, decision 3). The preflight runs every
pre-trade check and places nothing. Submit runs only the checks that protect what it places and
records, which Alpaca cannot enforce (``_check_batch`` without ``venue_rules``), and leaves the
account's status, the assets' tradability and fractions, the market hours and the buying power to
Alpaca.

Every provider and runtime collaborator is injectable through :class:`ExecutionDependencies`, so
the whole flow runs in tests against a fake Alpaca client and an in-memory ledger. The Alpaca
Agent has no tool over this module (ADR 0016): it is an HTTP capability for applications.
"""

from __future__ import annotations

import datetime as dt
import logging
import uuid
from collections.abc import Callable, Mapping, Sequence
from functools import partial
from typing import Any

from ms_markets_connectors.services import order_batches as _shared_order_batches
from ms_markets_connectors.services.execution import (
    MarketsOrderReservations,
    reconcile,
    verify_intent,
    verify_reservation,
)
from ms_markets_connectors.services.order_batches import (
    ExecutionDependencies,
    ExecutionLedger,
    OrderBatchPreflight,
    OrderBatchResult,
    _answer,
    _enum_str,
    _float,
    _require_batch,
    _same_uid,
)

from alpaca_connectors.execution.orders import (
    SUPPORTED_ORDER_TYPES,
    SUPPORTED_TIME_IN_FORCE,
    OrderBatchSubmission,
    OrderRecord,
    PreTradeCheck,
    PreTradeCheckError,
    batch_status,
    execution_rows,
    is_whole_quantity,
    new_fills,
    order_record_from_alpaca,
    order_rows,
    parse_alpaca_asset_identifier,
    rejected_record,
)
from alpaca_connectors.holdings.account import DEFAULT_CASH_ASSET_IDENTIFIER
from alpaca_connectors.provider_identity import VENUE

logger = logging.getLogger(__name__)

LEDGER_SOURCE = "alpaca-connectors"

# Alpaca's own buying-power rule is the authority; this tolerance only absorbs rounding in the
# estimate built from the latest trade prices.
BUYING_POWER_TOLERANCE = 0.01
ALPACA_MESSAGE_LIMIT = 240


# --------------------------------------------------------------------------------------------------
# collaborators
# --------------------------------------------------------------------------------------------------


def _refused(label: str, failed: Sequence[Any]) -> None:
    """Fail when ms-markets lists rows it did not write (it writes the others, issue #128)."""
    if failed:
        for refusal in failed:
            logger.error("Execution %s row not written: %s", label, refusal)
        raise RuntimeError(f"Writing the execution {label} rows failed for {len(failed)} rows.")


class MarketsExecutionLedger(MarketsOrderReservations):
    """The real ledger: Markets ``OrderManager`` and ``Order`` rows, and this application's order
    states and trades.

    A batch and its orders are written through the Markets API in one call
    (``OrderManager.create_batch``); the orders' state rows and trades are written by
    ``write_execution`` into the ``alpaca_connectors.instances`` tables, in one MetaTables
    transaction with no update execution (ms-markets ADR 0064).
    """

    def get_batch(self, batch_id: str) -> Any | None:
        from msm.api.execution import OrderManager

        return OrderManager.get_by_unique_identifier(batch_id)

    def list_batches(self, account_uid: str, *, limit: int = 500) -> list[Any]:
        from msm.api.execution import OrderManager

        return OrderManager.filter(target_account_uid=uuid.UUID(str(account_uid)), limit=limit)

    def create_batch(
        self,
        *,
        batch_id: str,
        account_uid: str,
        target_time: dt.datetime,
        received_time: dt.datetime,
        status: str,
        metadata: dict[str, Any],
        orders: list[dict[str, Any]],
    ) -> Any:
        from msm.api.execution import OrderManager

        written = OrderManager.create_batch(
            unique_identifier=batch_id,
            target_account_uid=str(account_uid),
            target_time=target_time,
            order_received_time=received_time,
            status=status,
            metadata_json=metadata,
            orders=orders,
        )
        _refused("order", written.failed)
        return written.order_manager

    def update_batch(self, batch_uid: Any, **values: Any) -> None:
        from msm.api.execution import OrderManager

        OrderManager.update(batch_uid, **values)

    def registered_asset_identifiers(self, identifiers: Sequence[str]) -> set[str]:
        from alpaca_connectors.assets.resolution import assets_by_unique_identifiers

        return set(assets_by_unique_identifiers(list(identifiers)))

    def ensure_cash_asset(self) -> str:
        from alpaca_connectors.account.services import ensure_cash_currency_asset

        return ensure_cash_currency_asset(DEFAULT_CASH_ASSET_IDENTIFIER)

    def write_execution(self, entries: list[dict[str, Any]]) -> None:
        if not entries:
            return
        from msm.time_index.execution import write_execution

        from alpaca_connectors.instances import (
            AlpacaOrderEventsStorage,
            AlpacaOrdersStorage,
            AlpacaTradesStorage,
        )

        written = write_execution(
            entries,
            orders_table=AlpacaOrdersStorage,
            order_events_table=AlpacaOrderEventsStorage,
            trades_table=AlpacaTradesStorage,
        )
        _refused("state and trade", written.failed)


PriceReader = Callable[[Sequence[str]], Mapping[str, float]]


def alpaca_latest_trade_prices(credentials: Any) -> PriceReader:
    """Latest trade prices from Alpaca's data API, for the buying-power estimate."""

    def read(symbols: Sequence[str]) -> Mapping[str, float]:
        from alpaca.data.requests import StockLatestTradeRequest

        from alpaca_connectors.account.credentials import build_alpaca_historical_data_client

        wanted = list(dict.fromkeys(symbol for symbol in symbols if symbol))
        if not wanted:
            return {}
        client = build_alpaca_historical_data_client(credentials=credentials)
        trades = client.get_stock_latest_trade(StockLatestTradeRequest(symbol_or_symbols=wanted))
        prices: dict[str, float] = {}
        for symbol, trade in dict(trades).items():
            price = _float(getattr(trade, "price", None))
            if price is not None:
                prices[str(symbol)] = price
        return prices

    return read


def load_account_registration(account_uid: str) -> dict[str, Any]:
    """The registered account, or ``LookupError`` (404) when it is not an Alpaca registration."""
    from alpaca_connectors.account.services import get_account_registration
    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    start_markets_engine(models=account_runtime_models())
    registration = get_account_registration(account_uid)
    if registration is None:
        raise LookupError(f"Alpaca account registration {account_uid!s} does not exist.")
    return registration


def build_dependencies(
    account_uid: str,
    registration: dict[str, Any],
    *,
    client: Any | None = None,
    ledger: ExecutionLedger | None = None,
) -> ExecutionDependencies:
    """Clients from the account's stored credentials, the markets ledger and the holdings capture.

    The capture uses ``registration`` rather than reading it again.
    """
    from alpaca_connectors.account.credentials import (
        build_alpaca_trading_client,
        resolve_registered_alpaca_credentials,
    )
    from alpaca_connectors.holdings.allocation import size_and_allocate
    from alpaca_connectors.holdings.services import capture_alpaca_account_holdings
    from alpaca_connectors.markets_api import account_target_positions

    credentials = resolve_registered_alpaca_credentials(registration)
    trading_client = client or build_alpaca_trading_client(
        credentials=credentials, paper=bool(registration["is_paper"])
    )
    price_reader = alpaca_latest_trade_prices(credentials)
    return ExecutionDependencies(
        client=trading_client,
        ledger=ledger or MarketsExecutionLedger(),
        price_reader=price_reader,
        capture_holdings=lambda: capture_alpaca_account_holdings(
            account_uid, client=trading_client, registration=registration
        ),
        allocate_holdings=lambda capture, target: size_and_allocate(
            account_uid,
            valuation_time=capture.time_index,
            equity=getattr(capture, "equity", None),
            price_reader=price_reader,
            target=target,
        ),
        read_target=lambda: account_target_positions(account_uid),
    )


def _markets_ledger() -> MarketsExecutionLedger:
    """The real ledger, once the Markets engine its reads need is started: the reads that go with
    the registration's must not race its start."""
    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    start_markets_engine(models=account_runtime_models())
    return MarketsExecutionLedger()


def _start(
    account_uid: str,
    batch_id: str,
    deps: ExecutionDependencies | None,
    asset_identifiers: Sequence[str] | None = None,
) -> tuple[dict[str, Any], ExecutionDependencies, Any, Any]:
    return _shared_order_batches._start(
        account_uid,
        batch_id,
        deps,
        asset_identifiers,
        markets_ledger=_markets_ledger,
        provider_build_dependencies=build_dependencies,
        provider_load_account_registration=load_account_registration,
    )


# --------------------------------------------------------------------------------------------------
# results
# --------------------------------------------------------------------------------------------------


# --------------------------------------------------------------------------------------------------
# pre-trade checks
# --------------------------------------------------------------------------------------------------


def _alpaca_error_message(exc: Exception, default: str) -> str:
    try:
        message = str(exc.message)  # type: ignore[attr-defined]
    except Exception:
        return default
    message = " ".join(message.split())
    return message[:ALPACA_MESSAGE_LIMIT] or default


def _alpaca_status_code(exc: Exception) -> int | None:
    try:
        return exc.status_code  # type: ignore[attr-defined]
    except Exception:
        return None


def _reject_credentials_if_unauthorized(exc: Exception) -> None:
    from alpaca_connectors.account.credentials import AlpacaCredentialsRejectedError

    if _alpaca_status_code(exc) == 401:
        raise AlpacaCredentialsRejectedError() from None


def _validate_legs(submission: OrderBatchSubmission) -> list[PreTradeCheck]:
    return _shared_order_batches._validate_legs(
        submission,
        PreTradeCheck=PreTradeCheck,
        supported_order_types=SUPPORTED_ORDER_TYPES,
        supported_time_in_force=SUPPORTED_TIME_IN_FORCE,
    )


def _registration_checks(registration: dict[str, Any]) -> list[PreTradeCheck]:
    return _shared_order_batches._registration_checks(registration, PreTradeCheck=PreTradeCheck)


def _account_checks(account: Any) -> list[PreTradeCheck]:
    return _shared_order_batches._account_checks(account, PreTradeCheck=PreTradeCheck, venue=VENUE)


def _live_alpaca_asset(client: Any, asset_id: uuid.UUID) -> Any | None:
    """One Alpaca asset by immutable id, or ``None`` when Alpaca does not know it."""
    from alpaca.common.exceptions import APIError

    try:
        return client.get_asset(str(asset_id))
    except APIError as exc:
        _reject_credentials_if_unauthorized(exc)
        return None


def _readable_identifiers(submission: OrderBatchSubmission) -> dict[str, uuid.UUID]:
    return _shared_order_batches._readable_identifiers(
        submission, parse_asset_identifier=parse_alpaca_asset_identifier
    )


def _resolve_assets(
    deps: ExecutionDependencies,
    submission: OrderBatchSubmission,
    registered: Any = None,
    *,
    venue_rules: bool = True,
) -> tuple[list[OrderRecord], list[PreTradeCheck], list[str]]:
    """Resolve each leg's canonical identifier to the live Alpaca asset, which names the symbol
    the order is placed under, and check the asset is registered here; with ``venue_rules``,
    also that Alpaca would trade it (tradable, fractionable for a fraction).

    The registered set is one markets query, ``registered`` when the caller read it already (as a
    ``_settled`` answer). Alpaca offers no batched asset lookup by id, so the live state is one
    request per distinct asset of the batch, all together (issue #46); the stored
    ``AlpacaAssetDetails`` are registration-time facts and not a pre-trade gate.
    """
    from alpaca_connectors.markets_api import each_together

    readable = _readable_identifiers(submission)
    if registered is None:
        registered = deps.ledger.registered_asset_identifiers(list(readable))
    registered = _answer(registered)
    live_assets: dict[str, Any] = dict(
        zip(
            readable,
            each_together(partial(_live_alpaca_asset, deps.client), readable.values()),
            strict=True,
        )
    )
    return _shared_order_batches.resolve_order_assets(
        submission,
        venue=VENUE,
        readable=readable,
        registered=registered,
        live_assets=live_assets,
        record_type=OrderRecord,
        venue_rules=venue_rules,
        invalid_identifier_message="The asset identifier is not an Alpaca asset (ALPACA::<uuid>).",
    )


def _market_hours_check(
    deps: ExecutionDependencies, submission: OrderBatchSubmission
) -> list[PreTradeCheck]:
    return _shared_order_batches._market_hours_check(deps, submission, PreTradeCheck=PreTradeCheck)


def _buying_power_check(
    deps: ExecutionDependencies, account: Any, records: list[OrderRecord]
) -> tuple[list[PreTradeCheck], list[str]]:
    """Estimate the net cash the buys need against Alpaca's buying power."""
    return _shared_order_batches.cash_buying_power_check(
        deps, account, records, venue=VENUE, tolerance=BUYING_POWER_TOLERANCE
    )


def _read_account(deps: ExecutionDependencies, registration: dict[str, Any]) -> Any:
    from alpaca_connectors.account.credentials import read_alpaca_account_or_reject

    account = read_alpaca_account_or_reject(deps.client)
    if str(getattr(account, "id", "")) != str(registration["alpaca_account_id"]):
        raise ValueError(
            "The configured Secrets resolve to a different Alpaca account than the registered row."
        )
    return account


def _check_batch(
    deps: ExecutionDependencies,
    registration: dict[str, Any],
    submission: OrderBatchSubmission,
    registered: Any = None,
    *,
    venue_rules: bool = True,
) -> tuple[list[OrderRecord], list[PreTradeCheck], list[str]]:
    """The checks of a batch.

    Without ``venue_rules`` they are submit's: the request, the Alpaca account the keys open, the
    registration's own state, and each asset's identity at Alpaca and registration here. They
    protect what submit places and records, and Alpaca cannot enforce them. ``venue_rules`` adds
    what Alpaca refuses an order for on its own, for the preflight to report before anything is
    placed: the account's status, each asset's tradability and fractions, the market hours and
    the buying power. Submit leaves those to Alpaca, which answers each order it refuses.

    The Alpaca account, the assets and the clock are read together (issue #46); a failed read
    raises in that order. The buying power waits for the account and the assets' venue symbols.
    """
    return _shared_order_batches.check_batch(
        validate_legs=lambda: _validate_legs(submission),
        read_account=lambda: _read_account(deps, registration),
        resolve_assets=lambda: _resolve_assets(
            deps, submission, registered, venue_rules=venue_rules
        ),
        registration_checks=lambda: _registration_checks(registration),
        account_checks=_account_checks if venue_rules else None,
        market_hours=partial(_market_hours_check, deps, submission) if venue_rules else None,
        buying_power=partial(_buying_power_check, deps) if venue_rules else None,
    )


# --------------------------------------------------------------------------------------------------
# Alpaca orders
# --------------------------------------------------------------------------------------------------


def _find_alpaca_order(client: Any, client_order_id: str) -> Any | None:
    from alpaca.common.exceptions import APIError

    try:
        return client.get_order_by_client_id(client_order_id)
    except APIError as exc:
        _reject_credentials_if_unauthorized(exc)
        if _alpaca_status_code(exc) in (404, 422):
            return None
        raise


def _place_order(deps: ExecutionDependencies, record: OrderRecord, now: dt.datetime) -> OrderRecord:
    from alpaca.common.exceptions import APIError
    from alpaca.trading.enums import OrderSide, TimeInForce
    from alpaca.trading.requests import MarketOrderRequest

    # alpaca-py sends ``qty`` as a float; Alpaca reads a whole number as whole shares, and the
    # pre-trade checks have refused fractions on non-fractionable assets.
    request = MarketOrderRequest(
        symbol=record.venue_symbol or record.symbol,
        qty=float(record.quantity),
        side=OrderSide(record.side),
        time_in_force=TimeInForce.DAY,
        client_order_id=record.client_order_id,
    )
    try:
        order = deps.client.submit_order(request)
    except APIError as exc:
        _reject_credentials_if_unauthorized(exc)
        if _alpaca_status_code(exc) == 422:
            existing = _find_alpaca_order(deps.client, record.client_order_id)
            if existing is not None:
                verify_intent(record, None, existing)
                return order_record_from_alpaca(record, existing)
        return rejected_record(
            record, message=_alpaca_error_message(exc, "Alpaca refused the order."), when=now
        )
    return order_record_from_alpaca(record, order)


def _refresh(deps: ExecutionDependencies, records: list[OrderRecord]) -> list[OrderRecord]:
    """Re-read every order Alpaca holds, together (issue #46); orders refused at submission keep
    their state."""
    from alpaca_connectors.markets_api import each_together

    def refreshed(record: OrderRecord) -> OrderRecord:
        if record.terminal and not record.broker_order_id:
            return record
        order = _find_alpaca_order(deps.client, record.client_order_id)
        return reconcile(record, record, order, translate=order_record_from_alpaca) or record

    return each_together(refreshed, records)


def _wait_for_terminal(
    deps: ExecutionDependencies, records: list[OrderRecord]
) -> list[OrderRecord]:
    return _shared_order_batches._wait_for_terminal(deps, records, refresh=_refresh)


# --------------------------------------------------------------------------------------------------
# ledger
# --------------------------------------------------------------------------------------------------


def _records_from_batch(batch: Any) -> list[OrderRecord]:
    return _shared_order_batches._records_from_batch(batch, OrderRecord=OrderRecord)


def _batch_metadata(
    registration: dict[str, Any],
    records: list[OrderRecord],
    *,
    warnings: list[str],
    now: dt.datetime,
    holdings_set_uid: str | None,
    previous: dict[str, Any] | None,
    holdings_time: dt.datetime | None = None,
) -> dict[str, Any]:
    return _shared_order_batches._batch_metadata(
        registration,
        records,
        warnings=warnings,
        now=now,
        holdings_set_uid=holdings_set_uid,
        previous=previous,
        holdings_time=holdings_time,
        ledger_source=LEDGER_SOURCE,
        venue=VENUE,
    )


def _publish_after_fills(
    deps: ExecutionDependencies, account_uid: str
) -> tuple[Any | None, list[str]]:
    from alpaca_connectors.holdings.allocation import UNREAD

    return _shared_order_batches._publish_after_fills(deps, account_uid, unread_target=UNREAD)


def _write_entries(deps: ExecutionDependencies, entries: list[dict[str, Any]]) -> None:
    if any(entry["trades"] for entry in entries):
        deps.ledger.ensure_cash_asset()
    deps.ledger.write_execution(entries)


def _persist(
    deps: ExecutionDependencies,
    registration: dict[str, Any],
    *,
    batch_id: str,
    batch: Any | None,
    previous: list[OrderRecord],
    records: list[OrderRecord],
    now: dt.datetime,
    warnings: list[str],
    message: str | None = None,
) -> OrderBatchResult:
    return _shared_order_batches._persist(
        deps,
        registration,
        batch_id=batch_id,
        batch=batch,
        previous=previous,
        records=records,
        now=now,
        warnings=warnings,
        message=message,
        ports=_shared_order_batches.PersistPorts(
            write_entries=_write_entries,
            update_batch=deps.ledger.update_batch,
            cash_identifier=DEFAULT_CASH_ASSET_IDENTIFIER,
            batch_status=batch_status,
            execution_rows=execution_rows,
            new_fills=new_fills,
            batch_metadata=_batch_metadata,
            publish_after_fills=_publish_after_fills,
        ),
    )


# --------------------------------------------------------------------------------------------------
# public services
# --------------------------------------------------------------------------------------------------


def preflight_order_batch(
    account_uid: str,
    submission: OrderBatchSubmission,
    *,
    deps: ExecutionDependencies | None = None,
) -> OrderBatchPreflight:
    return _shared_order_batches.preflight_order_batch(
        account_uid,
        submission,
        deps=deps,
        PreTradeCheck=PreTradeCheck,
        check_batch=_check_batch,
        readable_identifiers=_readable_identifiers,
        start=_start,
    )


def submit_order_batch(
    account_uid: str,
    submission: OrderBatchSubmission,
    *,
    deps: ExecutionDependencies | None = None,
) -> OrderBatchResult:
    """Place a batch of market orders on the account.

    Submit runs only the checks that protect what it places and records (``_check_batch`` without
    ``venue_rules``); what Alpaca refuses on its own is the preflight's to report, and an order
    Alpaca refuses at submission comes back ``rejected`` with Alpaca's reason. Alpaca decides the
    market hours: a day order placed while the market is closed is queued for the next session.

    Idempotent on ``client_order_id``: an order Alpaca already holds under that identifier is
    read back instead of placed again, so a retried submission never doubles a trade. Sells are
    placed before buys. An order Alpaca refuses is returned as ``rejected`` with Alpaca's reason;
    the rest of the batch proceeds. Alpaca takes one order per request, so the orders of one
    step (the lookups, the sells, the buys) go together (issue #46).
    """
    from alpaca_connectors.markets_api import each_together

    registration, deps, batch, registered = _start(
        account_uid, submission.batch_id, deps, list(_readable_identifiers(submission))
    )
    plan = _shared_order_batches.plan_submission(
        account_uid=account_uid,
        batch=batch,
        check=lambda: _check_batch(deps, registration, submission, registered, venue_rules=False),
        records_from_batch=_records_from_batch,
        now=deps.now,
        translate=order_record_from_alpaca,
        lookup=lambda record: _find_alpaca_order(deps.client, record.client_order_id),
    )
    records, warnings, now = plan.records, plan.warnings, plan.now
    # Reserve both a unique batch and immutable account-scoped rows before placement.
    identifier = str(registration["unique_identifier"])
    if batch is None:
        metadata = _batch_metadata(
            registration, records, warnings=warnings, now=now, holdings_set_uid=None, previous=None
        )
        batch = deps.ledger.claim_batch(
            batch_id=submission.batch_id, account_uid=account_uid, when=now, metadata=metadata
        )
        batch = deps.ledger.create_batch(
            batch_id=submission.batch_id,
            account_uid=account_uid,
            target_time=now,
            received_time=now,
            status="submitting",
            metadata=metadata,
            orders=order_rows(records, account_identifier=identifier),
        )
    placed = plan.ordered_results(
        batch_id=submission.batch_id,
        submitting=getattr(batch, "status", None) == "submitting",
        reservations=partial(deps.ledger.reserved_orders, identifier),
        place_group=lambda group: each_together(
            lambda record: _place_order(deps, record, now), group
        ),
        wait_for_sells=partial(_wait_for_terminal, deps),
    )
    final = _refresh(deps, placed)
    message = _shared_order_batches.submission_message(final, VENUE)
    return _persist(
        deps,
        registration,
        batch_id=submission.batch_id,
        batch=batch,
        previous=plan.previous,
        records=final,
        now=now,
        warnings=warnings,
        message=message,
    )


def sync_order_batch(
    account_uid: str,
    batch_id: str,
    *,
    deps: ExecutionDependencies | None = None,
) -> OrderBatchResult:
    return _shared_order_batches.sync_order_batch(
        account_uid,
        batch_id,
        deps=deps,
        refresh=_refresh,
        persist=_persist,
        records_from_batch=_records_from_batch,
        start=_start,
    )


def cancel_order_batch(
    account_uid: str,
    batch_id: str,
    *,
    deps: ExecutionDependencies | None = None,
) -> OrderBatchResult:
    """Ask Alpaca to cancel every open order of the batch, then record the resulting states.

    Alpaca cancels asynchronously: an order can still read ``submitted`` (``pending_cancel`` at
    Alpaca) right after this call; the next sync settles it. Alpaca cancels one order per
    request, so the batch's cancellations go together (issue #46).
    """
    from alpaca.common.exceptions import APIError

    from alpaca_connectors.markets_api import each_together

    registration, deps, batch, _ = _start(account_uid, batch_id, deps)
    batch = _require_batch(batch, account_uid, batch_id)
    previous = _records_from_batch(batch)
    current = _refresh(deps, previous)

    def cancel(record: OrderRecord) -> str | None:
        """None once Alpaca took the cancellation, else the warning saying why not."""
        try:
            deps.client.cancel_order_by_id(record.broker_order_id)
        except APIError as exc:
            _reject_credentials_if_unauthorized(exc)
            return f"{record.client_order_id}: " + _alpaca_error_message(
                exc, "Alpaca did not accept the cancellation."
            )
        return None

    records, warnings, message = _shared_order_batches.cancellation_outcome(
        current, cancel_group=partial(each_together, cancel), refresh=partial(_refresh, deps)
    )
    return _persist(
        deps,
        registration,
        batch_id=batch_id,
        batch=batch,
        previous=previous,
        records=records,
        now=deps.now(),
        warnings=warnings,
        message=message,
    )


def list_account_orders(
    account_uid: str,
    *,
    batch_id: str | None = None,
    limit: int = 25,
    offset: int = 0,
    ledger: ExecutionLedger | None = None,
) -> tuple[list[dict[str, Any]], int]:
    return _shared_order_batches.list_account_orders(
        account_uid,
        batch_id=batch_id,
        limit=limit,
        offset=offset,
        ledger=ledger,
        markets_ledger=_markets_ledger,
        provider_load_account_registration=load_account_registration,
        records_from_batch=_records_from_batch,
    )


__all__ = [
    "ExecutionDependencies",
    "ExecutionLedger",
    "MarketsExecutionLedger",
    "OrderBatchPreflight",
    "OrderBatchResult",
    "alpaca_latest_trade_prices",
    "build_dependencies",
    "cancel_order_batch",
    "list_account_orders",
    "load_account_registration",
    "preflight_order_batch",
    "submit_order_batch",
    "sync_order_batch",
]
