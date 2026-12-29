"""A signal's published observations, read from Markets (ADR 0031, decision 6).

Signal weights are Markets' own rows; this application reads them through the ms-markets recipe
``signal_history`` (``markets_api.signal_bounds`` and ``markets_api.latest_signal_observations``)
and keeps only what is its own: the limits of its routes, and the join of each asset to its Alpaca
symbol and name, read from this application's Alpaca details.
"""

from __future__ import annotations

from collections.abc import Sequence

from ms_markets_connectors.services import signal_observations as _shared_signal_observations
from ms_markets_connectors.services.signal_observations import (
    MAX_SIGNAL_OBSERVATIONS,
    SignalObservationAsset,
    SignalObservationMatrix,
)

from alpaca_connectors.markets_api import SignalObservationBounds


def read_signal_observation_bounds_by_signal(
    signal_uids: Sequence[str],
) -> dict[str, SignalObservationBounds]:
    from alpaca_connectors.markets_api import signal_bounds

    return _shared_signal_observations.read_signal_observation_bounds_by_signal(
        signal_uids, signal_bounds=signal_bounds
    )


def read_signal_observation_bounds(*, signal_uid: str) -> SignalObservationBounds:
    return _shared_signal_observations.read_signal_observation_bounds(
        signal_uid=signal_uid,
        provider_read_signal_observation_bounds_by_signal=read_signal_observation_bounds_by_signal,
    )


def read_signal_observation_matrix(
    *,
    signal_uid: str,
    observation_limit: int = MAX_SIGNAL_OBSERVATIONS,
) -> SignalObservationMatrix:
    from alpaca_connectors.assets.resolution import alpaca_details_by_identifier
    from alpaca_connectors.markets_api import latest_signal_observations

    return _shared_signal_observations.read_signal_observation_matrix(
        signal_uid=signal_uid,
        observation_limit=observation_limit,
        details_by_identifier=alpaca_details_by_identifier,
        latest_signal_observations=latest_signal_observations,
    )


__all__ = [
    "MAX_SIGNAL_OBSERVATIONS",
    "SignalObservationAsset",
    "SignalObservationBounds",
    "SignalObservationMatrix",
    "read_signal_observation_bounds",
    "read_signal_observation_bounds_by_signal",
    "read_signal_observation_matrix",
]
