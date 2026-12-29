from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from ms_markets_connectors.contracts.resources import BarConfigurationUpdateRequest
from pydantic import ValidationError

from alpaca_connectors.account.ownership import AccountOwner
from alpaca_connectors.api.app.schemas import BarConfigurationCreateRequest
from alpaca_connectors.api.app.services.bar_configurations import (
    create_configuration as create_api_configuration,
)
from alpaca_connectors.api.app.services.bar_configurations import (
    get_configuration as get_api_configuration,
)
from alpaca_connectors.api.app.services.bar_configurations import (
    update_configuration as update_api_configuration,
)
from alpaca_connectors.holdings import held_asset_identifiers_from_snapshot_rows
from alpaca_connectors.holdings.services import _holdings_sets
from alpaca_connectors.market_data.alpaca_bars import AlpacaStockBarsConfig
from alpaca_connectors.market_data.configurations import (
    AlpacaBarsConfiguration,
    AlpacaBarsConfigurationAssetTable,
    AlpacaBarsConfigurationTable,
    _replace_memberships,
    project_configuration_models,
    validate_configuration_scope,
)
from alpaca_connectors.market_data.services import (
    MarketDataDataset,
    _physical_dataset_update_statistics,
    build_market_data_update,
    execute_market_data_update,
)
from alpaca_connectors.market_data.storage import AlpacaStockBars1dSipAllStorage

OWNER = AccountOwner.main_sequence_user("33333333-3333-4333-8333-333333333333")


def _typed_configuration_row() -> AlpacaBarsConfiguration:
    return AlpacaBarsConfiguration(
        uid=uuid.UUID("11111111-1111-4111-8111-111111111111"),
        name="Daily bars",
        description="Daily account holdings",
        enabled=True,
        scheduled=True,
        account_uid=uuid.UUID("22222222-2222-4222-8222-222222222222"),
        asset_source="account_holdings",
        asset_uids=[],
        frequency_id="1d",
        feed="sip",
        adjustment="all",
        created_at=datetime(2026, 9, 5, tzinfo=UTC),
        updated_at=datetime(2026, 9, 5, tzinfo=UTC),
    )


def test_api_service_projects_typed_configuration_rows_for_create_get_and_update() -> None:
    row = _typed_configuration_row()
    create_request = BarConfigurationCreateRequest(
        name=row.name,
        description=row.description,
        enabled=row.enabled,
        account_uid=str(row.account_uid),
        asset_source=row.asset_source,
        asset_uids=[],
        frequency_id=row.frequency_id,
        feed=row.feed,
        adjustment=row.adjustment,
    )

    with (
        patch(
            "alpaca_connectors.api.app.services.bar_configurations.create_bar_configuration",
            return_value=row,
        ),
        patch(
            "alpaca_connectors.api.app.services.bar_configurations.get_bar_configuration",
            return_value=row,
        ),
        patch(
            "alpaca_connectors.api.app.services.bar_configurations.update_bar_configuration",
            return_value=row,
        ),
        patch(
            "alpaca_connectors.api.app.services.bar_configurations.require_owner_may_configure_account"
        ) as require_owner,
    ):
        created = create_api_configuration(create_request, owner=OWNER)
        retrieved = get_api_configuration(str(row.uid))
        updated = update_api_configuration(
            str(row.uid),
            BarConfigurationUpdateRequest(name="Updated"),
            owner=OWNER,
        )

    # Create checks the account it names; an update without one checks the feed's own account,
    # whose owner alone changes it (ADR 0028).
    assert [(str(item.args[0]), item.args[1]) for item in require_owner.call_args_list] == [
        (str(row.account_uid), OWNER),
        (str(row.account_uid), OWNER),
    ]
    assert created.uid == str(row.uid)
    assert retrieved is not None and retrieved.account_uid == str(row.account_uid)
    assert updated.asset_uids == []


def test_configuration_table_has_uuid_identity_and_no_dataset_pointer() -> None:
    table = AlpacaBarsConfigurationTable.__table__
    assert [column.name for column in table.primary_key.columns] == ["uid"]
    assert "unique_identifier" not in table.columns
    assert "dataset_uid" not in table.columns
    assert "account_uid" in table.columns
    assert "asset_source" in table.columns
    # A configuration chooses its assets by list, account holdings or portfolios (ADR 0027).
    assert "universe_uid" not in table.columns
    # Exactly one parent: its account (a feed) or its portfolio (ADR 0028), each CASCADE.
    assert {key.column.table.name: key.ondelete for key in table.foreign_keys} == {
        "ms_markets__account": "CASCADE",
        "alpaca_connectors__portfolio_configuration": "CASCADE",
    }


def test_explicit_assets_use_a_normalized_composite_membership() -> None:
    table = AlpacaBarsConfigurationAssetTable.__table__
    assert [column.name for column in table.primary_key.columns] == [
        "configuration_uid",
        "asset_uid",
    ]
    targets = {foreign_key.target_fullname for foreign_key in table.foreign_keys}
    assert any(target.endswith("bars_configuration.uid") for target in targets)
    assert any(target.endswith("asset.uid") for target in targets)


def test_configuration_models_are_migration_managed() -> None:
    assert project_configuration_models() == [
        AlpacaBarsConfigurationTable,
        AlpacaBarsConfigurationAssetTable,
    ]


def test_explicit_asset_memberships_use_one_bulk_upsert_and_one_stale_delete() -> None:
    configuration_uid = uuid.UUID("11111111-1111-4111-8111-111111111111")
    asset_uids = [uuid.UUID(int=index + 1) for index in range(503)]
    context = object()
    returned_rows = [
        {"configuration_uid": str(configuration_uid), "asset_uid": str(asset_uid)}
        for asset_uid in asset_uids
    ]

    with (
        patch(
            "msm.bootstrap.resolve_runtime",
            return_value=SimpleNamespace(context=context),
        ),
        patch(
            "msm.repositories.crud.bulk_upsert_model",
            return_value={"rows": returned_rows},
        ) as bulk_upsert,
        patch(
            "msm.repositories.base.compile_markets_statement",
            return_value="delete-stale-operation",
        ) as compile_statement,
        patch("msm.repositories.base.execute_markets_operation") as execute_operation,
    ):
        _replace_memberships(configuration_uid, asset_uids)

    bulk_upsert.assert_called_once_with(
        context,
        model=AlpacaBarsConfigurationAssetTable,
        values=[
            {"configuration_uid": configuration_uid, "asset_uid": asset_uid}
            for asset_uid in asset_uids
        ],
        conflict_columns=("configuration_uid", "asset_uid"),
    )
    assert len(bulk_upsert.call_args.kwargs["values"]) == 503
    compile_statement.assert_called_once()
    execute_operation.assert_called_once_with("delete-stale-operation", context=context)


def test_scope_validation_owns_the_exclusive_source_shapes() -> None:
    asset_uid = uuid.uuid4()
    assert validate_configuration_scope(
        asset_source="assets", asset_uids=[asset_uid, asset_uid]
    ) == ("assets", [asset_uid])
    assert validate_configuration_scope(asset_source="account_holdings", asset_uids=None) == (
        "account_holdings",
        [],
    )
    assert validate_configuration_scope(
        asset_source="portfolios", asset_uids=None, portfolio_owned=True
    ) == ("portfolios", [])
    # A `portfolios` feed of an account stays valid, as before ADR 0028 (amended 2026-11-18).
    assert validate_configuration_scope(asset_source="portfolios", asset_uids=None) == (
        "portfolios",
        [],
    )
    with pytest.raises(ValueError, match="requires"):
        validate_configuration_scope(asset_source="assets", asset_uids=None)
    with pytest.raises(ValueError, match="forbids"):
        validate_configuration_scope(asset_source="account_holdings", asset_uids=[asset_uid])
    with pytest.raises(ValueError, match="Unsupported"):
        validate_configuration_scope(asset_source="universe", asset_uids=None)


def test_runtime_config_hash_material_uses_source_identity_not_resolved_members() -> None:
    account_uid = uuid.uuid4()
    account_config = AlpacaStockBarsConfig(
        frequency_id="1d",
        feed="sip",
        adjustment="all",
        asset_source="account_holdings",
        account_uid=account_uid,
    )
    assert account_config.asset_list is None
    assert account_config.account_uid == account_uid
    # The retired category field stays in the hash material, always null (ADR 0027).
    assert account_config.asset_category_unique_identifier is None


def test_runtime_config_rejects_mixed_source_fields() -> None:
    with pytest.raises(ValidationError, match="forbids"):
        AlpacaStockBarsConfig(
            frequency_id="1d",
            feed="sip",
            adjustment="all",
            asset_source="account_holdings",
            account_uid=uuid.uuid4(),
            asset_list=["BBG000BBJQV0"],
        )


def test_account_holdings_asset_scope_excludes_cash_zeroes_and_duplicates() -> None:
    rows = [
        {"asset_identifier": "USD", "quantity": 100, "extra_details": {"kind": "cash"}},
        {"asset_identifier": "A", "quantity": 1, "extra_details": {}},
        {"asset_identifier": "A", "quantity": 2, "extra_details": {}},
        {"asset_identifier": "B", "quantity": 0, "extra_details": {}},
        {"asset_identifier": "C", "quantity": 1, "extra_details": {"kind": "cash"}},
    ]
    assert held_asset_identifiers_from_snapshot_rows(rows) == ["A"]


def test_account_holdings_window_is_inclusive_and_selects_the_newest_set() -> None:
    from msm.api.accounts import AccountHoldingsSet

    boundary = datetime(2026, 9, 3, 12, tzinfo=UTC)
    account_uid = uuid.uuid4()
    calls: list[dict] = []
    with patch.object(
        AccountHoldingsSet,
        "filter",
        classmethod(lambda cls, **kw: calls.append(kw) or []),
    ):
        _holdings_sets(account_uid, as_of=boundary, since=boundary - timedelta(days=30), limit=1)

    assert calls == [
        {
            "account_uid": str(account_uid),
            "time_index__lte": boundary,
            "time_index__gte": boundary - timedelta(days=30),
            "order_by": ["-time_index", "-uid"],
            "limit": 1,
        }
    ]


def test_api_configuration_never_accepts_dataset_uid() -> None:
    with pytest.raises(ValidationError):
        BarConfigurationCreateRequest.model_validate(
            {
                "name": "Daily",
                "account_uid": str(uuid.uuid4()),
                "asset_source": "account_holdings",
                "frequency_id": "1d",
                "feed": "sip",
                "adjustment": "all",
                "dataset_uid": str(uuid.uuid4()),
            }
        )


def test_review_resolution_never_resolves_secret_values() -> None:
    account_uid = uuid.uuid4()
    configuration_uid = uuid.uuid4()
    asset_uid = uuid.uuid4()
    configuration = SimpleNamespace(
        uid=configuration_uid,
        enabled=True,
        account_uid=account_uid,
        asset_source="assets",
        asset_uids=[asset_uid],
        frequency_id="1d",
        feed="sip",
        adjustment="all",
        model_dump=lambda mode=None: {
            "uid": str(configuration_uid),
            "account_uid": str(account_uid),
            "asset_source": "assets",
            "asset_uids": [str(asset_uid)],
            "frequency_id": "1d",
            "feed": "sip",
            "adjustment": "all",
            "enabled": True,
            "name": "Daily",
            "description": None,
            "created_at": datetime(2026, 9, 3, tzinfo=UTC),
            "updated_at": datetime(2026, 9, 3, tzinfo=UTC),
        },
    )
    dataset = MarketDataDataset(
        uid=str(uuid.uuid4()),
        key="1d/sip/all",
        identifier="alpaca_stock_bars_1d_sip_all",
        physical_table="alpaca_connectors__bars_1d_sip_all",
        frequency_id="1d",
        feed="sip",
        adjustment="all",
        cadence="1d",
        columns=["time_index", "asset_identifier", "close"],
        row_count=0,
        earliest_observation=None,
        latest_observation=None,
    )

    class FakeNode:
        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.update_hash = "resolved-update-hash"

    with (
        patch("alpaca_connectors.runtime.account_runtime_models", return_value=[]),
        patch("alpaca_connectors.runtime.start_markets_engine"),
        patch(
            "alpaca_connectors.market_data.configurations.get_bar_configuration",
            return_value=configuration,
        ),
        patch(
            "alpaca_connectors.account.services.get_account_registration",
            return_value={"account_uid": str(account_uid)},
        ),
        patch("alpaca_connectors.market_data.services.storage_for", create=True),
        patch("alpaca_connectors.market_data.storage.storage_for", return_value=object()),
        patch("alpaca_connectors.market_data.services._dataset_from_storage", return_value=dataset),
        patch(
            "alpaca_connectors.market_data.services._asset_identifiers_from_uids",
            return_value=["A"],
        ),
        patch("alpaca_connectors.market_data.alpaca_bars.AlpacaStockBarsNode", FakeNode),
        patch(
            "alpaca_connectors.market_data.services.resolve_registered_alpaca_credentials"
        ) as resolve_credentials,
    ):
        _, summary = build_market_data_update(configuration_uid=configuration_uid)

    resolve_credentials.assert_not_called()
    assert summary["dataset"]["uid"] == dataset.uid
    assert summary["asset_identifiers"] == ["A"]


def test_physical_dataset_statistics_are_grouped_by_asset() -> None:
    storage = AlpacaStockBars1dSipAllStorage
    rows = [
        {
            "asset_identifier": "ALPACA::A",
            "earliest_observation": datetime(2020, 1, 2, tzinfo=UTC),
            "latest_observation": datetime(2024, 1, 2, tzinfo=UTC),
        },
        {
            "asset_identifier": "ALPACA::B",
            "earliest_observation": datetime(2021, 1, 2, tzinfo=UTC),
            "latest_observation": datetime(2023, 1, 2, tzinfo=UTC),
        },
    ]
    runtime = SimpleNamespace(context=object())

    with (
        patch("alpaca_connectors.runtime.start_markets_engine", return_value=runtime),
        patch("msm.repositories.base.compile_markets_statement", return_value=object()),
        patch("msm.repositories.base.execute_markets_operation", return_value=rows),
    ):
        statistics = _physical_dataset_update_statistics(storage)

    assert statistics.index_min == {
        "ALPACA::A": datetime(2020, 1, 2, tzinfo=UTC),
        "ALPACA::B": datetime(2021, 1, 2, tzinfo=UTC),
    }
    assert statistics.index_progress == {
        "ALPACA::A": datetime(2024, 1, 2, tzinfo=UTC),
        "ALPACA::B": datetime(2023, 1, 2, tzinfo=UTC),
    }
    assert statistics.global_index_progress == {
        "min": datetime(2020, 1, 2, tzinfo=UTC),
        "max": datetime(2024, 1, 2, tzinfo=UTC),
    }


def test_execute_uses_physical_bar_progress_instead_of_cached_updater_statistics() -> None:
    configuration_uid = uuid.uuid4()
    account_uid = uuid.uuid4()
    physical_statistics = object()
    scoped_physical_statistics = object()
    storage = object()
    node = MagicMock()
    node.scope_update_statistics_to_assets.return_value = scoped_physical_statistics
    node.run.return_value = (False, [object(), object()])
    summary = {
        "account_uid": str(account_uid),
        "dataset": {"row_count": 0},
        "configuration": {
            "frequency_id": "1d",
            "feed": "sip",
            "adjustment": "all",
        },
    }

    with (
        patch(
            "alpaca_connectors.market_data.services.build_market_data_update",
            return_value=(node, summary),
        ),
        patch(
            "alpaca_connectors.account.services.get_account_registration",
            return_value={
                "account_uid": str(account_uid),
                "api_key_secret_name": "alpaca-api-key",
                "secret_key_secret_name": "alpaca-secret-key",
                "is_paper": True,
            },
        ),
        patch(
            "alpaca_connectors.market_data.services.resolve_registered_alpaca_credentials",
            return_value=object(),
        ),
        patch("alpaca_connectors.market_data.services.build_alpaca_historical_data_client"),
        patch("alpaca_connectors.market_data.services.build_alpaca_trading_client"),
        patch("alpaca_connectors.market_data.storage.storage_for", return_value=storage),
        patch(
            "alpaca_connectors.market_data.services._physical_dataset_update_statistics",
            return_value=physical_statistics,
        ) as physical_progress,
    ):
        result = execute_market_data_update(configuration_uid=configuration_uid)

    physical_progress.assert_called_once_with(storage)
    node.scope_update_statistics_to_assets.assert_called_once_with(physical_statistics)
    node.run.assert_called_once_with(override_update_stats=scoped_physical_statistics)
    assert result["rows_persisted"] == 2


# ------------------------------------------------------------------------------------------------
# The scheduled flag (ADR 0021, revision 0024)
# ------------------------------------------------------------------------------------------------
def test_revision_0024_adds_the_scheduled_column_the_model_declares() -> None:
    import importlib.util
    from pathlib import Path

    path = (
        Path(__file__).resolve().parents[1]
        / "src/alpaca_connectors/migrations/versions/alpaca_connectors"
        / "0024_add_bar_configuration_scheduled_flag.py"
    )
    spec = importlib.util.spec_from_file_location("revision_0024", path)
    revision = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(revision)
    model = AlpacaBarsConfigurationTable.__table__.columns["scheduled"]

    assert (revision.revision, revision.down_revision) == ("0024", "0023")
    assert revision.TABLE_NAME == AlpacaBarsConfigurationTable.__table__.name
    op = MagicMock()
    with patch.object(revision, "op", op):
        revision.upgrade()
    [added] = op.add_column.call_args_list
    table_name, column = added.args
    assert table_name == revision.TABLE_NAME
    assert (column.name, type(column.type), column.nullable) == (
        "scheduled",
        type(model.type),
        False,
    )
    # Existing rows join the daily update, and the release serving during the rollout still
    # inserts rows without the column.
    assert str(column.server_default.arg) == str(model.server_default.arg) == "true"
    assert model.nullable is False and model.default.arg is True
    assert "scheduled" in AlpacaBarsConfiguration.model_fields

    op = MagicMock()
    with patch.object(revision, "op", op):
        revision.downgrade()
    op.drop_column.assert_called_once_with(revision.TABLE_NAME, "scheduled")


def test_api_create_defaults_to_scheduled_and_passes_the_flag_through() -> None:
    values = {
        "name": "Daily bars",
        "account_uid": "22222222-2222-4222-8222-222222222222",
        "asset_source": "account_holdings",
        "frequency_id": "1d",
        "feed": "sip",
        "adjustment": "all",
    }
    assert BarConfigurationCreateRequest(**values).scheduled is True

    row = _typed_configuration_row().model_copy(update={"scheduled": False})
    with (
        patch(
            "alpaca_connectors.api.app.services.bar_configurations.create_bar_configuration",
            return_value=row,
        ) as create,
        patch(
            "alpaca_connectors.api.app.services.bar_configurations.require_owner_may_configure_account"
        ),
    ):
        created = create_api_configuration(
            BarConfigurationCreateRequest(**values, scheduled=False), owner=OWNER
        )

    assert create.call_args.kwargs["scheduled"] is False
    assert created.scheduled is False


def _update_dependencies(current: AlpacaBarsConfiguration):
    module = "alpaca_connectors.market_data.configurations"
    return (
        patch(f"{module}.get_bar_configuration", return_value=current),
        patch(f"{module}._validate_references"),
        patch(f"{module}._replace_memberships"),
        patch(f"{module}._configuration_asset_uids", return_value=[]),
        patch.object(
            AlpacaBarsConfiguration,
            "update",
            side_effect=lambda uid, values: current.model_copy(update=values),
        ),
    )


def test_a_scheduled_only_update_skips_the_scope_checks() -> None:
    from alpaca_connectors.market_data.configurations import update_bar_configuration

    current = _typed_configuration_row().model_copy(update={"asset_uids": [uuid.uuid4()]})
    get, validate, replace, read_members, update = _update_dependencies(current)
    with (
        get,
        validate as validate_references,
        replace as replace_memberships,
        read_members as read_memberships,
        update as stored,
    ):
        updated = update_bar_configuration(current.uid, scheduled=False)

    validate_references.assert_not_called()
    replace_memberships.assert_not_called()
    read_memberships.assert_not_called()
    [call] = stored.call_args_list
    assert set(call.args[1]) == {"scheduled", "updated_at"}
    assert call.args[1]["scheduled"] is False
    assert (updated.scheduled, updated.enabled, updated.asset_uids) == (
        False,
        True,
        current.asset_uids,
    )


def test_an_update_with_other_fields_stores_scheduled_beside_them() -> None:
    from alpaca_connectors.market_data.configurations import update_bar_configuration

    current = _typed_configuration_row()
    get, validate, replace, read_members, update = _update_dependencies(current)
    with get, validate as validate_references, replace, read_members, update as stored:
        update_bar_configuration(current.uid, name="Renamed", scheduled=False)

    validate_references.assert_called_once()
    values = stored.call_args.args[1]
    assert (values["name"], values["scheduled"]) == ("Renamed", False)


def test_the_list_filters_on_scheduled() -> None:
    from alpaca_connectors.market_data.configurations import list_bar_configurations

    with (
        patch("alpaca_connectors.runtime.account_runtime_models", return_value=[]),
        patch("alpaca_connectors.runtime.start_markets_engine"),
        patch("msm.bootstrap.resolve_runtime", return_value=SimpleNamespace(context=object())),
        patch("msm.repositories.base.compile_markets_statement") as compile_statement,
        patch(
            "msm.repositories.base.execute_markets_operation",
            side_effect=[{"rows": []}, {"rows": [{"count": 0}]}],
        ),
        patch(
            "alpaca_connectors.market_data.configurations."
            "_configuration_asset_uids_by_configuration",
            return_value={},
        ),
    ):
        assert list_bar_configurations(scheduled=False) == ([], 0)

    page = compile_statement.call_args_list[0].args[0]
    sql = " ".join(str(page.compile(compile_kwargs={"literal_binds": True})).split())
    assert f"{AlpacaBarsConfigurationTable.__table__.name}.scheduled = false" in sql


def test_a_portfolios_feed_is_created_and_deleted_as_before() -> None:
    # ADR 0028 as amended on 2026-11-18: nothing that worked before is blocked.
    values = {
        "name": "Portfolio prices",
        "account_uid": str(uuid.uuid4()),
        "asset_source": "portfolios",
        "frequency_id": "1d",
        "feed": "sip",
        "adjustment": "all",
    }
    assert BarConfigurationCreateRequest(**values).asset_source == "portfolios"
    with pytest.raises(ValidationError):
        BarConfigurationCreateRequest(**values, asset_uids=[str(uuid.uuid4())])

    from alpaca_connectors.api.app.services import bar_configurations as service

    feed = SimpleNamespace(portfolio_configuration_uid=None, account_uid=uuid.uuid4())
    with (
        patch.object(service, "get_bar_configuration", return_value=feed),
        patch.object(service, "require_owner_may_configure_account") as checked,
        patch.object(service, "delete_bar_configuration", return_value={"deleted": True}) as delete,
    ):
        assert service.delete_configuration("feed", owner=AccountOwner.main_sequence_user("u")) == {
            "deleted": True
        }
    # A feed's delete checks no owner, as before ADR 0028.
    checked.assert_not_called()
    delete.assert_called_once_with("feed")


def test_a_feed_that_portfolios_name_stays_while_they_do() -> None:
    # Their key refused this delete before ADR 0028; the connector keeps refusing it.
    from alpaca_connectors.market_data import configurations

    feed = SimpleNamespace(portfolio_configuration_uid=None)
    naming = "alpaca_connectors.portfolios.configurations.portfolio_configurations_naming_bars"
    with (
        patch.object(configurations, "get_bar_configuration", return_value=feed),
        patch(naming, return_value=[object()]),
        patch.object(configurations.AlpacaBarsConfiguration, "delete") as delete,
        pytest.raises(ValueError, match="name this bars feed"),
    ):
        configurations.delete_bar_configuration(uuid.uuid4())
    delete.assert_not_called()

    with (
        patch.object(configurations, "get_bar_configuration", return_value=feed),
        patch(naming, return_value=[]),
        patch.object(configurations.AlpacaBarsConfiguration, "delete", return_value={}) as delete,
    ):
        configurations.delete_bar_configuration("feed")
    delete.assert_called_once_with("feed")
