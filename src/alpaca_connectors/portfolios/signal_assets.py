"""Every asset each signal has ever published (ADR 0024, decision 5).

`AlpacaSignalWeightsStorage` grows with every observation, and its only index leads with
``time_index``, so "every asset this signal ever published" read from it walks the series. This
table keeps the answer as one row per ``(signal_uid, asset_identifier)``, so a `portfolios` bars
configuration resolves its assets by primary key, whatever the number of observations.

The provided-weights service writes it before ``ApplicationWeights.publish``. Writing first keeps
it a superset of what is published: a publication that then fails leaves at worst an asset fetched
that no portfolio holds yet, never a held asset without bars.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Iterable, Sequence
from typing import Any

from ms_markets_connectors.services import signal_assets as _shared_signal_assets
from msm.base import markets_table_args
from sqlalchemy import DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from alpaca_connectors.base import ProjectBase
from alpaca_connectors.metatables import PROJECT_TABLE_APP, AlpacaMarketsMetaTableMixin
from metatables import schema_table_name

UTC = dt.timezone.utc


def utc_now() -> dt.datetime:
    return dt.datetime.now(UTC).replace(microsecond=0)


class SignalAssetTable(AlpacaMarketsMetaTableMixin, ProjectBase):
    """One row per signal and asset the signal has ever published."""

    __tablename__ = schema_table_name(PROJECT_TABLE_APP, "signal_asset")
    __markets_base_identifier__ = "SignalAsset"
    __metatable_description__ = (
        "One row per weight signal and asset it has ever published. Which US stocks and "
        "exchange-traded funds each application-provided weights signal of the Alpaca "
        "Connectors application has given a weight, zero included, so price updates can find "
        "the assets a portfolio needs without reading the signal's whole history; written by "
        "the application each time a signal publishes."
    )
    __metatable_labels__ = ["signals", "portfolios", "configuration", "alpaca"]
    __table_args__ = markets_table_args("SignalAsset")

    signal_uid: Mapped[str] = mapped_column(
        String(255),
        primary_key=True,
        nullable=False,
        info={
            "label": "Signal UID",
            "description": "UID of the weight signal that published the asset.",
        },
    )
    asset_identifier: Mapped[str] = mapped_column(
        String(255),
        primary_key=True,
        nullable=False,
        info={
            "label": "Asset identifier",
            "description": "Main Sequence asset unique identifier the signal gave a weight.",
        },
    )
    first_published_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        info={
            "label": "First published at",
            "description": "Time, in UTC, the asset was first recorded for the signal.",
        },
    )


def _start_runtime() -> Any:
    from msm.bootstrap import resolve_runtime

    from alpaca_connectors.runtime import application_runtime_models, start_markets_engine

    start_markets_engine(models=application_runtime_models())
    return resolve_runtime(models=[SignalAssetTable], row_model_name="SignalAsset")


def record_signal_assets(
    signal_uid: str,
    asset_identifiers: Iterable[str],
    *,
    at: dt.datetime | None = None,
    new_signal: bool = False,
) -> list[str]:
    return _shared_signal_assets.record_signal_assets(
        signal_uid,
        asset_identifiers,
        at=at,
        new_signal=new_signal,
        SignalAssetTableType=SignalAssetTable,
        start_runtime=_start_runtime,
        provider_utc_now=utc_now,
    )


def assets_by_signal(signal_uids: Sequence[str]) -> dict[str, list[str]]:
    return _shared_signal_assets.assets_by_signal(
        signal_uids, SignalAssetTableType=SignalAssetTable, start_runtime=_start_runtime
    )


def assets_for_signals(signal_uids: Sequence[str]) -> list[str]:
    return _shared_signal_assets.assets_for_signals(
        signal_uids, SignalAssetTableType=SignalAssetTable, start_runtime=_start_runtime
    )


def forget_signal_assets(signal_uid: str) -> None:
    return _shared_signal_assets.forget_signal_assets(
        signal_uid, provider_forget_signals_assets=forget_signals_assets
    )


def forget_signals_assets(signal_uids: Iterable[str]) -> None:
    return _shared_signal_assets.forget_signals_assets(
        signal_uids, SignalAssetTableType=SignalAssetTable, start_runtime=_start_runtime
    )


def project_signal_asset_models() -> list[type[ProjectBase]]:
    return [SignalAssetTable]


__all__ = [
    "SignalAssetTable",
    "assets_by_signal",
    "assets_for_signals",
    "forget_signal_assets",
    "forget_signals_assets",
    "project_signal_asset_models",
    "record_signal_assets",
]
