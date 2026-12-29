from __future__ import annotations

import datetime as dt
import unittest
from unittest.mock import patch

import pandas as pd

from alpaca_connectors.market_data.alpaca_bars_support import (
    normalize_stock_bars_frame,
    resolve_asset_bindings_from_category_assets,
)

UTC = dt.timezone.utc


class AlpacaBarsSupportTests(unittest.TestCase):
    def test_normalize_stock_bars_frame_filters_duplicates_and_last_updates(self) -> None:
        frame = pd.DataFrame(
            [
                {
                    "symbol": "AAPL",
                    "timestamp": pd.Timestamp("2026-04-10T04:00:00Z"),
                    "open": 100.0,
                    "high": 101.0,
                    "low": 99.0,
                    "close": 100.5,
                    "volume": 1_000.0,
                    "trade_count": 10.0,
                    "vwap": 100.2,
                },
                {
                    "symbol": "AAPL",
                    "timestamp": pd.Timestamp("2026-04-11T04:00:00Z"),
                    "open": 101.0,
                    "high": 102.0,
                    "low": 100.0,
                    "close": 101.5,
                    "volume": 1_100.0,
                    "trade_count": 11.0,
                    "vwap": 101.2,
                },
                {
                    "symbol": "AAPL",
                    "timestamp": pd.Timestamp("2026-04-11T04:00:00Z"),
                    "open": 101.1,
                    "high": 102.1,
                    "low": 100.1,
                    "close": 101.6,
                    "volume": 1_111.0,
                    "trade_count": 12.0,
                    "vwap": 101.3,
                },
            ]
        ).set_index(["symbol", "timestamp"])

        normalized = normalize_stock_bars_frame(
            frame=frame,
            frequency_id="1d",
            asset_identifier_by_symbol={"AAPL": "FIGI_AAPL"},
            last_update_by_asset_identifier={
                "FIGI_AAPL": dt.datetime(2026, 4, 11, 12, 0, tzinfo=UTC),
            },
            period_cutoff=dt.datetime(2026, 4, 12, tzinfo=UTC),
        )

        self.assertEqual(list(normalized.index.names), ["time_index", "asset_identifier"])
        self.assertEqual(
            str(normalized.index.get_level_values("time_index").dtype), "datetime64[ns, UTC]"
        )
        self.assertEqual(len(normalized), 1)
        self.assertEqual(
            normalized.index[0],
            (pd.Timestamp("2026-04-11T20:00:00Z"), "FIGI_AAPL"),
        )
        self.assertEqual(
            normalized.iloc[0]["open_time"],
            pd.Timestamp("2026-04-11T13:30:00Z"),
        )
        self.assertEqual(float(normalized.iloc[0]["close"]), 101.6)

    def test_daily_bars_are_stamped_at_their_nyse_session_close(self) -> None:
        # ms-markets puts daily bars on the session closes of the asset's calendar: a bar stamped
        # 16:00 on an early-close day would fall between two sessions.
        # Alpaca stamps a daily bar at midnight New York: 04:00Z in summer, 05:00Z in winter.
        starts = ("2025-07-03T04:00:00Z", "2025-11-26T05:00:00Z", "2025-11-28T05:00:00Z")
        frame = pd.DataFrame(
            [
                {
                    "symbol": "AAPL",
                    "timestamp": pd.Timestamp(start),
                    "open": 100.0,
                    "high": 101.0,
                    "low": 99.0,
                    "close": 100.5,
                    "volume": 1_000.0,
                    "trade_count": 10.0,
                    "vwap": 100.2,
                }
                for start in starts
            ]
        ).set_index(["symbol", "timestamp"])

        normalized = normalize_stock_bars_frame(
            frame=frame,
            frequency_id="1d",
            asset_identifier_by_symbol={"AAPL": "FIGI_AAPL"},
            last_update_by_asset_identifier={"FIGI_AAPL": dt.datetime(2025, 1, 1, tzinfo=UTC)},
            period_cutoff=dt.datetime(2025, 12, 1, tzinfo=UTC),
        )

        self.assertEqual(
            list(normalized.index.get_level_values("time_index")),
            [
                pd.Timestamp("2025-07-03T17:00:00Z"),  # 13:00 New York, early close (EDT)
                pd.Timestamp("2025-11-26T21:00:00Z"),  # 16:00 New York
                pd.Timestamp("2025-11-28T18:00:00Z"),  # 13:00 New York, early close (EST)
            ],
        )
        self.assertEqual(
            list(normalized["open_time"]),
            [
                pd.Timestamp("2025-07-03T13:30:00Z"),
                pd.Timestamp("2025-11-26T14:30:00Z"),
                pd.Timestamp("2025-11-28T14:30:00Z"),
            ],
        )

    def test_resolve_asset_bindings_reuses_stored_symbol_for_canonical_alpaca_asset(
        self,
    ) -> None:
        class StubAsset:
            def __init__(self):
                self.unique_identifier = "ALPACA::11111111-1111-4111-8111-111111111111"
                self.figi = "BBG000BJKPG0"
                self.ticker = "FI"
                self.current_snapshot = None

        with patch(
            "alpaca_connectors.market_data.alpaca_bars_support.build_alpaca_symbol_lookup",
            return_value={"FISV": "FISV"},
        ) as lookup:
            bindings = resolve_asset_bindings_from_category_assets(assets=[StubAsset()])

        # A canonical Alpaca asset never needs Alpaca's whole asset list.
        lookup.assert_not_called()
        self.assertEqual(len(bindings), 1)
        self.assertEqual(bindings[0].alpaca_symbol, "FI")
        self.assertEqual(
            bindings[0].unique_identifier,
            "ALPACA::11111111-1111-4111-8111-111111111111",
        )

    def test_resolve_asset_bindings_does_not_use_figi_for_non_alpaca_identity(self) -> None:
        class StubAsset:
            unique_identifier = "PUBLIC::FI"
            figi = "BBG000BJKPG0"
            ticker = "FI"

        with patch(
            "alpaca_connectors.market_data.alpaca_bars_support.build_alpaca_symbol_lookup",
            return_value={"FISV": "FISV"},
        ):
            with self.assertRaisesRegex(ValueError, "could not be resolved to Alpaca symbols"):
                resolve_asset_bindings_from_category_assets(assets=[StubAsset()])


if __name__ == "__main__":
    unittest.main()
