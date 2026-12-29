from __future__ import annotations

import datetime as dt
import uuid
from types import SimpleNamespace
from unittest.mock import patch

from ms_markets_connectors.contracts.resources import (
    ConfigurationJobResponse,
)

from alpaca_connectors.api.app.schemas import (
    PortfolioConfigurationDetailResponse,
    PortfolioConfigurationResponse,
)
from alpaca_connectors.api.app.services import portfolio_configurations as portfolio_service
from alpaca_connectors.portfolios import (
    AlpacaPortfolioConfiguration,
    PortfolioRebalanceConfiguration,
)

CONFIGURATION_UID = "11111111-1111-4111-8111-111111111111"
BARS_CONFIGURATION_UID = "33333333-3333-4333-8333-333333333333"
REBALANCE_CONFIGURATION_UID = "44444444-4444-4444-8444-444444444444"
JOB_UID = "55555555-5555-4555-8555-555555555555"
ACCOUNT_UID = "88888888-8888-4888-8888-888888888888"
DEFINITION_UID = "99999999-9999-4999-8999-999999999999"


def response() -> PortfolioConfigurationResponse:
    now = dt.datetime(2026, 9, 5, 10, tzinfo=dt.UTC)
    return PortfolioConfigurationResponse(
        uid=CONFIGURATION_UID,
        name="Daily analytical portfolio",
        description="NYSE-close portfolio backtest.",
        signal_uid="signal-uid",
        bars_configuration_uid=BARS_CONFIGURATION_UID,
        rebalance_configuration_uid=REBALANCE_CONFIGURATION_UID,
        rebalance_strategy="calendar_event_signal",
        portfolio_uid=None,
        scheduled=True,
        job_uid=JOB_UID,
        upsample_frequency_id="1d",
        intraday_bar_interpolation_rule="ffill",
        valuation_column="close",
        valuation_maximum_staleness_seconds=86_400,
        fail_on_missing_prices=True,
        commission_fee=0.00018,
        job=ConfigurationJobResponse(
            uid=JOB_UID,
            schedule_type="crontab",
            schedule_every=None,
            schedule_period=None,
            schedule_expression="0 2 * * *",
            schedule_timezone="UTC",
            schedule_timezone_explicit=True,
            schedule_start_time=None,
            cpu_request="0.25",
            memory_request="0.5",
            max_runtime_seconds=3600,
            spot=False,
            image_status="ready",
            automatic_deployment=True,
        ),
        latest_run_status=None,
        latest_run_at=None,
        created_at=now,
        updated_at=now,
    )


def rebalance_row() -> PortfolioRebalanceConfiguration:
    now = dt.datetime(2026, 9, 5, 12, tzinfo=dt.UTC)
    return PortfolioRebalanceConfiguration.model_validate(
        {
            "uid": uuid.UUID(REBALANCE_CONFIGURATION_UID),
            "name": "NYSE close",
            "description": "Use the latest weights observed at each NYSE close.",
            "strategy": "calendar_event_signal",
            "calendar_identifier": "NYSE",
            "session_label": "regular",
            "rebalance_event": "market_close",
            "event_offset_seconds": 0,
            "rebalance_cadence": "every_session",
            "rebalance_weekday": 0,
            "created_at": now,
            "updated_at": now,
        }
    )


def portfolio_row() -> AlpacaPortfolioConfiguration:
    now = dt.datetime(2026, 9, 5, 12, tzinfo=dt.UTC)
    return AlpacaPortfolioConfiguration.model_validate(
        {
            "uid": uuid.UUID(CONFIGURATION_UID),
            "name": "Daily analytical portfolio",
            "description": "NYSE-close portfolio backtest.",
            "owner_gateway_uid": "owner-uid",
            "owner_user_uid": "owner-uid",
            "account_uid": uuid.UUID(ACCOUNT_UID),
            "signal_definition_uid": uuid.UUID(DEFINITION_UID),
            "bars_configuration_uid": None,
            "rebalance_configuration_uid": uuid.UUID(REBALANCE_CONFIGURATION_UID),
            "portfolio_uid": None,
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
    )


def test_portfolio_detail_route_loads_latest_100_observations(api_client) -> None:
    detail = PortfolioConfigurationDetailResponse.model_validate(
        {
            **response().model_dump(mode="json"),
            "provided_weights": {
                "signal_uid": "signal-uid",
                "first_observation_at": None,
                "last_observation_at": None,
                "asset_count": 0,
            },
            "linked_bars": {
                "name": "Daily portfolio bars",
                "description": None,
                "enabled": True,
                "scheduled": True,
                "account_name": "Paper account",
                "account_environment": "paper",
                "asset_source": "portfolios",
                "asset_source_name": "Every asset of the live portfolios that use these prices",
                "asset_count": None,
                "frequency_id": "1d",
                "feed": "sip",
                "adjustment": "all",
            },
            "linked_rebalance": {
                "name": "NYSE close",
                "description": None,
                "strategy": "calendar_event_signal",
                "calendar_identifier": "NYSE",
                "session_label": "regular",
                "rebalance_event": "market_close",
                "event_offset_seconds": 0,
                "rebalance_cadence": "every_session",
                "rebalance_weekday": 0,
            },
            "canonical_portfolio": {
                "materialized": True,
                "description": None,
                "calendar_name": "US equities",
                "calendar_type": "exchange",
                "calendar_timezone": "America/New_York",
                "calendar_valid_from": "2018-01-01",
                "calendar_valid_to": "2027-01-01",
                "backtest_price_column": "close",
                "observation_count": 0,
                "total_observation_count": 0,
                "history_window_truncated": False,
                "latest_observation_at": None,
                "latest_close": None,
                "latest_period_return": None,
                "performance": {
                    "methodology": "empyrical-reloaded",
                    "frequency": "daily",
                    "annualization_factor": 252,
                    "risk_free_rate": 0.0,
                    "observation_count": 0,
                    "return_observation_count": 0,
                    "period_start": None,
                    "period_end": None,
                    "total_return": None,
                    "annualized_return": None,
                    "annualized_volatility": None,
                    "sharpe_ratio": None,
                    "sortino_ratio": None,
                    "max_drawdown": None,
                    "calmar_ratio": None,
                    "best_period_return": None,
                    "worst_period_return": None,
                    "positive_period_ratio": None,
                },
                "observations": [],
            },
        }
    )
    with patch(
        "alpaca_connectors.api.app.routers.portfolio_configurations.get_configuration_detail",
        return_value=detail,
    ) as get_detail:
        result = api_client.get(
            f"/v1/portfolio-configurations/{CONFIGURATION_UID}?observation_limit=100"
        )

    assert result.status_code == 200
    assert result.json()["provided_weights"]["signal_uid"] == "signal-uid"
    assert "linked_signal" not in result.json()
    get_detail.assert_called_once_with(CONFIGURATION_UID, observation_limit=100)


def test_only_the_accounts_owner_creates_its_portfolio(api_client, local_caller) -> None:
    """ADR 0028: the account's owner creates its portfolios, which follow one of its signals."""
    body = {
        "name": "Momentum basket",
        "account_uid": ACCOUNT_UID,
        "signal_definition_uid": DEFINITION_UID,
        "rebalance_configuration_uid": REBALANCE_CONFIGURATION_UID,
        "bars": {"feed": "iex", "adjustment": "raw"},
    }
    accounts = "alpaca_connectors.api.app.services.accounts.get_account_registration"
    owned = {"account_uid": ACCOUNT_UID, "owner_gateway_uid": "x", "owner_user_uid": "x"}
    with (
        patch(accounts, return_value=owned),
        patch.object(portfolio_service, "create_portfolio") as create,
    ):
        refused = api_client.post("/v1/portfolio-configurations", json=body)
    assert refused.status_code == 409
    assert refused.json()["detail"]["code"] == "account_owned_by_another"
    create.assert_not_called()

    owned = {**owned, "owner_gateway_uid": local_caller.uid, "owner_user_uid": local_caller.uid}
    with (
        patch(accounts, return_value=owned),
        patch.object(
            portfolio_service, "create_portfolio", side_effect=LookupError("stop")
        ) as create,
    ):
        api_client.post("/v1/portfolio-configurations", json=body)
    kwargs = create.call_args.kwargs
    assert (kwargs["account_uid"], kwargs["signal_definition_uid"]) == (ACCOUNT_UID, DEFINITION_UID)
    assert (kwargs["bars"]["feed"], kwargs["bars"]["adjustment"]) == ("iex", "raw")
    assert "bars_configuration_uid" not in kwargs


def _run(uid: int, status: str, started: dt.datetime | None):
    from alpaca_connectors.operations import ConfigurationJobRun

    other = "77777777-7777-4777-8777-777777777777"
    return ConfigurationJobRun(
        uid=str(uuid.UUID(int=uid)),
        job_uid=JOB_UID,
        job_name="Alpaca Portfolio",
        configuration_uid=CONFIGURATION_UID,
        status=status,
        execution_start=started,
        execution_end=None,
        commit_hash=None,
        runtime_image_uid=None,
        runtime_image_digest=None,
        command_args=["--configuration-uid", CONFIGURATION_UID, "--configuration-uid", other],
        logs_url=None,
        failure_message="The scheduled portfolio run failed." if status == "FAILED" else None,
        # A tick's run carries several configurations; this field stays internal.
        configuration_uids=(CONFIGURATION_UID, other),
    )


def test_each_succeeded_run_says_whether_it_reached_the_first_rebalance(api_client) -> None:
    close = dt.datetime(2026, 11, 23, 21, tzinfo=dt.UTC)
    runs = [
        _run(3, "SUCCEEDED", dt.datetime(2026, 11, 24, 2, tzinfo=dt.UTC)),
        _run(2, "FAILED", dt.datetime(2026, 11, 23, 2, tzinfo=dt.UTC)),
        _run(1, "SUCCEEDED", dt.datetime(2026, 11, 21, 14, 12, tzinfo=dt.UTC)),
    ]
    ran = portfolio_row().model_copy(update={"portfolio_uid": uuid.UUID(int=7)})
    bounds = SimpleNamespace(
        first_observation_at=dt.datetime(2026, 11, 21, 14, 11, tzinfo=dt.UTC),
        last_observation_at=dt.datetime(2026, 11, 21, 14, 11, tzinfo=dt.UTC),
    )
    with (
        patch.object(portfolio_service, "get_portfolio_configuration", return_value=ran),
        patch.object(
            portfolio_service, "get_rebalance_configuration", return_value=rebalance_row()
        ),
        patch.object(portfolio_service, "list_configuration_runs", return_value=runs) as listed,
        patch.object(portfolio_service, "portfolio_signal_uid", return_value="signal-uid"),
        patch(
            "alpaca_connectors.portfolios.signal_observations.read_signal_observation_bounds",
            return_value=bounds,
        ),
        patch(
            "alpaca_connectors.portfolios.rebalance_schedule.first_rebalance_at",
            return_value=close,
        ) as calendar,
        patch(
            "alpaca_connectors.markets_api.portfolio_weights_bounds",
            return_value=SimpleNamespace(row_count=0, last_time=None),
        ),
    ):
        result = api_client.get(f"/v1/portfolio-configurations/{CONFIGURATION_UID}/runs?limit=3")

    assert result.status_code == 200, result.text
    assert listed.call_args.kwargs == {"kind": "portfolio", "limit": 3}
    # One calendar read for all of them: only the first rebalance is asked.
    calendar.assert_called_once()
    newest, failed, first = result.json()
    assert "configuration_uids" not in newest
    assert newest["command_args"] == runs[0].command_args
    # Started after the first rebalance, and Markets holds no weights: no run recorded it.
    assert newest["first_rebalance"]["rebalanced"] is False
    assert newest["first_rebalance"]["first_rebalance_at"] == "2026-11-23T21:00:00Z"
    assert "no run has recorded that rebalance" in newest["first_rebalance"]["message"]
    assert failed["first_rebalance"] is None
    # The first run, right after the create on Saturday: nothing yet, and why.
    assert first["first_rebalance"] == {
        "rebalanced": False,
        "first_rebalance_at": "2026-11-23T21:00:00Z",
        "message": (
            "No rebalance yet: the portfolio's first rebalance is at 2026-11-23T21:00:00+00:00 "
            "(NYSE market_close). It has weights after a run at or after that time."
        ),
    }
