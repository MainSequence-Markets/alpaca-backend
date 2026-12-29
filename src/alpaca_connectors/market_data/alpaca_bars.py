from __future__ import annotations

import datetime as dt
import uuid
from typing import Literal

import pandas as pd
from ms_markets_connectors.services import ingestion
from msm.time_index.assets import (
    ASSET_IDENTIFIER_DIMENSION,
    AssetIndexedUpdater,
    AssetIndexedUpdaterConfiguration,
)
from pydantic import Field, field_validator, model_validator

from alpaca_connectors.assets.resolution import ticker_and_optional_figi_by_unique_identifiers

from .alpaca_bars_support import (
    DEFAULT_BAR_SYMBOL_BATCH_SIZE,
    AssetTickerFigi,
    current_period_start,
    fetch_stock_bars_frame,
    normalize_adjustment,
    normalize_feed,
    normalize_frequency_id,
    normalize_stock_bars_frame,
    resolve_asset_bindings_from_category_assets,
)
from .storage import AlpacaStockBars1dSipAllStorage, storage_for

UTC = dt.timezone.utc


class AlpacaStockBarsConfig(AssetIndexedUpdaterConfiguration):
    """Updater-scope configuration for Alpaca OHLCV stock bars.

    Storage-first: the published column schema, table identifier, and ``asset_identifier``
    foreign key live on the storage class (``alpaca_connectors.market_data.storage``), NOT here. This
    config carries only the fields that select the table meaning and the source identity. For an
    explicit-asset source, the inherited ``asset_list`` is hashed. For account holdings, the
    Account UID is hashed while the newest eligible snapshot is resolved dynamically. A
    ``portfolios`` bars configuration runs as its account's ``AccountStockBars`` (ADR 0033), not
    with this config. Storage identity lives on the selected storage class.
    """

    frequency_id: str = Field(
        ...,
        description="Alpaca stock bar frequency identifier such as 1m, 5m, 1h, or 1d.",
    )
    feed: str = Field(
        ...,
        description="Alpaca market data feed, for example iex or sip.",
    )
    adjustment: str = Field(
        ...,
        description="Alpaca adjustment mode, for example raw, split, dividend, or all.",
    )
    asset_source: Literal["assets", "account_holdings"] = Field(
        ...,
        description="Asset resolution strategy for this updater identity.",
    )
    # Retired with the category source (ADR 0027) and always null. Every declared field enters
    # the update hash, so removing it would give every bars configuration a new updater identity.
    asset_category_unique_identifier: None = Field(
        default=None,
        description="Retired; always null.",
    )
    account_uid: uuid.UUID | None = Field(
        default=None,
        description="Account UID used only as the dynamic account_holdings source identity.",
    )

    @field_validator("frequency_id")
    @classmethod
    def _normalize_frequency_id(cls, value: str) -> str:
        return normalize_frequency_id(value)

    @field_validator("feed")
    @classmethod
    def _normalize_feed(cls, value: str) -> str:
        return normalize_feed(value)

    @field_validator("adjustment")
    @classmethod
    def _normalize_adjustment(cls, value: str) -> str:
        return normalize_adjustment(value)

    @model_validator(mode="after")
    def _validate_asset_source(self) -> "AlpacaStockBarsConfig":
        if self.asset_source == "assets":
            if not self.asset_list:
                raise ValueError("assets source requires a non-empty asset_list.")
            if self.account_uid:
                raise ValueError("assets source forbids account_uid.")
        elif not self.account_uid or self.asset_list:
            raise ValueError("account_holdings source requires account_uid and forbids asset_list.")
        return self


class AlpacaStockBarsFetch:
    """The Alpaca OHLCV fetch shared by the bars updaters.

    A mixin with no constructor, so each updater's own ``__init__`` is the whole of what MetaTables
    saves and hashes for it. The updater sets ``_historical_client`` and ``_trading_client`` before
    ``update()`` and answers ``get_asset_list()``; ``config`` carries ``frequency_id``, ``feed`` and
    ``adjustment``.
    """

    # Same value the base already defines; kept explicit so the 2018 first-run floor is obvious.
    OFFSET_START = dt.datetime(2018, 1, 1, tzinfo=UTC)

    _asset_bindings = None
    _historical_client = None
    _trading_client = None

    @classmethod
    def _required_output_table(cls):
        """Default output table for class-level identifier/description derivation.

        Instances bind the per-``(frequency_id, feed, adjustment)`` output table resolved in
        ``__init__``; this default only seeds ``_default_identifier()`` at the class level.
        """
        return AlpacaStockBars1dSipAllStorage

    @property
    def frequency_id(self) -> str:
        return self.config.frequency_id

    @property
    def feed(self) -> str:
        return self.config.feed

    @property
    def adjustment(self) -> str:
        return self.config.adjustment

    @property
    def bars_profile(self) -> tuple[str, str, str]:
        return (self.frequency_id, self.feed, self.adjustment)

    def dependencies(self) -> dict:
        """No upstream updaters.

        An ``account_holdings`` source reads the account's newest holdings snapshot through the
        Markets API when the update runs (``resolve_recent_account_holdings_assets``); the
        Markets holdings table is not attached in this process (ms-markets ADR 0047), so it is
        not declared as an upstream table.
        """
        return {}

    def _resolve_asset_bindings(self):
        if self._asset_bindings is not None:
            return self._asset_bindings

        unique_identifiers = [
            self._asset_unique_identifier(item) for item in (self.get_asset_list() or [])
        ]
        self._asset_bindings = ingestion.read_bindings(
            unique_identifiers,
            lookup=ticker_and_optional_figi_by_unique_identifiers,
            record=AssetTickerFigi,
            resolve=resolve_asset_bindings_from_category_assets,
            client=self._trading_client,
        )
        return self._asset_bindings

    def _get_historical_client(self):
        if self._historical_client is None:
            raise RuntimeError(
                f"{type(self).__name__} requires an account-resolved historical_client."
            )
        return self._historical_client

    def update(self) -> pd.DataFrame:
        return ingestion.ingest(
            self,
            cutoff=current_period_start,
            symbol=lambda binding: binding.alpaca_symbol,
            fetch=fetch_stock_bars_frame,
            normalize=normalize_stock_bars_frame,
            batch_size=DEFAULT_BAR_SYMBOL_BATCH_SIZE,
        )

    _range_start = staticmethod(ingestion.range_start)


class AlpacaStockBarsNode(AlpacaStockBarsFetch, AssetIndexedUpdater):
    """Asset-indexed Alpaca OHLCV bars producer of an ``assets`` or ``account_holdings`` source.

    Subclasses ``AssetIndexedUpdater`` (not ``AssetTimestampedUpdater``) because it *fetches*
    from Alpaca during ``update()`` rather than receiving pre-built frames. The base supplies the
    asset scoping and per-asset incremental ``update_statistics`` that the old node hand-rolled.
    """

    def __init__(
        self,
        config: AlpacaStockBarsConfig,
        *,
        historical_client=None,
        trading_client=None,
        resolved_asset_identifiers: list[str] | None = None,
        **kwargs,
    ):
        self._asset_bindings = None
        self._historical_client = historical_client
        self._trading_client = trading_client
        self._resolved_asset_identifiers = resolved_asset_identifiers
        output_table = storage_for(config.frequency_id, config.feed, config.adjustment)
        super().__init__(config=config, output_table=output_table, **kwargs)

    def get_asset_list(self) -> list[str]:
        """Resolve the updater's assets to a list of asset unique identifiers (strings)."""
        config = self.config
        if self._resolved_asset_identifiers is not None:
            return self.validate_asset_list(self._resolved_asset_identifiers)
        if config.asset_source == "assets":
            return self.validate_asset_list(list(config.asset_list or []))
        from alpaca_connectors.holdings import resolve_recent_account_holdings_assets

        resolved = resolve_recent_account_holdings_assets(config.account_uid)
        return self.validate_asset_list(resolved.asset_identifiers)


__all__ = [
    "ASSET_IDENTIFIER_DIMENSION",
    "AlpacaStockBarsConfig",
    "AlpacaStockBarsFetch",
    "AlpacaStockBarsNode",
]
