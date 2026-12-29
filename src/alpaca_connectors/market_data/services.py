"""Dataset catalog, constrained observation reads, and account-backed price updates."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Sequence
from dataclasses import asdict
from typing import Any

from ms_markets_connectors.services import bar_updates as _shared_bar_updates
from ms_markets_connectors.services.bar_updates import MarketDataDataset, _utc_time
from msm.api.base import operation_result_rows

from alpaca_connectors.account.credentials import (
    build_alpaca_historical_data_client,
    build_alpaca_trading_client,
    resolve_registered_alpaca_credentials,
)
from alpaca_connectors.market_data.storage import ALPACA_STOCK_BARS_STORAGE_BY_TRIPLE
from alpaca_connectors.provider_identity import VENUE


def _dataset_coverage(storage: type) -> tuple[int, dt.datetime | None, dt.datetime | None]:
    from alpaca_connectors.runtime import start_markets_engine

    return _shared_bar_updates._dataset_coverage(
        storage,
        start_markets_engine=start_markets_engine,
        operation_result_rows=operation_result_rows,
    )


def _physical_dataset_update_statistics(storage: type):
    from alpaca_connectors.runtime import start_markets_engine

    return _shared_bar_updates._physical_dataset_update_statistics(
        storage,
        start_markets_engine=start_markets_engine,
        operation_result_rows=operation_result_rows,
    )


def _dataset_from_storage(triple: tuple[str, str, str], storage: type) -> MarketDataDataset:
    return _shared_bar_updates._dataset_from_storage(
        triple, storage, dataset_coverage=_dataset_coverage
    )


def list_market_data_datasets() -> list[MarketDataDataset]:
    from alpaca_connectors.runtime import start_markets_engine

    return _shared_bar_updates.list_market_data_datasets(
        start_markets_engine=start_markets_engine,
        storage_by_profile=ALPACA_STOCK_BARS_STORAGE_BY_TRIPLE,
        dataset_from_storage=_dataset_from_storage,
        feed=None,
    )


def get_market_data_dataset(dataset_uid: uuid.UUID | str) -> MarketDataDataset | None:
    return _shared_bar_updates.get_market_data_dataset(
        dataset_uid, provider_list_market_data_datasets=list_market_data_datasets
    )


def _storage_for_dataset_uid(dataset_uid: uuid.UUID | str) -> tuple[type, MarketDataDataset]:
    return _shared_bar_updates._storage_for_dataset_uid(
        dataset_uid,
        storage_by_profile=ALPACA_STOCK_BARS_STORAGE_BY_TRIPLE,
        provider_get_market_data_dataset=get_market_data_dataset,
    )


def query_price_observations(
    dataset_uid: uuid.UUID | str,
    *,
    asset_uids: list[str] | None = None,
    asset_identifiers: list[str] | None = None,
    start: dt.datetime | None = None,
    end: dt.datetime | None = None,
    limit: int = 100,
    offset: int = 0,
    ordering: str = "-time_index",
) -> tuple[list[dict[str, Any]], int]:
    from alpaca_connectors.assets.resolution import assets_by_unique_identifiers
    from alpaca_connectors.runtime import start_markets_engine

    return _shared_bar_updates.query_price_observations(
        dataset_uid,
        asset_uids=asset_uids,
        asset_identifiers=asset_identifiers,
        start=start,
        end=end,
        limit=limit,
        offset=offset,
        ordering=ordering,
        start_markets_engine=start_markets_engine,
        assets_by_unique_identifiers=assets_by_unique_identifiers,
        operation_result_rows=operation_result_rows,
        asset_identifiers_from_uids=_asset_identifiers_from_uids,
        storage_for_dataset_uid=_storage_for_dataset_uid,
    )


def _asset_identifiers_from_uids(asset_uids: list[str]) -> list[str]:
    from alpaca_connectors.assets.resolution import assets_by_uids

    return _shared_bar_updates._asset_identifiers_from_uids(
        asset_uids, assets_by_uids=assets_by_uids
    )


def _asset_uids_from_identifiers(asset_identifiers: list[str]) -> list[str]:
    from alpaca_connectors.assets.resolution import assets_by_unique_identifiers

    return _shared_bar_updates._asset_uids_from_identifiers(
        asset_identifiers, assets_by_unique_identifiers=assets_by_unique_identifiers
    )


def last_final_daily_close(now: dt.datetime | None = None) -> dt.datetime:
    """The close of the last NYSE session whose daily bar the bars update may store.

    The update requests only finished periods: a daily bar starts at its session's midnight in
    New York and is kept when that start is before today's 00:00 UTC (``current_period_start``).
    It is stamped at the session's close (``stock_sessions``).
    """
    from alpaca_connectors.market_data.alpaca_bars_support import (
        NEW_YORK,
        current_period_start,
        stock_sessions,
    )

    cutoff = current_period_start(now or dt.datetime.now(dt.UTC), "1d")
    sessions = stock_sessions(cutoff.date() - dt.timedelta(days=14), cutoff.date())
    final = [
        day
        for day in sessions
        if dt.datetime.combine(day, dt.time(0), tzinfo=NEW_YORK).astimezone(dt.UTC) < cutoff
    ]
    return sessions[max(final)][1]


def last_session_close_before(moment: dt.datetime) -> dt.datetime:
    """The close of the last NYSE session that ended before ``moment``, in UTC.

    A daily price is stamped at its session's close (``stock_sessions``), so this is the time of
    the last daily price observed before ``moment``: where a portfolio's ledger opens, so that its
    first rebalance, at ``moment``, finds a price to size its shares with (ms-markets ADR 0058,
    ADR 0065).
    """
    from alpaca_connectors.market_data.alpaca_bars_support import stock_sessions

    moment = _utc_time(moment)
    sessions = stock_sessions(moment.date() - dt.timedelta(days=14), moment.date())
    closes = [close for _open, close in sessions.values() if close < moment]
    if not closes:
        raise ValueError(f"No NYSE session closed in the two weeks before {moment.isoformat()}.")
    return max(closes)


def daily_bars_current_through(
    profile: tuple[str, str, str],
    asset_identifiers: Sequence[str],
    *,
    now: dt.datetime | None = None,
) -> dt.datetime | None:
    from alpaca_connectors.market_data.alpaca_bars_support import normalize_frequency_id
    from alpaca_connectors.market_data.storage import storage_for
    from alpaca_connectors.runtime import start_markets_engine

    return _shared_bar_updates.daily_bars_current_through(
        profile,
        asset_identifiers,
        now=now,
        normalize_frequency_id=normalize_frequency_id,
        storage_for=storage_for,
        start_markets_engine=start_markets_engine,
        provider_last_final_daily_close=last_final_daily_close,
        operation_result_rows=operation_result_rows,
    )


def build_market_data_update(
    *,
    configuration_uid: uuid.UUID | str,
    hash_namespace: str | None = None,
) -> tuple[Any, dict[str, Any]]:
    from alpaca_connectors.account.services import get_account_registration
    from alpaca_connectors.holdings import resolve_recent_account_holdings_assets
    from alpaca_connectors.market_data.account_bars import (
        AccountStockBars,
        AccountStockBarsConfig,
    )
    from alpaca_connectors.market_data.alpaca_bars import (
        AlpacaStockBarsConfig,
        AlpacaStockBarsNode,
    )
    from alpaca_connectors.market_data.configurations import (
        bar_configuration_account_uid,
        get_bar_configuration,
    )
    from alpaca_connectors.market_data.storage import storage_for
    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    return _shared_bar_updates.build_market_data_update(
        configuration_uid=configuration_uid,
        hash_namespace=hash_namespace,
        ports=_shared_bar_updates.BuildMarketDataUpdatePorts(
            get_account_registration=get_account_registration,
            resolve_recent_account_holdings_assets=resolve_recent_account_holdings_assets,
            AccountBars=AccountStockBars,
            AccountBarsConfig=AccountStockBarsConfig,
            BarsConfig=AlpacaStockBarsConfig,
            BarsNode=AlpacaStockBarsNode,
            bar_configuration_account_uid=bar_configuration_account_uid,
            get_bar_configuration=get_bar_configuration,
            storage_for=storage_for,
            account_runtime_models=account_runtime_models,
            start_markets_engine=start_markets_engine,
            asdict=asdict,
            asset_identifiers_from_uids=_asset_identifiers_from_uids,
            asset_uids_from_identifiers=_asset_uids_from_identifiers,
            dataset_from_storage=_dataset_from_storage,
            venue=VENUE,
        ),
    )


def resolve_market_data_update(
    *,
    configuration_uid: uuid.UUID | str,
    hash_namespace: str | None = None,
) -> dict[str, Any]:
    return _shared_bar_updates.resolve_market_data_update(
        configuration_uid=configuration_uid,
        hash_namespace=hash_namespace,
        provider_build_market_data_update=build_market_data_update,
    )


def execute_market_data_update(
    *,
    configuration_uid: uuid.UUID | str,
    hash_namespace: str | None = None,
) -> dict[str, Any]:
    from alpaca_connectors.account.services import get_account_registration
    from alpaca_connectors.market_data.storage import storage_for

    return _shared_bar_updates.execute_market_data_update(
        configuration_uid=configuration_uid,
        hash_namespace=hash_namespace,
        get_account_registration=get_account_registration,
        storage_for=storage_for,
        physical_dataset_update_statistics=_physical_dataset_update_statistics,
        provider_build_market_data_update=build_market_data_update,
        attach_clients=_attach_clients,
        venue=VENUE,
    )


__all__ = [
    "MarketDataDataset",
    "build_market_data_update",
    "daily_bars_current_through",
    "execute_market_data_update",
    "get_market_data_dataset",
    "last_final_daily_close",
    "last_session_close_before",
    "list_market_data_datasets",
    "query_price_observations",
    "resolve_market_data_update",
]


def _attach_clients(node: Any, registration: dict[str, Any]) -> None:
    credentials = resolve_registered_alpaca_credentials(registration)
    node._historical_client = build_alpaca_historical_data_client(credentials=credentials)
    node._trading_client = build_alpaca_trading_client(
        credentials=credentials,
        paper=bool(registration["is_paper"]),
    )
