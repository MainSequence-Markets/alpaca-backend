from __future__ import annotations

import uuid
from types import SimpleNamespace
from unittest.mock import patch

from alpaca_connectors.assets.resolution import (
    assets_for_ticker,
    ticker_and_optional_figi_by_unique_identifiers,
)


def _asset(asset_uid: uuid.UUID) -> SimpleNamespace:
    return SimpleNamespace(
        uid=asset_uid, unique_identifier=f"ALPACA::{asset_uid}", asset_type="equity"
    )


def test_bar_identity_details_use_one_markets_read_and_one_own_query() -> None:
    from msm.api.assets import Asset, OpenFigiDetails

    asset_uids = [uuid.UUID(int=index + 1) for index in range(3)]
    identifiers = [f"ALPACA::{asset_uid}" for asset_uid in asset_uids]
    own_queries: list[object] = []

    def details_rows(where):
        own_queries.append(where)
        return [
            {"asset_uid": asset_uids[0], "symbol": "AAA"},
            {"asset_uid": asset_uids[1], "symbol": "BBB"},
        ]

    with (
        patch.object(
            Asset,
            "get_many_by_unique_identifier",
            classmethod(
                lambda cls, values: {value: _asset(uuid.UUID(value[8:])) for value in values}
            ),
        ),
        patch.object(
            OpenFigiDetails,
            "filter",
            classmethod(
                lambda cls, **kw: [SimpleNamespace(asset_uid=asset_uids[0], figi="BBG000")]
            ),
        ),
        patch("alpaca_connectors.assets.resolution._alpaca_details_rows", details_rows),
    ):
        result = ticker_and_optional_figi_by_unique_identifiers([*identifiers, identifiers[0]])

    assert result == {
        identifiers[0]: ("AAA", "BBG000"),
        identifiers[1]: ("BBB", None),
        identifiers[2]: (None, None),
    }
    assert len(own_queries) == 1


def test_ticker_lookup_reads_own_details_then_markets_assets() -> None:
    from msm.api.assets import Asset

    asset_uid = uuid.UUID(int=9)
    with (
        patch(
            "alpaca_connectors.assets.resolution._alpaca_details_rows",
            lambda where: [{"asset_uid": asset_uid, "symbol": "IVV"}],
        ),
        patch.object(Asset, "filter", classmethod(lambda cls, **kw: [_asset(asset_uid)])),
    ):
        (asset,) = assets_for_ticker("ivv")

    assert asset.unique_identifier == f"ALPACA::{asset_uid}"
