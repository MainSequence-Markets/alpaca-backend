"""Signal definitions: the one kind of signal this connector makes (ADR 0028, decision 5).

ms-markets' signal belongs to nobody, and any ``Portfolio`` may follow any signal. This connector
builds one kind of portfolio (ADR 0027), so it makes one kind of signal, and only for an account:

- A definition belongs to one account (``CASCADE``) and is created by the account's owner. The
  application gives its key, unique within the account.
- Its signal is ms-markets' ``ApplicationWeights`` with provider ``alpaca-connectors`` and the key
  ``signal_key``: the account's UID with the application's key, so two accounts never produce the
  same signal. A definition adopted from a portfolio created before ADR 0028 keeps that
  portfolio's configuration UID as its key (decision 9), so its signal and history continue.
- Only the account's portfolios follow it: the portfolio configuration's
  ``(signal_definition_uid, account_uid)`` references ``(uid, account_uid)`` here.
- Its rows (the signal-asset rows here, and in Markets its observations and ``SignalMetadata``,
  which ``end_signal`` deletes) are deleted with it, once no ``Portfolio`` follows the signal
  (ADR 0031, decision 7).
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any, ClassVar

from ms_markets_connectors.services import signal_definitions as _shared_signal_definitions
from ms_markets_connectors.services.configuration_queries import ConfigurationQuery
from ms_markets_connectors.services.signal_definitions import (
    _UNSET_DESCRIPTION,
    SIGNAL_KEY_SEPARATOR,
    SignalDefinitionError,
    account_signal_key,
    legacy_signal_key,
    normalize_key,  # noqa: F401
)
from msm.api.base import MarketsMetaTableRow
from msm.base import markets_table_args, new_markets_uid
from msm.models import AccountTable
from pydantic import ConfigDict
from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from alpaca_connectors.base import ProjectBase
from alpaca_connectors.metatables import PROJECT_TABLE_APP, AlpacaMarketsMetaTableMixin
from metatables import schema_table_name

UTC = dt.timezone.utc


def utc_now() -> dt.datetime:
    return dt.datetime.now(UTC).replace(microsecond=0)


class SignalDefinitionTable(AlpacaMarketsMetaTableMixin, ProjectBase):
    """One signal an account's application provides weights for (ADR 0028, decision 5)."""

    __tablename__ = schema_table_name(PROJECT_TABLE_APP, "signal_definition")
    __markets_base_identifier__ = "AlpacaSignalDefinition"
    __metatable_description__ = (
        "One row per weights signal an application provides for one registered Alpaca account. "
        "The application's own key for the stream of weights, unique within the account, and the "
        "key of the Main Sequence signal it publishes to; only the account's portfolios follow "
        "it, and it is deleted with the account; created by the account's owner through the "
        "Alpaca Connectors application."
    )
    __metatable_labels__ = ["signals", "portfolios", "configuration", "alpaca"]
    __table_args__ = markets_table_args(
        "AlpacaSignalDefinition",
        CheckConstraint("length(trim(key)) > 0", name="ck_signal_definition_key"),
        UniqueConstraint("account_uid", "key", name="uq_signal_definition_account_key"),
        UniqueConstraint("uid", "account_uid", name="uq_signal_definition_uid_account"),
        Index(None, "account_uid"),
        Index(None, "signal_key", unique=True),
    )

    uid: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=new_markets_uid,
        info={
            "label": "Signal definition UID",
            "description": "Public UUID that identifies the signal definition.",
        },
    )
    account_uid: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(AccountTable.__table__.c.uid, ondelete="CASCADE"),
        nullable=False,
        info={
            "label": "Account UID",
            "description": (
                "Main Sequence account UID of the registered Alpaca brokerage account the signal "
                "belongs to; the signal is deleted with the account."
            ),
        },
    )
    key: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        info={
            "label": "Key",
            "description": (
                "The application's own stable key for this stream of weights, unique within the "
                "account."
            ),
        },
    )
    signal_key: Mapped[str] = mapped_column(
        String(512),
        nullable=False,
        info={
            "label": "Signal key",
            "description": (
                "Key of the Main Sequence application-weights signal the definition publishes to: "
                "the account UID and the application's key, or the configuration UID of a "
                "portfolio created before signal definitions existed."
            ),
        },
    )
    name: Mapped[str] = mapped_column(
        String(255),
        nullable=False,
        info={"label": "Name", "description": "Display name of the signal."},
    )
    description: Mapped[str | None] = mapped_column(
        Text,
        nullable=True,
        info={
            "label": "Description",
            "description": "Free-text description of the signal; null when none was given.",
        },
    )
    created_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        info={"label": "Created at", "description": "Time, in UTC, the definition was created."},
    )
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utc_now,
        onupdate=utc_now,
        info={"label": "Updated at", "description": "Time, in UTC, the definition last changed."},
    )


class SignalDefinition(MarketsMetaTableRow):
    model_config = ConfigDict(extra="ignore", frozen=True)

    __table__: ClassVar[type[SignalDefinitionTable]] = SignalDefinitionTable
    __required_tables__: ClassVar[list[type[ProjectBase]]] = [SignalDefinitionTable]

    account_uid: uuid.UUID
    key: str
    signal_key: str
    name: str
    description: str | None
    created_at: dt.datetime
    updated_at: dt.datetime


def signal_configuration(signal_key: str) -> Any:
    from msm_portfolios.contrib.signals import ApplicationWeightsConfig

    from alpaca_connectors.settings import PROJECT_NAMESPACE

    return ApplicationWeightsConfig(provider=PROJECT_NAMESPACE, key=str(signal_key))


def weights_signal(signal_key: str) -> Any:
    """The ``ApplicationWeights`` signal of a key, on Markets' published series (ADR 0031).

    No output table: the signal's weights are Markets' own rows, and this application keeps no
    table of them.
    """
    from msm_portfolios.contrib.signals import ApplicationWeights

    return ApplicationWeights.from_signal_configuration(signal_configuration(signal_key))


class _SignalIdentity:
    """The payload ``ApplicationWeights`` hashes into its signal UID, without an updater.

    Building the updater binds its output table to the backend catalog; a UID is a pure hash of
    the class path and the configuration, so listings and the bars resolution compute it here.
    """

    def __init__(self, signal_key: str) -> None:
        self._configuration = signal_configuration(signal_key)

    def build_configuration(self) -> dict[str, Any]:
        from msm_portfolios.contrib.signals import ApplicationWeights
        from msm_portfolios.time_index.signals.weights import _class_import_path

        return {
            "table_updater_class_import_path": _class_import_path(ApplicationWeights),
            "config": self._configuration,
        }


def signal_uid_for_key(signal_key: str) -> str:
    """The UID of the signal published under ``signal_key``."""
    from msm_portfolios.time_index.signals.weights import compute_signal_uid

    return str(compute_signal_uid(_SignalIdentity(signal_key)))


def definition_signal_uid(definition: SignalDefinition) -> str:
    return _shared_signal_definitions.definition_signal_uid(
        definition, provider_signal_uid_for_key=signal_uid_for_key
    )


def _start_runtime() -> None:
    from alpaca_connectors.runtime import application_runtime_models, start_markets_engine

    start_markets_engine(models=application_runtime_models())


def get_signal_definition(definition_uid: Any) -> SignalDefinition | None:
    _start_runtime()
    return SignalDefinition.get_by_uid(definition_uid)


def signal_definitions_by_uids(definition_uids: Any) -> dict[str, SignalDefinition]:
    """The definitions of the given UIDs, in requests of at most ``MARKETS_BATCH_SIZE`` keys."""
    from alpaca_connectors.markets_api import read_in_batches

    uids = sorted({str(uuid.UUID(str(uid))) for uid in definition_uids if uid is not None})
    if not uids:
        return {}
    _start_runtime()
    rows = read_in_batches(
        lambda batch: SignalDefinition.filter(uid__in=batch, limit=len(batch)), uids
    )
    return {str(row.uid): row for row in rows}


def account_signal_definition(account_uid: Any, key: str) -> SignalDefinition | None:
    return _shared_signal_definitions.account_signal_definition(
        account_uid, key, SignalDefinitionType=SignalDefinition, start_runtime=_start_runtime
    )


def _signal_query() -> ConfigurationQuery:
    from msm.bootstrap import resolve_runtime

    _start_runtime()
    table = SignalDefinitionTable
    runtime = resolve_runtime(models=[table], row_model_name="SignalDefinition")
    return ConfigurationQuery(
        table=table, model=SignalDefinition, context=runtime.context, scope=()
    )


def list_signal_definitions(
    *,
    account_uids: Any = None,
    limit: int = 25,
    offset: int = 0,
    search: str | None = None,
    uids: Any = None,
) -> tuple[list[SignalDefinition], int]:
    """A page of definitions, optionally of the given accounts or ``uids`` only, by name."""
    return _signal_query().signals(
        account_uids=account_uids, limit=limit, offset=offset, search=search, uids=uids
    )


def _require_signal_free(signal_key: str) -> None:
    from alpaca_connectors.portfolios.signal_observations import read_signal_observation_bounds

    return _shared_signal_definitions._require_signal_free(
        signal_key,
        read_signal_observation_bounds=read_signal_observation_bounds,
        provider_signal_uid_for_key=signal_uid_for_key,
    )


def create_signal_definition(
    *,
    account_uid: Any,
    key: Any,
    name: Any,
    description: Any = None,
    signal_key: str | None = None,
    key_checked: bool = False,
) -> SignalDefinition:
    return _shared_signal_definitions.create_signal_definition(
        account_uid=account_uid,
        key=key,
        name=name,
        description=description,
        signal_key=signal_key,
        key_checked=key_checked,
        SignalDefinitionType=SignalDefinition,
        SignalDefinitionTableType=SignalDefinitionTable,
        start_runtime=_start_runtime,
        provider_utc_now=utc_now,
        require_signal_free=_require_signal_free,
        provider_account_signal_definition=account_signal_definition,
    )


def update_signal_definition(
    definition_uid: Any,
    *,
    name: Any = None,
    description: Any = _UNSET_DESCRIPTION,
) -> SignalDefinition:
    return _shared_signal_definitions.update_signal_definition(
        definition_uid,
        name=name,
        description=description,
        SignalDefinitionType=SignalDefinition,
        provider_get_signal_definition=get_signal_definition,
        provider_utc_now=utc_now,
    )


def signal_kept_by_ended_portfolio(signal_uid: str) -> bool:
    from alpaca_connectors.portfolios.configurations import ended_signal_uids

    return _shared_signal_definitions.signal_kept_by_ended_portfolio(
        signal_uid, ended_signal_uids=ended_signal_uids
    )


def delete_signal_rows(signal_uid: str) -> str:
    return _shared_signal_definitions.delete_signal_rows(
        signal_uid, provider_delete_signals_rows=delete_signals_rows
    )


def delete_signals_rows(signal_uids: Any, *, kept: Any = ()) -> dict[str, str]:
    from alpaca_connectors.markets_api import end_signals
    from alpaca_connectors.portfolios.configurations import ended_signal_uids
    from alpaca_connectors.portfolios.signal_assets import forget_signals_assets

    return _shared_signal_definitions.delete_signals_rows(
        signal_uids,
        kept=kept,
        end_signals=end_signals,
        ended_signal_uids=ended_signal_uids,
        forget_signals_assets=forget_signals_assets,
    )


def end_signal_definitions(definitions: Any) -> dict[str, dict[str, Any]]:
    from alpaca_connectors.portfolios.configurations import (
        delete_rows_in,
        portfolio_counts_by_definition,
    )

    return _shared_signal_definitions.end_signal_definitions(
        definitions,
        delete_rows_in=delete_rows_in,
        portfolio_counts_by_definition=portfolio_counts_by_definition,
        SignalDefinitionTableType=SignalDefinitionTable,
        provider_definition_signal_uid=definition_signal_uid,
        provider_delete_signals_rows=delete_signals_rows,
    )


def delete_signal_definition(definition_uid: Any) -> dict[str, Any]:
    from alpaca_connectors.portfolios.configurations import AlpacaPortfolioConfiguration

    return _shared_signal_definitions.delete_signal_definition(
        definition_uid,
        PortfolioConfiguration=AlpacaPortfolioConfiguration,
        SignalDefinitionType=SignalDefinition,
        provider_get_signal_definition=get_signal_definition,
        provider_definition_signal_uid=definition_signal_uid,
        provider_delete_signal_rows=delete_signal_rows,
    )


def project_signal_definition_models() -> list[type[ProjectBase]]:
    return [SignalDefinitionTable]


__all__ = [
    "SIGNAL_KEY_SEPARATOR",
    "SignalDefinition",
    "SignalDefinitionError",
    "SignalDefinitionTable",
    "account_signal_definition",
    "account_signal_key",
    "create_signal_definition",
    "definition_signal_uid",
    "delete_signal_definition",
    "delete_signal_rows",
    "delete_signals_rows",
    "end_signal_definitions",
    "get_signal_definition",
    "legacy_signal_key",
    "list_signal_definitions",
    "project_signal_definition_models",
    "signal_configuration",
    "signal_definitions_by_uids",
    "signal_kept_by_ended_portfolio",
    "signal_uid_for_key",
    "update_signal_definition",
    "weights_signal",
]
