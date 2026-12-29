"""One simulated order. The in-memory double is for a single process only."""

from dataclasses import dataclass, replace
from math import isfinite
from types import SimpleNamespace
from uuid import uuid4

from ms_markets_connectors.services.execution import (
    PreTradeCheckError,
    order_identity,
    reconcile,
    verify_batch,
    verify_reservation,
)


@dataclass(frozen=True)
class Record:
    client_order_id: str
    order_uid: str
    asset_identifier: str = "DEMO::1"
    symbol: str = "ONE"
    venue_symbol: str = "ONE"
    side: str = "buy"
    side_sign: int = 1
    quantity: float = 2.0
    order_type: str = "market"
    time_in_force: str = "day"
    status: str = "submitted"
    broker_order_id: str | None = None
    filled_quantity: float = 0.0
    terminal: bool = False


class FakeVenue:
    def __init__(self):
        self.sent = {}
        self.submissions = 0
        self.visible = False

    def lookup(self, account_uid, client_order_id):
        if self.visible:
            return self.sent.get((account_uid, client_order_id))
        return None

    def submit(self, account_uid, order):
        self.submissions += 1
        self.sent[account_uid, order.client_order_id] = SimpleNamespace(
            id="fake-1",
            client_order_id=order.client_order_id,
            qty=order.quantity,
            side=order.side,
            symbol=order.venue_symbol,
            order_type=order.order_type,
            time_in_force=order.time_in_force,
            filled=order.quantity,
        )
        raise TimeoutError("Simulated lost acknowledgement")

    def cancel(self, account_uid, client_order_id):
        raise ValueError("This simulation has no open orders")


def translate(prior, remote):
    if (
        not remote.id
        or remote.time_in_force != prior.time_in_force
        or remote.filled not in (0, prior.quantity)
    ):
        raise ValueError("Invalid simulated receipt")
    return replace(
        prior,
        broker_order_id=remote.id,
        status="filled" if remote.filled else "accepted",
        terminal=bool(remote.filled),
        filled_quantity=remote.filled,
    )


def simulate(account, batch, request, venue: FakeVenue, ledger):
    # The test caller has already authorized the account. The ledger models
    # a single-leg batch. Real services need a durable, exclusive reservation.
    if (
        not batch
        or not request.client_order_id
        or not isfinite(request.quantity)
        or request.quantity <= 0
        or request != Record(request.client_order_id, request.order_uid, quantity=request.quantity)
    ):
        raise ValueError("Expected a fresh buy request for the demo instrument")
    key = account, request.client_order_id
    legs = [
        row for (uid, _), (manager, row) in ledger.items() if uid == account and manager == batch
    ]
    if legs:
        verify_batch(legs, [request])
    previous = ledger.get(key)
    if previous:
        stored_batch, prior = previous
        verify_reservation(
            [request],
            batch,
            [
                SimpleNamespace(
                    uid=prior.order_uid,
                    client_order_id=prior.client_order_id,
                    order_manager_identifier=stored_batch,
                )
            ],
        )
        remote = venue.lookup(*key)
        # In a database, lock and re-read this claim after the lookup.
        _, latest = ledger[key]
        result = reconcile(request, latest, remote, translate=translate)
        if result is None:
            raise ValueError("Retry requires review")
        ledger[key] = (batch, result)
        return result
    if request.order_uid != order_identity(*key):
        raise ValueError("Invalid new order identity")
    remote = venue.lookup(*key)
    if remote is not None:
        raise ValueError("Unclaimed remote order")
    ledger[key] = (batch, request)
    return venue.submit(account, request)


if __name__ == "__main__":
    account = str(uuid4())
    order = Record("first", order_identity(account, "first"))
    venue, ledger = FakeVenue(), {}
    try:
        simulate(account, "one", order, venue, ledger)
    except TimeoutError:
        pass
    else:
        raise AssertionError("Expected simulated timeout")
    for candidate, code in [
        (order, "order_outcome_unknown"),
        (replace(order, quantity=3), "client_order_id_in_use"),
        (Record("second", order_identity(account, "second")), "batch_id_in_use"),
    ]:
        try:
            simulate(account, "one", candidate, venue, ledger)
        except PreTradeCheckError as exc:
            assert exc.code == code
        else:
            raise AssertionError("Expected refusal")
    venue.visible = True
    filled = simulate(account, "one", order, venue, ledger)
    assert filled.terminal and filled.filled_quantity == order.quantity
    venue.sent[account, "first"].filled = 0  # Late, stale acceptance.
    assert simulate(account, "one", order, venue, ledger) == filled
    venue.visible = False
    assert simulate(account, "one", order, venue, ledger) == filled
    assert venue.submissions == 1
