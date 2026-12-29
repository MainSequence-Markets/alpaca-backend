"""Resolve and run durable portfolio configurations.

Every portfolio belongs to one account and follows the ``ApplicationWeights`` signal of one of its
account's signal definitions, the weights the application provides (ADR 0024, ADR 0027, ADR 0028).
A portfolio not yet adopted runs as it did before ADR 0028: on its own signal and the bars feed it
names. A run is the ms-markets recipe ``run_portfolio``, which publishes the portfolio's weights and
values to Markets (ADR 0031); this application supplies its prices, its private rebalance-state and
calendar-events tables, and the configuration.
"""

from __future__ import annotations

import datetime as dt
import logging
from collections.abc import Sequence
from typing import Any

from ms_markets_connectors.services import portfolio_runs as _shared_portfolio_runs
from ms_markets_connectors.services.portfolio_runs import LEDGER_INITIAL_NAV as LEDGER_INITIAL_NAV
from ms_markets_connectors.services.portfolio_runs import (
    HeldPortfolioInputs,
    PortfolioBatchResult,
    PortfolioExecutionResult,
    PortfolioPreflight,
    PortfolioRunPlan,
    ResolvedPortfolioConfiguration,
    _PortfolioInputs,
)

from alpaca_connectors.assets.calendars import ensure_trading_calendar
from alpaca_connectors.portfolios.configurations import (
    AlpacaPortfolioConfiguration,
    get_portfolio_configuration,
    update_portfolio_configuration_row,
)
from alpaca_connectors.portfolios.interpolated_prices import (
    build_account_interpolated_prices,
    resolve_alpaca_bars_tables,
)
from alpaca_connectors.portfolios.rebalance_schedule import (
    first_rebalance_state,
    recorded_rebalance_state,
)
from alpaca_connectors.portfolios.signal_observations import read_signal_observation_matrix
from alpaca_connectors.provider_identity import VENUE

logger = logging.getLogger(__name__)


# The cash a portfolio's ledger opens with, in US dollars (ms-markets ADR 0065). It is the unit the
# rebalance sizes in; the published values are the NAV over it, so every portfolio starts at 1.


def portfolio_unique_identifier(configuration_uid: Any) -> str:
    from alpaca_connectors.portfolios.provided_weights import provided_portfolio_unique_identifier

    return _shared_portfolio_runs.portfolio_unique_identifier(
        configuration_uid, provided_portfolio_unique_identifier=provided_portfolio_unique_identifier
    )


def _resolve_inputs(
    configurations: Sequence[AlpacaPortfolioConfiguration],
    *,
    held: HeldPortfolioInputs | None = None,
) -> dict[str, _PortfolioInputs | Exception]:
    from alpaca_connectors.market_data.configurations import (
        bar_configuration_rows_by_uids,
        portfolio_bar_configurations,
    )
    from alpaca_connectors.portfolios.configurations import (
        normalize_rebalance_strategy,
        rebalance_configurations_by_uids,
    )
    from alpaca_connectors.portfolios.signal_definitions import (
        legacy_signal_key,
        signal_definitions_by_uids,
        signal_uid_for_key,
    )
    from alpaca_connectors.portfolios.signal_observations import (
        read_signal_observation_bounds_by_signal,
    )
    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    return _shared_portfolio_runs._resolve_inputs(
        configurations,
        held=held,
        bar_configuration_rows_by_uids=bar_configuration_rows_by_uids,
        portfolio_bar_configurations=portfolio_bar_configurations,
        normalize_rebalance_strategy=normalize_rebalance_strategy,
        rebalance_configurations_by_uids=rebalance_configurations_by_uids,
        legacy_signal_key=legacy_signal_key,
        signal_definitions_by_uids=signal_definitions_by_uids,
        signal_uid_for_key=signal_uid_for_key,
        read_signal_observation_bounds_by_signal=read_signal_observation_bounds_by_signal,
        account_runtime_models=account_runtime_models,
        start_markets_engine=start_markets_engine,
        resolve_bars_tables=resolve_alpaca_bars_tables,
    )


def resolve_portfolio_configuration(
    configuration_uid: Any,
) -> ResolvedPortfolioConfiguration:
    from alpaca_connectors.portfolios.signal_assets import assets_for_signals

    return _shared_portfolio_runs.resolve_portfolio_configuration(
        configuration_uid,
        assets_for_signals=assets_for_signals,
        get_portfolio_configuration=get_portfolio_configuration,
        read_signal_observation_matrix=read_signal_observation_matrix,
        resolve_inputs=_resolve_inputs,
    )


def preflight_portfolio_configurations(
    configurations: Sequence[AlpacaPortfolioConfiguration],
    *,
    held: HeldPortfolioInputs | None = None,
) -> dict[str, PortfolioPreflight | Exception]:
    return _shared_portfolio_runs.preflight_portfolio_configurations(
        configurations, held=held, resolve_inputs=_resolve_inputs
    )


def preflight_portfolio_configuration(
    configuration_uid: Any,
    *,
    configuration: AlpacaPortfolioConfiguration | None = None,
    held: HeldPortfolioInputs | None = None,
) -> PortfolioPreflight:
    return _shared_portfolio_runs.preflight_portfolio_configuration(
        configuration_uid,
        configuration=configuration,
        held=held,
        get_portfolio_configuration=get_portfolio_configuration,
        provider_preflight_portfolio_configurations=preflight_portfolio_configurations,
    )


def account_price_chain(
    resolved: ResolvedPortfolioConfiguration,
    chains: dict[tuple[Any, ...], Any] | None = None,
) -> Any:
    return _shared_portfolio_runs.account_price_chain(
        resolved, chains, build_account_interpolated_prices=build_account_interpolated_prices
    )


def build_portfolio_run(
    resolved: ResolvedPortfolioConfiguration,
    *,
    price_chains: dict[tuple[Any, ...], Any] | None = None,
) -> PortfolioRunPlan:
    from alpaca_connectors.holdings.account import DEFAULT_CASH_ASSET_IDENTIFIER
    from alpaca_connectors.instances import AlpacaPortfolioCalendarEventsStorage
    from alpaca_connectors.market_data.alpaca_bars import AlpacaStockBarsFetch
    from alpaca_connectors.market_data.services import last_session_close_before
    from alpaca_connectors.portfolios.provided_weights import portfolio_signal_key
    from alpaca_connectors.portfolios.signal_definitions import weights_signal

    return _shared_portfolio_runs.build_portfolio_run(
        resolved,
        price_chains=price_chains,
        cash_identifier=DEFAULT_CASH_ASSET_IDENTIFIER,
        PortfolioCalendarEventsStorage=AlpacaPortfolioCalendarEventsStorage,
        BarsFetch=AlpacaStockBarsFetch,
        last_session_close_before=last_session_close_before,
        portfolio_signal_key=portfolio_signal_key,
        weights_signal=weights_signal,
        ensure_trading_calendar=ensure_trading_calendar,
        provider_account_price_chain=account_price_chain,
        provider_portfolio_unique_identifier=portfolio_unique_identifier,
        accounting=None,
        venue=VENUE,
    )


def execute_portfolio_configuration(configuration_uid: Any) -> PortfolioExecutionResult:
    from alpaca_connectors.instances import (
        AlpacaPortfolioEventLedgerStorage,
        AlpacaPortfolioRebalanceStateStorage,
    )
    from alpaca_connectors.markets_api import portfolio_weights_recorded, run_portfolio
    from alpaca_connectors.runtime import start_portfolio_job_engine

    return _shared_portfolio_runs.execute_portfolio_configuration(
        configuration_uid,
        PortfolioEventLedgerStorage=AlpacaPortfolioEventLedgerStorage,
        PortfolioRebalanceStateStorage=AlpacaPortfolioRebalanceStateStorage,
        portfolio_weights_recorded=portfolio_weights_recorded,
        run_portfolio=run_portfolio,
        start_portfolio_job_engine=start_portfolio_job_engine,
        finish_run=_finish_run,
        first_rebalance=_first_rebalance,
        recorded_rebalance=_recorded_rebalance,
        provider_build_portfolio_run=build_portfolio_run,
        provider_resolve_portfolio_configuration=resolve_portfolio_configuration,
    )


def _first_rebalance(
    resolved: ResolvedPortfolioConfiguration, *, at: dt.datetime
) -> dict[str, Any]:
    return _shared_portfolio_runs._first_rebalance(
        resolved, at=at, first_rebalance_state=first_rebalance_state
    )


def _recorded_rebalance(first_rebalance: dict[str, Any], recorded: bool) -> dict[str, Any]:
    return _shared_portfolio_runs._recorded_rebalance(
        first_rebalance, recorded, recorded_rebalance_state=recorded_rebalance_state
    )


def _finish_run(
    resolved: ResolvedPortfolioConfiguration,
    answer: Any,
    *,
    first_rebalance: dict[str, Any],
) -> PortfolioExecutionResult:
    return _shared_portfolio_runs._finish_run(
        resolved,
        answer,
        first_rebalance=first_rebalance,
        update_portfolio_configuration_row=update_portfolio_configuration_row,
    )


def resolve_portfolio_configurations(
    configuration_uids: Sequence[Any],
) -> dict[str, ResolvedPortfolioConfiguration | Exception]:
    from alpaca_connectors.portfolios.configurations import portfolio_configurations_by_uids
    from alpaca_connectors.portfolios.signal_assets import assets_by_signal

    return _shared_portfolio_runs.resolve_portfolio_configurations(
        configuration_uids,
        portfolio_configurations_by_uids=portfolio_configurations_by_uids,
        assets_by_signal=assets_by_signal,
        read_signal_observation_matrix=read_signal_observation_matrix,
        resolve_inputs=_resolve_inputs,
    )


def execute_portfolio_configurations(configuration_uids: Sequence[Any]) -> PortfolioBatchResult:
    from alpaca_connectors.instances import (
        AlpacaPortfolioEventLedgerStorage,
        AlpacaPortfolioRebalanceStateStorage,
    )
    from alpaca_connectors.markets_api import (
        PortfolioRunEntry,
        portfolio_weights_recorded,
        run_portfolios,
    )
    from alpaca_connectors.runtime import start_portfolio_job_engine

    return _shared_portfolio_runs.execute_portfolio_configurations(
        configuration_uids,
        PortfolioEventLedgerStorage=AlpacaPortfolioEventLedgerStorage,
        PortfolioRebalanceStateStorage=AlpacaPortfolioRebalanceStateStorage,
        PortfolioRunEntry=PortfolioRunEntry,
        portfolio_weights_recorded=portfolio_weights_recorded,
        run_portfolios=run_portfolios,
        start_portfolio_job_engine=start_portfolio_job_engine,
        finish_run=_finish_run,
        first_rebalance=_first_rebalance,
        recorded_rebalance=_recorded_rebalance,
        provider_build_portfolio_run=build_portfolio_run,
        provider_resolve_portfolio_configurations=resolve_portfolio_configurations,
    )


__all__ = [
    "HeldPortfolioInputs",
    "PortfolioExecutionResult",
    "PortfolioRunPlan",
    "PortfolioPreflight",
    "ResolvedPortfolioConfiguration",
    "account_price_chain",
    "build_portfolio_run",
    "PortfolioBatchResult",
    "execute_portfolio_configuration",
    "execute_portfolio_configurations",
    "portfolio_unique_identifier",
    "preflight_portfolio_configuration",
    "preflight_portfolio_configurations",
    "resolve_portfolio_configuration",
    "resolve_portfolio_configurations",
]
