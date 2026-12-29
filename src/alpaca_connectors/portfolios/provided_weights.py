"""Portfolios built from weights an application provides (ADR 0024), owned by accounts (ADR 0028).

Every portfolio of this connector is one (ADR 0027): a row of the portfolio configuration table
that belongs to one account and follows one signal definition of that account (ADR 0028). The
signal is ms-markets' ``ApplicationWeights`` with ``provider`` = this connector's namespace and the
definition's ``signal_key``. Each call that gives weights publishes one or more observations to
that signal in Markets with the ms-markets recipe ``publish_signal_weights`` (ADR 0031); Markets
writes a dropped asset at ``0`` and refuses an observation at or before the last one.

Only a portfolio's owner gives it weights, changes, pauses or deletes it. Errors carry a code and
never name an asset, a weight or an owner.

The routes of ADR 0024 are supported, with the rules they had before ADR 0028; Hunch uses them.
``create_provided_weights_portfolio`` creates the portfolio with a definition of its own whose key
is the configuration UID, as its signal's key was, and ``give_portfolio_weights`` publishes to the
signal the portfolio follows. A portfolio not yet adopted keeps working as before ADR 0028: it
publishes to its own signal, keyed by its configuration UID, and runs on the bars feed it names.
"""

from __future__ import annotations

import datetime as dt
import logging
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any

from ms_markets_connectors.services import portfolio_lifecycle as _shared_portfolio_lifecycle
from ms_markets_connectors.services.portfolio_lifecycle import (
    OWN_BARS_SOURCE,
    PortfolioRemoval,
    ProvidedPortfolioCreation,
    _observation_assets,
    is_owner,
    require_portfolio_owner,
)
from ms_markets_connectors.services.portfolio_lifecycle import OWN_BARS_SUFFIX as OWN_BARS_SUFFIX
from ms_markets_connectors.services.price_sources import require_priced_assets
from ms_markets_connectors.services.weights import (
    PortfolioOwnedByAnotherError as PortfolioOwnedByAnotherError,
)
from ms_markets_connectors.services.weights import ProvidedWeightsError as ProvidedWeightsError
from ms_markets_connectors.services.weights import PublishedWeights as PublishedWeights
from ms_markets_connectors.services.weights import normalize_observations as normalize_observations
from msm.base import new_markets_uid

from alpaca_connectors.account.ownership import AccountOwner
from alpaca_connectors.portfolios.configurations import (
    AlpacaPortfolioConfiguration,
    OwnTableWrites,
)
from alpaca_connectors.portfolios.signal_definitions import (
    SignalDefinition,
    legacy_signal_key,
    signal_uid_for_key,
)
from alpaca_connectors.provider_identity import VENUE

PROVIDED_PORTFOLIO_PREFIX = "ALPACA_PORTFOLIO__"


logger = logging.getLogger(__name__)


def provided_portfolio_unique_identifier(configuration_uid: Any) -> str:
    return _shared_portfolio_lifecycle.provided_portfolio_unique_identifier(
        configuration_uid, provided_portfolio_prefix=PROVIDED_PORTFOLIO_PREFIX
    )


def configuration_uid_from_portfolio_identifier(unique_identifier: str) -> uuid.UUID | None:
    return _shared_portfolio_lifecycle.configuration_uid_from_portfolio_identifier(
        unique_identifier, provided_portfolio_prefix=PROVIDED_PORTFOLIO_PREFIX
    )


def provided_signal_uid(configuration_uid: Any) -> str:
    return _shared_portfolio_lifecycle.provided_signal_uid(
        configuration_uid,
        legacy_signal_key=legacy_signal_key,
        signal_uid_for_key=signal_uid_for_key,
    )


def portfolio_signal_key(
    configuration: AlpacaPortfolioConfiguration,
    *,
    definitions: Mapping[str, SignalDefinition] | None = None,
) -> str:
    """The key of the signal the portfolio follows: its definition's, or its own UID before it."""
    from alpaca_connectors.portfolios.signal_definitions import get_signal_definition

    if configuration.signal_definition_uid is None:
        return legacy_signal_key(configuration.uid)
    definition = (definitions or {}).get(str(configuration.signal_definition_uid))
    if definition is None:
        definition = get_signal_definition(configuration.signal_definition_uid)
    if definition is None:
        raise LookupError(
            f"Signal definition {configuration.signal_definition_uid!s} does not exist."
        )
    return definition.signal_key


def portfolio_signal_uid(
    configuration: AlpacaPortfolioConfiguration,
    *,
    definitions: Mapping[str, SignalDefinition] | None = None,
) -> str:
    return _shared_portfolio_lifecycle.portfolio_signal_uid(
        configuration,
        definitions=definitions,
        provider_portfolio_signal_key=portfolio_signal_key,
        signal_uid_for_key=signal_uid_for_key,
    )


def require_alpaca_assets(asset_identifiers: Sequence[str]) -> list[str]:
    """Refuse an identifier that is not a registered Alpaca asset.

    One read of this application's Alpaca details, by the ``alpaca_asset_id`` each
    ``ALPACA::<alpaca_asset_id>`` identifier carries (ADR 0004), and no Markets call (issue #46):
    a details row goes with its Markets asset, so a row found is a registered asset. An Alpaca
    identifier with no row is ``unknown_asset``; an identifier that is not an Alpaca one can have
    no bars, ``asset_not_alpaca``. No message names an asset.
    """
    from alpaca_connectors.assets.alpaca_asset_details import parse_alpaca_unique_identifier
    from alpaca_connectors.assets.resolution import alpaca_details_by_identifier

    return require_priced_assets(
        asset_identifiers,
        venue=VENUE,
        details_by_identifier=alpaca_details_by_identifier,
        parse_identifier=parse_alpaca_unique_identifier,
    )


def publish_definition_weights(
    definition: SignalDefinition,
    observations: Sequence[Mapping[str, Any]],
) -> PublishedWeights:
    return _shared_portfolio_lifecycle.publish_definition_weights(
        definition,
        observations,
        require_assets=require_alpaca_assets,
        publish_validated=_publish_validated,
    )


def publish_provided_weights(
    configuration: AlpacaPortfolioConfiguration,
    observations: Sequence[Mapping[str, Any]],
) -> PublishedWeights:
    """Publish to the signal the portfolio follows (the routes of ADR 0024).

    A portfolio adopted by an account follows its signal definition. One not yet adopted publishes
    to its own signal, keyed by its configuration UID, as it did before ADR 0028; adopting it
    later keeps that signal.
    """
    from alpaca_connectors.portfolios.signal_definitions import get_signal_definition

    if configuration.signal_definition_uid is None:
        normalized = normalize_observations(observations)
        assets = _observation_assets(normalized)
        require_alpaca_assets(assets)
        return _publish_validated(
            legacy_signal_key(configuration.uid),
            normalized,
            assets,
            description=configuration.description,
            metadata_description=(
                f"Weights the application provides for the portfolio {configuration.name!r}."
            ),
        )
    definition = get_signal_definition(configuration.signal_definition_uid)
    if definition is None:
        raise LookupError(
            f"Signal definition {configuration.signal_definition_uid!s} does not exist."
        )
    return publish_definition_weights(definition, observations)


def _last_observed_at(signal_uid: str) -> dt.datetime | None:
    from alpaca_connectors.portfolios.signal_observations import read_signal_observation_bounds

    return _shared_portfolio_lifecycle._last_observed_at(
        signal_uid, read_signal_observation_bounds=read_signal_observation_bounds
    )


def _publish_validated(
    signal_key: str,
    normalized: Mapping[dt.datetime, Mapping[str, float]],
    assets: Sequence[str],
    *,
    description: str | None,
    metadata_description: str,
    new_signal: bool = False,
) -> PublishedWeights:
    from alpaca_connectors.markets_api import SignalWeightsRefused, publish_signal_weights
    from alpaca_connectors.portfolios.signal_assets import record_signal_assets

    return _shared_portfolio_lifecycle._publish_validated(
        signal_key,
        normalized,
        assets,
        description=description,
        metadata_description=metadata_description,
        new_signal=new_signal,
        SignalWeightsRefused=SignalWeightsRefused,
        publish_signal_weights=publish_signal_weights,
        record_signal_assets=record_signal_assets,
        signal_uid_for_key=signal_uid_for_key,
        last_observed_at=_last_observed_at,
    )


def ended_portfolio_account_uid(configuration: AlpacaPortfolioConfiguration) -> str | None:
    """The account an ended portfolio belonged to.

    A portfolio not yet adopted has none; its former bars configuration's account, whose keys
    priced it, takes its place.
    """
    if configuration.account_uid is not None:
        return str(configuration.account_uid)
    if configuration.bars_configuration_uid is None:
        return None
    from alpaca_connectors.market_data.configurations import get_bar_configuration

    bars = get_bar_configuration(configuration.bars_configuration_uid)
    if bars is None or bars.account_uid is None:
        return None
    return str(bars.account_uid)


def _ended_accounts(configurations: Sequence[AlpacaPortfolioConfiguration]) -> dict[str, str]:
    """The account each ended portfolio belonged to, as ``ended_portfolio_account_uid`` says,
    with the former feeds of the portfolios not yet adopted read in one request."""
    from alpaca_connectors.market_data.configurations import bar_configuration_rows_by_uids

    feeds = bar_configuration_rows_by_uids(
        [
            configuration.bars_configuration_uid
            for configuration in configurations
            if configuration.account_uid is None
            and configuration.bars_configuration_uid is not None
        ]
    )
    accounts: dict[str, str] = {}
    for configuration in configurations:
        if configuration.account_uid is not None:
            accounts[str(configuration.uid)] = str(configuration.account_uid)
            continue
        feed = feeds.get(str(configuration.bars_configuration_uid))
        if feed is not None and feed.account_uid is not None:
            accounts[str(configuration.uid)] = str(feed.account_uid)
    return accounts


def end_portfolio_configuration(
    configuration: AlpacaPortfolioConfiguration,
) -> PortfolioRemoval:
    return _shared_portfolio_lifecycle.end_portfolio_configuration(
        configuration, provider_end_portfolio_configurations=end_portfolio_configurations
    )


def end_portfolio_configurations(
    configurations: Sequence[AlpacaPortfolioConfiguration],
    *,
    definitions: Iterable[SignalDefinition] | None = None,
    writes: OwnTableWrites | None = None,
) -> list[PortfolioRemoval]:
    from alpaca_connectors.markets_api import retire_portfolios
    from alpaca_connectors.portfolios.configurations import (
        AlpacaPortfolioConfigurationTable,
        EndedPortfolioTable,
        PortfolioRebalanceConfigurationTable,
        ended_portfolio_rows,
        inline_rebalance_configurations,
        portfolio_counts_by_definition,
        rebalance_configuration_uids_named,
    )
    from alpaca_connectors.portfolios.signal_definitions import (
        SignalDefinitionTable,
        definition_signal_uid,
        delete_signals_rows,
        signal_definitions_by_uids,
    )

    return _shared_portfolio_lifecycle.end_portfolio_configurations(
        configurations,
        definitions=definitions,
        writes=writes,
        ports=_shared_portfolio_lifecycle.EndPortfolioConfigurationsPorts(
            retire_portfolios=retire_portfolios,
            PortfolioConfigurationTable=AlpacaPortfolioConfigurationTable,
            EndedPortfolioTable=EndedPortfolioTable,
            PortfolioRebalanceConfigurationTable=PortfolioRebalanceConfigurationTable,
            ended_portfolio_rows=ended_portfolio_rows,
            inline_rebalance_configurations=inline_rebalance_configurations,
            portfolio_counts_by_definition=portfolio_counts_by_definition,
            rebalance_configuration_uids_named=rebalance_configuration_uids_named,
            SignalDefinitionTable=SignalDefinitionTable,
            definition_signal_uid=definition_signal_uid,
            delete_signals_rows=delete_signals_rows,
            signal_definitions_by_uids=signal_definitions_by_uids,
            OwnTableWrites=OwnTableWrites,
            ended_accounts=_ended_accounts,
            provider_portfolio_signal_uid=portfolio_signal_uid,
            provider_provided_portfolio_unique_identifier=provided_portfolio_unique_identifier,
        ),
    )


def delete_provided_weights_portfolio(
    configuration_uid: Any,
    *,
    owner: AccountOwner,
) -> PortfolioRemoval:
    from alpaca_connectors.portfolios.configurations import get_portfolio_configuration

    return _shared_portfolio_lifecycle.delete_provided_weights_portfolio(
        configuration_uid,
        owner=owner,
        get_portfolio_configuration=get_portfolio_configuration,
        provider_end_portfolio_configuration=end_portfolio_configuration,
    )


def give_portfolio_weights(
    configuration_uid: Any,
    observations: Sequence[Mapping[str, Any]],
    *,
    owner: AccountOwner,
) -> PublishedWeights:
    from alpaca_connectors.portfolios.configurations import get_portfolio_configuration

    return _shared_portfolio_lifecycle.give_portfolio_weights(
        configuration_uid,
        observations,
        owner=owner,
        get_portfolio_configuration=get_portfolio_configuration,
        provider_publish_provided_weights=publish_provided_weights,
        rebalance_after=_rebalance_after,
    )


def _rebalance_after(rebalance_configuration_uid: Any, observed_at: dt.datetime) -> Any:
    from alpaca_connectors.portfolios import rebalance_schedule
    from alpaca_connectors.portfolios.configurations import get_rebalance_configuration

    return _shared_portfolio_lifecycle._rebalance_after(
        rebalance_configuration_uid,
        observed_at,
        rebalance_schedule=rebalance_schedule,
        get_rebalance_configuration=get_rebalance_configuration,
    )


def _upsert_portfolio_row(configuration_uid: Any, rebalance: Any) -> Any:
    from alpaca_connectors.assets.calendars import ensure_trading_calendar

    return _shared_portfolio_lifecycle._upsert_portfolio_row(
        configuration_uid,
        rebalance,
        ensure_trading_calendar=ensure_trading_calendar,
        provider_provided_portfolio_unique_identifier=provided_portfolio_unique_identifier,
    )


def _create_own_bars(
    configuration: AlpacaPortfolioConfiguration,
    profile: Mapping[str, Any],
) -> Any:
    from alpaca_connectors.market_data.configurations import create_portfolio_bar_configuration

    return _shared_portfolio_lifecycle._create_own_bars(
        configuration,
        profile,
        create_portfolio_bar_configuration=create_portfolio_bar_configuration,
        default_feed="sip",
        default_adjustment="all",
    )


def create_portfolio(
    *,
    owner: AccountOwner,
    account_uid: Any,
    signal_definition_uid: Any,
    name: str,
    rebalance_configuration_uid: Any,
    bars: Mapping[str, Any] | None = None,
    description: str | None = None,
    upsample_frequency_id: str = "1d",
    intraday_bar_interpolation_rule: str = "ffill",
    valuation_column: str = "close",
    valuation_maximum_staleness_seconds: int = 86_400,
    fail_on_missing_prices: bool = True,
    commission_fee: float = 0.00018,
    scheduled: bool = True,
) -> ProvidedPortfolioCreation:
    from alpaca_connectors.portfolios.configurations import (
        create_portfolio_configuration_row,
        delete_portfolio_configuration_row,
        update_portfolio_configuration_row,
        validate_portfolio_references,
    )
    from alpaca_connectors.portfolios.signal_definitions import get_signal_definition

    return _shared_portfolio_lifecycle.create_portfolio(
        owner=owner,
        account_uid=account_uid,
        signal_definition_uid=signal_definition_uid,
        name=name,
        rebalance_configuration_uid=rebalance_configuration_uid,
        bars=bars,
        description=description,
        upsample_frequency_id=upsample_frequency_id,
        intraday_bar_interpolation_rule=intraday_bar_interpolation_rule,
        valuation_column=valuation_column,
        valuation_maximum_staleness_seconds=valuation_maximum_staleness_seconds,
        fail_on_missing_prices=fail_on_missing_prices,
        commission_fee=commission_fee,
        scheduled=scheduled,
        ports=_shared_portfolio_lifecycle.CreatePortfolioPorts(
            create_portfolio_configuration_row=create_portfolio_configuration_row,
            delete_portfolio_configuration_row=delete_portfolio_configuration_row,
            update_portfolio_configuration_row=update_portfolio_configuration_row,
            validate_portfolio_references=validate_portfolio_references,
            get_signal_definition=get_signal_definition,
            create_own_bars=_create_own_bars,
            upsert_portfolio_row=_upsert_portfolio_row,
        ),
    )


def _discard_failed_creation(
    definition: SignalDefinition | None,
    portfolio_row: Any,
    rebalance: Any = None,
) -> None:
    from alpaca_connectors.markets_api import delete_portfolio
    from alpaca_connectors.portfolios.configurations import delete_rebalance_configuration
    from alpaca_connectors.portfolios.signal_definitions import delete_signal_rows

    return _shared_portfolio_lifecycle._discard_failed_creation(
        definition,
        portfolio_row,
        rebalance,
        delete_portfolio=delete_portfolio,
        delete_rebalance_configuration=delete_rebalance_configuration,
        delete_signal_rows=delete_signal_rows,
        SignalDefinition=SignalDefinition,
        signal_uid_for_key=signal_uid_for_key,
    )


def _portfolio_created_with_key(
    account_uid: Any,
    key: str,
    *,
    owner: AccountOwner,
) -> ProvidedPortfolioCreation | None:
    from alpaca_connectors.market_data.configurations import portfolio_bar_configurations
    from alpaca_connectors.portfolios.configurations import list_portfolio_configurations
    from alpaca_connectors.portfolios.signal_definitions import account_signal_definition

    return _shared_portfolio_lifecycle._portfolio_created_with_key(
        account_uid,
        key,
        owner=owner,
        portfolio_bar_configurations=portfolio_bar_configurations,
        list_portfolio_configurations=list_portfolio_configurations,
        account_signal_definition=account_signal_definition,
        provider_provided_portfolio_unique_identifier=provided_portfolio_unique_identifier,
    )


def _together(*calls: Callable[[], Any]) -> list[Any]:
    return _shared_portfolio_lifecycle._together(*calls)


def create_provided_weights_portfolio(
    *,
    owner: AccountOwner,
    name: str,
    observations: Sequence[Mapping[str, Any]],
    key: str | None = None,
    rebalance_configuration_uid: Any | None = None,
    rebalance_configuration: Mapping[str, Any] | None = None,
    bars_configuration_uid: Any | None = None,
    bars_configuration: Mapping[str, Any] | None = None,
    description: str | None = None,
    upsample_frequency_id: str = "1d",
    intraday_bar_interpolation_rule: str = "ffill",
    valuation_column: str = "close",
    valuation_maximum_staleness_seconds: int = 86_400,
    fail_on_missing_prices: bool = True,
    commission_fee: float = 0.00018,
    scheduled: bool = True,
) -> ProvidedPortfolioCreation:
    from alpaca_connectors.market_data.configurations import (
        AlpacaBarsConfigurationTable,
        get_bar_configuration,
        portfolio_bar_configuration_values,
        stored_portfolio_bar_configuration,
    )
    from alpaca_connectors.portfolios import rebalance_schedule
    from alpaca_connectors.portfolios.configurations import (
        AlpacaPortfolioConfigurationTable,
        create_rebalance_configuration,
        portfolio_configuration_values,
        validate_portfolio_references,
    )
    from alpaca_connectors.portfolios.signal_definitions import (
        account_signal_definition,
        create_signal_definition,
        normalize_key,
    )

    return _shared_portfolio_lifecycle.create_provided_weights_portfolio(
        owner=owner,
        name=name,
        observations=observations,
        key=key,
        rebalance_configuration_uid=rebalance_configuration_uid,
        rebalance_configuration=rebalance_configuration,
        bars_configuration_uid=bars_configuration_uid,
        bars_configuration=bars_configuration,
        description=description,
        upsample_frequency_id=upsample_frequency_id,
        intraday_bar_interpolation_rule=intraday_bar_interpolation_rule,
        valuation_column=valuation_column,
        valuation_maximum_staleness_seconds=valuation_maximum_staleness_seconds,
        fail_on_missing_prices=fail_on_missing_prices,
        commission_fee=commission_fee,
        scheduled=scheduled,
        ports=_shared_portfolio_lifecycle.CreateProvidedWeightsPortfolioPorts(
            BarsConfigurationTable=AlpacaBarsConfigurationTable,
            get_bar_configuration=get_bar_configuration,
            portfolio_bar_configuration_values=portfolio_bar_configuration_values,
            stored_portfolio_bar_configuration=stored_portfolio_bar_configuration,
            rebalance_schedule=rebalance_schedule,
            PortfolioConfigurationTable=AlpacaPortfolioConfigurationTable,
            create_rebalance_configuration=create_rebalance_configuration,
            portfolio_configuration_values=portfolio_configuration_values,
            validate_portfolio_references=validate_portfolio_references,
            create_signal_definition=create_signal_definition,
            normalize_key=normalize_key,
            account_signal_definition=account_signal_definition,
            PortfolioConfiguration=AlpacaPortfolioConfiguration,
            OwnTableWrites=OwnTableWrites,
            legacy_signal_key=legacy_signal_key,
            new_markets_uid=new_markets_uid,
            require_assets=require_alpaca_assets,
            discard_failed_creation=_discard_failed_creation,
            portfolio_created_with_key=_portfolio_created_with_key,
            publish_validated=_publish_validated,
            together=_together,
            upsert_portfolio_row=_upsert_portfolio_row,
            default_feed="sip",
            default_adjustment="all",
        ),
    )


__all__ = [
    "OWN_BARS_SOURCE",
    "PROVIDED_PORTFOLIO_PREFIX",
    "PortfolioOwnedByAnotherError",
    "PortfolioRemoval",
    "ProvidedPortfolioCreation",
    "ProvidedWeightsError",
    "PublishedWeights",
    "create_portfolio",
    "create_provided_weights_portfolio",
    "delete_provided_weights_portfolio",
    "end_portfolio_configuration",
    "end_portfolio_configurations",
    "ended_portfolio_account_uid",
    "give_portfolio_weights",
    "is_owner",
    "normalize_observations",
    "portfolio_signal_key",
    "portfolio_signal_uid",
    "configuration_uid_from_portfolio_identifier",
    "provided_portfolio_unique_identifier",
    "provided_signal_uid",
    "publish_definition_weights",
    "publish_provided_weights",
    "require_alpaca_assets",
    "require_portfolio_owner",
]
