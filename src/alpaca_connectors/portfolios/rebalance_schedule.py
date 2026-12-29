"""When a portfolio's first rebalance is (issue #41), and when its latest weights take effect.

A portfolio has weights only from its first rebalance: a run before it succeeds with no weights,
and a sync of an account that targets the portfolio finds none. Both say so, with its time. The
same rule says when every later set of weights takes effect; until then the portfolio holds the
previous ones. Callers read both times, and whether Markets holds them, as fields (issue #48):
the configuration's detail, the provided-weights create, the weights route, the run history and a
sync whose allocation waits for a first rebalance.

A trade happens at the next observed price (ms-markets ADR 0058). The strategy's moment is the
signal's first observation for ``immediate_signal``, and the first configured event at or after
it for ``calendar_event_signal`` (NYSE ``market_close`` by default, ADR 0009). The earliest moment
is that moment while the calendar is in session, otherwise the next open; each asset then trades
at its first price observed at or after it, strictly after the signal, inside a session. This
application's prices are daily Alpaca bars, stamped at the session's close, so the first
rebalance is the first session close at or after the earliest moment and after the signal.

The events are the stored calendar's sessions from ms-markets (``Calendar.sessions``), selected as
``CalendarEventSignal`` selects them: the configured event of the configured session, moved by the
offset, on the configured weekday when the cadence is weekly.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from ms_markets_connectors.services import rebalance_schedule as _shared_rebalance_schedule
from ms_markets_connectors.services.rebalance_schedule import (
    FIRST_REBALANCE_SEARCH_DAYS,
    PendingFirstRebalance,
    PortfolioRebalanceTimes,
    describe_event,
    first_rebalance_event,
    first_trade_at,
    rebalance_state,
    recorded_rebalance_state,
    run_first_rebalance,
)

# A configured event follows the first weights within a week for a weekly cadence; three weeks
# also cover a run of holidays.


def first_rebalance_at(rebalance: Any, *, starts_at: dt.datetime) -> dt.datetime | None:
    from alpaca_connectors.assets.calendars import ensure_trading_calendar

    return _shared_rebalance_schedule.first_rebalance_at(
        rebalance, starts_at=starts_at, ensure_trading_calendar=ensure_trading_calendar
    )


def first_rebalance_state(
    rebalance: Any,
    *,
    starts_at: dt.datetime,
    at: dt.datetime,
) -> dict[str, Any]:
    return _shared_rebalance_schedule.first_rebalance_state(
        rebalance, starts_at=starts_at, at=at, provider_first_rebalance_at=first_rebalance_at
    )


def portfolio_rebalance_times(
    rebalance: Any,
    *,
    first_observation_at: dt.datetime | None,
    last_observation_at: dt.datetime | None,
    portfolio_identifier: str | None,
    weights_effective: bool = True,
) -> PortfolioRebalanceTimes:
    from alpaca_connectors.markets_api import portfolio_weights_bounds

    return _shared_rebalance_schedule.portfolio_rebalance_times(
        rebalance,
        first_observation_at=first_observation_at,
        last_observation_at=last_observation_at,
        portfolio_identifier=portfolio_identifier,
        weights_effective=weights_effective,
        portfolio_weights_bounds=portfolio_weights_bounds,
        provider_first_rebalance_at=first_rebalance_at,
    )


def configuration_rebalance_times(
    configuration: Any,
    *,
    rebalance: Any = None,
    weights_effective: bool = True,
) -> PortfolioRebalanceTimes:
    from alpaca_connectors.portfolios.configurations import get_rebalance_configuration
    from alpaca_connectors.portfolios.provided_weights import (
        portfolio_signal_uid,
        provided_portfolio_unique_identifier,
    )
    from alpaca_connectors.portfolios.signal_observations import read_signal_observation_bounds

    return _shared_rebalance_schedule.configuration_rebalance_times(
        configuration,
        rebalance=rebalance,
        weights_effective=weights_effective,
        get_rebalance_configuration=get_rebalance_configuration,
        portfolio_signal_uid=portfolio_signal_uid,
        provided_portfolio_unique_identifier=provided_portfolio_unique_identifier,
        read_signal_observation_bounds=read_signal_observation_bounds,
        provider_portfolio_rebalance_times=portfolio_rebalance_times,
    )


def pending_first_rebalance(
    portfolio_identifier: str, *, portfolio_uid: str
) -> PendingFirstRebalance | None:
    from alpaca_connectors.portfolios.configurations import (
        get_portfolio_configuration,
        get_rebalance_configuration,
    )
    from alpaca_connectors.portfolios.provided_weights import (
        configuration_uid_from_portfolio_identifier,
        portfolio_signal_uid,
    )
    from alpaca_connectors.portfolios.signal_observations import read_signal_observation_bounds

    return _shared_rebalance_schedule.pending_first_rebalance(
        portfolio_identifier,
        portfolio_uid=portfolio_uid,
        get_portfolio_configuration=get_portfolio_configuration,
        get_rebalance_configuration=get_rebalance_configuration,
        configuration_uid_from_portfolio_identifier=configuration_uid_from_portfolio_identifier,
        portfolio_signal_uid=portfolio_signal_uid,
        read_signal_observation_bounds=read_signal_observation_bounds,
        provider_first_rebalance_at=first_rebalance_at,
    )


__all__ = [
    "FIRST_REBALANCE_SEARCH_DAYS",
    "PendingFirstRebalance",
    "PortfolioRebalanceTimes",
    "configuration_rebalance_times",
    "describe_event",
    "first_rebalance_at",
    "first_rebalance_event",
    "first_rebalance_state",
    "first_trade_at",
    "pending_first_rebalance",
    "portfolio_rebalance_times",
    "rebalance_state",
    "recorded_rebalance_state",
    "run_first_rebalance",
]
