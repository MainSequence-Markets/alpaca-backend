"""Size an account's target and allocate one holdings snapshot to its funds (ADR 0023).

ms-markets states the account target as exposure and reads no price (ms-markets ADR 0054). After
a holdings snapshot is published at time ``T``, the connector reads the account's target, sizes
every exposure into units with this sync's prices, and asks Markets to assign the snapshot to
the account's funds. Markets records each owner's target, what it was assigned and the delta.
The connector writes no target and stores no line.
"""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Mapping, Sequence
from typing import Any

from ms_markets_connectors.services import allocation as _shared_allocation
from ms_markets_connectors.services.allocation import (
    MARKETS_REFUSALS,
    RETRYABLE_REFUSALS,
    UNREAD,
    FundAllocationResult,
    PriceReader,
    SizedAccountTarget,
    _number,
)

from alpaca_connectors.holdings.sizing import (
    AssetTerms,
    Exposure,
    FundAllocationError,
    PortfolioRebalancePending,
    size_targets,
)

logger = logging.getLogger(__name__)


# The Markets refusals of the target read, the plan and the allocation, in the connector's own
# words. Markets' detail can name stored rows, so it is kept only as the cause.


def markets_refusal(exc: Exception) -> Exception:
    return _shared_allocation.markets_refusal(exc, FundAllocationError=FundAllocationError)


def account_exposures(positions: Sequence[Any]) -> list[Exposure]:
    return _shared_allocation.account_exposures(
        positions, Exposure=Exposure, FundAllocationError=FundAllocationError
    )


def read_portfolio_weights(
    portfolio_identifiers: Sequence[str], *, at: dt.datetime
) -> dict[str, dict[str, float]]:
    from alpaca_connectors.markets_api import portfolio_weights_as_of

    return _shared_allocation.read_portfolio_weights(
        portfolio_identifiers, at=at, portfolio_weights_as_of=portfolio_weights_as_of
    )


def read_alpaca_details(asset_uids: Sequence[str]) -> dict[str, tuple[str, bool]]:
    from alpaca_connectors.assets.alpaca_asset_details import AlpacaAssetDetailsTable
    from alpaca_connectors.runtime import start_markets_engine

    return _shared_allocation.read_details(
        asset_uids,
        AssetDetailsTable=AlpacaAssetDetailsTable,
        start_markets_engine=start_markets_engine,
    )


def read_asset_terms(
    asset_identifiers: Sequence[str], *, price_reader: PriceReader
) -> dict[str, AssetTerms]:
    """Uid, latest trade and ``fractionable`` flag of each registered Alpaca asset.

    Two reads: this application's Alpaca details by canonical identifier (the identifier is
    ``ALPACA::<alpaca_asset_id>``, so no Markets read is needed), and one latest-trade request for
    their symbols. An asset the details table does not have is absent from the answer.
    """
    from alpaca_connectors.assets.resolution import alpaca_details_by_identifier

    details = alpaca_details_by_identifier(asset_identifiers)
    prices = price_reader(sorted({str(row["symbol"]) for row in details.values()}))
    return {
        identifier: AssetTerms(
            asset_uid=row["asset_uid"],
            price=_number(prices.get(str(row["symbol"]))),
            fractionable=bool(row["fractionable"]),
        )
        for identifier, row in details.items()
    }


"""``size_account_target``'s ``target`` when the caller has not read it."""


def size_account_target(
    account_uid: Any,
    *,
    valuation_time: dt.datetime,
    equity: float | None,
    price_reader: PriceReader,
    target: Any = UNREAD,
) -> SizedAccountTarget | None:
    from alpaca_connectors.markets_api import account_target_positions
    from alpaca_connectors.portfolios.rebalance_schedule import pending_first_rebalance

    return _shared_allocation.size_account_target(
        account_uid,
        valuation_time=valuation_time,
        equity=equity,
        price_reader=price_reader,
        target=target,
        ports=_shared_allocation.SizeAccountTargetPorts(
            account_target_positions=account_target_positions,
            pending_first_rebalance=pending_first_rebalance,
            PortfolioRebalancePending=PortfolioRebalancePending,
            provider_read_asset_terms=read_asset_terms,
            size_targets=size_targets,
            provider_account_exposures=account_exposures,
            provider_markets_refusal=markets_refusal,
            provider_read_portfolio_weights=read_portfolio_weights,
            convert_units=None,
        ),
    )


def allocate_sized_target(account_uid: Any, sized: SizedAccountTarget) -> FundAllocationResult:
    from alpaca_connectors.markets_api import allocate_account_virtual_funds

    return _shared_allocation.allocate_sized_target(
        account_uid,
        sized,
        allocate_account_virtual_funds=allocate_account_virtual_funds,
        provider_markets_refusal=markets_refusal,
    )


def account_price_reader(credentials: Any) -> PriceReader:
    """Latest trades read with keys the caller already opened."""
    from alpaca_connectors.execution.services import alpaca_latest_trade_prices

    return alpaca_latest_trade_prices(credentials)


def registered_account_price_reader(account_uid: Any) -> PriceReader:
    """Latest trades read with the account's stored keys, resolved on the first read."""

    def read(symbols: Sequence[str]) -> Mapping[str, float]:
        from alpaca_connectors.account.credentials import resolve_registered_alpaca_credentials
        from alpaca_connectors.account.services import get_account_registration
        from alpaca_connectors.execution.services import alpaca_latest_trade_prices

        registration = get_account_registration(account_uid)
        if registration is None:
            raise LookupError("The Alpaca account registration does not exist.")
        credentials = resolve_registered_alpaca_credentials(registration)
        return alpaca_latest_trade_prices(credentials)(symbols)

    return read


def size_and_allocate(
    account_uid: Any,
    *,
    valuation_time: dt.datetime,
    equity: float | None,
    price_reader: PriceReader | None = None,
    target: Any = UNREAD,
) -> FundAllocationResult:
    return _shared_allocation.size_and_allocate(
        account_uid,
        valuation_time=valuation_time,
        equity=equity,
        price_reader=price_reader,
        target=target,
        provider_registered_account_price_reader=registered_account_price_reader,
        provider_allocate_sized_target=allocate_sized_target,
        provider_size_account_target=size_account_target,
    )


__all__ = [
    "MARKETS_REFUSALS",
    "UNREAD",
    "RETRYABLE_REFUSALS",
    "FundAllocationResult",
    "SizedAccountTarget",
    "account_exposures",
    "account_price_reader",
    "allocate_sized_target",
    "markets_refusal",
    "read_alpaca_details",
    "read_asset_terms",
    "read_portfolio_weights",
    "registered_account_price_reader",
    "size_account_target",
    "size_and_allocate",
]
