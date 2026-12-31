"""Durable analytical portfolio and rebalance configurations.

Every portfolio is built from the weights the application that owns it provides (ADR 0024,
ADR 0027). The rows in this module own calculation intent, the owner and one operational flag,
``scheduled``: whether the scheduled run of the portfolio Job declared in
``.mainsequence/workflows/alpaca-connectors-api.yaml`` includes the configuration (ADR 0013).
Schedule, compute, image and automatic deployment belong to that declaration, and execution
history to its JobRuns.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Sequence
from typing import Any, ClassVar

from ms_markets_connectors.services import (
    portfolio_configurations as _shared_portfolio_configurations,
)
from ms_markets_connectors.services.configuration_queries import ConfigurationQuery
from ms_markets_connectors.services.portfolio_configurations import (
    _UNSET,
    REBALANCE_CADENCES,
    REBALANCE_EVENTS,
    REBALANCE_STRATEGIES,
    RebalanceCadence,
    RebalanceEvent,
    RebalanceStrategy,
    _uuid_list,
    normalize_rebalance_cadence,
    normalize_rebalance_event,
    normalize_rebalance_strategy,
    valuation_column_value,  # noqa: F401
)
from ms_markets_connectors.services.private_writes import (
    STATEMENT_LIST_LIMIT as STATEMENT_LIST_LIMIT,
)
from ms_markets_connectors.services.private_writes import OwnTableWrites as PrivateWrites
from msm.api.base import MarketsMetaTableRow, operation_result_rows
from msm.base import markets_table_args, new_markets_uid
from msm.models import AccountTable
from msm.models.portfolios import PortfolioTable
from pydantic import ConfigDict
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from alpaca_connectors.base import ProjectBase
from alpaca_connectors.metatables import PROJECT_TABLE_APP, AlpacaMarketsMetaTableMixin
from alpaca_connectors.portfolios.signal_definitions import SignalDefinitionTable
from metatables import schema_table_name

# calendar_event_signal rebalances at the configured calendar events; immediate_signal at each
# signal observation. Both trade at the next observed price while the calendar's market is open
# (ms-markets ADR 0058), so both read the calendar's sessions.


DEFAULT_PORTFOLIO_CALENDAR_IDENTIFIER = "NYSE"
UTC = dt.timezone.utc


def utc_now() -> dt.datetime:
    return dt.datetime.now(UTC).replace(microsecond=0)


class PortfolioRebalanceConfigurationTable(AlpacaMarketsMetaTableMixin, ProjectBase):
    """Reusable configuration for converting signal weights into executed weights."""

    __tablename__ = schema_table_name(PROJECT_TABLE_APP, "portfolio_rebalance_configuration")
    __markets_base_identifier__ = "PortfolioRebalanceConfiguration"
    __metatable_description__ = (
        "One row per portfolio rebalance rule. When an analytical portfolio trades to its "
        "signal's target weights: at each new set of weights as it is observed, or at a market "
        "calendar's session open or close, every session or weekly, optionally offset in time, "
        "using the latest weights observed at or before that moment; created by operators of "
        "the Alpaca Connectors application."
    )
    __metatable_labels__ = ["portfolios", "rebalancing", "configuration", "alpaca"]
    __table_args__ = markets_table_args(
        "PortfolioRebalanceConfiguration",
        CheckConstraint(
            "strategy IN ('calendar_event_signal', 'immediate_signal')",
            name="ck_portfolio_rebalance_configuration_strategy",
        ),
        CheckConstraint(
            "length(trim(calendar_identifier)) > 0",
            name="ck_portfolio_rebalance_calendar_identifier",
        ),
        CheckConstraint(
            "length(trim(session_label)) > 0",
            name="ck_portfolio_rebalance_session_label",
        ),
        CheckConstraint(
            "rebalance_event IN ('market_open', 'market_close')",
            name="ck_portfolio_rebalance_event",
        ),
        CheckConstraint(
            "rebalance_cadence IN ('every_session', 'weekly')",
            name="ck_portfolio_rebalance_cadence",
        ),
        CheckConstraint(
            "rebalance_weekday >= 0 AND rebalance_weekday <= 6",
            name="ck_portfolio_rebalance_weekday",
        ),
        Index(None, "name"),
        Index(None, "strategy"),
        Index(None, "calendar_identifier"),
        Index(None, "portfolio_configuration_uid"),
    )

    uid: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=new_markets_uid,
        info={
            "label": "Rebalance rule UID",
            "description": "Public UUID that identifies the rebalance rule.",
        },
    )
    name: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        info={"label": "Name", "description": "Display name of the rebalance rule."},
    )
    description: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        info={
            "label": "Description",
            "description": "Free-text note about the rule; null when none was given.",
        },
    )
    strategy: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        info={
            "label": "Strategy",
            "description": (
                "Rebalance strategy code: calendar_event_signal trades to the latest signal "
                "weights observed at or before each selected calendar event, immediate_signal "
                "trades to each signal observation; both at the next observed price while the "
                "calendar's market is open."
            ),
        },
    )
    calendar_identifier: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        info={
            "label": "Calendar",
            "description": (
                "Unique identifier of the Main Sequence market calendar whose sessions supply "
                "the events, such as NYSE."
            ),
        },
    )
    session_label: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        info={
            "label": "Session",
            "description": (
                "Label of the calendar sessions whose events qualify, such as regular for the "
                "regular trading session."
            ),
        },
    )
    rebalance_event: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        info={
            "label": "Rebalance event",
            "description": "Session boundary the portfolio trades at: market_open or market_close.",
        },
    )
    event_offset_seconds: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        info={
            "label": "Event offset",
            "description": (
                "Seconds added to the event time to get the trade time; negative trades before "
                "the event and 0 trades at it."
            ),
        },
    )
    rebalance_cadence: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        info={
            "label": "Rebalance cadence",
            "description": (
                "every_session to trade at every session's event, or weekly to trade once a "
                "week on the rebalance weekday."
            ),
        },
    )
    rebalance_weekday: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=0,
        info={
            "label": "Rebalance weekday",
            "description": (
                "Local weekday of the session used by a weekly cadence, 0 for Monday to 6 for "
                "Sunday; ignored by every_session."
            ),
        },
    )
    # No foreign key: the portfolio configuration already references this rule, and the rule
    # outlives that row by one step when the portfolio ends (issue #42).
    portfolio_configuration_uid: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        nullable=True,
        info={
            "label": "Created with portfolio",
            "description": (
                "For a rule created inline with a portfolio, the UID of that portfolio "
                "configuration; the rule is deleted when that portfolio ends and no other "
                "portfolio names it. Null for a shared rule created on its own."
            ),
        },
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        info={"label": "Created at", "description": "Time, in UTC, the rule was created."},
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
        info={"label": "Updated at", "description": "Time, in UTC, the rule last changed."},
    )


class AlpacaPortfolioConfigurationTable(AlpacaMarketsMetaTableMixin, ProjectBase):
    """One analytical portfolio of one account, following one of its account's signals.

    The account (ADR 0028, decision 3) and the signal definition it follows (decision 5) are
    null for a portfolio created before ADR 0028 that revision 0029 and the ``portfolio adopt``
    command could not give one, because its owner does not own its bars' account. Such a row is
    not adopted and works as before: it follows its own signal and runs on the bars feed it names.
    """

    __tablename__ = schema_table_name(PROJECT_TABLE_APP, "portfolio_configuration")
    __markets_base_identifier__ = "AlpacaPortfolioConfiguration"
    __metatable_description__ = (
        "One row per analytical portfolio valued with Alpaca stock prices and built from the "
        "weights an application provides. Saved settings for the simulated portfolio: the "
        "registered Alpaca account it belongs to, the account's signal it follows, its rebalance "
        "rule, its valuation and trading-fee settings, the application's person who owns it, "
        "and whether the scheduled portfolio update includes it; created by the account's owner "
        "through the applications that give the Alpaca Connectors application the weights."
    )
    __metatable_labels__ = ["portfolios", "configuration", "alpaca"]
    __table_args__ = markets_table_args(
        "AlpacaPortfolioConfiguration",
        CheckConstraint("commission_fee >= 0", name="ck_portfolio_commission_fee"),
        CheckConstraint(
            "length(trim(valuation_column)) > 0",
            name="ck_portfolio_valuation_column",
        ),
        CheckConstraint(
            "length(trim(upsample_frequency_id)) > 0",
            name="ck_portfolio_upsample_frequency",
        ),
        CheckConstraint(
            "length(trim(intraday_bar_interpolation_rule)) > 0",
            name="ck_portfolio_interpolation_rule",
        ),
        CheckConstraint(
            "upsample_frequency_id = '1d'",
            name="ck_portfolio_phase_one_upsample_frequency",
        ),
        CheckConstraint(
            "intraday_bar_interpolation_rule = 'ffill'",
            name="ck_portfolio_phase_one_interpolation_rule",
        ),
        CheckConstraint(
            "valuation_maximum_staleness_seconds > 0",
            name="ck_portfolio_valuation_maximum_staleness",
        ),
        # The definition must be one of the portfolio's own account (ADR 0028, decision 2).
        ForeignKeyConstraint(
            ["signal_definition_uid", "account_uid"],
            [
                f"{SignalDefinitionTable.__table__.fullname}.uid",
                f"{SignalDefinitionTable.__table__.fullname}.account_uid",
            ],
            ondelete="RESTRICT",
        ),
        Index(None, "name"),
        Index(None, "bars_configuration_uid"),
        Index(None, "rebalance_configuration_uid"),
        Index(None, "portfolio_uid", unique=True),
        Index(None, "account_uid"),
        Index(None, "signal_definition_uid"),
    )

    uid: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=new_markets_uid,
        info={
            "label": "Configuration UID",
            "description": "Public UUID that identifies the configuration and selects it to run.",
        },
    )
    name: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        info={
            "label": "Name",
            "description": "Display name of the configuration, also used as the portfolio name.",
        },
    )
    description: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        info={
            "label": "Description",
            "description": "Free-text description of the portfolio; null when none was given.",
        },
    )
    account_uid: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(AccountTable.__table__.c.uid, ondelete="RESTRICT"),
        nullable=True,
        info={
            "label": "Account UID",
            "description": (
                "Main Sequence account UID of the registered Alpaca brokerage account the "
                "portfolio belongs to; the account cannot be deleted while it has portfolios. "
                "Null only for a portfolio created before accounts owned portfolios and not yet "
                "adopted."
            ),
        },
    )
    signal_definition_uid: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        nullable=True,
        info={
            "label": "Signal definition UID",
            "description": (
                "UID of the account's signal definition whose weights the portfolio follows; "
                "null only for a portfolio not yet adopted."
            ),
        },
    )
    bars_configuration_uid: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        nullable=True,
        info={
            "label": "Former price configuration UID",
            "description": (
                "UID of the stock price-update configuration a portfolio not yet adopted named; "
                "null once the portfolio has its own price-update configuration. Retired: a "
                "later revision drops it."
            ),
        },
    )
    rebalance_configuration_uid: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            f"{PortfolioRebalanceConfigurationTable.__table__.fullname}.uid",
            ondelete="RESTRICT",
        ),
        nullable=False,
        info={
            "label": "Rebalance rule UID",
            "description": "UID of the rebalance rule that decides when the portfolio trades.",
        },
    )
    portfolio_uid: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(PortfolioTable.__table__.c.uid, ondelete="SET NULL"),
        nullable=True,
        info={
            "label": "Portfolio UID",
            "description": (
                "Main Sequence portfolio UID of the portfolio the configuration builds; null until "
                "the first run creates it or after that portfolio is deleted."
            ),
        },
    )
    upsample_frequency_id: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        info={
            "label": "Upsample frequency",
            "description": (
                "Interval the prices are resampled to on the rebalance calendar before "
                "valuation; only 1d (daily) is accepted."
            ),
        },
    )
    intraday_bar_interpolation_rule: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        info={
            "label": "Interpolation rule",
            "description": (
                "How resampled times without a bar get a price; only ffill (carry the last "
                "price forward) is accepted."
            ),
        },
    )
    valuation_column: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        info={
            "label": "Valuation price",
            "description": "Bar price field that values each position, such as close.",
        },
    )
    valuation_maximum_staleness_seconds: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=86_400,
        info={
            "label": "Maximum price age",
            "description": (
                "Oldest a price may be, in seconds, to value an asset at a portfolio observation "
                "time; 86400 is one day."
            ),
        },
    )
    fail_on_missing_prices: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        info={
            "label": "Fail on missing prices",
            "description": (
                "Whether a run fails when an asset has no price within the maximum price age at "
                "an observation time."
            ),
        },
    )
    commission_fee: Mapped[float] = mapped_column(
        Float,
        nullable=False,
        default=0.00018,
        info={
            "label": "Commission rate",
            "description": (
                "Trading cost per unit of turnover, as a fraction: each rebalance costs the sum of "
                "absolute weight changes times this rate, so 0.00018 is 1.8 basis points."
            ),
        },
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        info={"label": "Created at", "description": "Time, in UTC, the configuration was created."},
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
        info={
            "label": "Updated at",
            "description": "Time, in UTC, the configuration last changed.",
        },
    )
    scheduled: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=True,
        server_default=true(),
        info={
            "label": "Scheduled",
            "description": "Whether the scheduled portfolio update includes this configuration.",
        },
    )
    owner_gateway_uid: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        info={
            "label": "Owner gateway",
            "description": (
                "Gateway half of the portfolio's owner: the owner's own user UID for a Main "
                "Sequence user, or the gateway application's workload user UID for an external "
                "person."
            ),
        },
    )
    owner_user_uid: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        info={
            "label": "Owner",
            "description": (
                "Person half of the portfolio's owner: a Main Sequence user UID, or the "
                "gateway's own id for an external person."
            ),
        },
    )


class EndedPortfolioTable(AlpacaMarketsMetaTableMixin, ProjectBase):
    """A deleted portfolio whose retired ``Portfolio`` or signal ms-markets still keeps.

    No key names the account, so the record never blocks ms-markets' account delete; the
    account delete reads it to finish what it may delete (ADR 0028, decision 8 and open
    question 2).
    """

    __tablename__ = schema_table_name(PROJECT_TABLE_APP, "ended_portfolio")
    __markets_base_identifier__ = "AlpacaEndedPortfolio"
    __metatable_description__ = (
        "One row per deleted Alpaca portfolio whose retired Main Sequence portfolio, or whose "
        "signal, still exists: the account it belonged to, the portfolio and the signal it "
        "followed, kept until both can be deleted with the account; written by the Alpaca "
        "Connectors application when a portfolio is deleted."
    )
    __metatable_labels__ = ["portfolios", "configuration", "alpaca"]
    __table_args__ = markets_table_args(
        "AlpacaEndedPortfolio",
        Index(None, "account_uid"),
        Index(None, "portfolio_uid", unique=True),
        Index(None, "signal_uid"),
    )

    uid: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=new_markets_uid,
        info={"label": "UID", "description": "UUID of this record."},
    )
    account_uid: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        nullable=False,
        info={
            "label": "Account UID",
            "description": (
                "Main Sequence account UID of the account the portfolio belonged to; no key, so "
                "the record outlives the account until its portfolio and signal are deleted."
            ),
        },
    )
    portfolio_uid: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        nullable=False,
        info={
            "label": "Portfolio UID",
            "description": "Main Sequence portfolio UID of the retired portfolio.",
        },
    )
    portfolio_configuration_uid: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        nullable=False,
        info={
            "label": "Configuration UID",
            "description": "UID the deleted portfolio configuration had.",
        },
    )
    signal_uid: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        info={
            "label": "Signal UID",
            "description": "UID of the Main Sequence signal the portfolio followed.",
        },
    )
    ended_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        info={"label": "Ended at", "description": "Time, in UTC, the portfolio was deleted."},
    )


class PortfolioRebalanceConfiguration(MarketsMetaTableRow):
    model_config = ConfigDict(extra="ignore", frozen=True)

    __table__: ClassVar[type[PortfolioRebalanceConfigurationTable]] = (
        PortfolioRebalanceConfigurationTable
    )
    __required_tables__: ClassVar[list[type[ProjectBase]]] = [PortfolioRebalanceConfigurationTable]

    name: str
    description: str | None
    strategy: RebalanceStrategy
    calendar_identifier: str
    session_label: str
    rebalance_event: RebalanceEvent
    event_offset_seconds: int
    rebalance_cadence: RebalanceCadence
    rebalance_weekday: int
    portfolio_configuration_uid: uuid.UUID | None = None
    created_at: dt.datetime
    updated_at: dt.datetime


class AlpacaPortfolioConfiguration(MarketsMetaTableRow):
    model_config = ConfigDict(extra="ignore", frozen=True)

    __table__: ClassVar[type[AlpacaPortfolioConfigurationTable]] = AlpacaPortfolioConfigurationTable
    # Own tables only; the Account and Portfolio keys are references (ms-markets ADR 0047).
    __required_tables__: ClassVar[list[type[ProjectBase]]] = [
        SignalDefinitionTable,
        PortfolioRebalanceConfigurationTable,
        AlpacaPortfolioConfigurationTable,
    ]

    name: str
    description: str | None
    account_uid: uuid.UUID | None = None
    signal_definition_uid: uuid.UUID | None = None
    bars_configuration_uid: uuid.UUID | None = None
    rebalance_configuration_uid: uuid.UUID
    portfolio_uid: uuid.UUID | None
    scheduled: bool
    upsample_frequency_id: str
    intraday_bar_interpolation_rule: str
    valuation_column: str
    valuation_maximum_staleness_seconds: int
    fail_on_missing_prices: bool
    commission_fee: float
    owner_gateway_uid: str
    owner_user_uid: str
    created_at: dt.datetime
    updated_at: dt.datetime

    @property
    def adopted(self) -> bool:
        """Whether the portfolio belongs to an account and follows one of its signals."""
        return self.account_uid is not None and self.signal_definition_uid is not None


class EndedPortfolio(MarketsMetaTableRow):
    model_config = ConfigDict(extra="ignore", frozen=True)

    __table__: ClassVar[type[EndedPortfolioTable]] = EndedPortfolioTable
    __required_tables__: ClassVar[list[type[ProjectBase]]] = [EndedPortfolioTable]

    account_uid: uuid.UUID
    portfolio_uid: uuid.UUID
    portfolio_configuration_uid: uuid.UUID
    signal_uid: str
    ended_at: dt.datetime


def _start_runtime() -> None:
    from alpaca_connectors.runtime import application_runtime_models, start_markets_engine

    start_markets_engine(models=application_runtime_models())


def create_rebalance_configuration(
    *,
    name: str,
    strategy: str = "calendar_event_signal",
    description: str | None = None,
    calendar_identifier: str = DEFAULT_PORTFOLIO_CALENDAR_IDENTIFIER,
    session_label: str = "regular",
    rebalance_event: str = "market_close",
    event_offset_seconds: int = 0,
    rebalance_cadence: str = "every_session",
    rebalance_weekday: int = 0,
    uid: uuid.UUID | str | None = None,
    portfolio_configuration_uid: uuid.UUID | str | None = None,
) -> PortfolioRebalanceConfiguration:
    return _shared_portfolio_configurations.create_rebalance_configuration(
        name=name,
        strategy=strategy,
        description=description,
        calendar_identifier=calendar_identifier,
        session_label=session_label,
        rebalance_event=rebalance_event,
        event_offset_seconds=event_offset_seconds,
        rebalance_cadence=rebalance_cadence,
        rebalance_weekday=rebalance_weekday,
        uid=uid,
        portfolio_configuration_uid=portfolio_configuration_uid,
        PortfolioRebalanceConfigurationType=PortfolioRebalanceConfiguration,
        PortfolioRebalanceConfigurationTableType=PortfolioRebalanceConfigurationTable,
        start_runtime=_start_runtime,
        provider_utc_now=utc_now,
    )


def get_rebalance_configuration(
    configuration_uid: uuid.UUID | str,
) -> PortfolioRebalanceConfiguration | None:
    return _shared_portfolio_configurations.get_rebalance_configuration(
        configuration_uid,
        PortfolioRebalanceConfigurationType=PortfolioRebalanceConfiguration,
        start_runtime=_start_runtime,
    )


def rebalance_configurations_by_uids(
    configuration_uids: Sequence[uuid.UUID | str],
) -> dict[str, PortfolioRebalanceConfiguration]:
    return _shared_portfolio_configurations.rebalance_configurations_by_uids(
        configuration_uids,
        PortfolioRebalanceConfigurationType=PortfolioRebalanceConfiguration,
        PortfolioRebalanceConfigurationTableType=PortfolioRebalanceConfigurationTable,
        start_runtime=_start_runtime,
    )


def list_rebalance_configurations(
    *,
    limit: int = 25,
    offset: int = 0,
    search: str | None = None,
    ordering: str = "name",
    uids: Sequence[uuid.UUID | str] | None = None,
) -> tuple[list[PortfolioRebalanceConfiguration], int]:
    return _shared_portfolio_configurations.list_rebalance_configurations(
        limit=limit,
        offset=offset,
        search=search,
        ordering=ordering,
        uids=uids,
        PortfolioRebalanceConfigurationType=PortfolioRebalanceConfiguration,
        PortfolioRebalanceConfigurationTableType=PortfolioRebalanceConfigurationTable,
        start_runtime=_start_runtime,
    )


def update_rebalance_configuration(
    configuration_uid: uuid.UUID | str,
    *,
    name: str | None = None,
    description: str | None | object = _UNSET,
    strategy: str | None = None,
    calendar_identifier: str | None = None,
    session_label: str | None = None,
    rebalance_event: str | None = None,
    event_offset_seconds: int | None = None,
    rebalance_cadence: str | None = None,
    rebalance_weekday: int | None = None,
) -> PortfolioRebalanceConfiguration:
    return _shared_portfolio_configurations.update_rebalance_configuration(
        configuration_uid,
        name=name,
        description=description,
        strategy=strategy,
        calendar_identifier=calendar_identifier,
        session_label=session_label,
        rebalance_event=rebalance_event,
        event_offset_seconds=event_offset_seconds,
        rebalance_cadence=rebalance_cadence,
        rebalance_weekday=rebalance_weekday,
        PortfolioRebalanceConfigurationType=PortfolioRebalanceConfiguration,
        provider_utc_now=utc_now,
        provider_get_rebalance_configuration=get_rebalance_configuration,
    )


def delete_rebalance_configuration(configuration_uid: uuid.UUID | str) -> dict[str, Any]:
    return _shared_portfolio_configurations.delete_rebalance_configuration(
        configuration_uid,
        PortfolioRebalanceConfigurationType=PortfolioRebalanceConfiguration,
        provider_get_rebalance_configuration=get_rebalance_configuration,
    )


def validate_portfolio_references(
    *,
    rebalance_configuration_uid: uuid.UUID,
) -> PortfolioRebalanceConfiguration:
    return _shared_portfolio_configurations.validate_portfolio_references(
        rebalance_configuration_uid=rebalance_configuration_uid,
        provider_get_rebalance_configuration=get_rebalance_configuration,
    )


def portfolio_configuration_values(
    *,
    name: str,
    account_uid: uuid.UUID | str,
    signal_definition_uid: uuid.UUID | str | None,
    rebalance_configuration_uid: uuid.UUID | str,
    owner_gateway_uid: str,
    owner_user_uid: str,
    description: str | None = None,
    upsample_frequency_id: str = "1d",
    intraday_bar_interpolation_rule: str = "ffill",
    valuation_column: str = "close",
    valuation_maximum_staleness_seconds: int = 86_400,
    fail_on_missing_prices: bool = True,
    commission_fee: float = 0.00018,
    scheduled: bool = True,
    uid: uuid.UUID | str | None = None,
) -> dict[str, Any]:
    return _shared_portfolio_configurations.portfolio_configuration_values(
        name=name,
        account_uid=account_uid,
        signal_definition_uid=signal_definition_uid,
        rebalance_configuration_uid=rebalance_configuration_uid,
        owner_gateway_uid=owner_gateway_uid,
        owner_user_uid=owner_user_uid,
        description=description,
        upsample_frequency_id=upsample_frequency_id,
        intraday_bar_interpolation_rule=intraday_bar_interpolation_rule,
        valuation_column=valuation_column,
        valuation_maximum_staleness_seconds=valuation_maximum_staleness_seconds,
        fail_on_missing_prices=fail_on_missing_prices,
        commission_fee=commission_fee,
        scheduled=scheduled,
        uid=uid,
        provider_utc_now=utc_now,
        legacy_feed_column=True,
    )


def create_portfolio_configuration_row(
    *,
    name: str,
    account_uid: uuid.UUID | str,
    signal_definition_uid: uuid.UUID | str | None,
    rebalance_configuration_uid: uuid.UUID | str,
    owner_gateway_uid: str,
    owner_user_uid: str,
    description: str | None = None,
    upsample_frequency_id: str = "1d",
    intraday_bar_interpolation_rule: str = "ffill",
    valuation_column: str = "close",
    valuation_maximum_staleness_seconds: int = 86_400,
    fail_on_missing_prices: bool = True,
    commission_fee: float = 0.00018,
    scheduled: bool = True,
    uid: uuid.UUID | str | None = None,
    rebalance: PortfolioRebalanceConfiguration | None = None,
) -> AlpacaPortfolioConfiguration:
    return _shared_portfolio_configurations.create_portfolio_configuration_row(
        name=name,
        account_uid=account_uid,
        signal_definition_uid=signal_definition_uid,
        rebalance_configuration_uid=rebalance_configuration_uid,
        owner_gateway_uid=owner_gateway_uid,
        owner_user_uid=owner_user_uid,
        description=description,
        upsample_frequency_id=upsample_frequency_id,
        intraday_bar_interpolation_rule=intraday_bar_interpolation_rule,
        valuation_column=valuation_column,
        valuation_maximum_staleness_seconds=valuation_maximum_staleness_seconds,
        fail_on_missing_prices=fail_on_missing_prices,
        commission_fee=commission_fee,
        scheduled=scheduled,
        uid=uid,
        rebalance=rebalance,
        PortfolioConfigurationType=AlpacaPortfolioConfiguration,
        PortfolioConfigurationTableType=AlpacaPortfolioConfigurationTable,
        start_runtime=_start_runtime,
        provider_portfolio_configuration_values=portfolio_configuration_values,
        provider_validate_portfolio_references=validate_portfolio_references,
    )


def get_portfolio_configuration(
    configuration_uid: uuid.UUID | str,
) -> AlpacaPortfolioConfiguration | None:
    _start_runtime()
    return AlpacaPortfolioConfiguration.get_by_uid(configuration_uid)


def _portfolio_query() -> ConfigurationQuery:
    from msm.bootstrap import resolve_runtime

    _start_runtime()
    table = AlpacaPortfolioConfigurationTable
    runtime = resolve_runtime(models=[table], row_model_name="AlpacaPortfolioConfiguration")
    return ConfigurationQuery(
        table=table, model=AlpacaPortfolioConfiguration, context=runtime.context, scope=()
    )


def list_portfolio_configurations(
    *,
    limit: int = 25,
    offset: int = 0,
    search: str | None = None,
    account_uids: Sequence[uuid.UUID | str] | None = None,
    signal_definition_uid: uuid.UUID | str | None = None,
    key: str | None = None,
    ordering: str = "name",
    uids: Sequence[uuid.UUID | str] | None = None,
) -> tuple[list[AlpacaPortfolioConfiguration], int]:
    """A page of portfolio configurations; ``key`` keeps those whose signal definition has it,
    the key a provided-weights create was given (issue #43), and ``uids`` only those (#46)."""
    return _portfolio_query().portfolios(
        definitions=SignalDefinitionTable,
        limit=limit,
        offset=offset,
        search=search,
        account_uids=account_uids,
        signal_definition_uid=signal_definition_uid,
        key=key,
        ordering=ordering,
        uids=uids,
    )


def update_portfolio_configuration_row(
    configuration_uid: uuid.UUID | str,
    *,
    values: dict[str, Any],
) -> AlpacaPortfolioConfiguration:
    return _shared_portfolio_configurations.update_portfolio_configuration_row(
        configuration_uid,
        values=values,
        PortfolioConfigurationType=AlpacaPortfolioConfiguration,
        start_runtime=_start_runtime,
        provider_utc_now=utc_now,
    )


def update_portfolio_configuration(
    configuration_uid: uuid.UUID | str,
    *,
    name: str | None = None,
    description: str | None | object = _UNSET,
    rebalance_configuration_uid: uuid.UUID | str | None = None,
    upsample_frequency_id: str | None = None,
    intraday_bar_interpolation_rule: str | None = None,
    valuation_column: str | None = None,
    valuation_maximum_staleness_seconds: int | None = None,
    fail_on_missing_prices: bool | None = None,
    commission_fee: float | None = None,
    scheduled: bool | None = None,
) -> AlpacaPortfolioConfiguration:
    return _shared_portfolio_configurations.update_portfolio_configuration(
        configuration_uid,
        name=name,
        description=description,
        rebalance_configuration_uid=rebalance_configuration_uid,
        upsample_frequency_id=upsample_frequency_id,
        intraday_bar_interpolation_rule=intraday_bar_interpolation_rule,
        valuation_column=valuation_column,
        valuation_maximum_staleness_seconds=valuation_maximum_staleness_seconds,
        fail_on_missing_prices=fail_on_missing_prices,
        commission_fee=commission_fee,
        scheduled=scheduled,
        provider_get_portfolio_configuration=get_portfolio_configuration,
        provider_update_portfolio_configuration_row=update_portfolio_configuration_row,
        provider_validate_portfolio_references=validate_portfolio_references,
    )


def scheduled_portfolio_configurations() -> list[AlpacaPortfolioConfiguration]:
    """Return every portfolio configuration the portfolio Job's scheduled run includes.

    A portfolio not yet adopted runs as every other one does (ADR 0028, as amended).
    """
    return _portfolio_query().scheduled_portfolios()


def portfolio_configurations_by_uids(
    configuration_uids: Sequence[uuid.UUID | str],
) -> dict[str, AlpacaPortfolioConfiguration]:
    """The portfolio configurations of these UIDs, keyed by UID string, in one read.

    A UID with no configuration is absent from the answer.
    """
    uids = _uuid_list(list(configuration_uids))
    return _portfolio_query().by_uids(uids) if uids else {}


def delete_portfolio_configuration_row(configuration_uid: uuid.UUID | str) -> dict[str, Any]:
    return _shared_portfolio_configurations.delete_portfolio_configuration_row(
        configuration_uid,
        PortfolioConfigurationType=AlpacaPortfolioConfiguration,
        provider_get_portfolio_configuration=get_portfolio_configuration,
    )


def _select_rows(table: type[ProjectBase], statement: Any) -> list[dict[str, Any]]:
    """Run one select of this application's own tables and answer its rows."""
    from msm.bootstrap import resolve_runtime
    from msm.repositories.base import compile_markets_statement, execute_markets_operation

    _start_runtime()
    runtime = resolve_runtime(models=[table], row_model_name=table.__markets_base_identifier__)
    operation = compile_markets_statement(statement, context=runtime.context, operation="select")
    return operation_result_rows(execute_markets_operation(operation, context=runtime.context))


def delete_rows_in(table: type[ProjectBase], column: str, values: Sequence[Any]) -> None:
    return _shared_portfolio_configurations.delete_rows_in(
        table, column, values, start_runtime=_start_runtime
    )


# Statements one MetaTables transaction holds (MetaTables ADR 0026).
class OwnTableWrites(PrivateWrites):
    """Use this provider's authorized runtime for its private tables."""

    def __init__(self) -> None:
        super().__init__(start_runtime=_start_runtime, name="alpaca_connectors.own_table_writes")


def delete_portfolio_configuration_rows(configuration_uids: Sequence[uuid.UUID | str]) -> None:
    return _shared_portfolio_configurations.delete_portfolio_configuration_rows(
        configuration_uids,
        PortfolioConfigurationTableType=AlpacaPortfolioConfigurationTable,
        provider_delete_rows_in=delete_rows_in,
    )


def inline_rebalance_configurations(
    portfolio_configuration_uids: Sequence[uuid.UUID | str],
) -> dict[str, PortfolioRebalanceConfiguration]:
    return _shared_portfolio_configurations.inline_rebalance_configurations(
        portfolio_configuration_uids,
        PortfolioRebalanceConfigurationType=PortfolioRebalanceConfiguration,
        PortfolioRebalanceConfigurationTableType=PortfolioRebalanceConfigurationTable,
        select_rows=_select_rows,
    )


def rebalance_configuration_uids_named(
    rebalance_configuration_uids: Sequence[uuid.UUID | str],
    *,
    excluding: Sequence[uuid.UUID | str] = (),
) -> set[str]:
    return _shared_portfolio_configurations.rebalance_configuration_uids_named(
        rebalance_configuration_uids,
        excluding=excluding,
        PortfolioConfigurationTableType=AlpacaPortfolioConfigurationTable,
        select_rows=_select_rows,
    )


def delete_rebalance_configuration_rows(configuration_uids: Sequence[uuid.UUID | str]) -> None:
    return _shared_portfolio_configurations.delete_rebalance_configuration_rows(
        configuration_uids,
        PortfolioRebalanceConfigurationTableType=PortfolioRebalanceConfigurationTable,
        provider_delete_rows_in=delete_rows_in,
    )


def portfolio_configurations_of_account(
    account_uid: uuid.UUID | str,
) -> list[AlpacaPortfolioConfiguration]:
    from alpaca_connectors.markets_api import MARKETS_BATCH_SIZE

    return _shared_portfolio_configurations.portfolio_configurations_of_account(
        account_uid,
        markets_batch_size=MARKETS_BATCH_SIZE,
        provider_list_portfolio_configurations=list_portfolio_configurations,
    )


def portfolio_configurations_naming_bars(
    bars_configuration_uid: uuid.UUID | str,
) -> list[AlpacaPortfolioConfiguration]:
    """The portfolios that name a bars feed: those not yet adopted, priced by it (ADR 0024)."""
    return portfolio_configurations_naming_any_bars([bars_configuration_uid])


def portfolio_configurations_naming_any_bars(
    bars_configuration_uids: Sequence[uuid.UUID | str],
) -> list[AlpacaPortfolioConfiguration]:
    """The portfolios that name any of these bars feeds, in one read (issue #46)."""
    from sqlalchemy import select

    from alpaca_connectors.markets_api import read_in_batches

    table = AlpacaPortfolioConfigurationTable
    return [
        AlpacaPortfolioConfiguration.model_validate(row)
        for row in read_in_batches(
            lambda batch: _select_rows(
                table, select(table).where(table.bars_configuration_uid.in_(batch))
            ),
            _uuid_list(bars_configuration_uids),
        )
    ]


def unadopted_portfolio_configurations() -> list[AlpacaPortfolioConfiguration]:
    """Every portfolio without an account or a signal definition yet (ADR 0028, decision 9)."""
    from msm.bootstrap import resolve_runtime
    from msm.repositories.base import compile_markets_statement, execute_markets_operation
    from sqlalchemy import or_, select

    table = AlpacaPortfolioConfigurationTable
    _start_runtime()
    runtime = resolve_runtime(models=[table], row_model_name="AlpacaPortfolioConfiguration")
    operation = compile_markets_statement(
        select(table)
        .where(or_(table.account_uid.is_(None), table.signal_definition_uid.is_(None)))
        .order_by(table.name.asc(), table.uid.asc()),
        context=runtime.context,
        operation="select",
    )
    return [
        AlpacaPortfolioConfiguration.model_validate(row)
        for row in operation_result_rows(
            execute_markets_operation(operation, context=runtime.context)
        )
    ]


def portfolio_counts_by_definition(
    signal_definition_uids: Sequence[uuid.UUID | str],
    *,
    excluding: Sequence[uuid.UUID | str] = (),
) -> dict[str, int]:
    return _shared_portfolio_configurations.portfolio_counts_by_definition(
        signal_definition_uids,
        excluding=excluding,
        PortfolioConfigurationTableType=AlpacaPortfolioConfigurationTable,
        start_runtime=_start_runtime,
    )


def record_ended_portfolio(
    *,
    account_uid: uuid.UUID | str,
    portfolio_uid: uuid.UUID | str,
    portfolio_configuration_uid: uuid.UUID | str,
    signal_uid: str,
) -> EndedPortfolio:
    return _shared_portfolio_configurations.record_ended_portfolio(
        account_uid=account_uid,
        portfolio_uid=portfolio_uid,
        portfolio_configuration_uid=portfolio_configuration_uid,
        signal_uid=signal_uid,
        provider_record_ended_portfolios=record_ended_portfolios,
    )


def ended_portfolio_rows(records: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    return _shared_portfolio_configurations.ended_portfolio_rows(records, provider_utc_now=utc_now)


def record_ended_portfolios(records: Sequence[dict[str, Any]]) -> list[EndedPortfolio]:
    return _shared_portfolio_configurations.record_ended_portfolios(
        records,
        EndedPortfolioType=EndedPortfolio,
        EndedPortfolioTableType=EndedPortfolioTable,
        select_rows=_select_rows,
        provider_ended_portfolio_rows=ended_portfolio_rows,
    )


def ended_portfolios_of_account(account_uid: uuid.UUID | str) -> list[EndedPortfolio]:
    from alpaca_connectors.markets_api import MARKETS_BATCH_SIZE

    return _shared_portfolio_configurations.ended_portfolios_of_account(
        account_uid,
        markets_batch_size=MARKETS_BATCH_SIZE,
        EndedPortfolioType=EndedPortfolio,
        start_runtime=_start_runtime,
    )


def forget_ended_portfolio(record: EndedPortfolio) -> None:
    return _shared_portfolio_configurations.forget_ended_portfolio(
        record, provider_forget_ended_portfolios=forget_ended_portfolios
    )


def forget_ended_portfolios(records: Sequence[EndedPortfolio]) -> None:
    return _shared_portfolio_configurations.forget_ended_portfolios(
        records, EndedPortfolioTableType=EndedPortfolioTable, provider_delete_rows_in=delete_rows_in
    )


def ended_signal_uids(
    signal_uids: Sequence[str],
    *,
    excluding_portfolio_uids: Sequence[uuid.UUID | str] = (),
) -> set[str]:
    return _shared_portfolio_configurations.ended_signal_uids(
        signal_uids,
        excluding_portfolio_uids=excluding_portfolio_uids,
        EndedPortfolioTableType=EndedPortfolioTable,
        select_rows=_select_rows,
    )


def project_portfolio_configuration_models() -> list[type[ProjectBase]]:
    from alpaca_connectors.portfolios.signal_assets import SignalAssetTable

    return [
        SignalDefinitionTable,
        PortfolioRebalanceConfigurationTable,
        AlpacaPortfolioConfigurationTable,
        EndedPortfolioTable,
        SignalAssetTable,
    ]


__all__ = [
    "AlpacaPortfolioConfiguration",
    "AlpacaPortfolioConfigurationTable",
    "EndedPortfolio",
    "EndedPortfolioTable",
    "ended_portfolios_of_account",
    "delete_portfolio_configuration_rows",
    "delete_rows_in",
    "delete_rebalance_configuration_rows",
    "ended_signal_uids",
    "forget_ended_portfolio",
    "forget_ended_portfolios",
    "inline_rebalance_configurations",
    "portfolio_configurations_naming_any_bars",
    "rebalance_configuration_uids_named",
    "record_ended_portfolios",
    "portfolio_configurations_of_account",
    "portfolio_counts_by_definition",
    "record_ended_portfolio",
    "portfolio_configurations_naming_bars",
    "unadopted_portfolio_configurations",
    "PortfolioRebalanceConfiguration",
    "PortfolioRebalanceConfigurationTable",
    "DEFAULT_PORTFOLIO_CALENDAR_IDENTIFIER",
    "REBALANCE_CADENCES",
    "REBALANCE_EVENTS",
    "REBALANCE_STRATEGIES",
    "create_portfolio_configuration_row",
    "portfolio_configuration_values",
    "create_rebalance_configuration",
    "delete_portfolio_configuration_row",
    "delete_rebalance_configuration",
    "get_portfolio_configuration",
    "portfolio_configurations_by_uids",
    "get_rebalance_configuration",
    "list_portfolio_configurations",
    "list_rebalance_configurations",
    "normalize_rebalance_cadence",
    "normalize_rebalance_event",
    "normalize_rebalance_strategy",
    "project_portfolio_configuration_models",
    "rebalance_configurations_by_uids",
    "scheduled_portfolio_configurations",
    "update_portfolio_configuration",
    "update_portfolio_configuration_row",
    "update_rebalance_configuration",
    "validate_portfolio_references",
]
