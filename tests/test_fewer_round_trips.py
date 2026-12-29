"""Bound venue requests when resolving assets, submitting orders and building portfolio inputs."""

from __future__ import annotations

import threading
import uuid
from types import SimpleNamespace
from unittest.mock import patch

import pytest

FIRST = uuid.UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
SECOND = uuid.UUID("bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb")


def test_the_agent_lists_accounts_and_bar_configurations_by_uids() -> None:
    from alpaca_connectors import agent_tools

    with (
        patch("alpaca_connectors.api.app.services.accounts.list_accounts") as accounts,
        patch("alpaca_connectors.api.app.services.bar_configurations.list_configurations") as bars,
    ):
        agent_tools.query_accounts({"operation": "list", "uids": [str(FIRST)]})
        agent_tools.query_bar_configurations({"operation": "list", "uids": [str(SECOND).upper()]})
        agent_tools.query_accounts({"operation": "list"})
        with pytest.raises(ValueError) as refused:
            agent_tools.query_accounts({"operation": "list", "uids": ["secret-looking-value"]})
    assert accounts.call_args_list[0].kwargs["uids"] == [str(FIRST)]
    assert bars.call_args.kwargs["uids"] == [str(SECOND)]
    assert accounts.call_args_list[1].kwargs["uids"] is None
    assert "secret-looking-value" not in str(refused.value)


def test_an_order_batch_reads_its_alpaca_assets_concurrently() -> None:
    from test_execution import AAPL, MSFT, Harness, leg, submission

    from alpaca_connectors.execution.services import _resolve_assets

    harness = Harness()
    read_one = harness.client.get_asset
    # Each read waits for the other: read one after the other, the barrier times out.
    both = threading.Barrier(2, timeout=5)

    def get_asset(key):
        both.wait()
        return read_one(key)

    harness.client.get_asset = get_asset
    records, checks, _ = _resolve_assets(
        harness.deps,
        submission(leg("a", AAPL, "AAPL", "buy", 1), leg("m", MSFT, "MSFT", "sell", 1)),
    )
    assert [record.client_order_id for record in records] == ["a", "m"]
    assert checks == []


def test_a_concurrent_asset_read_still_rejects_refused_keys() -> None:
    from test_execution import AAPL, MSFT, Harness, alpaca_error, leg, submission

    from alpaca_connectors.account.credentials import AlpacaCredentialsRejectedError
    from alpaca_connectors.execution.services import _resolve_assets

    harness = Harness()

    def unauthorized(key):
        raise alpaca_error(401, "unauthorized", 40110000)

    harness.client.get_asset = unauthorized
    with pytest.raises(AlpacaCredentialsRejectedError):
        _resolve_assets(
            harness.deps,
            submission(leg("a", AAPL, "AAPL", "buy", 1), leg("m", MSFT, "MSFT", "sell", 1)),
        )


def _waiting(barrier: threading.Barrier, call):
    """``call`` that first waits for the barrier's other parties: read in turn, it times out."""

    def waited(*args, **kwargs):
        barrier.wait()
        return call(*args, **kwargs)

    return waited


def test_a_submission_reads_its_registration_batch_and_registered_assets_together() -> None:
    from test_execution import ACCOUNT_UID, MSFT, REGISTRATION, Harness, leg, submission

    from alpaca_connectors.execution import services

    harness = Harness()
    together = threading.Barrier(3, timeout=5)
    harness.ledger.get_batch = _waiting(together, harness.ledger.get_batch)
    harness.ledger.registered_asset_identifiers = _waiting(
        together, harness.ledger.registered_asset_identifiers
    )
    with patch.object(
        services,
        "load_account_registration",
        side_effect=_waiting(together, lambda uid: dict(REGISTRATION)),
    ):
        preflight = services.preflight_order_batch(
            ACCOUNT_UID, submission(leg("m", MSFT, "MSFT", "sell", 1)), deps=harness.deps
        )
    assert preflight.allowed, preflight.blockers


def test_an_unknown_account_is_refused_before_the_batch_read_fails() -> None:
    from test_execution import ACCOUNT_UID, Harness

    from alpaca_connectors.execution import services

    harness = Harness()
    harness.ledger.get_batch = lambda batch_id: (_ for _ in ()).throw(RuntimeError("down"))
    with patch.object(services, "load_account_registration", side_effect=LookupError("gone")):
        with pytest.raises(LookupError):
            services.sync_order_batch(ACCOUNT_UID, "HUNCH_BATCH__1", deps=harness.deps)


def test_a_batch_cancels_its_open_orders_together() -> None:
    from test_execution import AAPL, ACCOUNT_UID, MSFT, REGISTRATION, Harness, leg, submission

    from alpaca_connectors.execution import services

    harness = Harness()
    with patch.object(services, "load_account_registration", return_value=dict(REGISTRATION)):
        services.submit_order_batch(
            ACCOUNT_UID,
            submission(leg("a", AAPL, "AAPL", "buy", 1), leg("m", MSFT, "MSFT", "buy", 1)),
            deps=harness.deps,
        )
        harness.client.cancel_order_by_id = _waiting(
            threading.Barrier(2, timeout=5), harness.client.cancel_order_by_id
        )
        result = services.cancel_order_batch(ACCOUNT_UID, "HUNCH_BATCH__1", deps=harness.deps)
    assert result.message == "Cancellation requested for 2 orders."
    assert {order.status for order in result.orders} == {"cancelled"}


def test_fills_ensure_cash_and_publish_the_snapshot_together_after_reservation() -> None:
    from test_execution import ACCOUNT_UID, MSFT, REGISTRATION, Harness, leg, submission

    from alpaca_connectors.execution import services

    harness = Harness()
    harness.client.fill_on_lookup["m"] = 401.0
    # Reserve the orders before placement. After fills, capture holdings and ensure cash together.
    together = threading.Barrier(2, timeout=5)
    harness.ledger.ensure_cash_asset = _waiting(together, harness.ledger.ensure_cash_asset)
    harness.deps.capture_holdings = _waiting(together, harness.deps.capture_holdings)
    target = SimpleNamespace(position_set_uid="set", positions=[])
    harness.deps.read_target = lambda: target
    with patch.object(services, "load_account_registration", return_value=dict(REGISTRATION)):
        result = services.submit_order_batch(
            ACCOUNT_UID, submission(leg("m", MSFT, "MSFT", "sell", 1)), deps=harness.deps
        )
    assert result.status == "filled" and result.holdings_set_uid == "set-1"
    # The target read alongside the capture is the one the allocation sizes.
    assert harness.targets == [target]
    assert harness.ledger.batches["HUNCH_BATCH__1"].metadata_json["holdings_set_uid"] == "set-1"


def test_a_portfolio_runs_inputs_are_read_in_two_steps() -> None:
    import datetime as dt

    from alpaca_connectors.portfolios import execution

    configuration = SimpleNamespace(
        uid=uuid.UUID(int=1),
        rebalance_configuration_uid=uuid.UUID(int=2),
        signal_definition_uid=uuid.UUID(int=3),
        bars_configuration_uid=None,
    )
    bars = SimpleNamespace(
        uid=uuid.UUID(int=4), enabled=True, frequency_id="1d", feed="sip", adjustment="all"
    )
    first = dt.datetime(2026, 11, 20, 15, tzinfo=dt.UTC)
    signal_uid = "signal-of-key"
    # Read one after another, either barrier times out.
    by_configuration = threading.Barrier(3, timeout=5)
    by_inputs = threading.Barrier(2, timeout=5)
    with (
        patch("alpaca_connectors.runtime.start_markets_engine"),
        patch(
            "alpaca_connectors.portfolios.configurations.rebalance_configurations_by_uids",
            _waiting(
                by_configuration,
                lambda uids: {str(uuid.UUID(int=2)): SimpleNamespace(strategy="immediate_signal")},
            ),
        ),
        patch(
            "alpaca_connectors.market_data.configurations.portfolio_bar_configurations",
            _waiting(by_configuration, lambda uids: {str(uuid.UUID(int=1)): bars}),
        ),
        patch(
            "alpaca_connectors.portfolios.signal_definitions.signal_definitions_by_uids",
            _waiting(
                by_configuration,
                lambda uids: {str(uuid.UUID(int=3)): SimpleNamespace(signal_key="key")},
            ),
        ),
        patch(
            "alpaca_connectors.portfolios.signal_definitions.signal_uid_for_key",
            return_value=signal_uid,
        ),
        patch(
            "alpaca_connectors.portfolios.signal_observations."
            "read_signal_observation_bounds_by_signal",
            _waiting(
                by_inputs,
                lambda uids: {
                    signal_uid: SimpleNamespace(
                        first_observation_at=first, last_observation_at=first
                    )
                },
            ),
        ),
        patch.object(
            execution,
            "resolve_alpaca_bars_tables",
            _waiting(
                by_inputs,
                lambda profiles: {("1d", "sip", "all"): SimpleNamespace(uid="bars-table")},
            ),
        ),
    ):
        resolved = execution._resolve_inputs([configuration])
    inputs = resolved[str(uuid.UUID(int=1))]
    assert inputs.signal_uid == signal_uid and inputs.signal_start_time == first
    assert inputs.source_time_index_meta_table_uid == "bars-table"
