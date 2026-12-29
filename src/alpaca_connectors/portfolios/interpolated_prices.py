"""The interpolated Alpaca prices that value every portfolio of this connector."""

from __future__ import annotations

from typing import Any

from ms_markets_connectors.services import price_sources

from alpaca_connectors.market_data import storage_for
from alpaca_connectors.provider_identity import VENUE


def resolve_alpaca_bars_time_index_meta_table_uid(
    *,
    frequency_id: str = "1d",
    feed: str = "sip",
    adjustment: str = "all",
) -> str:
    """Resolve the registered Alpaca bars table UID for one migrated storage profile."""
    profile = (frequency_id, feed, adjustment)
    answer = resolve_alpaca_bars_tables([profile])[profile]
    if isinstance(answer, Exception):
        raise answer
    return str(answer.uid)


def resolve_alpaca_bars_tables(
    profiles: list[tuple[str, str, str]],
) -> dict[tuple[str, str, str], Any]:
    """The registered bars table of each ``(frequency_id, feed, adjustment)``, in one read.

    The batch form of ``resolve_alpaca_bars_time_index_meta_table_uid`` (issue #46): one
    MetaTables request for every profile. Each profile is answered with its ``TimeIndexMetaTable``,
    which a portfolio's interpolated prices read as their source (``TimeIndexTableRef``, ms-markets
    ADR 0066), or with the error the single form raises for it: ``ValueError`` for a profile
    without storage, ``RuntimeError`` when its table is not registered exactly once.
    """
    return price_sources.resolve_bars_tables(profiles, storage_for=storage_for, venue=VENUE)


def resolve_alpaca_bars_time_index_meta_table_uids(
    profiles: list[tuple[str, str, str]],
) -> dict[tuple[str, str, str], str | Exception]:
    """The registered bars table UID of each profile, as ``resolve_alpaca_bars_tables`` reads it."""
    return {
        profile: table if isinstance(table, Exception) else str(table.uid)
        for profile, table in resolve_alpaca_bars_tables(profiles).items()
    }


def build_alpaca_interpolated_prices(
    *,
    source: Any,
    profile: tuple[str, str, str],
    upsample_frequency_id: str = "1d",
    intraday_bar_interpolation_rule: str = "ffill",
) -> Any:
    """Build InterpolatedPrices that take their assets from their source bars updater.

    Neither ``asset_list`` nor ``asset_category_unique_id`` is set, so the assets are the
    source's ``get_asset_list()`` (ms-markets 6.2.1) and the update hash holds the source's update
    hash, never an asset (ADR 0033). The source is a dependency, so the bars run first, in the
    same graph. Each asset's bars follow the stored trading calendar it is linked to (ms-markets
    ADR 0056), which registration sets from its Alpaca class (ADR 0026). It writes the
    interpolated-price table of the bars profile (``INTERPOLATED_PRICES_BY_PROFILE``, ADR 0029),
    and ms-markets refuses a table keyed by another configuration.
    """
    from alpaca_connectors.instances import INTERPOLATED_PRICES_BY_PROFILE

    return price_sources.interpolated_prices(
        source=source,
        output_table=INTERPOLATED_PRICES_BY_PROFILE[profile],
        upsample_frequency_id=upsample_frequency_id,
        intraday_bar_interpolation_rule=intraday_bar_interpolation_rule,
    )


def build_account_interpolated_prices(
    *,
    account_uid: Any,
    profile: tuple[str, str, str],
    upsample_frequency_id: str = "1d",
    intraday_bar_interpolation_rule: str = "ffill",
) -> Any:
    """The account's price chain on one profile: its ``AccountStockBars`` and their prices."""
    from alpaca_connectors.market_data.account_bars import (
        AccountStockBars,
        AccountStockBarsConfig,
    )

    frequency_id, feed, adjustment = profile
    bars = AccountStockBars(
        AccountStockBarsConfig(
            account_uid=account_uid,
            frequency_id=frequency_id,
            feed=feed,
            adjustment=adjustment,
        )
    )
    return build_alpaca_interpolated_prices(
        source=bars,
        profile=bars.bars_profile,
        upsample_frequency_id=upsample_frequency_id,
        intraday_bar_interpolation_rule=intraday_bar_interpolation_rule,
    )


__all__ = [
    "build_account_interpolated_prices",
    "build_alpaca_interpolated_prices",
    "resolve_alpaca_bars_tables",
    "resolve_alpaca_bars_time_index_meta_table_uid",
    "resolve_alpaca_bars_time_index_meta_table_uids",
]
