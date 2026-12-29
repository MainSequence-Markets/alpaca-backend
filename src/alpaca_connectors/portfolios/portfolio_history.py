"""Read canonical ms-markets portfolio metadata and value observations."""

from __future__ import annotations

from functools import partial
from typing import Any

from ms_markets_connectors.services import performance
from ms_markets_connectors.services import portfolio_history as _shared_portfolio_history
from ms_markets_connectors.services.performance import (
    MAX_PORTFOLIO_OBSERVATIONS,
    PORTFOLIO_RISK_FREE_RATE,
    PortfolioHistory,
    PortfolioPerformance,
    PortfolioValueObservation,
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
    from alpaca_connectors.markets_api import portfolio_values
    from alpaca_connectors.portfolios.execution import portfolio_unique_identifier
    from alpaca_connectors.runtime import start_markets_engine

    return _shared_portfolio_history.read_portfolio_history(
        configuration_uid=configuration_uid,
        observation_limit=observation_limit,
        portfolio_values=portfolio_values,
        portfolio_unique_identifier=portfolio_unique_identifier,
        start_markets_engine=start_markets_engine,
        history_from_rows=_history_from_rows,
    )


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
