"""API shaping for durable analytical portfolio configurations.

Every configuration runs on the portfolio Job declared in the repository workflow (ADR 0013). A
portfolio belongs to one account and follows one of its account's signal definitions (ADR 0028);
it is built from the weights an application provides (ADR 0024, ADR 0027) and is created,
changed, paused, given weights or deleted only by its owner, the account's owner.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import asdict
from typing import Any

from ms_markets_connectors.contracts.resources import (
    PortfolioJobRunAcceptedResponse,
    PortfolioJobRunResponse,
    PortfolioPublishedWeightsResponse,
    PortfolioRebalanceConfigurationResponse,
    PortfolioRebalanceConfigurationUpdateRequest,
    PublishedWeightsResponse,
    SignalObservationAssetResponse,
    SignalObservationsResponse,
)
from ms_markets_connectors.fastapi.resources import collection_response

from alpaca_connectors.account.ownership import AccountOwner
from alpaca_connectors.operations import (
    configuration_job_state,
    launch_portfolio_job,
    list_configuration_runs,
)
from alpaca_connectors.portfolios import (
    PortfolioRebalanceConfiguration,
    create_rebalance_configuration,
    delete_rebalance_configuration,
    get_portfolio_configuration,
    get_rebalance_configuration,
    list_portfolio_configurations,
    list_rebalance_configurations,
    read_portfolio_history,
    rebalance_configurations_by_uids,
    update_portfolio_configuration,
    update_rebalance_configuration,
)
from alpaca_connectors.portfolios.provided_weights import (
    create_portfolio,
    create_provided_weights_portfolio,
    end_portfolio_configuration,
    give_portfolio_weights,
    portfolio_signal_uid,
    require_portfolio_owner,
)

from ..schemas import (
    PortfolioConfigurationDetailResponse,
    PortfolioConfigurationResponse,
    PortfolioConfigurationUpdateRequest,
    PortfolioCreateRequest,
    PortfolioCreateResponse,
    PortfolioRebalanceConfigurationCreateRequest,
    PortfolioWeightsRequest,
    ProvidedWeightsPortfolioCreateRequest,
    ProvidedWeightsPortfolioCreateResponse,
)
from .configuration_jobs import accepted_run, job_fields

logger = logging.getLogger(__name__)


def _responses(
    rows: list[Any],
    *,
    rebalance_configurations: Mapping[str, Any] | None = None,
    definitions: Mapping[str, Any] | None = None,
    own_bars: Mapping[str, Any] | None = None,
) -> list[PortfolioConfigurationResponse]:
    """Shape configuration rows, with one read per kind of what they name.

    A caller that already holds a kind (a create, which just wrote them) passes it, keyed by UID
    (``own_bars`` by configuration UID), and that kind is not read (issue #46).
    """
    from alpaca_connectors.market_data.configurations import portfolio_bar_configurations
    from alpaca_connectors.portfolios.signal_definitions import signal_definitions_by_uids

    if not rows:
        return []
    state = configuration_job_state("portfolio", [row.uid for row in rows])
    if rebalance_configurations is None:
        rebalance_uids = list(dict.fromkeys(str(row.rebalance_configuration_uid) for row in rows))
        rebalance_configurations = rebalance_configurations_by_uids(rebalance_uids)
    if definitions is None:
        definitions = signal_definitions_by_uids(row.signal_definition_uid for row in rows)
    if own_bars is None:
        own_bars = portfolio_bar_configurations([row.uid for row in rows])
    responses: list[PortfolioConfigurationResponse] = []
    for row in rows:
        rebalance_configuration = rebalance_configurations.get(str(row.rebalance_configuration_uid))
        if rebalance_configuration is None:
            raise RuntimeError(
                f"Portfolio configuration {row.uid!s} has an unresolved required relationship."
            )
        # The owner pair stays internal: it can name a gateway's person (ADR 0019).
        values = row.model_dump(mode="json", exclude={"owner_gateway_uid", "owner_user_uid"})
        bars = own_bars.get(str(row.uid))
        definition = definitions.get(str(row.signal_definition_uid))
        responses.append(
            PortfolioConfigurationResponse.model_validate(
                {
                    **values,
                    "adopted": row.adopted,
                    "bars_configuration_uid": (
                        str(bars.uid) if bars is not None else values["bars_configuration_uid"]
                    ),
                    "signal_uid": portfolio_signal_uid(row, definitions=definitions),
                    "key": definition.key if definition is not None else None,
                    "rebalance_strategy": rebalance_configuration.strategy,
                    **job_fields(
                        state.job,
                        state.latest_runs.get(str(row.uid)),
                        dispatcher=state.dispatcher,
                    ),
                }
            )
        )
    return responses


def list_configurations(
    *,
    limit: int,
    offset: int,
    search: str | None,
    ordering: str,
    account_uid: str | None = None,
    signal_definition_uid: str | None = None,
    key: str | None = None,
    uids: list[str] | None = None,
):
    rows, total = list_portfolio_configurations(
        limit=limit,
        offset=offset,
        search=search,
        account_uids=[account_uid] if account_uid is not None else None,
        signal_definition_uid=signal_definition_uid,
        key=key,
        ordering=ordering,
        uids=uids,
    )
    return collection_response(
        items=_responses(rows),
        total=total,
        limit=limit,
        offset=offset,
    )


def get_configuration(configuration_uid: str) -> PortfolioConfigurationResponse | None:
    row = get_portfolio_configuration(configuration_uid)
    return _responses([row])[0] if row is not None else None


def get_configuration_detail(
    configuration_uid: str,
    *,
    observation_limit: int,
) -> PortfolioConfigurationDetailResponse | None:
    """Resolve all business-facing portfolio detail and its latest value history."""
    from alpaca_connectors.account.services import get_account_registration
    from alpaca_connectors.market_data.configurations import (
        get_bar_configuration,
        portfolio_bar_configuration,
    )
    from alpaca_connectors.markets_api import all_together
    from alpaca_connectors.portfolios.provided_weights import (
        ended_portfolio_account_uid,
        provided_portfolio_unique_identifier,
    )
    from alpaca_connectors.portfolios.rebalance_schedule import portfolio_rebalance_times
    from alpaca_connectors.portfolios.signal_assets import assets_for_signals
    from alpaca_connectors.portfolios.signal_observations import read_signal_observation_bounds

    row = get_portfolio_configuration(configuration_uid)
    if row is None:
        return None
    base = _responses([row])[0]
    rebalance_configuration = get_rebalance_configuration(row.rebalance_configuration_uid)
    bars_configuration = (
        portfolio_bar_configuration(row.uid)
        if row.adopted
        else get_bar_configuration(row.bars_configuration_uid)
    )
    if rebalance_configuration is None or bars_configuration is None:
        raise RuntimeError(
            f"Portfolio configuration {configuration_uid!s} has an unresolved required relationship."
        )

    bounds = read_signal_observation_bounds(signal_uid=base.signal_uid)
    provided_weights = {
        "signal_uid": base.signal_uid,
        "first_observation_at": bounds.first_observation_at,
        "last_observation_at": bounds.last_observation_at,
        "asset_count": len(assets_for_signals([base.signal_uid])),
    }
    # The portfolio's account runs its bars (ADR 0028); before adoption, its former feed's did.
    account_uid = ended_portfolio_account_uid(row)
    bars_account = get_account_registration(str(account_uid)) if account_uid else None
    if bars_account is None:
        raise RuntimeError(f"Portfolio detail references missing Alpaca account {account_uid}.")
    asset_count: int | None
    if bars_configuration.asset_source == "assets":
        asset_count = len(bars_configuration.asset_uids)
        asset_source_name = f"{asset_count} explicitly selected registered assets"
    elif bars_configuration.asset_source == "portfolios":
        asset_count = None
        asset_source_name = "Every asset the portfolio's signal has published"
    else:
        asset_count = None
        asset_source_name = (
            f"Latest holdings for {bars_account['account_name']} within the trailing 30 days"
        )

    # When its weights take effect (issue #48), read while the value history is.
    history, times = all_together(
        lambda: read_portfolio_history(
            configuration_uid=configuration_uid,
            observation_limit=observation_limit,
        ),
        lambda: portfolio_rebalance_times(
            rebalance_configuration,
            first_observation_at=bounds.first_observation_at,
            last_observation_at=bounds.last_observation_at,
            portfolio_identifier=(
                provided_portfolio_unique_identifier(row.uid)
                if row.portfolio_uid is not None
                else None
            ),
        ),
    )
    observations = [
        {
            "time_index": observation.time_index,
            "close": observation.close,
            "period_return": observation.period_return,
            "calculated_close": observation.calculated_close,
            "close_time": observation.close_time,
            "cumulative_return": observation.cumulative_return,
            "drawdown": observation.drawdown,
        }
        for observation in history.observations
    ]
    performance = history.performance
    if performance is None:
        raise RuntimeError("Portfolio history did not include performance statistics.")
    latest_observation = history.observations[-1] if history.observations else None
    latest_close = (
        latest_observation.close
        if latest_observation is not None and latest_observation.close is not None
        else (latest_observation.calculated_close if latest_observation is not None else None)
    )
    return PortfolioConfigurationDetailResponse.model_validate(
        {
            **base.model_dump(mode="json"),
            "first_rebalance_at": times.first_rebalance_at,
            "first_rebalance_recorded": times.first_rebalance_recorded,
            "weights_effective_at": times.weights_effective_at,
            "weights_effective_recorded": times.weights_effective_recorded,
            "provided_weights": provided_weights,
            "linked_bars": {
                "name": bars_configuration.name,
                "description": bars_configuration.description,
                "enabled": bars_configuration.enabled,
                "scheduled": bars_configuration.scheduled,
                "account_name": bars_account["account_name"],
                "account_environment": "paper" if bars_account["is_paper"] else "live",
                "asset_source": bars_configuration.asset_source,
                "asset_source_name": asset_source_name,
                "asset_count": asset_count,
                "frequency_id": bars_configuration.frequency_id,
                "feed": bars_configuration.feed,
                "adjustment": bars_configuration.adjustment,
            },
            "linked_rebalance": {
                "name": rebalance_configuration.name,
                "description": rebalance_configuration.description,
                "strategy": rebalance_configuration.strategy,
                "calendar_identifier": rebalance_configuration.calendar_identifier,
                "session_label": rebalance_configuration.session_label,
                "rebalance_event": rebalance_configuration.rebalance_event,
                "event_offset_seconds": rebalance_configuration.event_offset_seconds,
                "rebalance_cadence": rebalance_configuration.rebalance_cadence,
                "rebalance_weekday": rebalance_configuration.rebalance_weekday,
            },
            "canonical_portfolio": {
                "materialized": history.materialized,
                "description": history.description,
                "calendar_name": history.calendar_name,
                "calendar_type": history.calendar_type,
                "calendar_timezone": history.calendar_timezone,
                "calendar_valid_from": history.calendar_valid_from,
                "calendar_valid_to": history.calendar_valid_to,
                "backtest_price_column": history.backtest_price_column,
                "observation_count": len(observations),
                "total_observation_count": history.total_observation_count,
                "history_window_truncated": (history.total_observation_count > len(observations)),
                "latest_observation_at": (
                    latest_observation.time_index if latest_observation is not None else None
                ),
                "latest_close": latest_close,
                "latest_period_return": (
                    latest_observation.period_return if latest_observation is not None else None
                ),
                "performance": {
                    "methodology": performance.methodology,
                    "frequency": performance.frequency,
                    "annualization_factor": performance.annualization_factor,
                    "risk_free_rate": performance.risk_free_rate,
                    "observation_count": performance.observation_count,
                    "return_observation_count": performance.return_observation_count,
                    "period_start": performance.period_start,
                    "period_end": performance.period_end,
                    "total_return": performance.total_return,
                    "annualized_return": performance.annualized_return,
                    "annualized_volatility": performance.annualized_volatility,
                    "sharpe_ratio": performance.sharpe_ratio,
                    "sortino_ratio": performance.sortino_ratio,
                    "max_drawdown": performance.max_drawdown,
                    "calmar_ratio": performance.calmar_ratio,
                    "best_period_return": performance.best_period_return,
                    "worst_period_return": performance.worst_period_return,
                    "positive_period_ratio": performance.positive_period_ratio,
                },
                "observations": observations,
            },
        }
    )


def _require_owner(row: Any, owner: Callable[[], AccountOwner]) -> None:
    """Refuse anyone but the portfolio's owner (ADR 0024, decision 6)."""
    require_portfolio_owner(row, owner())


def update_configuration(
    configuration_uid: str,
    request: PortfolioConfigurationUpdateRequest,
    *,
    owner: Callable[[], AccountOwner],
) -> PortfolioConfigurationResponse:
    current = get_portfolio_configuration(configuration_uid)
    if current is None:
        raise LookupError(f"Portfolio configuration {configuration_uid!s} does not exist.")
    _require_owner(current, owner)
    row = update_portfolio_configuration(
        configuration_uid,
        **request.model_dump(exclude_unset=True),
    )
    return _responses([row])[0]


def delete_configuration(
    configuration_uid: str,
    *,
    owner: Callable[[], AccountOwner],
) -> dict[str, Any]:
    """End a portfolio: retire its ms-markets `Portfolio`, then delete its configuration.

    Only its owner may end it. The answer says what became of its `Portfolio` under
    ``portfolio`` (issue #33, ADR 0027); its JobRuns and published data remain.
    """
    row = get_portfolio_configuration(configuration_uid)
    if row is None:
        raise LookupError(f"Portfolio configuration {configuration_uid!s} does not exist.")
    _require_owner(row, owner)
    return end_portfolio_configuration(row).summary()


def create_configuration(
    request: PortfolioCreateRequest,
    *,
    owner: AccountOwner,
) -> PortfolioCreateResponse:
    """Create a portfolio of an account the acting owner owns (ADR 0028, decision 3)."""
    from .accounts import require_account_owned_by

    require_account_owned_by(request.account_uid, owner)
    created = create_portfolio(
        owner=owner,
        **request.model_dump(exclude={"bars"}),
        bars=request.bars.model_dump(),
    )
    return PortfolioCreateResponse(
        configuration=_created_response(created),
        portfolio_uid=created.portfolio_uid,
        portfolio_unique_identifier=created.portfolio_unique_identifier,
        bars_configuration_uid=created.bars_configuration_uid,
    )


def create_provided_configuration(
    request: ProvidedWeightsPortfolioCreateRequest,
    *,
    owner: AccountOwner,
) -> ProvidedWeightsPortfolioCreateResponse:
    """Create a portfolio by ADR 0024's route, with the rules it had before ADR 0028.

    Hunch creates its portfolios this way. The acting owner owns the portfolio, which belongs to
    the account of the bars configuration given inline or named. An inline one runs with its
    account's keys, so its account must be one the owner may configure (ADR 0022): an account
    without an owner stays open to every caller.
    """
    from .accounts import require_owner_may_configure_account

    values = request.model_dump(
        exclude={"observations", "bars_configuration", "rebalance_configuration", "run"}
    )
    if request.bars_configuration is not None:
        require_owner_may_configure_account(request.bars_configuration.account_uid, owner)
        values["bars_configuration"] = request.bars_configuration.model_dump()
    if request.rebalance_configuration is not None:
        values["rebalance_configuration"] = request.rebalance_configuration.model_dump()
    created = create_provided_weights_portfolio(
        owner=owner,
        observations=[observation.model_dump() for observation in request.observations],
        **values,
    )
    run, run_error = None, None
    if request.run and created.created:
        run, run_error = _start_first_run(created)
    first_rebalance_at, first_rebalance_recorded = _first_rebalance(created)
    return ProvidedWeightsPortfolioCreateResponse(
        configuration=_created_response(created),
        portfolio_uid=created.portfolio_uid,
        portfolio_unique_identifier=created.portfolio_unique_identifier,
        created=created.created,
        bars_configuration_created=created.bars_configuration_created,
        rebalance_configuration_created=created.rebalance_configuration_created,
        first_rebalance_at=first_rebalance_at,
        first_rebalance_recorded=first_rebalance_recorded,
        weights=(
            _published_response(created.configuration.uid, created.published)
            if created.published is not None
            else None
        ),
        run=run,
        run_error=run_error,
    )


def _first_rebalance(created: Any) -> tuple[Any, bool]:
    """A create's first rebalance and whether it is recorded (issue #48).

    A create that created computed it with its publication, and no run can have recorded it yet.
    One that answered the portfolio a key already made reads it, with what Markets holds.
    """
    if created.created:
        return created.first_rebalance_at, False
    from alpaca_connectors.portfolios.rebalance_schedule import configuration_rebalance_times

    times = configuration_rebalance_times(
        created.configuration,
        rebalance=created.rebalance_configuration,
        weights_effective=False,
    )
    return times.first_rebalance_at, times.first_rebalance_recorded


def _created_response(created: Any) -> PortfolioConfigurationResponse:
    """A create's configuration, answered from what it wrote: only the Job state is read."""
    configuration = created.configuration
    rebalance = created.rebalance_configuration
    bars = created.bars_configuration
    return _responses(
        [configuration],
        rebalance_configurations=(
            {str(rebalance.uid): rebalance} if rebalance is not None else None
        ),
        definitions={str(created.signal_definition.uid): created.signal_definition},
        own_bars={str(configuration.uid): bars} if bars is not None else None,
    )[0]


def _held_inputs(created: Any) -> Any:
    """What a create wrote, which its first run's preflight does not read again (issue #46)."""
    from alpaca_connectors.portfolios.execution import HeldPortfolioInputs
    from alpaca_connectors.portfolios.signal_observations import SignalObservationBounds

    published = created.published
    return HeldPortfolioInputs(
        rebalance_configurations={
            str(created.rebalance_configuration.uid): created.rebalance_configuration
        },
        bars_configurations={str(created.configuration.uid): created.bars_configuration},
        definitions={str(created.signal_definition.uid): created.signal_definition},
        # The signal is the create's own, so what it published is all it holds.
        signal_bounds={
            published.signal_uid: SignalObservationBounds(
                signal_uid=published.signal_uid,
                first_observation_at=published.first_observed_at,
                last_observation_at=published.last_observed_at,
            )
        },
    )


def _start_first_run(
    created: Any,
) -> tuple[PortfolioJobRunAcceptedResponse | None, str | None]:
    """Start a new portfolio's first run, as actions/run does (issue #43).

    The portfolio already exists, so a run that does not start never fails the create: the answer
    says why, in the connector's own words, and the scheduled run covers it. Its preflight uses
    what the create wrote and reads none of it back (issue #46).
    """
    try:
        return (
            PortfolioJobRunAcceptedResponse.model_validate(
                accepted_run(
                    launch_portfolio_job(
                        created.configuration.uid,
                        configuration=created.configuration,
                        held=_held_inputs(created),
                    )
                )
            ),
            None,
        )
    except (LookupError, ValueError) as exc:
        reason = str(exc)
    except Exception as exc:  # noqa: BLE001 - the portfolio exists; the answer says why
        reason = f"The portfolio Job could not be started ({type(exc).__name__})."
    logger.warning("A created portfolio's first run did not start: %s", reason)
    return None, f"{reason} The scheduled run covers it."


def _published_response(configuration_uid: Any, published: Any) -> PublishedWeightsResponse:
    return PublishedWeightsResponse(
        configuration_uid=str(configuration_uid),
        signal_uid=published.signal_uid,
        observation_count=published.observation_count,
        asset_count=published.asset_count,
        first_observed_at=published.first_observed_at,
        last_observed_at=published.last_observed_at,
    )


def give_weights(
    configuration_uid: str,
    request: PortfolioWeightsRequest,
    *,
    owner: AccountOwner,
) -> PortfolioPublishedWeightsResponse:
    """Give a provided-weights portfolio one more observation, or several.

    The answer says when the latest of them takes effect (issue #48). No run has had them yet, so
    that rebalance is not recorded.
    """
    published = give_portfolio_weights(
        configuration_uid,
        [observation.model_dump() for observation in request.observations],
        owner=owner,
    )
    return PortfolioPublishedWeightsResponse(
        **_published_response(configuration_uid, published).model_dump(),
        weights_effective_at=published.weights_effective_at,
        weights_effective_recorded=False,
    )


def observations_response(configuration_uid: Any, matrix: Any) -> SignalObservationsResponse:
    """A portfolio's signal observation matrix as the API answers it."""
    assets = [
        SignalObservationAssetResponse(
            asset_identifier=asset.asset_identifier,
            symbol=asset.symbol,
            name=asset.name,
            weights=list(asset.weights),
        )
        for asset in matrix.assets
    ]
    return SignalObservationsResponse(
        configuration_uid=str(configuration_uid),
        signal_uid=matrix.signal_uid,
        observation_count=len(matrix.time_indexes),
        asset_count=len(assets),
        time_indexes=list(matrix.time_indexes),
        assets=assets,
    )


def configuration_weights(configuration_uid: str, *, limit: int) -> SignalObservationsResponse:
    """The stored observations of a portfolio's provided weights, newest first."""
    from alpaca_connectors.portfolios import read_signal_observation_matrix

    row = get_portfolio_configuration(configuration_uid)
    if row is None:
        raise LookupError(f"Portfolio configuration {configuration_uid!s} does not exist.")
    matrix = read_signal_observation_matrix(
        signal_uid=portfolio_signal_uid(row),
        observation_limit=limit,
    )
    return observations_response(row.uid, matrix)


def run_configuration(configuration_uid: str) -> PortfolioJobRunAcceptedResponse:
    return PortfolioJobRunAcceptedResponse.model_validate(
        accepted_run(launch_portfolio_job(configuration_uid))
    )


def configuration_runs(configuration_uid: str, *, limit: int) -> list[PortfolioJobRunResponse]:
    """The configuration's newest runs, each with the first rebalance as it saw it (issue #48).

    The runs, the portfolio's rebalance configuration and its signal's bounds are read together;
    the first rebalance and what Markets holds of it are read only when a run succeeded. A run
    that succeeded says whether it started at or after that rebalance and whether Markets holds
    its weights, as the run's summary says; any other run has none.
    """
    from alpaca_connectors.markets_api import all_together
    from alpaca_connectors.portfolios.provided_weights import provided_portfolio_unique_identifier
    from alpaca_connectors.portfolios.rebalance_schedule import (
        portfolio_rebalance_times,
        run_first_rebalance,
    )
    from alpaca_connectors.portfolios.signal_observations import read_signal_observation_bounds

    row = get_portfolio_configuration(configuration_uid)
    if row is None:
        raise LookupError(f"Portfolio configuration {configuration_uid!s} does not exist.")
    runs, rebalance, bounds = all_together(
        lambda: list_configuration_runs(row, kind="portfolio", limit=limit),
        lambda: get_rebalance_configuration(row.rebalance_configuration_uid),
        lambda: read_signal_observation_bounds(signal_uid=portfolio_signal_uid(row)),
    )
    times = None
    if rebalance is not None and any(run.status == "SUCCEEDED" for run in runs):
        times = portfolio_rebalance_times(
            rebalance,
            first_observation_at=bounds.first_observation_at,
            last_observation_at=bounds.last_observation_at,
            portfolio_identifier=(
                provided_portfolio_unique_identifier(row.uid)
                if row.portfolio_uid is not None
                else None
            ),
            weights_effective=False,
        )
    responses: list[PortfolioJobRunResponse] = []
    for run in runs:
        # A tick's run carries every configuration in ``command_args``; ``configuration_uids``
        # stays internal.
        values = {key: value for key, value in asdict(run).items() if key != "configuration_uids"}
        first_rebalance = (
            run_first_rebalance(
                rebalance, times=times, status=run.status, started_at=run.execution_start
            )
            if times is not None
            else None
        )
        responses.append(
            PortfolioJobRunResponse.model_validate({**values, "first_rebalance": first_rebalance})
        )
    return responses


def list_rebalances(
    *,
    limit: int,
    offset: int,
    search: str | None,
    ordering: str,
    uids: list[str] | None = None,
):
    rows, total = list_rebalance_configurations(
        limit=limit,
        offset=offset,
        search=search,
        ordering=ordering,
        uids=uids,
    )
    return collection_response(
        items=[_rebalance_response(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


def _rebalance_response(
    row: PortfolioRebalanceConfiguration,
) -> PortfolioRebalanceConfigurationResponse:
    """Convert the storage-domain model into the API response contract."""

    return PortfolioRebalanceConfigurationResponse.model_validate(row.model_dump(mode="json"))


def create_rebalance(
    request: PortfolioRebalanceConfigurationCreateRequest,
) -> PortfolioRebalanceConfigurationResponse:
    return _rebalance_response(create_rebalance_configuration(**request.model_dump()))


def get_rebalance(configuration_uid: str) -> PortfolioRebalanceConfigurationResponse | None:
    row = get_rebalance_configuration(configuration_uid)
    return _rebalance_response(row) if row else None


def update_rebalance(
    configuration_uid: str,
    request: PortfolioRebalanceConfigurationUpdateRequest,
) -> PortfolioRebalanceConfigurationResponse:
    return _rebalance_response(
        update_rebalance_configuration(
            configuration_uid,
            **request.model_dump(exclude_unset=True),
        )
    )


def delete_rebalance(configuration_uid: str) -> dict[str, Any]:
    return delete_rebalance_configuration(configuration_uid)


__all__ = [
    "configuration_runs",
    "configuration_weights",
    "create_provided_configuration",
    "create_rebalance",
    "delete_configuration",
    "delete_rebalance",
    "get_configuration",
    "get_configuration_detail",
    "get_rebalance",
    "give_weights",
    "list_configurations",
    "list_rebalances",
    "observations_response",
    "run_configuration",
    "update_configuration",
    "update_rebalance",
]
