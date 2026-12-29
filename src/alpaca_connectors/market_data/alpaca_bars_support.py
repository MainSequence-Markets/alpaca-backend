"""Alpaca bar request, normalization, and asset-binding helpers."""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd
from alpaca.data.enums import Adjustment, DataFeed
from alpaca.data.historical.stock import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest
from alpaca.data.timeframe import TimeFrame, TimeFrameUnit
from ms_markets_connectors.services import ingestion
from ms_markets_connectors.services.ingestion import (
    group_bindings_by_last_update as group_bindings_by_last_update,
)

from alpaca_connectors.assets.alpaca_us_equities import fetch_alpaca_us_equities
from alpaca_connectors.provider_identity import VENUE

UTC = dt.timezone.utc
NEW_YORK = ZoneInfo("America/New_York")
SUPPORTED_ALPACA_BAR_FREQUENCIES = (
    "1m",
    "5m",
    "15m",
    "30m",
    "1h",
    "1d",
)
SUPPORTED_ALPACA_DATA_FEEDS = tuple(feed.value for feed in DataFeed)
SUPPORTED_ALPACA_ADJUSTMENTS = tuple(adjustment.value for adjustment in Adjustment)
DEFAULT_BAR_SYMBOL_BATCH_SIZE = 200
ALPACA_ASSET_IDENTIFIER_PREFIX = "ALPACA::"


@dataclass(frozen=True)
class AssetTickerFigi:
    """Lightweight asset-resolution record fed to the symbol binder.

    Replaces the old SDK ``Asset`` object. The ticker comes from required
    ``AlpacaAssetDetails``; FIGI is optional reference metadata only. The canonical
    ``unique_identifier`` is the Alpaca-UUID-backed identity used in storage.
    """

    unique_identifier: str
    ticker: str | None = None
    figi: str | None = None


@dataclass(frozen=True)
class AlpacaBarAssetBinding:
    asset: Any
    unique_identifier: str
    alpaca_symbol: str


def _build_symbol_alias_candidates(symbol: str) -> list[str]:
    normalized_symbol = symbol.strip().upper()
    if not normalized_symbol:
        return []

    candidates = [normalized_symbol]
    alias_candidates = [
        normalized_symbol.replace("/", ".").replace("-", "."),
        normalized_symbol.replace(".", "/").replace("-", "/"),
        normalized_symbol.replace(".", "-").replace("/", "-"),
    ]
    if (
        all(separator not in normalized_symbol for separator in (".", "/", "-"))
        and len(normalized_symbol) >= 3
    ):
        base_symbol = normalized_symbol[:-1]
        share_class_suffix = normalized_symbol[-1]
        alias_candidates.extend(
            [
                f"{base_symbol}.{share_class_suffix}",
                f"{base_symbol}/{share_class_suffix}",
                f"{base_symbol}-{share_class_suffix}",
            ]
        )

    for candidate in alias_candidates:
        if candidate and candidate not in candidates:
            candidates.append(candidate)
    return candidates


def normalize_frequency_id(frequency_id: str) -> str:
    return ingestion.normalize_frequency_id(
        frequency_id, venue=VENUE, supported=SUPPORTED_ALPACA_BAR_FREQUENCIES
    )


def frequency_id_to_timeframe(frequency_id: str) -> TimeFrame:
    normalized_frequency = normalize_frequency_id(frequency_id)
    mapping = {
        "1m": TimeFrame.Minute,
        "5m": TimeFrame(5, TimeFrameUnit.Minute),
        "15m": TimeFrame(15, TimeFrameUnit.Minute),
        "30m": TimeFrame(30, TimeFrameUnit.Minute),
        "1h": TimeFrame.Hour,
        "1d": TimeFrame.Day,
    }
    return mapping[normalized_frequency]


def frequency_id_to_timedelta(frequency_id: str) -> dt.timedelta:
    normalized_frequency = normalize_frequency_id(frequency_id)
    mapping = {
        "1m": dt.timedelta(minutes=1),
        "5m": dt.timedelta(minutes=5),
        "15m": dt.timedelta(minutes=15),
        "30m": dt.timedelta(minutes=30),
        "1h": dt.timedelta(hours=1),
        "1d": dt.timedelta(days=1),
    }
    return mapping[normalized_frequency]


def normalize_feed(feed: str) -> str:
    normalized_feed = feed.strip().lower()
    if normalized_feed not in SUPPORTED_ALPACA_DATA_FEEDS:
        raise ValueError(
            f"Unsupported Alpaca data feed {feed!r}. Supported values: "
            f"{', '.join(SUPPORTED_ALPACA_DATA_FEEDS)}."
        )
    return normalized_feed


def normalize_adjustment(adjustment: str) -> str:
    normalized_adjustment = adjustment.strip().lower()
    if normalized_adjustment not in SUPPORTED_ALPACA_ADJUSTMENTS:
        raise ValueError(
            f"Unsupported Alpaca adjustment {adjustment!r}. Supported values: "
            f"{', '.join(SUPPORTED_ALPACA_ADJUSTMENTS)}."
        )
    return normalized_adjustment


def current_period_start(now_utc: dt.datetime, frequency_id: str) -> dt.datetime:
    return ingestion.current_period_start(now_utc, normalize_frequency_id(frequency_id))


def build_alpaca_symbol_lookup(*, trading_client=None) -> dict[str, str]:
    lookup: dict[str, str] = {}
    for alpaca_asset in fetch_alpaca_us_equities(
        trading_client=trading_client,
    ):
        for candidate in _build_symbol_alias_candidates(alpaca_asset.symbol):
            lookup[candidate] = alpaca_asset.symbol
    return lookup


def _is_canonical_alpaca_asset_identifier(unique_identifier: str) -> bool:
    if not unique_identifier.startswith(ALPACA_ASSET_IDENTIFIER_PREFIX):
        return False
    provider_uid = unique_identifier.removeprefix(ALPACA_ASSET_IDENTIFIER_PREFIX)
    try:
        uuid.UUID(provider_uid)
    except ValueError:
        return False
    return True


def resolve_asset_bindings_from_category_assets(
    *,
    assets: Sequence[Any],
    trading_client=None,
) -> list[AlpacaBarAssetBinding]:
    # A canonical Alpaca asset's stored symbol is the one Alpaca's catalog gave at registration,
    # so it is used as is. Alpaca's whole asset list is read only when some asset is not a
    # canonical Alpaca one and its ticker must be matched against it.
    symbol_lookup: dict[str, str] | None = None
    bindings: list[AlpacaBarAssetBinding] = []
    unresolved_assets: list[Any] = []

    for asset in assets:
        ticker = getattr(asset, "ticker", None)
        if not ticker:
            unresolved_assets.append(asset)
            continue

        # The required AlpacaAssetDetails row is the durable provider identity mapping; FIGI is
        # never an identity fallback.
        resolved_symbol = None
        if _is_canonical_alpaca_asset_identifier(str(asset.unique_identifier)):
            resolved_symbol = str(ticker).strip().upper()
        else:
            if symbol_lookup is None:
                symbol_lookup = build_alpaca_symbol_lookup(trading_client=trading_client)
            for candidate in _build_symbol_alias_candidates(str(ticker)):
                resolved_symbol = symbol_lookup.get(candidate)
                if resolved_symbol is not None:
                    break

        if resolved_symbol is None:
            unresolved_assets.append(asset)
            continue

        bindings.append(
            AlpacaBarAssetBinding(
                asset=asset,
                unique_identifier=asset.unique_identifier,
                alpaca_symbol=resolved_symbol,
            )
        )

    if unresolved_assets:
        raise ValueError(
            "These category assets could not be resolved to Alpaca symbols: "
            f"{sorted(asset.unique_identifier for asset in unresolved_assets)!r}"
        )

    return bindings


def build_stock_bars_request(
    *,
    symbols: Sequence[str],
    frequency_id: str,
    start: dt.datetime,
    end: dt.datetime,
    feed: str,
    adjustment: str,
) -> StockBarsRequest:
    return StockBarsRequest(
        symbol_or_symbols=list(symbols),
        timeframe=frequency_id_to_timeframe(frequency_id),
        start=start,
        end=end,
        feed=DataFeed(normalize_feed(feed)),
        adjustment=Adjustment(normalize_adjustment(adjustment)),
    )


def fetch_stock_bars_frame(
    *,
    client: StockHistoricalDataClient,
    symbol_batch: Sequence[str],
    frequency_id: str,
    start: dt.datetime,
    end: dt.datetime,
    feed: str,
    adjustment: str,
) -> pd.DataFrame:
    if not symbol_batch:
        return pd.DataFrame()
    request = build_stock_bars_request(
        symbols=symbol_batch,
        frequency_id=frequency_id,
        start=start,
        end=end,
        feed=feed,
        adjustment=adjustment,
    )
    bar_set = client.get_stock_bars(request)
    return bar_set.df.copy()


# The stored ms-markets calendar a US equity is linked to (ADR 0026), built from this
# pandas-market-calendars calendar. Daily stock bars are stamped with its sessions.
STOCK_SESSION_CALENDAR = "NYSE"


def stock_sessions(first: dt.date, last: dt.date) -> dict[dt.date, tuple[dt.datetime, dt.datetime]]:
    """The ``(open, close)`` in UTC of each NYSE session from ``first`` to ``last``.

    A daily bar is stamped at its session's close, its time of observation, as ms-markets puts
    daily bars on the session closes of the asset's stored calendar: 16:00 New York, or 13:00 on
    an early-close day. A bar stamped 16:00 on an early-close day falls between two sessions, and
    interpolation replaces it with the previous close.
    """
    import pandas_market_calendars as market_calendars

    schedule = market_calendars.get_calendar(STOCK_SESSION_CALENDAR).schedule(
        start_date=first, end_date=last
    )
    return {
        session.date(): (
            row["market_open"].to_pydatetime().astimezone(UTC),
            row["market_close"].to_pydatetime().astimezone(UTC),
        )
        for session, row in schedule.iterrows()
    }


def normalize_stock_bars_frame(
    *,
    frame: pd.DataFrame,
    frequency_id: str,
    asset_identifier_by_symbol: dict[str, str],
    last_update_by_asset_identifier: dict[str, dt.datetime],
    period_cutoff: dt.datetime,
) -> pd.DataFrame:
    if frame.empty:
        return pd.DataFrame()

    normalized = frame.reset_index().rename(columns={"timestamp": "bar_start_time"})
    normalized["symbol"] = normalized["symbol"].astype(str).str.upper()
    normalized["bar_start_time"] = pd.to_datetime(normalized["bar_start_time"], utc=True).astype(
        "datetime64[ns, UTC]"
    )
    if normalize_frequency_id(frequency_id) == "1d":
        session_date = normalized["bar_start_time"].dt.tz_convert(NEW_YORK).dt.date
        sessions = stock_sessions(min(session_date), max(session_date))
        session_open = [
            sessions[current_date][0]
            if current_date in sessions
            else dt.datetime.combine(
                current_date,
                dt.time(hour=9, minute=30),
                tzinfo=NEW_YORK,
            ).astimezone(UTC)
            for current_date in session_date
        ]
        session_close = [
            sessions[current_date][1]
            if current_date in sessions
            else dt.datetime.combine(
                current_date,
                dt.time(hour=16, minute=0),
                tzinfo=NEW_YORK,
            ).astimezone(UTC)
            for current_date in session_date
        ]
        normalized["open_time"] = pd.to_datetime(session_open, utc=True).astype(
            "datetime64[ns, UTC]"
        )
        normalized["time_index"] = pd.to_datetime(session_close, utc=True).astype(
            "datetime64[ns, UTC]"
        )
    else:
        bar_interval = frequency_id_to_timedelta(frequency_id)
        normalized["open_time"] = normalized["bar_start_time"]
        normalized["time_index"] = (
            normalized["bar_start_time"] + pd.Timedelta(bar_interval)
        ).astype("datetime64[ns, UTC]")
    normalized["asset_identifier"] = normalized["symbol"].map(asset_identifier_by_symbol)
    normalized = normalized[normalized["asset_identifier"].notna()].copy()
    normalized = normalized[normalized["bar_start_time"] < period_cutoff].copy()
    if normalized.empty:
        return pd.DataFrame()

    normalized["last_update"] = normalized["asset_identifier"].map(last_update_by_asset_identifier)
    normalized = normalized[normalized["time_index"] > normalized["last_update"]].copy()
    if normalized.empty:
        return pd.DataFrame()

    for column_name in ("open", "high", "low", "close", "volume", "trade_count", "vwap"):
        if column_name not in normalized.columns:
            normalized[column_name] = pd.NA

    normalized = normalized[
        [
            "time_index",
            "asset_identifier",
            "open_time",
            "open",
            "high",
            "low",
            "close",
            "volume",
            "trade_count",
            "vwap",
        ]
    ].copy()
    for column_name in ("open", "high", "low", "close", "volume", "trade_count", "vwap"):
        normalized[column_name] = pd.to_numeric(normalized[column_name], errors="coerce")

    normalized = normalized.drop_duplicates(
        subset=["time_index", "asset_identifier"],
        keep="last",
    )
    normalized = normalized.sort_values(["time_index", "asset_identifier"])
    normalized = normalized.set_index(["time_index", "asset_identifier"])
    normalized.index = normalized.index.set_names(["time_index", "asset_identifier"])
    normalized.index = pd.MultiIndex.from_arrays(
        [
            normalized.index.get_level_values("time_index").astype("datetime64[ns, UTC]"),
            normalized.index.get_level_values("asset_identifier"),
        ],
        names=["time_index", "asset_identifier"],
    )
    return normalized


__all__ = [
    "AlpacaBarAssetBinding",
    "AssetTickerFigi",
    "DEFAULT_BAR_SYMBOL_BATCH_SIZE",
    "SUPPORTED_ALPACA_ADJUSTMENTS",
    "SUPPORTED_ALPACA_BAR_FREQUENCIES",
    "SUPPORTED_ALPACA_DATA_FEEDS",
    "current_period_start",
    "fetch_stock_bars_frame",
    "frequency_id_to_timedelta",
    "group_bindings_by_last_update",
    "normalize_adjustment",
    "normalize_feed",
    "normalize_frequency_id",
    "normalize_stock_bars_frame",
    "resolve_asset_bindings_from_category_assets",
]
