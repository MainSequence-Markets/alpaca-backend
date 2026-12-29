"""The assets an account's ``AccountStockBars`` fetches on one bars profile (ADR 0033).

The asset list is stored nowhere. Each resolution derives it in bounded reads, none of them over a
time series:

1. the account's portfolio configurations, and its ``portfolios`` feeds, together; then the
   portfolios not yet adopted that name one of those feeds (ADR 0028, as amended);
2. together: those portfolios' own bars configurations, their `Portfolio` rows in one Markets read
   for ``retired_at``, and their signal definitions;
3. every asset the signals of the live portfolios on the profile ever published, from the
   signal-asset table by primary key.

A portfolio is priced by its own bars configuration, else by the feed it names. One whose bars
configuration is on another profile, or disabled, is left out; so is one whose `Portfolio` is
retired at or before the resolution time. A paused one still counts, and so does one whose
`Portfolio` does not exist yet. Feeds of explicit assets or holdings resolve to nothing here.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from typing import Any

from ms_markets_connectors.services import portfolio_scope as _shared_portfolio_scope
from ms_markets_connectors.services.portfolio_scope import (
    AccountBarsScope,
)


def retired_portfolio_uids(portfolio_uids: Sequence[str], *, at: dt.datetime) -> set[str]:
    return _shared_portfolio_scope.retired_portfolio_uids(portfolio_uids, at=at)


def _normalized_profile(frequency_id: str, feed: str, adjustment: str) -> tuple[str, str, str]:
    from alpaca_connectors.market_data.alpaca_bars_support import (
        normalize_adjustment,
        normalize_feed,
        normalize_frequency_id,
    )

    return _shared_portfolio_scope._normalized_profile(
        frequency_id,
        feed,
        adjustment,
        normalize_adjustment=normalize_adjustment,
        normalize_feed=normalize_feed,
        normalize_frequency_id=normalize_frequency_id,
    )


def resolve_account_bars_scope(
    account_uid: Any,
    profile: tuple[str, str, str],
    *,
    at: dt.datetime | None = None,
) -> AccountBarsScope:
    from alpaca_connectors.market_data.configurations import (
        bar_configurations_for_account,
        portfolio_bar_configurations,
    )
    from alpaca_connectors.portfolios.configurations import (
        portfolio_configurations_naming_any_bars,
        portfolio_configurations_of_account,
    )
    from alpaca_connectors.portfolios.provided_weights import portfolio_signal_uid
    from alpaca_connectors.portfolios.signal_assets import assets_for_signals
    from alpaca_connectors.portfolios.signal_definitions import signal_definitions_by_uids

    return _shared_portfolio_scope.resolve_account_bars_scope(
        account_uid,
        profile,
        at=at,
        bar_configurations_for_account=bar_configurations_for_account,
        portfolio_bar_configurations=portfolio_bar_configurations,
        portfolio_configurations_naming_any_bars=portfolio_configurations_naming_any_bars,
        portfolio_configurations_of_account=portfolio_configurations_of_account,
        portfolio_signal_uid=portfolio_signal_uid,
        assets_for_signals=assets_for_signals,
        signal_definitions_by_uids=signal_definitions_by_uids,
        normalized_profile=_normalized_profile,
        provider_retired_portfolio_uids=retired_portfolio_uids,
    )


__all__ = ["AccountBarsScope", "resolve_account_bars_scope", "retired_portfolio_uids"]
