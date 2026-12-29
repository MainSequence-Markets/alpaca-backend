"""Offline capture only. SQLite illustrates the provider's operation store."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from tempfile import TemporaryDirectory
from uuid import uuid4

from mainsequence_command_center import OperationError

from ms_markets_connectors.contracts.account_sync import (
    AccountSyncOperation,
    AccountSyncResult,
)
from ms_markets_connectors.operations.steps import finished_steps
from ms_markets_connectors.services.ownership import AccountOwner, OwnerPolicy
from ms_markets_connectors.services.sync import ALLOCATE_STEP, CAPTURE_STEP, SIZE_STEP, synchronize


def now():
    return datetime.now(UTC)


class PendingRebalance(Exception):
    """Only raised by a provider that implements sizing."""


def lookup(call):
    try:
        return call()
    except LookupError as exc:
        return exc


class Store:
    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(path)) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS operations "
                "(uid TEXT PRIMARY KEY, gateway TEXT, owner TEXT, payload TEXT)"
            )

    def start(self, *, account_uid, owner):
        at = now()
        operation = AccountSyncOperation(
            operation_uid=str(uuid4()),
            status="running",
            current_step=CAPTURE_STEP,
            steps=[{"key": k, "label": k} for k in (CAPTURE_STEP, SIZE_STEP, ALLOCATE_STEP)],
            request={"account_uid": account_uid},
            created_at=at,
            updated_at=at,
            started_at=at,
        )
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute(
                "INSERT INTO operations VALUES (?, ?, ?, ?)",
                (
                    operation.operation_uid,
                    owner.gateway_uid,
                    owner.user_uid,
                    operation.model_dump_json(),
                ),
            )
        return operation

    def finish(
        self,
        operation,
        *,
        times,
        result=None,
        error=None,
        step=None,
        skipped=(),
        skipped_message="",
    ):
        at = now()
        data = operation.model_dump()
        data.update(
            status="failed" if error else "succeeded",
            current_step=None,
            result=result,
            error=error,
            completed_at=at,
            updated_at=at,
            steps=finished_steps(
                operation,
                now=at,
                times=times,
                skipped=skipped,
                skipped_message=skipped_message,
                failed_step=step,
                message=error.message if error else None,
            ),
        )
        saved = AccountSyncOperation.model_validate(data)
        with closing(sqlite3.connect(self.path)) as db, db:
            updated = db.execute(
                "UPDATE operations SET payload=? WHERE uid=?",
                (saved.model_dump_json(), saved.operation_uid),
            )
            if updated.rowcount != 1:
                raise LookupError("Operation missing")
        return saved

    def get(self, uid, owner):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute(
                "SELECT payload FROM operations WHERE uid=? AND gateway=? AND owner=?",
                (uid, owner.gateway_uid, owner.user_uid),
            ).fetchone()
        return AccountSyncOperation.model_validate_json(row[0]) if row else None


def sync(uid, owner, registration, store, reader):
    if not registration or registration["account_uid"] != uid:
        raise LookupError("Unknown account")
    OwnerPolicy(PermissionError, PermissionError).require_account_owner(registration, owner)

    def format_result(captured, allocation, *, deferred):
        if allocation is not None or deferred is not None:
            raise ValueError("This reader only captures holdings")
        return AccountSyncResult(
            account_uid=captured["account_uid"],
            holdings_set_uid=captured["holdings_set_uid"],
            time_index=captured["time_index"],
            holdings_rows=captured["holdings_rows"],
        )

    def unsupported(*args, **kwargs):
        raise RuntimeError("No allocation configured")

    return synchronize(
        uid,
        owner=owner,
        start=store.start,
        credentials_or_error=lambda: lookup(lambda: registration["source"]),
        build_client=lambda source: reader(source),
        capture=lambda client: client.capture(uid),
        target_or_error=lambda: None,
        prices=lambda source: unsupported,
        size=lambda uid, **inputs: None,  # This example has no target, even after publication.
        allocate=unsupported,
        deferred_type=PendingRebalance,
        format_result=format_result,
        success=store.finish,
        failure=store.finish,
        public_error=lambda exc: OperationError(code="capture_failed", message="Capture failed."),
        respond=lambda op: op,
        log_timings=lambda *args: None,
        now=now,
    )


class Reader:
    def __init__(self, source):
        self.source = source

    def capture(self, uid):
        return {
            "account_uid": uid,
            "time_index": now(),
            "holdings_rows": 0,
            "holdings_set_uid": None,
        }


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        path = folder + "/operations.db"
        uid = str(uuid4())
        owner = AccountOwner.main_sequence_user(str(uuid4()))
        row = dict(account_uid=uid, source="fixture", **owner.column_values())
        op = sync(uid, owner, row, Store(path), Reader)
        assert [s.status for s in op.steps] == ["succeeded", "skipped", "skipped"]
        assert Store(path).get(op.operation_uid, owner) == op
        other = AccountOwner.main_sequence_user(str(uuid4()))
        assert Store(path).get(op.operation_uid, other) is None
        del row["source"]
        failed = sync(uid, owner, row, Store(path), Reader)
        assert failed.status == "failed" and failed.steps[0].status == "failed"
