"""Project-owned Alpaca identity details for canonical ms-markets assets.

``AssetTable`` remains provider-neutral.  Every asset registered by this connector is keyed by
the immutable Alpaca asset UUID and has exactly one row in this table.  OpenFIGI details are a
separate, optional enrichment.
"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any, ClassVar

from ms_markets_connectors.services import asset_details as _shared_asset_details
from msm.api.base import MarketsMetaTableRow, operation_result_rows
from msm.base import markets_table_args
from msm.models import AssetTable
from pydantic import AliasChoices, ConfigDict, Field
from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import Uuid

from alpaca_connectors.base import ProjectBase
from alpaca_connectors.metatables import PROJECT_TABLE_APP, AlpacaMarketsMetaTableMixin
from alpaca_connectors.provider_identity import VENUE
from metatables import schema_table_name

ALPACA_IDENTIFIER_PREFIX = "ALPACA::"

ASSET_TYPE_BY_ALPACA_CLASS = {
    "us_equity": "equity",
    "us_option": "option",
    "crypto": "crypto",
    "crypto_perp": "crypto_perpetual",
}

# The stored ms-markets calendar each Alpaca class trades on (ADR 0026). ms-markets 4 computes an
# asset's price bars from its linked calendar and refuses a price update for an asset with none.
# US equities and US equity options trade NYSE sessions; crypto trades every day.
TRADING_CALENDAR_BY_ALPACA_CLASS = {
    "us_equity": "NYSE",
    "us_option": "NYSE",
    "crypto": "CRYPTO_24_7",
    "crypto_perp": "CRYPTO_24_7",
}


def normalize_alpaca_asset_id(value: uuid.UUID | str) -> uuid.UUID:
    """Return a validated Alpaca UUID."""
    return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value).strip())


def build_alpaca_unique_identifier(value: uuid.UUID | str) -> str:
    """Build the canonical provider-native ``Asset.unique_identifier``."""
    return f"{ALPACA_IDENTIFIER_PREFIX}{normalize_alpaca_asset_id(value)}"


def parse_alpaca_unique_identifier(value: str) -> uuid.UUID:
    """Parse a canonical Alpaca identifier, rejecting every other namespace."""
    if not value.startswith(ALPACA_IDENTIFIER_PREFIX):
        raise ValueError(f"Not an Alpaca asset identifier: {value!r}.")
    return normalize_alpaca_asset_id(value.removeprefix(ALPACA_IDENTIFIER_PREFIX))


def asset_type_from_alpaca_class(asset_class: str) -> str:
    """Map the Alpaca provider class to the small ms-markets asset taxonomy."""
    normalized = str(asset_class).strip().lower()
    try:
        return ASSET_TYPE_BY_ALPACA_CLASS[normalized]
    except KeyError as exc:
        supported = ", ".join(sorted(ASSET_TYPE_BY_ALPACA_CLASS))
        raise ValueError(
            f"Unsupported Alpaca asset_class {asset_class!r}. Supported values: {supported}."
        ) from exc


def trading_calendar_from_alpaca_class(asset_class: str) -> str:
    """The ``unique_identifier`` of the stored calendar an Alpaca class trades on."""
    normalized = str(asset_class).strip().lower()
    try:
        return TRADING_CALENDAR_BY_ALPACA_CLASS[normalized]
    except KeyError as exc:
        supported = ", ".join(sorted(TRADING_CALENDAR_BY_ALPACA_CLASS))
        raise ValueError(
            f"Unsupported Alpaca asset_class {asset_class!r}. Supported values: {supported}."
        ) from exc


class AlpacaAssetDetailsTable(AlpacaMarketsMetaTableMixin, ProjectBase):
    """Required Alpaca provider details, one row per connector-owned Asset."""

    __tablename__ = schema_table_name(PROJECT_TABLE_APP, "asset_alpaca")
    __markets_base_identifier__ = "AlpacaAssetDetails"
    __metatable_description__ = (
        "One row per asset registered from Alpaca. Security reference data for US stocks and "
        "exchange-traded funds: the immutable Alpaca asset ID, ticker symbol, listing exchange, "
        "catalog status and trading permissions, taken from the Alpaca trading asset catalog each "
        "time the asset is registered."
    )
    __metatable_labels__ = ["equities", "us", "reference-data", "alpaca"]
    __table_args__ = markets_table_args(
        "AlpacaAssetDetails",
        Index(None, "alpaca_asset_id", unique=True),
        Index(None, "symbol"),
        Index(None, "asset_class", "symbol"),
        Index(None, "exchange"),
    )

    asset_uid: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(AssetTable.__table__.c.uid, ondelete="CASCADE"),
        primary_key=True,
        nullable=False,
        info={
            "label": "Asset UID",
            "description": "Main Sequence asset UID of the registered asset these details describe.",
        },
    )
    alpaca_asset_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        nullable=False,
        info={
            "label": "Alpaca asset ID",
            "description": (
                "Immutable UUID Alpaca assigns to the asset; the asset's Main Sequence unique "
                "identifier is ALPACA:: followed by this UUID."
            ),
        },
    )
    symbol: Mapped[str] = mapped_column(
        String(64),
        nullable=False,
        info={
            "label": "Symbol",
            "description": (
                "Upper-case ticker symbol Alpaca listed the asset under at the latest "
                "registration, for example IVV; unlike the Alpaca asset ID it can change."
            ),
        },
    )
    name: Mapped[str | None] = mapped_column(
        String(255),
        nullable=True,
        info={
            "label": "Name",
            "description": "Company or fund name Alpaca reports; null when Alpaca reports none.",
        },
    )
    asset_class: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        info={
            "label": "Asset class",
            "description": "Alpaca asset class: us_equity, us_option, crypto or crypto_perp.",
        },
    )
    exchange: Mapped[str | None] = mapped_column(
        String(32),
        nullable=True,
        info={
            "label": "Exchange",
            "description": (
                "Alpaca listing exchange code, such as NASDAQ, NYSE, ARCA, AMEX, BATS or OTC; "
                "null or empty when Alpaca reports none."
            ),
        },
    )
    status: Mapped[str] = mapped_column(
        String(32),
        nullable=False,
        info={
            "label": "Catalog status",
            "description": (
                "Status of the asset in the Alpaca catalog at the latest registration: active or "
                "inactive."
            ),
        },
    )
    tradable: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        info={
            "label": "Tradable",
            "description": "Whether Alpaca accepted orders for the asset at the latest registration.",
        },
    )
    marginable: Mapped[bool | None] = mapped_column(
        Boolean,
        nullable=True,
        info={
            "label": "Marginable",
            "description": (
                "Whether Alpaca lets the asset be bought on margin; null when Alpaca did not "
                "report it."
            ),
        },
    )
    shortable: Mapped[bool | None] = mapped_column(
        Boolean,
        nullable=True,
        info={
            "label": "Shortable",
            "description": (
                "Whether Alpaca allows short selling the asset; null when Alpaca did not report it."
            ),
        },
    )
    easy_to_borrow: Mapped[bool | None] = mapped_column(
        Boolean,
        nullable=True,
        info={
            "label": "Easy to borrow",
            "description": (
                "Whether Alpaca classifies the asset as easy to borrow for short selling; null "
                "when Alpaca did not report it."
            ),
        },
    )
    fractionable: Mapped[bool | None] = mapped_column(
        Boolean,
        nullable=True,
        info={
            "label": "Fractionable",
            "description": (
                "Whether Alpaca accepts fractional-share orders for the asset; null when Alpaca "
                "did not report it."
            ),
        },
    )
    attributes: Mapped[list[str]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
        info={
            "label": "Attributes",
            "description": (
                "JSON list of Alpaca asset attribute codes, such as ptp_no_exception, ipo or "
                "has_options; an empty list when Alpaca reports none."
            ),
        },
    )
    raw_payload: Mapped[dict[str, Any] | None] = mapped_column(
        JSON,
        nullable=True,
        info={
            "label": "Raw payload",
            "description": (
                "Alpaca asset record exactly as the trading API returned it, as a JSON object; "
                "null when it was not captured."
            ),
        },
    )
    refreshed_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        info={
            "label": "Refreshed at",
            "description": "Time, in UTC, these details were last read from the Alpaca catalog.",
        },
    )


class AlpacaAssetDetails(MarketsMetaTableRow):
    """Typed row API for ``AlpacaAssetDetailsTable``."""

    model_config = ConfigDict(extra="ignore", frozen=True)

    __table__: ClassVar[type[AlpacaAssetDetailsTable]] = AlpacaAssetDetailsTable
    # Own tables only: the Asset foreign key is a reference by physical name (ms-markets ADR 0047).
    __required_tables__: ClassVar[list[type[Any]]] = [AlpacaAssetDetailsTable]
    __upsert_keys__: ClassVar[tuple[str, ...]] = ("asset_uid",)

    uid: uuid.UUID = Field(validation_alias=AliasChoices("uid", "asset_uid"))
    asset_uid: uuid.UUID
    alpaca_asset_id: uuid.UUID
    symbol: str
    name: str | None
    asset_class: str
    exchange: str | None
    status: str
    tradable: bool
    marginable: bool | None
    shortable: bool | None
    easy_to_borrow: bool | None
    fractionable: bool | None
    attributes: list[str]
    raw_payload: dict[str, Any] | None
    refreshed_at: dt.datetime


def alpaca_details_for_asset_uid(asset_uid: uuid.UUID | str) -> AlpacaAssetDetails | None:
    """Return the required Alpaca detail row for one Asset UID."""
    rows = AlpacaAssetDetails.filter(asset_uid=str(asset_uid), limit=1)
    return rows[0] if rows else None


def alpaca_details_for_asset_id(alpaca_asset_id: uuid.UUID | str) -> AlpacaAssetDetails | None:
    """Return the Alpaca detail row for one immutable provider UUID."""
    rows = AlpacaAssetDetails.filter(
        alpaca_asset_id=str(normalize_alpaca_asset_id(alpaca_asset_id)),
        limit=1,
    )
    return rows[0] if rows else None


def upsert_alpaca_asset_details(
    *,
    asset_uid: uuid.UUID | str,
    values: dict[str, Any],
) -> AlpacaAssetDetails:
    return _shared_asset_details.upsert_asset_details(
        asset_uid=asset_uid,
        values=values,
        AssetDetailsType=AlpacaAssetDetails,
        AssetDetailsTableType=AlpacaAssetDetailsTable,
        build_unique_identifier=build_alpaca_unique_identifier,
        normalize_asset_id=normalize_alpaca_asset_id,
        operation_result_rows=operation_result_rows,
        venue=VENUE,
    )


def project_asset_models() -> list[type]:
    """Project-owned asset MetaTables for migrations and runtime attachment."""
    return [AlpacaAssetDetailsTable]


__all__ = [
    "ALPACA_IDENTIFIER_PREFIX",
    "AlpacaAssetDetails",
    "AlpacaAssetDetailsTable",
    "alpaca_details_for_asset_id",
    "alpaca_details_for_asset_uid",
    "asset_type_from_alpaca_class",
    "build_alpaca_unique_identifier",
    "normalize_alpaca_asset_id",
    "parse_alpaca_unique_identifier",
    "project_asset_models",
    "upsert_alpaca_asset_details",
]
