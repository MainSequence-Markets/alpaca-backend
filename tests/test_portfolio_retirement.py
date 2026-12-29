"""Deleting a portfolio retires its ms-markets Portfolio (issue #33, ADR 0027).

Only its owner ends it through the API and the Agent; the CLI ends any portfolio for the operator.
"""

from __future__ import annotations

import datetime as dt
import uuid
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from msm.api.remote import MarketsConflictError

from alpaca_connectors.account.ownership import AccountOwner
from alpaca_connectors.portfolios.configurations import (
    AlpacaPortfolioConfiguration,
)
from alpaca_connectors.portfolios.provided_weights import (
    delete_provided_weights_portfolio,
)

CONFIGURATION_UID = uuid.UUID("11111111-1111-4111-8111-111111111111")
PORTFOLIO_UID = uuid.UUID("55555555-5555-4555-8555-555555555555")
OWNER = AccountOwner.main_sequence_user("owner-uid")
RETIRED_AT = dt.datetime(2026, 11, 16, 15, tzinfo=dt.UTC)
ACCOUNT_UID = uuid.UUID("66666666-6666-4666-8666-666666666666")
DEFINITION_UID = uuid.UUID("77777777-7777-4777-8777-777777777777")
CONFIGURATIONS = "alpaca_connectors.portfolios.configurations"


def configuration(**overrides) -> AlpacaPortfolioConfiguration:
    now = dt.datetime(2026, 11, 16, 9, tzinfo=dt.UTC)
    values = {
        "uid": CONFIGURATION_UID,
        "name": "Thesis basket",
        "description": None,
        "owner_gateway_uid": OWNER.gateway_uid,
        "owner_user_uid": OWNER.user_uid,
        "account_uid": ACCOUNT_UID,
        "signal_definition_uid": DEFINITION_UID,
        "bars_configuration_uid": None,
        "rebalance_configuration_uid": uuid.uuid4(),
        "portfolio_uid": PORTFOLIO_UID,
        "scheduled": True,
        "upsample_frequency_id": "1d",
        "intraday_bar_interpolation_rule": "ffill",
        "valuation_column": "close",
        "valuation_maximum_staleness_seconds": 86_400,
        "fail_on_missing_prices": True,
        "commission_fee": 0.00018,
        "created_at": now,
        "updated_at": now,
    }
    values.update(overrides)
    return AlpacaPortfolioConfiguration.model_validate(values)


DEFINITIONS = "alpaca_connectors.portfolios.signal_definitions"
# The definition revision 0029 gave the portfolio: its signal's key is still the configuration UID.
DEFINITION = SimpleNamespace(uid=DEFINITION_UID, signal_key=str(CONFIGURATION_UID))


def _removal(row, *, retire=None):
    """Replace Markets and storage around an ending; return the recorder and the patches.

    The signal is the one revision 0029 gave the portfolio: its key is still the configuration
    UID, so its UID is ``provided_signal_uid``. Every write of the ending is one transaction
    (issue #46): ``calls.transaction`` receives its writes, in order, as ``OwnTableWrites``
    names them.
    """
    calls = MagicMock()
    calls.retire.side_effect = retire or (
        lambda uid: SimpleNamespace(uid=uid, retired_at=RETIRED_AT)
    )
    calls.followers.return_value = {}
    calls.inline.return_value = {}
    calls.named.return_value = set()
    calls.signals.side_effect = lambda signal_uids, kept=(): {
        uid: "kept" if uid in set(kept) else "deleted" for uid in signal_uids
    }

    def run(writes):
        calls.transaction(list(writes.entries))

    def retire_portfolios(uids):
        """One bulk retirement (MainSequenceMarkets#124); ``calls.retire`` sees each portfolio."""
        from alpaca_connectors.markets_api import Retirements

        calls.retire_portfolios(list(uids))
        retired, refused = {}, {}
        for uid in (str(uuid.UUID(str(uid))) for uid in uids):
            try:
                retired[uid] = calls.retire(uid)
            except MarketsConflictError as exc:
                refused[uid] = str(exc)
        return Retirements(retired=retired, missing=set(), refused=refused)

    patches = [
        patch(f"{CONFIGURATIONS}.get_portfolio_configuration", return_value=row),
        patch("alpaca_connectors.markets_api.retire_portfolios", retire_portfolios),
        patch(f"{CONFIGURATIONS}.OwnTableWrites.run", run),
        patch(f"{CONFIGURATIONS}.portfolio_counts_by_definition", calls.followers),
        patch(
            f"{DEFINITIONS}.signal_definitions_by_uids",
            return_value={str(DEFINITION_UID): DEFINITION},
        ),
        patch(f"{DEFINITIONS}.delete_signals_rows", calls.signals),
        # A shared rebalance rule: none was created with this portfolio (issue #42).
        patch(f"{CONFIGURATIONS}.inline_rebalance_configurations", calls.inline),
        patch(f"{CONFIGURATIONS}.rebalance_configuration_uids_named", calls.named),
    ]
    return calls, patches


def _entered(patches) -> ExitStack:
    stack = ExitStack()
    for item in patches:
        stack.enter_context(item)
    return stack


def _writes(calls) -> list[tuple[str, str, list]]:
    """The one transaction's writes, ``(kind, table, keys)``; an insert gives its portfolios."""
    [entries] = [recorded.args[0] for recorded in calls.transaction.call_args_list]
    return [
        (
            kind,
            table,
            [row["portfolio_uid"] for row in values] if kind == "insert" else list(values),
        )
        for kind, table, _, values in entries
    ]


def test_a_portfolio_not_yet_adopted_has_no_definition_to_delete() -> None:
    calls, patches = _removal(
        configuration(account_uid=None, signal_definition_uid=None, bars_configuration_uid=None)
    )
    with _entered(patches):
        removal = delete_provided_weights_portfolio(CONFIGURATION_UID, owner=OWNER)

    assert [table for _, table, _ in _writes(calls)] == ["AlpacaPortfolioConfigurationTable"]
    assert removal.summary()["signal_definition"] is None


def test_forgetting_a_signals_assets_is_one_delete() -> None:
    from alpaca_connectors.portfolios import signal_assets

    statements = []
    with (
        patch.object(signal_assets, "_start_runtime", return_value=SimpleNamespace(context="c")),
        patch(
            "msm.repositories.base.compile_markets_statement",
            side_effect=lambda statement, **kwargs: (
                statements.append((statement, kwargs)) or statement
            ),
        ),
        patch("msm.repositories.base.execute_markets_operation") as execute,
    ):
        signal_assets.forget_signal_assets("signal-a")

    [(statement, kwargs)] = statements
    assert kwargs["operation"] == "delete"
    assert "DELETE FROM alpaca_connectors__signal_asset" in str(statement)
    execute.assert_called_once()
