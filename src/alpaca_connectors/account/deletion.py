"""Deleting an account deletes everything that belongs to it (ADR 0028, decision 8).

ms-markets' rules stay as they are; the order of this connector's calls is the one their keys
impose: the account's history before its ``Portfolio`` rows, a ``Portfolio`` before the signal it
follows.

1. Refused before anything changes when ms-markets' account delete preflight reports a blocker,
   or when another account's current target holds one of the account's portfolios (ms-markets
   ADR 0049: retiring is refused while any current target names the portfolio).
2. The account's own current target is cleared, since it also names its portfolios.
3. Each portfolio ends as every portfolio does (ADR 0027): its ``Portfolio`` is retired and
   recorded under the account, and the configuration goes with its own bars configuration. A
   portfolio not yet adopted that a ``portfolios`` feed of the account prices runs with the
   account's keys, so it is the account's too and ends with it. The account's orders and trades
   in this application's instances go in the same transaction: their ``RESTRICT`` keys would
   refuse step 4. A signal definition whose signal no retired ``Portfolio`` follows has its
   signal deleted now.
4. ``Account.delete`` deletes the account with its whole history in one transaction;
   ``ProviderAccountDetails``, the account's bars feeds and its signal definitions go with it.
   A registration made before revision 0018 still names the Main Sequence Secrets its keys were
   in; those this application created are deleted next, as removing the keys deletes them.
5. Each retired ``Portfolio`` of the account that no other account's history names is deleted,
   its ledger and rebalance state in this application's instances first
   (``delete_private_series``); Markets
   deletes its weights and values with it (ADR 0031). One another account's history names stays
   retired, recorded.
6. Each signal no ``Portfolio`` follows any more is deleted, with the records of the deleted
   ``Portfolio`` rows.

Every step can run again: a retry after a partial failure finds the records of step 3 and
finishes steps 5 and 6.

The delete works in bulk (issue #46):

- **Reads in one step.** The preflight's independent reads run together
  (``markets_api.all_together``); the delete reuses what they read, and the registration its
  caller read for the owner check.
- **Writes in one transaction each.** This application's own writes go as MetaTables statement
  lists (``OwnTableWrites``, MetaTables ADR 0026): ending the portfolios with the orders and
  trades is one transaction, and forgetting the deleted ``Portfolio`` rows' records with their
  signals' asset rows is another.
- **One Markets call per kind.** The portfolios are retired in one call, the retired
  ``Portfolio`` rows go through one preflight and one bulk delete, and the signals end in one
  call (ms-markets 5.3.0, MainSequenceMarkets#124, #126, #127). Listing the accounts whose
  current target names a portfolio stays one call per portfolio, made together
  (``markets_api.each_together``; #125 points to the account delete's own
  ``delete_portfolios`` option instead).
"""

from __future__ import annotations

from typing import Any

from ms_markets_connectors.services import account_deletion as _shared_account_deletion
from ms_markets_connectors.services.account_deletion import (
    _UNREAD,
    AccountDeletePreflight,
    AccountDeleteRefused,
    AccountDeletion,
    _AccountContents,
)


def delete_portfolio_series(portfolio_identifiers: list[str]) -> None:
    from alpaca_connectors.instances import (
        AlpacaPortfolioEventLedgerStorage,
        AlpacaPortfolioRebalanceStateStorage,
    )
    from alpaca_connectors.markets_api import delete_private_series

    return _shared_account_deletion.delete_portfolio_series(
        portfolio_identifiers,
        PortfolioEventLedgerStorage=AlpacaPortfolioEventLedgerStorage,
        PortfolioRebalanceStateStorage=AlpacaPortfolioRebalanceStateStorage,
        delete_private_series=delete_private_series,
    )


def _account_definitions(account_uid: str) -> list[Any]:
    from alpaca_connectors.markets_api import MARKETS_BATCH_SIZE
    from alpaca_connectors.portfolios.signal_definitions import list_signal_definitions

    return _shared_account_deletion._account_definitions(
        account_uid,
        markets_batch_size=MARKETS_BATCH_SIZE,
        list_signal_definitions=list_signal_definitions,
    )


def _with_priced_portfolios(own: list[Any], feeds: list[Any]) -> list[Any]:
    """The account's portfolios, and those not yet adopted that its ``portfolios`` feeds price.

    ``own`` are the account's configurations and ``feeds`` its bars feeds; the portfolios naming
    the feeds are read in one request, only when there is such a feed.
    """
    from alpaca_connectors.portfolios.configurations import (
        portfolio_configurations_naming_any_bars,
    )

    rows = {str(row.uid): row for row in own}
    priced = [feed.uid for feed in feeds if feed.asset_source == "portfolios"]
    if priced:
        for row in portfolio_configurations_naming_any_bars(priced):
            rows.setdefault(str(row.uid), row)
    return list(rows.values())


def _preflight(
    normalized: str, *, for_delete: bool = False, account_identifier: str | None = None
) -> _AccountContents:
    from alpaca_connectors.market_data.configurations import bar_configurations_for_account
    from alpaca_connectors.markets_api import (
        account_delete_preflight,
        account_order_uids,
        account_target_positions,
        current_target_account_uids,
    )
    from alpaca_connectors.portfolios.configurations import (
        ended_portfolios_of_account,
        portfolio_configurations_of_account,
    )

    return _shared_account_deletion._preflight(
        normalized,
        for_delete=for_delete,
        account_identifier=account_identifier,
        bar_configurations_for_account=bar_configurations_for_account,
        account_delete_preflight=account_delete_preflight,
        account_order_uids=account_order_uids,
        account_target_positions=account_target_positions,
        current_target_account_uids=current_target_account_uids,
        ended_portfolios_of_account=ended_portfolios_of_account,
        portfolio_configurations_of_account=portfolio_configurations_of_account,
        with_priced_portfolios=_with_priced_portfolios,
        account_definitions=_account_definitions,
    )


def preflight_account_delete(account_uid: Any) -> AccountDeletePreflight:
    return _shared_account_deletion.preflight_account_delete(account_uid, preflight=_preflight)


def _clear_own_target(account_uid: str, target: Any) -> None:
    from alpaca_connectors.markets_api import clear_account_target

    return _shared_account_deletion._clear_own_target(
        account_uid, target, clear_account_target=clear_account_target
    )


def _finish(account_uid: str, deletion: AccountDeletion, records: list[Any] | None) -> None:
    from alpaca_connectors.markets_api import (
        delete_portfolios,
        end_signals,
        portfolios_delete_blockers,
    )
    from alpaca_connectors.portfolios.configurations import (
        EndedPortfolioTable,
        OwnTableWrites,
        ended_portfolios_of_account,
        ended_signal_uids,
    )
    from alpaca_connectors.portfolios.provided_weights import (
        provided_portfolio_unique_identifier,
    )
    from alpaca_connectors.portfolios.signal_assets import SignalAssetTable

    return _shared_account_deletion._finish(
        account_uid,
        deletion,
        records,
        delete_portfolios=delete_portfolios,
        end_signals=end_signals,
        portfolios_delete_blockers=portfolios_delete_blockers,
        EndedPortfolioTable=EndedPortfolioTable,
        OwnTableWrites=OwnTableWrites,
        ended_portfolios_of_account=ended_portfolios_of_account,
        ended_signal_uids=ended_signal_uids,
        provided_portfolio_unique_identifier=provided_portfolio_unique_identifier,
        SignalAssetTable=SignalAssetTable,
        provider_delete_portfolio_series=delete_portfolio_series,
    )


def delete_account(account_uid: Any, *, registration: Any = _UNREAD) -> AccountDeletion:
    from alpaca_connectors.account.services import get_account_registration
    from alpaca_connectors.instances import (
        AlpacaOrderEventsStorage,
        AlpacaOrdersStorage,
        AlpacaTradesStorage,
    )
    from alpaca_connectors.markets_api import delete_account as delete_markets_account
    from alpaca_connectors.portfolios.configurations import OwnTableWrites
    from alpaca_connectors.portfolios.provided_weights import end_portfolio_configurations
    from alpaca_connectors.portfolios.signal_definitions import (
        definition_signal_uid,
        delete_signals_rows,
    )
    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    return _shared_account_deletion.delete_account(
        account_uid,
        registration=registration,
        ports=_shared_account_deletion.DeleteAccountPorts(
            get_account_registration=get_account_registration,
            OrderEventsStorage=AlpacaOrderEventsStorage,
            OrdersStorage=AlpacaOrdersStorage,
            TradesStorage=AlpacaTradesStorage,
            delete_markets_account=delete_markets_account,
            OwnTableWrites=OwnTableWrites,
            end_portfolio_configurations=end_portfolio_configurations,
            definition_signal_uid=definition_signal_uid,
            delete_signals_rows=delete_signals_rows,
            account_runtime_models=account_runtime_models,
            start_markets_engine=start_markets_engine,
            clear_own_target=_clear_own_target,
            finish=_finish,
            preflight=_preflight,
        ),
    )


__all__ = [
    "AccountDeletePreflight",
    "AccountDeleteRefused",
    "AccountDeletion",
    "delete_account",
    "delete_portfolio_series",
    "preflight_account_delete",
]
