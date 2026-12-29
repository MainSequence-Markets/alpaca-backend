"""Offline statement import. The source key is checked before mapping to an account UID."""

import sqlite3
from datetime import UTC, datetime
from decimal import Decimal
from tempfile import TemporaryDirectory

from ms_markets_connectors.providers import Instrument, Provider


class Statement:
    def __init__(self, account, rows):
        self.account = account
        self.rows = rows

    def resolve(self, identifiers):
        known = Instrument("REPORT::17", "17", currency="EUR", unit="share")
        return {key: known for key in identifiers if key == known.identifier}

    def snapshot(self, account_uid):
        if self.account != account_uid:
            raise PermissionError
        return {
            "account_uid": self.account,
            "time_index": datetime(2026, 1, 5, 16, tzinfo=UTC),
            "positions": [{"identifier": "REPORT::17", "quantity": Decimal("1.25")}],
        }

    def fills(self, account_uid):
        if self.account != account_uid:
            raise PermissionError
        yield from self.rows


def ingest(path, uid, row_account, price="1.25"):
    row = {
        "account_uid": row_account,
        "fill_id": "F1",
        "identifier": "REPORT::17",
        "price": Decimal(price),
    }
    report = Statement(uid, [row])
    provider = Provider(catalog=report, accounts=report, history=report)
    assert provider.capabilities() == ("catalog", "accounts", "history")
    position = provider.accounts.snapshot(uid)["positions"][0]
    key = position["identifier"]
    assert provider.catalog.resolve([key])[key].trading_identifier is None
    db = sqlite3.connect(path)
    try:
        with db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS fills (account TEXT, fill TEXT, instrument TEXT,"
                " price TEXT, PRIMARY KEY (account, fill))"
            )

            def insert_once(account, fill_id, record):
                key = account, fill_id
                price = record["price"]
                if not price.is_finite() or price <= 0:
                    raise ValueError("Invalid price")
                if db.execute(
                    "INSERT INTO fills VALUES (?, ?, ?, ?) ON CONFLICT(account, fill) DO NOTHING",
                    (*key, record["identifier"], str(price)),
                ).rowcount:
                    return True
                asset, previous = db.execute(
                    "SELECT instrument, price FROM fills WHERE account=? AND fill=?", key
                ).fetchone()
                if (asset, Decimal(previous)) != (record["identifier"], price):
                    raise ValueError("Conflicting fill")
                return False

            return provider.import_history(uid, insert_once=insert_once)
    finally:
        db.close()


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        path = folder + "/history.db"
        assert [ingest(path, uid, uid) for uid in ("one", "one", "two")] == [1, 0, 1]
        assert ingest(path, "one", "one", "1.250") == 0
        try:
            ingest(path, "one", "one", "3.5")
        except ValueError:
            pass
        else:
            raise AssertionError("Conflicting replay accepted")
        try:
            ingest(path, "one", "two")
        except ValueError:
            pass
        else:
            raise AssertionError("Wrong account accepted")
