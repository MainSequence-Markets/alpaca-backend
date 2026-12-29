"""One worker, one frozen publication. SQLite and the remote service are test doubles."""

import sqlite3
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from ms_markets_connectors.services.transactions import MarketsTransactions


def markets():
    from msm.api.remote import active_remote_backend, use_remote_backend
    from msm.client import LazyRemoteBackend

    if active_remote_backend() is None:
        use_remote_backend(LazyRemoteBackend())
    return MarketsTransactions(lambda: active_remote_backend().client)


def migrate(db):
    with db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS operations (uid TEXT PRIMARY KEY, "
            "owner TEXT NOT NULL, payload TEXT NOT NULL, receipt TEXT)"
        )
        db.execute("PRAGMA user_version=1")


def finish(db, uid, owner, publish):
    row = db.execute(
        "SELECT payload, receipt FROM operations WHERE uid=? AND owner=?", (uid, owner)
    ).fetchone()
    if not row:
        raise PermissionError
    payload, receipt = row
    if receipt is None:
        receipt = publish(uid, payload)
        with db:
            changed = db.execute(
                "UPDATE operations SET receipt=? WHERE uid=? AND owner=? AND receipt IS NULL",
                (receipt, uid, owner),
            )
            if changed.rowcount != 1:
                raise RuntimeError("Claim changed. Reconcile again.")
    return receipt


if __name__ == "__main__":
    remote = {}
    uid, owner = str(uuid4()), str(uuid4())

    def publish(key, payload):
        # A real service must implement stable request identity or verified readback.
        if key not in remote:
            remote[key] = (payload, str(uuid4()))
            raise TimeoutError("Lost receipt")
        sent, receipt = remote[key]
        if sent != payload:
            raise ValueError("Conflicting replay")
        return receipt

    with TemporaryDirectory() as temp:
        path = Path(temp) / "operations.sqlite"
        with closing(sqlite3.connect(path)) as db:
            migrate(db)
            with db:
                db.execute("INSERT INTO operations VALUES (?, ?, ?, NULL)", (uid, owner, "frozen"))
            try:
                finish(db, uid, owner, publish)
            except TimeoutError:
                pass
            else:
                raise AssertionError("Expected lost receipt")
        with closing(sqlite3.connect(path)) as db:
            try:
                finish(db, uid, "other", publish)
            except PermissionError:
                pass
            else:
                raise AssertionError("Unexpected access")
            assert finish(db, uid, owner, publish) == remote[uid][1]
            assert finish(db, uid, owner, None) == remote[uid][1]
            assert len(remote) == 1
