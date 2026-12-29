"""API shaping for durable analytical portfolio configurations.

Every configuration runs on the portfolio Job declared in the repository workflow (ADR 0013). A
portfolio belongs to one account and follows one of its account's signal definitions (ADR 0028);
it is built from the weights an application provides (ADR 0024, ADR 0027) and is created,
changed, paused, given weights or deleted only by its owner, the account's owner.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any

from ms_markets_connectors.contracts.resources import (
    PortfolioJobRunAcceptedResponse,
    PortfolioJobRunResponse,
    PortfolioPublishedWeightsResponse,
    PortfolioRebalanceConfigurationResponse,
    PortfolioRebalanceConfigurationUpdateRequest,
    SignalObservationsResponse,
)
from ms_markets_connectors.fastapi import portfolios as _shared_portfolios
from ms_markets_connectors.fastapi.portfolios import (
    _published_response,
    _rebalance_response,
    observations_response,
)
from ms_markets_connectors.fastapi.resources import collection_response

from alpaca_connectors.account.ownership import AccountOwner
from alpaca_connectors.operations import (
    configuration_job_state,
    launch_portfolio_job,
    list_configuration_runs,
)
from alpaca_connectors.portfolios import (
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
from alpaca_connectors.provider_identity import VENUE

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
    from alpaca_connectors.market_data.configurations import portfolio_bar_configurations
    from alpaca_connectors.portfolios.signal_definitions import signal_definitions_by_uids

    return _shared_portfolios._responses(
        rows,
        rebalance_configurations=rebalance_configurations,
        definitions=definitions,
        own_bars=own_bars,
        portfolio_bar_configurations=portfolio_bar_configurations,
        signal_definitions_by_uids=signal_definitions_by_uids,
        PortfolioConfigurationResponse=PortfolioConfigurationResponse,
        configuration_job_state=configuration_job_state,
        job_fields=job_fields,
        portfolio_signal_uid=portfolio_signal_uid,
        rebalance_configurations_by_uids=rebalance_configurations_by_uids,
    )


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
    from alpaca_connectors.account.services import get_account_registration
    from alpaca_connectors.market_data.configurations import (
        get_bar_configuration,
        portfolio_bar_configuration,
    )
    from alpaca_connectors.portfolios.provided_weights import (
        ended_portfolio_account_uid,
        provided_portfolio_unique_identifier,
    )
    from alpaca_connectors.portfolios.rebalance_schedule import portfolio_rebalance_times
    from alpaca_connectors.portfolios.signal_assets import assets_for_signals
    from alpaca_connectors.portfolios.signal_observations import read_signal_observation_bounds

    return _shared_portfolios.get_configuration_detail(
        configuration_uid,
        observation_limit=observation_limit,
        ports=_shared_portfolios.GetConfigurationDetailPorts(
            get_account_registration=get_account_registration,
            get_bar_configuration=get_bar_configuration,
            portfolio_bar_configuration=portfolio_bar_configuration,
            ended_portfolio_account_uid=ended_portfolio_account_uid,
            provided_portfolio_unique_identifier=provided_portfolio_unique_identifier,
            portfolio_rebalance_times=portfolio_rebalance_times,
            assets_for_signals=assets_for_signals,
            read_signal_observation_bounds=read_signal_observation_bounds,
            PortfolioConfigurationDetailResponse=PortfolioConfigurationDetailResponse,
            get_portfolio_configuration=get_portfolio_configuration,
            get_rebalance_configuration=get_rebalance_configuration,
            read_portfolio_history=read_portfolio_history,
            responses=_responses,
            venue=VENUE,
        ),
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
    from alpaca_connectors.portfolios.rebalance_schedule import configuration_rebalance_times

    return _shared_portfolios._first_rebalance(
        created, configuration_rebalance_times=configuration_rebalance_times
    )


def _created_response(created: Any) -> PortfolioConfigurationResponse:
    return _shared_portfolios._created_response(created, responses=_responses)


def _held_inputs(created: Any) -> Any:
    from alpaca_connectors.portfolios.execution import HeldPortfolioInputs
    from alpaca_connectors.portfolios.signal_observations import SignalObservationBounds

    return _shared_portfolios._held_inputs(
        created,
        HeldPortfolioInputs=HeldPortfolioInputs,
        SignalObservationBounds=SignalObservationBounds,
    )


def _start_first_run(
    created: Any,
) -> tuple[PortfolioJobRunAcceptedResponse | None, str | None]:
    return _shared_portfolios._start_first_run(
        created,
        accepted_run=accepted_run,
        launch_portfolio_job=launch_portfolio_job,
        held_inputs=_held_inputs,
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


def configuration_weights(configuration_uid: str, *, limit: int) -> SignalObservationsResponse:
    from alpaca_connectors.portfolios import read_signal_observation_matrix

    return _shared_portfolios.configuration_weights(
        configuration_uid,
        limit=limit,
        read_signal_observation_matrix=read_signal_observation_matrix,
        get_portfolio_configuration=get_portfolio_configuration,
        portfolio_signal_uid=portfolio_signal_uid,
    )


def run_configuration(configuration_uid: str) -> PortfolioJobRunAcceptedResponse:
    return PortfolioJobRunAcceptedResponse.model_validate(
        accepted_run(launch_portfolio_job(configuration_uid))
    )


def configuration_runs(configuration_uid: str, *, limit: int) -> list[PortfolioJobRunResponse]:
    from alpaca_connectors.portfolios.provided_weights import provided_portfolio_unique_identifier
    from alpaca_connectors.portfolios.rebalance_schedule import (
        portfolio_rebalance_times,
        run_first_rebalance,
    )
    from alpaca_connectors.portfolios.signal_observations import read_signal_observation_bounds

    return _shared_portfolios.configuration_runs(
        configuration_uid,
        limit=limit,
        provided_portfolio_unique_identifier=provided_portfolio_unique_identifier,
        portfolio_rebalance_times=portfolio_rebalance_times,
        run_first_rebalance=run_first_rebalance,
        read_signal_observation_bounds=read_signal_observation_bounds,
        get_portfolio_configuration=get_portfolio_configuration,
        get_rebalance_configuration=get_rebalance_configuration,
        list_configuration_runs=list_configuration_runs,
        portfolio_signal_uid=portfolio_signal_uid,
    )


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
