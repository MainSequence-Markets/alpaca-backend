"""Every Alpaca asset is linked to the trading calendar of its class (ADR 0026)."""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from alpaca_connectors.assets.alpaca_asset_details import (
    ASSET_TYPE_BY_ALPACA_CLASS,
    TRADING_CALENDAR_BY_ALPACA_CLASS,
    build_alpaca_unique_identifier,
    trading_calendar_from_alpaca_class,
)
from alpaca_connectors.assets.calendars import ensure_trading_calendar
from alpaca_connectors.operations import asset_calendars

AAPL_ID = uuid.UUID("11111111-1111-4111-8111-111111111111")
AAPL = build_alpaca_unique_identifier(AAPL_ID)


def test_every_alpaca_class_the_connector_registers_has_a_trading_calendar() -> None:
    assert set(TRADING_CALENDAR_BY_ALPACA_CLASS) == set(ASSET_TYPE_BY_ALPACA_CLASS)
    assert trading_calendar_from_alpaca_class("US_EQUITY") == "NYSE"
    assert trading_calendar_from_alpaca_class("crypto") == "CRYPTO_24_7"
    with pytest.raises(ValueError, match="Unsupported Alpaca asset_class"):
        trading_calendar_from_alpaca_class("fx")


def test_linker_passes_only_the_provider_identifiers_to_markets():
    asset_calendar = Mock()
    asset_calendar.unlinked_assets.return_value = [
        SimpleNamespace(unique_identifier=AAPL),
        SimpleNamespace(unique_identifier="OTHER::7"),
    ]
    asset_calendar.link_many.return_value = SimpleNamespace(linked=[AAPL], kept=[], unknown=[])
    with (
        patch(
            "alpaca_connectors.runtime.start_markets_engine",
            return_value=SimpleNamespace(context="context"),
        ),
        patch("msm.repositories.base.compile_markets_statement"),
        patch(
            "msm.repositories.base.execute_markets_operation",
            return_value=[{"alpaca_asset_id": AAPL_ID, "asset_class": "us_equity"}],
        ),
        patch("msm.api.assets.AssetCalendar", asset_calendar),
        patch("alpaca_connectors.assets.calendars.ensure_trading_calendars_stored"),
    ):
        asset_calendars.link_alpaca_asset_calendars(execute=True)
    asset_calendar.link_many.assert_called_once_with(
        [AAPL], calendar_identifier="NYSE", relink=False
    )


def _stored_calendars(*stored: str) -> Mock:
    calendar = Mock()
    calendar.filter.side_effect = lambda *, unique_identifier__in, limit: [
        SimpleNamespace(unique_identifier=key) for key in stored if key in unique_identifier__in
    ][:limit]
    calendar.create_from_pandas_calendar.side_effect = lambda source, key, **kwargs: (
        SimpleNamespace(unique_identifier=key, source=source, **kwargs)
    )
    return calendar


def test_a_missing_exchange_calendar_is_stored_from_the_library_calendar_of_its_name() -> None:
    from msm.api.calendars import CalendarType

    calendar = _stored_calendars()
    with patch("msm.api.calendars.Calendar", calendar):
        ensure_trading_calendar("NYSE")

    calendar.create_from_pandas_calendar.assert_called_once_with(
        "NYSE",
        "NYSE",
        display_name="NYSE trading sessions",
        calendar_type=CalendarType.TRADING,
    )


@pytest.mark.parametrize("key", ["CRYPTO_24_7", "24/7"])
def test_a_missing_always_open_calendar_is_stored_from_the_library_24_7_calendar(key) -> None:
    from msm.api.calendars import CalendarType

    calendar = _stored_calendars()
    with patch("msm.api.calendars.Calendar", calendar):
        ensure_trading_calendar(key)

    calendar.create_from_pandas_calendar.assert_called_once_with(
        "24/7",
        key,
        display_name=f"{key} always-open sessions",
        calendar_type=CalendarType.TRADING,
    )


def test_every_class_calendar_the_connector_names_is_one_the_library_can_store() -> None:
    import pandas_market_calendars

    for key in set(TRADING_CALENDAR_BY_ALPACA_CLASS.values()):
        source = "24/7" if key == "CRYPTO_24_7" else key
        assert pandas_market_calendars.get_calendar(source).name
