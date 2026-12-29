"""Validate contracts and account payloads against the installed Markets SDK."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from msm.api.accounts import (
    AccountHoldingsSet,
    AccountHoldingsSnapshots,
    AccountRegistrationPosition,
    AccountRegistrationRequest,
)
from msm.api.derivatives import FutureCreate

from ms_markets_connectors.services.holdings import publish_flat, read_snapshot
from ms_markets_connectors.services.transactions import MarketsTransactions


def position(identifier, signed):
    if not signed.is_finite():
        raise ValueError("Invalid size")
    if not signed:
        return None
    return AccountRegistrationPosition(
        asset_identifier=identifier, quantity=abs(signed), direction=-1 if signed < 0 else 1
    )


def publish(client, account, sizes, at):
    """Call only for a complete observation under an authorized account lease."""
    positions = [p for key, size in sizes.items() if (p := position(key, size)) is not None]
    if not positions:
        return publish_flat(account.uid, at)
    request = AccountRegistrationRequest(
        account={"unique_identifier": account.unique_identifier, "account_name": "Example"},
        holdings_date=at,
        positions=positions,
        overwrite=False,
    )
    receipt = MarketsTransactions(lambda: client).register_account(
        request.model_dump(mode="json", exclude_none=True)
    )
    if receipt.account.uid != account.uid or receipt.holdings_date != at:
        raise ValueError("Wrong registration receipt")
    return receipt.holdings_set_uid


if __name__ == "__main__":
    currency = uuid4()
    instrument = FutureCreate(
        unique_identifier="DEMO:PERP:ONE",
        kind="PERPETUAL",
        underlying_index_uid=uuid4(),
        quote_unit="USD",
        settlement_asset=currency,
        margin_asset=currency,
        settlement_model="LINEAR",
        settlement_method="CASH",
        contract_size=Decimal(1),
        contract_unit="ONE",
        calendar_uid=uuid4(),
    )
    assert instrument.expires_at is None
    # The fixture treats the verified contract as already registered.
    key, at = instrument.unique_identifier, datetime.now(UTC)
    client = Mock()
    account = SimpleNamespace(uid=uuid4(), unique_identifier="demo")
    client.register_account.return_value = SimpleNamespace(
        holdings_set_uid=uuid4(), account=account, holdings_date=at
    )
    uid = publish(client, account, {key: Decimal("-0.032")}, at)
    assert uid == client.register_account.return_value.holdings_set_uid
    request = AccountRegistrationRequest.model_validate(client.register_account.call_args.args[0])
    assert request.positions[0].quantity == Decimal("0.032")
    assert request.positions[0].direction == -1

    # Later, the venue reports a complete, flat account. Simulate only the remote rows.
    close = at + timedelta(seconds=1)
    header = AccountHoldingsSet(uid=uuid4(), account_uid=account.uid, time_index=close)
    empty = {"holdings_set_uid": None, "holdings_date": None, "holdings": []}
    with (
        patch.object(AccountHoldingsSet, "filter", side_effect=[[], [header], [header], [header]]),
        patch.object(AccountHoldingsSet, "create", return_value=header) as create,
        patch.object(AccountHoldingsSnapshots, "get", return_value=empty) as read,
    ):
        for _ in range(2):
            assert publish(client, account, {key: Decimal(0)}, close) == header.uid
        current = read_snapshot(account.uid)
        assert current.holdings_set_uid == header.uid and current.holdings == []
        create.assert_called_once_with(account_uid=account.uid, time_index=close)
        assert read.call_args.kwargs["holdings_date"] == close
    client.register_account.assert_called_once()
