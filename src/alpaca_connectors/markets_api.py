"""Provider binding for bounded Markets reads, authorized transactions and series recipes."""

from __future__ import annotations

from typing import Any

from ms_markets_connectors.services.markets import MARKETS_BATCH_SIZE as MARKETS_BATCH_SIZE
from ms_markets_connectors.services.markets import (
    MARKETS_CONCURRENT_CALLS as MARKETS_CONCURRENT_CALLS,
)
from ms_markets_connectors.services.markets import account_order_uids as account_order_uids
from ms_markets_connectors.services.markets import all_together as all_together
from ms_markets_connectors.services.markets import assets_by_identifier as assets_by_identifier
from ms_markets_connectors.services.markets import assets_by_uid as assets_by_uid
from ms_markets_connectors.services.markets import batches as batches
from ms_markets_connectors.services.markets import (
    category_member_asset_uids as category_member_asset_uids,
)
from ms_markets_connectors.services.markets import each_together as each_together
from ms_markets_connectors.services.markets import (
    openfigi_details_by_asset_uid as openfigi_details_by_asset_uid,
)
from ms_markets_connectors.services.markets import read_all_pages as read_all_pages
from ms_markets_connectors.services.markets import read_in_batches as read_in_batches
from ms_markets_connectors.services.markets import write_in_batches as write_in_batches
from ms_markets_connectors.services.series import (
    LatestSignalObservations as LatestSignalObservations,
)
from ms_markets_connectors.services.series import PortfolioRunAnswer as PortfolioRunAnswer
from ms_markets_connectors.services.series import PortfolioRunEntry as PortfolioRunEntry
from ms_markets_connectors.services.series import PortfolioValuesPage as PortfolioValuesPage
from ms_markets_connectors.services.series import SignalObservationBounds as SignalObservationBounds
from ms_markets_connectors.services.series import SignalsNotEnded as SignalsNotEnded
from ms_markets_connectors.services.series import SignalWeightsRefused as SignalWeightsRefused
from ms_markets_connectors.services.series import delete_private_series as delete_private_series
from ms_markets_connectors.services.series import end_signals as end_signals
from ms_markets_connectors.services.series import (
    latest_signal_observations as latest_signal_observations,
)
from ms_markets_connectors.services.series import portfolio_series_bounds as portfolio_series_bounds
from ms_markets_connectors.services.series import portfolio_values as portfolio_values
from ms_markets_connectors.services.series import portfolio_weights_as_of as portfolio_weights_as_of
from ms_markets_connectors.services.series import (
    portfolio_weights_bounds as portfolio_weights_bounds,
)
from ms_markets_connectors.services.series import (
    portfolio_weights_recorded as portfolio_weights_recorded,
)
from ms_markets_connectors.services.series import (
    publish_portfolio_weights as publish_portfolio_weights,
)
from ms_markets_connectors.services.series import publish_signal_weights as publish_signal_weights
from ms_markets_connectors.services.series import run_portfolio as run_portfolio
from ms_markets_connectors.services.series import run_portfolios as run_portfolios
from ms_markets_connectors.services.series import signal_bounds as signal_bounds
from ms_markets_connectors.services.transactions import MarketsTransactions
from ms_markets_connectors.services.transactions import PortfolioDeletes as PortfolioDeletes
from ms_markets_connectors.services.transactions import Retirements as Retirements
from ms_markets_connectors.services.transactions import delete_account as delete_account


def _client() -> Any:
    from alpaca_connectors.runtime import use_markets_api

    return use_markets_api().client


_transactions = MarketsTransactions(_client)
register_account = _transactions.register_account
account_target_positions = _transactions.account_target_positions
allocate_account_virtual_funds = _transactions.allocate_account_virtual_funds
retire_portfolios = _transactions.retire_portfolios
current_target_account_uids = _transactions.current_target_account_uids
clear_account_target = _transactions.clear_account_target
account_delete_preflight = _transactions.account_delete_preflight
portfolio_delete_blockers = _transactions.portfolio_delete_blockers
portfolios_delete_blockers = _transactions.portfolios_delete_blockers
delete_portfolios = _transactions.delete_portfolios
delete_portfolio = _transactions.delete_portfolio
