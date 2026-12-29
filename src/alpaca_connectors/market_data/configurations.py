"""Durable user-maintained Alpaca stock-bar update configurations.

The configuration MetaTable is the application control plane.  It records which registered
Alpaca account supplies credentials, which asset source should be resolved at execution time, and
which already-migrated bar profile receives the observations.  Output MetaTable UIDs are never
stored here: the ``(frequency_id, feed, adjustment)`` triple deterministically selects storage.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Mapping
from typing import Any, ClassVar

from ms_markets_connectors.services import bar_configurations as _shared_bar_configurations
from ms_markets_connectors.services.bar_configurations import _UNSET
from ms_markets_connectors.services.bars import ASSET_SOURCES as ASSET_SOURCES
from ms_markets_connectors.services.bars import AssetSource as AssetSource
from ms_markets_connectors.services.bars import validate_configuration_scope as _scope
from ms_markets_connectors.services.configuration_queries import ConfigurationQuery
from msm.api.base import MarketsMetaTableRow, operation_result_rows
from msm.base import markets_table_args, new_markets_uid
from msm.models import AccountTable
from msm.models.assets.core import AssetTable
from pydantic import ConfigDict, Field
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from alpaca_connectors.base import ProjectBase
from alpaca_connectors.metatables import (
    PROJECT_TABLE_APP,
    AlpacaMarketsMetaTableMixin,
    ProjectStorageNameMixin,
)
from alpaca_connectors.provider_identity import VENUE
from metatables import schema_table_name

# A bars feed's sources; a portfolio's own configuration prices its portfolio (`portfolios`).
# A feed of an account may also be a ``portfolios`` feed, which prices the portfolios not yet
# adopted that name it, as before ADR 0028.
FEED_ASSET_SOURCES: tuple[AssetSource, ...] = ("assets", "account_holdings", "portfolios")
UTC = dt.timezone.utc

# Named by its physical name: the portfolio tables import this module (ADR 0028, decision 4).
PORTFOLIO_CONFIGURATION_TABLE = schema_table_name(PROJECT_TABLE_APP, "portfolio_configuration")


def utc_now() -> dt.datetime:
    return dt.datetime.now(UTC).replace(microsecond=0)


class AlpacaBarsConfigurationTable(
    ProjectStorageNameMixin,
    AlpacaMarketsMetaTableMixin,
    ProjectBase,
):
    """One stock-bar update configuration with exactly one parent (ADR 0028, decision 4).

    A bars feed names its account, whose keys fetch its explicit assets or the account's
    holdings. A portfolio's own configuration names its portfolio configuration, and fetches
    that portfolio's assets with the portfolio's account's keys. Either goes with its parent.
    Every configuration writes the one shared price table of its bar profile, whose rows name no
    account.
    """

    __project_storage_concept__ = "bars_configuration"
    __markets_base_identifier__ = "AlpacaBarsConfiguration"
    __metatable_description__ = (
        "One row per stored stock price-update configuration. Saved settings for downloading "
        "stock prices (OHLCV bars) from Alpaca: either a feed of one registered Alpaca account, "
        "whose keys fetch an explicit list of assets or the account's recent holdings, or one "
        "portfolio's own configuration, which fetches every asset that portfolio's signal has "
        "published with the portfolio's account's keys; and the bar frequency, data feed and "
        "corporate-action adjustment that choose the shared price table; created by the "
        "account's owner through the Alpaca Connectors application."
    )
    __metatable_labels__ = ["equities", "prices", "configuration", "alpaca"]
    __table_args__ = markets_table_args(
        "AlpacaBarsConfiguration",
        CheckConstraint(
            "asset_source IN ('assets', 'account_holdings', 'portfolios')",
            name="ck_alpaca_bars_configuration_asset_source",
        ),
        CheckConstraint(
            "(account_uid IS NULL) <> (portfolio_configuration_uid IS NULL)",
            name="ck_alpaca_bars_configuration_one_parent",
        ),
        Index(None, "name"),
        Index(None, "enabled"),
        Index(None, "account_uid"),
        Index(None, "asset_source"),
        Index(None, "portfolio_configuration_uid", unique=True),
    )

    uid: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=new_markets_uid,
        info={
            "label": "Configuration UID",
            "description": "Public UUID that identifies the configuration and selects it to run.",
        },
    )
    name: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        info={"label": "Name", "description": "Display name of the configuration."},
    )
    description: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        info={
            "label": "Description",
            "description": "Free-text note about the configuration; null when none was given.",
        },
    )
    enabled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        info={
            "label": "Enabled",
            "description": (
                "Whether price updates may run the configuration; a disabled one can still be "
                "reviewed."
            ),
        },
    )
    account_uid: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(AccountTable.__table__.c.uid, ondelete="CASCADE"),
        nullable=True,
        info={
            "label": "Account UID",
            "description": (
                "For a bars feed, the Main Sequence account UID of the registered Alpaca "
                "brokerage account it belongs to, whose API keys authorize the price requests "
                "and, for account_holdings, whose holdings choose the assets; the feed is deleted "
                "with the account. Null for a portfolio's own configuration."
            ),
        },
    )
    portfolio_configuration_uid: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(f"{PORTFOLIO_CONFIGURATION_TABLE}.uid", ondelete="CASCADE"),
        nullable=True,
        info={
            "label": "Portfolio configuration UID",
            "description": (
                "For a portfolio's own configuration, the UID of the portfolio configuration it "
                "belongs to and is deleted with; its runs use that portfolio's account's keys. "
                "Null for a bars feed."
            ),
        },
    )
    asset_source: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        info={
            "label": "Asset source",
            "description": (
                "How the assets to price are chosen: assets for an explicit list, "
                "account_holdings for the account's latest holdings from the past 30 days, or "
                "portfolios for every asset ever published by the signal of the portfolio the "
                "configuration belongs to."
            ),
        },
    )
    frequency_id: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        info={
            "label": "Bar frequency",
            "description": (
                "Bar interval code, such as 1d for daily bars; with the feed and adjustment it "
                "must name an existing price table, currently 1d/sip/all or 1d/iex/raw."
            ),
        },
    )
    feed: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        info={
            "label": "Data feed",
            "description": (
                "Alpaca market-data feed code: sip for the consolidated feed of all US exchanges "
                "or iex for the IEX exchange only."
            ),
        },
    )
    adjustment: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        info={
            "label": "Adjustment",
            "description": (
                "Corporate-action adjustment code: all for prices adjusted for splits, dividends "
                "and other actions, or raw for unadjusted prices."
            ),
        },
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        info={"label": "Created at", "description": "Time, in UTC, the configuration was created."},
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
        info={
            "label": "Updated at",
            "description": "Time, in UTC, the configuration last changed.",
        },
    )
    scheduled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        # Revision 0024 (ADR 0021). The server default stays: a release that predates the column
        # inserts rows without it.
        server_default=true(),
        info={
            "label": "Scheduled",
            "description": (
                "Whether the daily bars update includes this configuration; an unscheduled one "
                "still runs on demand while enabled."
            ),
        },
    )


class AlpacaBarsConfigurationAssetTable(
    ProjectStorageNameMixin,
    AlpacaMarketsMetaTableMixin,
    ProjectBase,
):
    """Explicit Asset membership for configurations whose source is ``assets``."""

    __project_storage_concept__ = "bars_configuration_asset"
    __markets_base_identifier__ = "AlpacaBarsConfigurationAsset"
    __metatable_description__ = (
        "One row per asset per stock price-update configuration. The explicit list of US stocks "
        "and exchange-traded funds priced by each stored Alpaca price-update configuration that "
        "chooses its assets by list, maintained with the configuration by operators of the "
        "Alpaca Connectors application."
    )
    __metatable_labels__ = ["equities", "prices", "configuration", "alpaca"]
    __table_args__ = markets_table_args(
        "AlpacaBarsConfigurationAsset",
        Index(None, "asset_uid"),
    )

    configuration_uid: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(f"{AlpacaBarsConfigurationTable.__table__.fullname}.uid", ondelete="CASCADE"),
        primary_key=True,
        nullable=False,
        info={
            "label": "Configuration UID",
            "description": "UID of the price-update configuration that lists the asset.",
        },
    )
    asset_uid: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(AssetTable.__table__.c.uid, ondelete="RESTRICT"),
        primary_key=True,
        nullable=False,
        info={
            "label": "Asset UID",
            "description": (
                "Main Sequence asset UID of a stock or exchange-traded fund the configuration "
                "prices."
            ),
        },
    )


class AlpacaBarsConfiguration(MarketsMetaTableRow):
    """Typed configuration row enriched with explicit Asset memberships."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    __table__: ClassVar[type[AlpacaBarsConfigurationTable]] = AlpacaBarsConfigurationTable
    __required_tables__: ClassVar[list[type[ProjectBase]]] = [
        AlpacaBarsConfigurationTable,
        AlpacaBarsConfigurationAssetTable,
    ]

    name: str
    description: str | None
    enabled: bool
    account_uid: uuid.UUID | None = None
    portfolio_configuration_uid: uuid.UUID | None = None
    asset_source: AssetSource
    frequency_id: str
    feed: str
    adjustment: str
    created_at: dt.datetime
    updated_at: dt.datetime
    scheduled: bool
    asset_uids: list[uuid.UUID] = Field(default_factory=list)


def validate_configuration_scope(
    *, asset_source: str, asset_uids: list[uuid.UUID | str] | None, portfolio_owned: bool = False
) -> tuple[AssetSource, list[uuid.UUID]]:
    return _scope(
        asset_source=asset_source,
        asset_uids=asset_uids,
        portfolio_owned=portfolio_owned,
        allow_legacy_portfolios=True,
    )


def _validate_references(
    *,
    account_uid: uuid.UUID,
    asset_uids: list[uuid.UUID],
) -> None:
    from alpaca_connectors.account.services import get_account_registration
    from alpaca_connectors.assets.resolution import assets_by_uids

    return _shared_bar_configurations._validate_references(
        account_uid=account_uid,
        asset_uids=asset_uids,
        get_account_registration=get_account_registration,
        assets_by_uids=assets_by_uids,
        venue=VENUE,
    )


def bar_configuration_account_uid(configuration: AlpacaBarsConfiguration) -> uuid.UUID:
    from alpaca_connectors.portfolios.configurations import get_portfolio_configuration

    return _shared_bar_configurations.bar_configuration_account_uid(
        configuration, get_portfolio_configuration=get_portfolio_configuration
    )


def portfolio_bar_configuration(
    portfolio_configuration_uid: uuid.UUID | str,
) -> AlpacaBarsConfiguration | None:
    """The portfolio's own bars configuration (ADR 0028, decision 4)."""
    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    start_markets_engine(models=account_runtime_models())
    rows = AlpacaBarsConfiguration.filter(
        portfolio_configuration_uid=uuid.UUID(str(portfolio_configuration_uid)), limit=1
    )
    return _with_memberships(rows[0]) if rows else None


def portfolio_bar_configurations(
    portfolio_configuration_uids: list[uuid.UUID | str],
) -> dict[str, AlpacaBarsConfiguration]:
    """The own bars configurations of several portfolios, by portfolio configuration UID."""
    from alpaca_connectors.markets_api import read_in_batches
    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    uids = sorted({str(uuid.UUID(str(uid))) for uid in portfolio_configuration_uids})
    if not uids:
        return {}
    start_markets_engine(models=account_runtime_models())
    rows = read_in_batches(
        lambda batch: AlpacaBarsConfiguration.filter(
            portfolio_configuration_uid__in=batch, limit=len(batch)
        ),
        uids,
    )
    return {str(row.portfolio_configuration_uid): row for row in rows}


def bar_configuration_rows_by_uids(
    configuration_uids: list[uuid.UUID | str],
) -> dict[str, AlpacaBarsConfiguration]:
    """Several bars configurations' rows by UID, in one read per ``MARKETS_BATCH_SIZE`` UIDs.

    The rows alone, as ``portfolio_bar_configurations`` answers them: no asset memberships.
    """
    from alpaca_connectors.markets_api import read_in_batches
    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    uids = sorted({str(uuid.UUID(str(uid))) for uid in configuration_uids})
    if not uids:
        return {}
    start_markets_engine(models=account_runtime_models())
    rows = read_in_batches(
        lambda batch: AlpacaBarsConfiguration.filter(uid__in=batch, limit=len(batch)),
        uids,
    )
    return {str(row.uid): row for row in rows}


def bar_configurations_for_account(
    account_uid: uuid.UUID | str,
) -> list[AlpacaBarsConfiguration]:
    """Return the account's bars feeds, which run with its keys and go with it."""
    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    start_markets_engine(models=account_runtime_models())
    return sorted(
        AlpacaBarsConfiguration.filter(account_uid=str(account_uid), limit=10_000),
        key=lambda configuration: (configuration.name, str(configuration.uid)),
    )


def disable_bar_configuration(configuration_uid: uuid.UUID | str) -> AlpacaBarsConfiguration:
    return _shared_bar_configurations.disable_bar_configuration(
        configuration_uid, BarsConfigurationType=AlpacaBarsConfiguration, provider_utc_now=utc_now
    )


def _configuration_asset_uids(configuration_uid: uuid.UUID | str) -> list[uuid.UUID]:
    return _shared_bar_configurations._configuration_asset_uids(
        configuration_uid,
        configuration_asset_uids_by_configuration=_configuration_asset_uids_by_configuration,
    )


def _configuration_asset_uids_by_configuration(
    configuration_uids: list[uuid.UUID | str],
) -> dict[str, list[uuid.UUID]]:
    return _shared_bar_configurations._configuration_asset_uids_by_configuration(
        configuration_uids, BarsConfigurationAssetTableType=AlpacaBarsConfigurationAssetTable
    )


def _with_memberships(
    row: AlpacaBarsConfiguration,
    *,
    asset_uids: list[uuid.UUID] | None = None,
) -> AlpacaBarsConfiguration:
    return _shared_bar_configurations._with_memberships(
        row, asset_uids=asset_uids, configuration_asset_uids=_configuration_asset_uids
    )


def _replace_memberships(
    configuration_uid: uuid.UUID | str,
    asset_uids: list[uuid.UUID],
) -> None:
    return _shared_bar_configurations._replace_memberships(
        configuration_uid,
        asset_uids,
        BarsConfigurationAssetTableType=AlpacaBarsConfigurationAssetTable,
    )


def create_bar_configuration(
    *,
    name: str,
    account_uid: uuid.UUID | str,
    asset_source: str,
    frequency_id: str,
    feed: str,
    adjustment: str,
    asset_uids: list[uuid.UUID | str] | None = None,
    description: str | None = None,
    enabled: bool = True,
    scheduled: bool = True,
    uid: uuid.UUID | str | None = None,
) -> AlpacaBarsConfiguration:
    from alpaca_connectors.market_data.alpaca_bars_support import (
        normalize_adjustment,
        normalize_feed,
        normalize_frequency_id,
    )
    from alpaca_connectors.market_data.storage import storage_for
    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    return _shared_bar_configurations.create_bar_configuration(
        name=name,
        account_uid=account_uid,
        asset_source=asset_source,
        frequency_id=frequency_id,
        feed=feed,
        adjustment=adjustment,
        asset_uids=asset_uids,
        description=description,
        enabled=enabled,
        scheduled=scheduled,
        uid=uid,
        ports=_shared_bar_configurations.CreateBarConfigurationPorts(
            normalize_adjustment=normalize_adjustment,
            normalize_feed=normalize_feed,
            normalize_frequency_id=normalize_frequency_id,
            storage_for=storage_for,
            account_runtime_models=account_runtime_models,
            start_markets_engine=start_markets_engine,
            BarsConfigurationType=AlpacaBarsConfiguration,
            BarsConfigurationAssetTableType=AlpacaBarsConfigurationAssetTable,
            BarsConfigurationTableType=AlpacaBarsConfigurationTable,
            new_markets_uid=new_markets_uid,
            provider_utc_now=utc_now,
            provider_validate_configuration_scope=validate_configuration_scope,
            replace_memberships=_replace_memberships,
            validate_references=_validate_references,
            with_memberships=_with_memberships,
        ),
    )


def portfolio_bar_configuration_values(
    *,
    portfolio_configuration_uid: uuid.UUID | str,
    name: str,
    frequency_id: str,
    feed: str,
    adjustment: str,
    description: str | None = None,
    enabled: bool = True,
    scheduled: bool = True,
) -> dict[str, Any]:
    from alpaca_connectors.market_data.alpaca_bars_support import (
        normalize_adjustment,
        normalize_feed,
        normalize_frequency_id,
    )
    from alpaca_connectors.market_data.storage import storage_for

    return _shared_bar_configurations.portfolio_bar_configuration_values(
        portfolio_configuration_uid=portfolio_configuration_uid,
        name=name,
        frequency_id=frequency_id,
        feed=feed,
        adjustment=adjustment,
        description=description,
        enabled=enabled,
        scheduled=scheduled,
        ports=_shared_bar_configurations.PortfolioBarConfigurationValuesPorts(
            normalize_adjustment=normalize_adjustment,
            normalize_feed=normalize_feed,
            normalize_frequency_id=normalize_frequency_id,
            storage_for=storage_for,
            new_markets_uid=new_markets_uid,
            provider_utc_now=utc_now,
        ),
    )


def stored_portfolio_bar_configuration(values: Mapping[str, Any]) -> AlpacaBarsConfiguration:
    return _shared_bar_configurations.stored_portfolio_bar_configuration(
        values, BarsConfigurationType=AlpacaBarsConfiguration, with_memberships=_with_memberships
    )


def create_portfolio_bar_configuration(
    *,
    portfolio_configuration_uid: uuid.UUID | str,
    name: str,
    frequency_id: str,
    feed: str,
    adjustment: str,
    description: str | None = None,
    enabled: bool = True,
    scheduled: bool = True,
) -> AlpacaBarsConfiguration:
    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    return _shared_bar_configurations.create_portfolio_bar_configuration(
        portfolio_configuration_uid=portfolio_configuration_uid,
        name=name,
        frequency_id=frequency_id,
        feed=feed,
        adjustment=adjustment,
        description=description,
        enabled=enabled,
        scheduled=scheduled,
        ports=_shared_bar_configurations.CreatePortfolioBarConfigurationPorts(
            account_runtime_models=account_runtime_models,
            start_markets_engine=start_markets_engine,
            BarsConfigurationType=AlpacaBarsConfiguration,
            BarsConfigurationAssetTableType=AlpacaBarsConfigurationAssetTable,
            BarsConfigurationTableType=AlpacaBarsConfigurationTable,
            provider_portfolio_bar_configuration_values=portfolio_bar_configuration_values,
            with_memberships=_with_memberships,
        ),
    )


def get_bar_configuration(
    configuration_uid: uuid.UUID | str,
) -> AlpacaBarsConfiguration | None:
    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    start_markets_engine(models=account_runtime_models())
    row = AlpacaBarsConfiguration.get_by_uid(configuration_uid)
    return _with_memberships(row) if row is not None else None


def _bar_query() -> ConfigurationQuery:
    from msm.bootstrap import resolve_runtime

    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    start_markets_engine(models=account_runtime_models())
    table = AlpacaBarsConfigurationTable
    runtime = resolve_runtime(
        models=[table, AlpacaBarsConfigurationAssetTable], row_model_name="AlpacaBarsConfiguration"
    )
    return ConfigurationQuery(
        table=table, model=AlpacaBarsConfiguration, context=runtime.context, scope=()
    )


def list_bar_configurations(
    *,
    limit: int = 25,
    offset: int = 0,
    search: str | None = None,
    enabled: bool | None = None,
    scheduled: bool | None = None,
    asset_source: str | None = None,
    account_uids: list[uuid.UUID | str] | None = None,
    portfolio_owned: bool | None = None,
    ordering: str = "name",
    uids: list[uuid.UUID | str] | None = None,
) -> tuple[list[AlpacaBarsConfiguration], int]:
    """A page of bar configurations and their count; ``uids`` keeps only those (issue #46)."""
    rows, total = _bar_query().bars(
        limit=limit,
        offset=offset,
        search=search,
        enabled=enabled,
        scheduled=scheduled,
        asset_source=asset_source,
        account_uids=account_uids,
        portfolio_owned=portfolio_owned,
        ordering=ordering,
        uids=uids,
    )
    memberships = _configuration_asset_uids_by_configuration([row.uid for row in rows])
    return [
        _with_memberships(row, asset_uids=memberships.get(str(row.uid), [])) for row in rows
    ], total


def scheduled_bar_configuration_uids() -> list[uuid.UUID]:
    """Return the configurations the daily bars dispatcher's scheduled run includes.

    A configuration is updated daily when it is both enabled and scheduled (ADR 0021): an
    unscheduled one still runs on demand, and a disabled one runs neither way. A ``portfolios``
    feed prices the portfolios not yet adopted that name it, as before ADR 0028. Ordered by name,
    then UID.
    """
    return _bar_query().scheduled_bars()


def update_bar_configuration(
    configuration_uid: uuid.UUID | str,
    *,
    name: str | None = None,
    description: str | None | object = _UNSET,
    enabled: bool | None = None,
    scheduled: bool | None = None,
    account_uid: uuid.UUID | str | None = None,
    asset_source: str | None = None,
    asset_uids: list[uuid.UUID | str] | None | object = _UNSET,
    frequency_id: str | None = None,
    feed: str | None = None,
    adjustment: str | None = None,
) -> AlpacaBarsConfiguration:
    from alpaca_connectors.market_data.alpaca_bars_support import (
        normalize_adjustment,
        normalize_feed,
        normalize_frequency_id,
    )
    from alpaca_connectors.market_data.storage import storage_for

    return _shared_bar_configurations.update_bar_configuration(
        configuration_uid,
        name=name,
        description=description,
        enabled=enabled,
        scheduled=scheduled,
        account_uid=account_uid,
        asset_source=asset_source,
        asset_uids=asset_uids,
        frequency_id=frequency_id,
        feed=feed,
        adjustment=adjustment,
        ports=_shared_bar_configurations.UpdateBarConfigurationPorts(
            normalize_adjustment=normalize_adjustment,
            normalize_feed=normalize_feed,
            normalize_frequency_id=normalize_frequency_id,
            storage_for=storage_for,
            BarsConfigurationType=AlpacaBarsConfiguration,
            provider_get_bar_configuration=get_bar_configuration,
            provider_utc_now=utc_now,
            provider_validate_configuration_scope=validate_configuration_scope,
            replace_memberships=_replace_memberships,
            validate_references=_validate_references,
            with_memberships=_with_memberships,
        ),
    )


def delete_bar_configuration(configuration_uid: uuid.UUID | str) -> dict[str, Any]:
    """Delete a bars feed; a portfolio's own configuration goes only with its portfolio."""
    current = get_bar_configuration(configuration_uid)
    if current is None:
        raise LookupError(f"Bar configuration {configuration_uid!s} does not exist.")
    if current.portfolio_configuration_uid is not None:
        raise ValueError(
            "This bars configuration belongs to a portfolio; it is deleted with the portfolio."
        )
    from alpaca_connectors.portfolios.configurations import portfolio_configurations_naming_bars

    if portfolio_configurations_naming_bars(configuration_uid):
        # Their key to it refused this delete before ADR 0028; it prices them.
        raise ValueError(
            "Portfolios not yet adopted name this bars feed, which prices them; it stays while "
            "they do."
        )
    return AlpacaBarsConfiguration.delete(configuration_uid)


def project_configuration_models() -> list[type[ProjectBase]]:
    return [AlpacaBarsConfigurationTable, AlpacaBarsConfigurationAssetTable]


__all__ = [
    "ASSET_SOURCES",
    "AlpacaBarsConfiguration",
    "AlpacaBarsConfigurationAssetTable",
    "AlpacaBarsConfigurationTable",
    "AssetSource",
    "FEED_ASSET_SOURCES",
    "bar_configuration_account_uid",
    "create_bar_configuration",
    "create_portfolio_bar_configuration",
    "portfolio_bar_configuration_values",
    "stored_portfolio_bar_configuration",
    "bar_configurations_for_account",
    "delete_bar_configuration",
    "disable_bar_configuration",
    "get_bar_configuration",
    "list_bar_configurations",
    "portfolio_bar_configuration",
    "portfolio_bar_configurations",
    "bar_configuration_rows_by_uids",
    "project_configuration_models",
    "scheduled_bar_configuration_uids",
    "update_bar_configuration",
    "validate_configuration_scope",
]
