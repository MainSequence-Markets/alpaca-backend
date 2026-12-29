"""The historical account sync migration matches the installed operation table."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from unittest.mock import MagicMock, patch

from alpaca_connectors.operations.account_sync import (
    AccountSyncOperationTable,
)

ROOT = Path(__file__).resolve().parents[1]


def _revision():
    path = (
        ROOT
        / "src/alpaca_connectors/migrations/versions/alpaca_connectors"
        / "0023_add_account_sync_operations.py"
    )
    spec = importlib.util.spec_from_file_location("revision_0023", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_revision_0023_creates_the_table_the_model_declares() -> None:
    revision = _revision()
    table = AccountSyncOperationTable.__table__
    assert (revision.revision, revision.down_revision) == ("0023", "0022")
    assert revision.TABLE_NAME == table.name

    op = MagicMock()
    op.f.side_effect = lambda name: name
    with patch.object(revision, "op", op):
        revision.upgrade()
    [created] = op.create_table.call_args_list
    name, *columns = created.args
    assert name == table.name
    declared = {
        column.name: (type(column.type).__name__, getattr(column.type, "length", None))
        for column in columns
        if hasattr(column, "type")
    }
    assert declared == {
        column.name: (type(column.type).__name__, getattr(column.type, "length", None))
        for column in table.columns
    }
    nullable = {column.name: column.nullable for column in columns if hasattr(column, "type")}
    assert nullable == {column.name: column.nullable for column in table.columns}
    assert created.kwargs["info"] == table.info
    assert {(call.args[0], tuple(call.args[2])) for call in op.create_index.call_args_list} == {
        (index.name, tuple(c.name for c in index.columns)) for index in table.indexes
    }

    op = MagicMock()
    op.f.side_effect = lambda name: name
    with patch.object(revision, "op", op):
        revision.downgrade()
    op.drop_table.assert_called_once_with(table.name)
    assert len(op.drop_index.call_args_list) == len(table.indexes)
