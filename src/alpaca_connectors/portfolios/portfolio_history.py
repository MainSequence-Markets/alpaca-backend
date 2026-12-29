"""Read canonical ms-markets portfolio metadata and value observations."""

from __future__ import annotations

from functools import partial
from typing import Any

from ms_markets_connectors.services import performance
from ms_markets_connectors.services.performance import (
    MAX_PORTFOLIO_OBSERVATIONS,
    PORTFOLIO_RISK_FREE_RATE,
    PortfolioHistory,
    PortfolioPerformance,
    PortfolioValueObservation,
    _normalize_limit,
)

PORTFOLIO_ANNUALIZATION_FACTOR = 252
calculate_portfolio_performance = partial(
    performance.calculate_portfolio_performance, PORTFOLIO_ANNUALIZATION_FACTOR
)
_history_from_rows = partial(performance.history_from_rows, PORTFOLIO_ANNUALIZATION_FACTOR)


def read_portfolio_history(
    *,
    configuration_uid: Any,
    observation_limit: int = 100,
) -> PortfolioHistory:
    """Read one portfolio's canonical metadata and latest value observations.

    The Portfolio, its metadata and its Calendar are Markets rows read through the Markets API;
    the values are Markets' published series (ADR 0031), read with the ms-markets recipe
    ``portfolio_history`` by the stable configuration-derived portfolio identifier. The
    performance figures are this application's, calculated here.
    """
    from msm.api.calendars import Calendar
    from msm.api.portfolios import Portfolio
    from msm_portfolios.api import PortfolioMetadata

    from alpaca_connectors.markets_api import portfolio_values
    from alpaca_connectors.portfolios.execution import portfolio_unique_identifier
    from alpaca_connectors.runtime import start_markets_engine

    normalized_limit = _normalize_limit(observation_limit)
    portfolio_identifier = portfolio_unique_identifier(configuration_uid)
    start_markets_engine()
    portfolio = Portfolio.get_by_unique_identifier(portfolio_identifier)
    if portfolio is None:
        return _history_from_rows(portfolio_identifier=portfolio_identifier, rows=[])
    calendar = Calendar.get_by_uid(portfolio.calendar_uid)
    metadata = PortfolioMetadata.filter(unique_identifier=portfolio_identifier, limit=1)
    values = portfolio_values(portfolio_identifier, limit=normalized_limit)
    header = {
        "portfolio_identifier": portfolio.unique_identifier,
        "backtest_price_column": portfolio.backtest_table_price_column_name,
        "portfolio_description": metadata[0].description if metadata else None,
        "calendar_name": getattr(calendar, "display_name", None),
        "calendar_type": getattr(calendar, "calendar_type", None),
        "calendar_timezone": getattr(calendar, "timezone", None),
        "calendar_valid_from": getattr(calendar, "valid_from", None),
        "calendar_valid_to": getattr(calendar, "valid_to", None),
        "total_observation_count": values.total_count,
    }
    # A portfolio without observations keeps its metadata.
    rows = [{**header, **row} for row in values.rows] or [header]
    return _history_from_rows(portfolio_identifier=portfolio_identifier, rows=rows)


__all__ = [
    "MAX_PORTFOLIO_OBSERVATIONS",
    "PORTFOLIO_ANNUALIZATION_FACTOR",
    "PORTFOLIO_RISK_FREE_RATE",
    "PortfolioHistory",
    "PortfolioPerformance",
    "PortfolioValueObservation",
    "calculate_portfolio_performance",
    "read_portfolio_history",
]
