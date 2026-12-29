"""Pure transformation of Alpaca positions into canonical account holdings rows."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any

from ms_markets_connectors.services import positions as _shared_positions

DEFAULT_CASH_ASSET_IDENTIFIER = "USD"


def build_account_holdings_rows(
    *,
    positions: Sequence[Any],
    cash: Any,
    resolve_asset: Callable[[Any], str | None],
    currency_identifier: str | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    return _shared_positions.build_account_holdings_rows(
        positions=positions,
        cash=cash,
        resolve_asset=resolve_asset,
        currency_identifier=currency_identifier,
        asset_id_field="alpaca_asset_id",
    )


__all__ = [
    "DEFAULT_CASH_ASSET_IDENTIFIER",
    "build_account_holdings_rows",
]
