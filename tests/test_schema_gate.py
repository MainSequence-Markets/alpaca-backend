from __future__ import annotations

import json
import os
import runpy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from alpaca_connectors.migrations.schema_gate import (
    GATED_PROVIDERS,
    MARKETS_API_GATE,
    MIGRATION_PROVIDERS,
    ProviderSchemaState,
    SchemaState,
    applied_revisions,
    code_head_revision,
    load_provider,
    markets_api_state,
    schema_state,
    script_directory,
    skip_if_schema_behind,
)

JOBS = Path(__file__).resolve().parents[1] / "src" / "jobs"
MSM = "msm_migrations:migration"
APP = "alpaca_connectors.migrations:migration"


def _heads() -> dict[str, str]:
    return {ref: code_head_revision(script_directory(load_provider(ref))) for ref in (MSM, APP)}


def test_job_migrates_only_this_application_but_the_gate_also_waits_for_ms_markets() -> None:
    # ms-markets 2.1.1: only the ms-markets deployment migrates the ms-markets schema. This
    # application reads no Markets table (ADR 0047), so it waits on the Markets API's release.
    assert MIGRATION_PROVIDERS == (APP,)
    assert GATED_PROVIDERS == (APP,)


def test_each_provider_ships_one_head() -> None:
    heads = _heads()
    assert heads[APP] == "0037"
    assert heads[MSM]


@pytest.mark.parametrize(
    ("applied", "behind"),
    [
        ((), True),  # never migrated
        (("0016",), True),  # this image's revision not applied yet
        (("0036",), True),  # one revision behind
        (("0037",), False),  # current
        (("0099_from_a_newer_release",), False),  # database ahead: older image still runs
    ],
)
def test_provider_state_compares_database_with_code(applied, behind) -> None:
    state = schema_state([APP], read_applied=lambda migration: applied, read_markets=None)

    assert state.providers == (
        ProviderSchemaState(provider=APP, applied=applied, code_head="0037", behind=behind),
    )
    assert state.behind is behind


@pytest.mark.parametrize(
    ("deployed", "behind"),
    [("2.2.13", True), ("3.0.0", False), ("3.0.0.dev4", False), ("3.1.0", False)],
)
def test_a_behind_markets_deployment_blocks_the_run_even_when_ours_is_current(
    deployed, behind
) -> None:
    heads = _heads()

    state = schema_state(
        read_applied=lambda migration: (heads[APP],),
        read_markets=lambda: markets_api_state(
            read_version=lambda: deployed, required=lambda: "3.0.0"
        ),
    )

    assert [provider.provider for provider in state.providers] == [MARKETS_API_GATE, APP]
    assert [provider.behind for provider in state.providers] == [behind, False]
    assert state.behind is behind


def test_the_markets_release_is_read_from_the_markets_api_health_route() -> None:
    from alpaca_connectors.dependencies import JOB_WAKE_SECONDS
    from alpaca_connectors.migrations.schema_gate import markets_api_version

    client = MagicMock()
    # ms-markets-backend's own version is `version`; the ms-markets release is apart.
    client.request.return_value = {
        "status": "ok",
        "service": "apps/v1",
        "version": "1.1.1",
        "ms_markets_version": "6.6.1",
    }
    with patch("alpaca_connectors.dependencies.markets_client", return_value=client) as found:
        assert markets_api_version() == "6.6.1"

    # A Job waits out a Markets API that is waking (ADR 0020, decision 5).
    found.assert_called_once_with(discovery_timeout=JOB_WAKE_SECONDS)
    client.request.assert_called_once_with("GET", "/health")


def test_behind_schema_skips_and_names_the_provider() -> None:
    messages: list[str] = []
    state = SchemaState(
        providers=(
            ProviderSchemaState(provider=MSM, applied=("x",), code_head="x", behind=False),
            ProviderSchemaState(provider=APP, applied=("0014",), code_head="0015", behind=True),
        )
    )

    assert skip_if_schema_behind("Signal Job", read_state=lambda: state, emit=messages.append)
    assert f"{APP} at 0014, code at 0015" in messages[0]
    assert MSM not in messages[0]


def test_current_schema_runs_silently() -> None:
    messages: list[str] = []
    state = SchemaState(
        providers=(
            ProviderSchemaState(provider=APP, applied=("0015",), code_head="0015", behind=False),
        )
    )

    assert not skip_if_schema_behind("Signal Job", read_state=lambda: state, emit=messages.append)
    assert messages == []


@pytest.mark.parametrize("registrations", [[], [SimpleNamespace(provisioning_status="reserved")]])
def test_unfinalized_version_table_means_no_applied_revision(registrations) -> None:
    import metatables

    with (
        patch.object(metatables.MetaTable, "filter", return_value=registrations),
        patch.object(metatables.MetaTable, "execute_operation") as execute,
    ):
        assert applied_revisions(load_provider(APP)) == ()

    # A reserved table may not physically exist yet, so it is never queried.
    execute.assert_not_called()


@pytest.mark.parametrize(("reference", "table"), [(APP, "alpaca_connectors__alembic_version")])
def test_active_version_table_is_read_with_a_governed_select(reference, table) -> None:
    import metatables

    with (
        patch.object(
            metatables.MetaTable,
            "filter",
            return_value=[SimpleNamespace(provisioning_status="active")],
        ) as find,
        patch(
            "metatables.compiled_sql.v1.compile_sqlalchemy_statement",
            return_value="compiled",
        ) as compile_statement,
        patch.object(metatables.MetaTable, "execute_operation", return_value={}),
        patch("msm.api.base.operation_result_rows", return_value=[{"version_num": "rev"}]),
    ):
        assert applied_revisions(load_provider(reference)) == ("rev",)

    assert find.call_args.kwargs["identifier"].endswith(".alembic_version")
    statement = compile_statement.call_args.args[0]
    assert table in str(statement)
    assert compile_statement.call_args.kwargs["operation"] == "select"


def test_migration_job_applies_only_this_application(capsys) -> None:
    main = runpy.run_path(str(JOBS / "migrate_alpaca_connectors.py"))["main"]
    result = {"revision": "0015", "migrated": True, "data_source_uid": "ds-uid"}

    with patch("metatables.upgrade_application", return_value=result) as upgrade:
        assert main() == 0

    assert [call.args[0] for call in upgrade.call_args_list] == [APP]
    # Markets reads no table of this application (ADR 0031): there is no access to report.
    assert [json.loads(line) for line in capsys.readouterr().out.splitlines()] == [
        {"data_source_uid": "ds-uid", "provider": APP, "revision": "0015", "state": "migrated"},
    ]


def test_migration_job_failure_fails_the_job() -> None:
    main = runpy.run_path(str(JOBS / "migrate_alpaca_connectors.py"))["main"]

    with patch("metatables.upgrade_application", side_effect=RuntimeError("DDL failed")) as upgrade:
        with pytest.raises(RuntimeError, match="DDL failed"):
            main()

    assert [call.args[0] for call in upgrade.call_args_list] == [APP]


@pytest.mark.parametrize(
    ("launcher", "work"),
    [
        (
            "run_alpaca_portfolio.py",
            "alpaca_connectors.operations.configuration_jobs.run_configuration_job",
        ),
        (
            "dispatch_alpaca_portfolio.py",
            "alpaca_connectors.operations.configuration_jobs.run_dispatcher_job",
        ),
        (
            "dispatch_alpaca_bars_update.py",
            "alpaca_connectors.operations.bar_updates.run_bars_dispatcher_job",
        ),
        (
            "run_lifecycle_check.py",
            "alpaca_connectors.operations.lifecycle_check.run_platform_job",
        ),
    ],
)
def test_launchers_do_no_work_while_the_schema_is_behind(launcher, work) -> None:
    main = runpy.run_path(str(JOBS / launcher))["main"]
    with (
        patch(
            "alpaca_connectors.migrations.schema_gate.skip_if_schema_behind",
            return_value=True,
        ),
        patch(work, MagicMock()) as work_call,
    ):
        assert main() == 0

    work_call.assert_not_called()


def test_api_deploys_only_after_the_migration_job_in_one_workflow() -> None:
    import yaml

    root = JOBS.parents[1]
    workflow = yaml.safe_load(
        (root / ".mainsequence/workflows/alpaca-connectors-api.yaml").read_text()
    )
    resources = {resource["key"]: resource for resource in workflow["resources"]}
    api = resources["alpaca"]
    job = resources["alpaca-connectors-migrate"]

    # The API's key is the Agent's MCP tool prefix (ADR 0015); workflow API 3.0.0 kinds only.
    assert workflow["name"] == "alpaca-connectors-api"
    assert workflow["api_version"] == "3.0.0"
    assert api["kind"] == "fastapi"
    assert api["spec"]["mcp_enabled"] is True
    assert (root / api["spec"]["source_path"]).is_file()
    assert job["kind"] == "job"
    assert (root / job["spec"]["execution_path"]).is_file()
    for resource in (api, job):
        assert resource["spec"]["automatic_redeployment"]["enabled"] is True

    steps = workflow["execution"]["steps"]
    assert steps["image"] == {"prepare_image": "alpaca"}
    assert steps["migrate"] == {
        "run_job": "alpaca-connectors-migrate",
        "image_from": "image",
        "needs": ["image"],
    }
    assert steps["deploy_api"] == {
        "deploy": "alpaca",
        "image_from": "image",
        "needs": ["migrate"],
    }
    # The Agent deploys from its own image, and only after the API whose MCP it uses, so it also
    # waits for the migration.
    assert steps["agent_image"] == {"prepare_image": "alpaca-connectors-agent"}
    assert steps["deploy_agent"] == {
        "deploy": "alpaca-connectors-agent",
        "image_from": "agent_image",
        "needs": ["deploy_api", "agent_image"],
    }
    assert set(steps) == {"image", "migrate", "deploy_api", "agent_image", "deploy_agent"}
    assert not (root / ".mainsequence/workflows/alpaca-connectors-migrations.yaml").exists()


def test_the_bars_jobs_follow_main_outside_the_graph() -> None:
    """The graph cannot reference another file, so the bars Jobs do not wait for the migration.

    `alpaca-bars-update` follows main like the API's Jobs (PRs #7 and #8, issue #11), and so does
    its dispatcher (ADR 0021); their schema gates turn a run in the rollout gap into a skip
    (tests/test_run_alpaca_bars_update.py, tests/test_bar_update_jobs.py).
    """
    import yaml

    root = JOBS.parents[1]
    workflow = yaml.safe_load(
        (root / ".mainsequence/workflows/alpaca-bars-update.yaml").read_text()
    )
    resources = {resource["key"]: resource for resource in workflow["resources"]}
    assert set(resources) == {"alpaca-bars-update", "alpaca-bars-update-dispatcher"}
    for resource in resources.values():
        assert resource["kind"] == "job"
        assert resource["spec"]["automatic_redeployment"] == {"enabled": True, "tag_regex": None}
    assert "execution" not in workflow


def test_the_transitional_daily_bars_job_is_retired() -> None:
    """Its declaration and launcher are gone, so the push that removed them deleted its Job."""
    root = JOBS.parents[1]
    assert not (root / ".mainsequence/workflows/daily-stock-bars-holdings-ivv.yaml").exists()
    assert not (JOBS / "run_daily_stock_bars_holdings_ivv.py").exists()


def test_every_resource_that_uses_metatables_declares_its_branch() -> None:
    """Tables belong to a Team; each workload reaches MetaTables through its declared access."""
    import yaml

    root = JOBS.parents[1]
    declared: dict[str, bool] = {}
    for path in sorted((root / ".mainsequence/workflows").glob("*.yaml")):
        workflow = yaml.safe_load(path.read_text())
        assert workflow["api_version"] == "3.0.0", path.name
        for resource in workflow["resources"]:
            branches = (resource.get("access") or {}).get("branches") or []
            declared[resource["key"]] = {"repository": "MetaTables", "policy": "reader"} in branches

    # The Agent's tools run in the API, so it reads no tables and needs no MetaTables access.
    assert declared.pop("alpaca-connectors-agent") is False
    assert declared == {
        "alpaca": True,
        "alpaca-connectors-migrate": True,
        "alpaca-portfolio": True,
        "alpaca-portfolio-dispatcher": True,
        "alpaca-bars-update": True,
        "alpaca-bars-update-dispatcher": True,
    }
