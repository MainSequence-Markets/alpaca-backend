"""Canonical Alpaca account-holdings capture and query services.

Holdings are Markets data this application publishes into and reads back through the Markets API
(ms-markets ADR 0047): ``registerAccount`` writes the account, new assets and nonempty positions.
A verified zero balance with no positions creates an empty ``AccountHoldingsSet``.
Reads select the holdings sets first, then fetch their positions in batches.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Mapping
from typing import Any

from ms_markets_connectors.services import account_holdings as _shared_holdings
from ms_markets_connectors.services.account_holdings import (
    AccountHoldingsAssetScope,
    AccountHoldingsCaptureResult,
    AccountHoldingsRegistryError,
    AccountRegistrationConflictError,
    AccountRegistrationHoldings,
)
from ms_markets_connectors.services.holdings import publish_flat

from alpaca_connectors.holdings.account import (
    DEFAULT_CASH_ASSET_IDENTIFIER,
    build_account_holdings_rows,
)
from alpaca_connectors.provider_identity import VENUE


def resolve_account_registration_holdings(
    *,
    trading_client: Any,
    positions: list[Any],
    cash: Any,
    cash_asset_identifier: str = DEFAULT_CASH_ASSET_IDENTIFIER,
) -> AccountRegistrationHoldings:
    from alpaca_connectors.account.services import resolve_held_assets
    from alpaca_connectors.assets.alpaca_asset_details import build_alpaca_unique_identifier

    return _shared_holdings.resolve_account_registration_holdings(
        trading_client=trading_client,
        positions=positions,
        cash=cash,
        cash_asset_identifier=cash_asset_identifier,
        resolve_held_assets=resolve_held_assets,
        build_unique_identifier=build_alpaca_unique_identifier,
        build_account_holdings_rows=build_account_holdings_rows,
        venue=VENUE,
    )


def register_account_holdings(
    *,
    account: Mapping[str, Any],
    holdings: AccountRegistrationHoldings,
    holdings_date: dt.datetime,
) -> Any:
    from alpaca_connectors.assets.alpaca_us_equities import (
        account_registration_asset,
        ensure_trading_calendars,
        write_alpaca_asset_details,
    )
    from alpaca_connectors.markets_api import register_account

    return _shared_holdings.register_account_holdings(
        account=account,
        holdings=holdings,
        holdings_date=holdings_date,
        account_registration_asset=account_registration_asset,
        ensure_trading_calendars=ensure_trading_calendars,
        write_asset_details=write_alpaca_asset_details,
        register_account=register_account,
        overwrite=False,
    )


def held_asset_identifiers_from_snapshot_rows(rows: list[dict[str, Any]]) -> list[str]:
    return _shared_holdings.held_asset_identifiers_from_snapshot_rows(
        rows, cash_identifier=DEFAULT_CASH_ASSET_IDENTIFIER
    )


# Snapshots one ``AccountHoldingsSnapshots.get_many`` call reads when a listing spans many sets.


def _holdings_sets(
    account_uid: uuid.UUID | str,
    *,
    as_of: dt.datetime | None = None,
    since: dt.datetime | None = None,
    limit: int | None = None,
) -> list[Any]:
    return _shared_holdings._holdings_sets(account_uid, as_of=as_of, since=since, limit=limit)


def _rows_of_sets(account_uid: uuid.UUID | str, holdings_sets: list[Any]) -> list[dict[str, Any]]:
    return _shared_holdings._rows_of_sets(account_uid, holdings_sets)


def resolve_recent_account_holdings_assets(
    account_uid: uuid.UUID | str,
    *,
    as_of: dt.datetime | None = None,
    max_age: dt.timedelta = dt.timedelta(days=30),
) -> AccountHoldingsAssetScope:
    from alpaca_connectors.assets.resolution import assets_by_unique_identifiers
    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    return _shared_holdings.resolve_recent_account_holdings_assets(
        account_uid,
        as_of=as_of,
        max_age=max_age,
        account_runtime_models=account_runtime_models,
        start_markets_engine=start_markets_engine,
        assets_by_unique_identifiers=assets_by_unique_identifiers,
        holdings_sets=_holdings_sets,
        rows_of_sets=_rows_of_sets,
        provider_held_asset_identifiers_from_snapshot_rows=held_asset_identifiers_from_snapshot_rows,
    )


def plan_alpaca_account_holdings(
    account_uid: uuid.UUID | str,
    *,
    client: Any | None = None,
    registration: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    from alpaca_connectors.account.services import (
        build_registered_account_client,
        cash_asset_exists,
        get_account_registration,
        read_alpaca_account,
        resolve_held_assets,
    )
    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    return _shared_holdings.plan_account_holdings(
        account_uid,
        client=client,
        registration=registration,
        build_registered_account_client=build_registered_account_client,
        cash_asset_exists=cash_asset_exists,
        get_account_registration=get_account_registration,
        read_account=read_alpaca_account,
        resolve_held_assets=resolve_held_assets,
        account_runtime_models=account_runtime_models,
        start_markets_engine=start_markets_engine,
        configured_cash_identifier=DEFAULT_CASH_ASSET_IDENTIFIER,
        build_account_holdings_rows=build_account_holdings_rows,
        venue=VENUE,
    )


def capture_alpaca_account_holdings(
    account_uid: uuid.UUID | str,
    *,
    snapshot_time: dt.datetime | None = None,
    client: Any | None = None,
    registration: Mapping[str, Any] | None = None,
) -> AccountHoldingsCaptureResult:
    from alpaca_connectors.account.services import (
        build_registered_account_client,
        get_account_registration,
        read_alpaca_account,
    )
    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    return _shared_holdings.capture_account_holdings(
        account_uid,
        snapshot_time=snapshot_time,
        client=client,
        registration=registration,
        build_registered_account_client=build_registered_account_client,
        get_account_registration=get_account_registration,
        read_account=read_alpaca_account,
        account_runtime_models=account_runtime_models,
        start_markets_engine=start_markets_engine,
        provider_resolve_account_registration_holdings=resolve_account_registration_holdings,
        provider_register_account_holdings=register_account_holdings,
        publish_flat=publish_flat,
        venue=VENUE,
    )


def list_account_holdings(
    account_uid: uuid.UUID | str,
    *,
    limit: int = 25,
    offset: int = 0,
    as_of: dt.datetime | None = None,
    holdings_set_uid: uuid.UUID | str | None = None,
    latest_only: bool = False,
    asset_identifiers: list[str] | None = None,
    ordering: str = "-time_index",
) -> tuple[list[dict[str, Any]], int]:
    from alpaca_connectors.assets.resolution import assets_by_unique_identifiers
    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    return _shared_holdings.list_account_holdings(
        account_uid,
        limit=limit,
        offset=offset,
        as_of=as_of,
        holdings_set_uid=holdings_set_uid,
        latest_only=latest_only,
        asset_identifiers=asset_identifiers,
        ordering=ordering,
        account_runtime_models=account_runtime_models,
        start_markets_engine=start_markets_engine,
        assets_by_unique_identifiers=assets_by_unique_identifiers,
        holdings_sets=_holdings_sets,
        rows_of_sets=_rows_of_sets,
    )


def get_account_holdings_snapshot(
    account_uid: uuid.UUID | str,
    holdings_set_uid: uuid.UUID | str,
) -> dict[str, Any] | None:
    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    return _shared_holdings.get_account_holdings_snapshot(
        account_uid,
        holdings_set_uid,
        account_runtime_models=account_runtime_models,
        start_markets_engine=start_markets_engine,
        provider_list_account_holdings=list_account_holdings,
    )


__all__ = [
    "AccountHoldingsAssetScope",
    "AccountHoldingsCaptureResult",
    "AccountHoldingsRegistryError",
    "AccountRegistrationConflictError",
    "AccountRegistrationHoldings",
    "capture_alpaca_account_holdings",
    "get_account_holdings_snapshot",
    "held_asset_identifiers_from_snapshot_rows",
    "list_account_holdings",
    "plan_alpaca_account_holdings",
    "register_account_holdings",
    "resolve_account_registration_holdings",
    "resolve_recent_account_holdings_assets",
]
