"""Link this project's Alpaca assets that have no trading calendar to their class's one (ADR 0026).

ms-markets 4.0.0 computes an asset's price bars from the stored calendar it is linked to and
refuses a price update for an asset with no link; its revision 0028 creates the links empty.
Registration links every asset it writes. This admin operation links the Alpaca assets
registered before, once per Environment: of every asset this project's details table describes,
only those Markets lists as having no trading calendar are linked, on the calendar of their
Alpaca class. An asset that has a calendar is not written, and ``relink=False`` keeps one that
was linked between the read and the write.
"""

from __future__ import annotations

from typing import Any

from ms_markets_connectors.operations import asset_calendars as _shared_asset_calendars

from alpaca_connectors.provider_identity import VENUE


def _alpaca_identifiers_by_calendar() -> dict[str, list[str]]:
    from alpaca_connectors.assets.alpaca_asset_details import (
        AlpacaAssetDetailsTable,
        build_alpaca_unique_identifier,
        trading_calendar_from_alpaca_class,
    )
    from alpaca_connectors.runtime import start_markets_engine

    return _shared_asset_calendars.identifiers_by_calendar(
        AssetDetailsTable=AlpacaAssetDetailsTable,
        build_unique_identifier=build_alpaca_unique_identifier,
        trading_calendar_from_class=trading_calendar_from_alpaca_class,
        start_markets_engine=start_markets_engine,
        venue=VENUE,
    )


def _unlinked_identifiers() -> set[str]:
    return _shared_asset_calendars._unlinked_identifiers()


def link_alpaca_asset_calendars(*, execute: bool = False) -> dict[str, Any]:
    from alpaca_connectors.assets.calendars import ensure_trading_calendars_stored

    return _shared_asset_calendars.link_asset_calendars(
        execute=execute,
        ensure_trading_calendars_stored=ensure_trading_calendars_stored,
        load_calendars=_alpaca_identifiers_by_calendar,
        unlinked_identifiers=_unlinked_identifiers,
    )


__all__ = ["link_alpaca_asset_calendars"]
