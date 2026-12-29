"""ADR 0013: portfolio configurations run on a workflow-declared Job, whose scheduled run a
dispatcher Job starts; portfolios are the one configuration kind (ADR 0027)."""

from __future__ import annotations

import ast
import datetime as dt
import json
import runpy
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from alpaca_connectors.operations import configuration_jobs
from alpaca_connectors.operations.configuration_jobs import (
    ALPACA_PORTFOLIO_DISPATCHER_EXECUTION_PATH,
    ALPACA_PORTFOLIO_EXECUTION_PATH,
    JOB_SPECS,
    PORTFOLIO_DISPATCHER_JOB_NAME,
    PORTFOLIO_JOB_NAME,
    WORKFLOW_PATH,
    ConfigurationJobState,
)

PROJECT_ROOT = Path(__file__).resolve().parents[1]
JOBS = PROJECT_ROOT / "src" / "jobs"
PORTFOLIO_JOB_UID = "88888888-8888-4888-8888-888888888888"
PORTFOLIO_DISPATCHER_UID = "77777777-7777-4777-8777-777777777772"
A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
C = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
NOW = dt.datetime(2026, 10, 5, 9, tzinfo=dt.UTC)


class FakeJob:
    def __init__(
        self,
        *,
        uid: str = PORTFOLIO_JOB_UID,
        name: str = PORTFOLIO_JOB_NAME,
        execution_path: str = ALPACA_PORTFOLIO_EXECUTION_PATH,
        image_status: str = "ready",
        task_schedule: object | None = None,
        failing: set[str] | None = None,
    ) -> None:
        self.uid = uid
        self.name = name
        self.execution_path = execution_path
        self.image_status = image_status
        self.task_schedule = task_schedule
        self.failing = failing or set()
        self.cpu_request = "0.25"
        self.memory_request = "0.5"
        self.max_runtime_seconds = 3600
        self.spot = False
        self.automatic_deployment = True
        self.calls: list[list[str]] = []

    def run_job(self, *, timeout=None, command_args=None):
        if set(command_args[1::2]) & self.failing:
            raise RuntimeError("Job 'x' did not start.")
        self.calls.append(list(command_args))
        return {"message": "accepted", "job_run_uid": f"run-{len(self.calls)}"}


def _dispatcher(**overrides) -> FakeJob:
    """The portfolio dispatcher Job, which holds the schedule of the portfolio Job."""
    values = {
        "uid": PORTFOLIO_DISPATCHER_UID,
        "name": PORTFOLIO_DISPATCHER_JOB_NAME,
        "execution_path": ALPACA_PORTFOLIO_DISPATCHER_EXECUTION_PATH,
        **overrides,
    }
    return FakeJob(**values)


def _launcher(name: str):
    return runpy.run_path(str(JOBS / name))["main"]


def test_portfolio_entry_point_executes_the_selected_configuration(monkeypatch, capsys) -> None:
    main = _launcher("run_alpaca_portfolio.py")
    executed = []
    monkeypatch.delenv("JOB_RUN_UID", raising=False)
    monkeypatch.setattr(
        "alpaca_connectors.migrations.schema_gate.skip_if_schema_behind", lambda label: False
    )
    monkeypatch.setattr(
        "alpaca_connectors.portfolios.execution.execute_portfolio_configuration",
        lambda uid: executed.append(uid) or SimpleNamespace(summary=lambda: {"asset_count": 2}),
    )

    assert main(["--configuration-uid", A]) == 0
    assert executed == [A]
    timing_line, summary_line = capsys.readouterr().out.splitlines()
    # A plain line the platform's log keeps, then the summary.
    assert timing_line.startswith("start timings: imports_seconds ")
    assert "schema_gate_seconds " in timing_line and "run_seconds " in timing_line
    printed = json.loads(summary_line)
    timings = printed.pop("start_timings")
    assert printed == {"asset_count": 2, "configuration_uid": A, "job_run_uid": None}
    # The run reports where its time went, so a change of the Job's compute can be measured.
    assert set(timings) == {"imports_seconds", "schema_gate_seconds", "run_seconds"}
    assert all(value >= 0 for value in timings.values())


def test_a_ticks_run_executes_its_configurations_together(monkeypatch, capsys) -> None:
    main = _launcher("run_alpaca_portfolio.py")
    executed = []
    monkeypatch.setenv("JOB_RUN_UID", "tick")
    monkeypatch.setattr(
        "alpaca_connectors.migrations.schema_gate.skip_if_schema_behind", lambda label: False
    )
    monkeypatch.setattr(
        "alpaca_connectors.portfolios.execution.execute_portfolio_configuration",
        lambda uid: pytest.fail("a tick runs its portfolios together"),
    )
    monkeypatch.setattr(
        "alpaca_connectors.portfolios.execution.execute_portfolio_configurations",
        lambda uids: (
            executed.append(uids)
            or SimpleNamespace(
                summary=lambda: {"configuration_uids": uids, "ran": [], "failed": [{"x": B}]}
            )
        ),
    )

    # A portfolio that did not run fails the run, so the platform reports it.
    assert main(["--configuration-uid", A, "--configuration-uid", B]) == 1
    assert executed == [[A, B]]
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["job_run_uid"] == "tick"


def test_dispatcher_entry_point_fails_when_a_start_fails(monkeypatch, capsys) -> None:
    main = _launcher("dispatch_alpaca_portfolio.py")
    monkeypatch.setattr(
        "alpaca_connectors.migrations.schema_gate.skip_if_schema_behind", lambda label: False
    )
    monkeypatch.setattr(
        configuration_jobs,
        "dispatch_scheduled_configurations",
        lambda value: {"kind": value, "launched": [], "skipped": [], "failed": [{"x": 1}]},
    )

    assert main(["--scheduled"]) == 1
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["kind"] == "portfolio"


@pytest.mark.parametrize(
    ("launcher", "argv"),
    [
        ("run_alpaca_portfolio.py", ["--configuration-uid", A]),
        ("dispatch_alpaca_portfolio.py", ["--scheduled"]),
    ],
)
def test_entry_points_check_the_schema_before_any_work(monkeypatch, launcher, argv) -> None:
    main = _launcher(launcher)
    calls = []
    monkeypatch.setattr(
        "alpaca_connectors.migrations.schema_gate.skip_if_schema_behind",
        lambda label: calls.append(label) or True,
    )
    for work in ("run_configuration_job", "run_dispatcher_job"):
        monkeypatch.setattr(
            configuration_jobs,
            work,
            lambda *args: pytest.fail("ran work while the schema was behind"),
        )

    assert main(argv) == 0
    assert calls and calls[0].startswith("Alpaca portfolio")


def test_portfolio_responses_report_the_declared_job(monkeypatch) -> None:
    from alpaca_connectors.api.app.services import portfolio_configurations as service
    from alpaca_connectors.portfolios import AlpacaPortfolioConfiguration

    row = AlpacaPortfolioConfiguration.model_validate(
        {
            "uid": A,
            "name": "Daily analytical portfolio",
            "description": None,
            "owner_gateway_uid": "owner-uid",
            "owner_user_uid": "owner-uid",
            "bars_configuration_uid": C,
            "rebalance_configuration_uid": C,
            "portfolio_uid": None,
            "scheduled": False,
            "upsample_frequency_id": "1d",
            "intraday_bar_interpolation_rule": "ffill",
            "valuation_column": "close",
            "valuation_maximum_staleness_seconds": 86_400,
            "fail_on_missing_prices": True,
            "commission_fee": 0.00018,
            "created_at": NOW,
            "updated_at": NOW,
        }
    )
    job = FakeJob()
    dispatcher = _dispatcher(
        task_schedule={"schedule": {"type": "crontab", "expression": "0 2 * * *"}}
    )
    monkeypatch.setattr(
        service,
        "configuration_job_state",
        lambda kind, uids: ConfigurationJobState(job=job, latest_runs={}, dispatcher=dispatcher),
    )
    monkeypatch.setattr(
        service,
        "rebalance_configurations_by_uids",
        lambda uids: {C: SimpleNamespace(strategy="calendar_event_signal")},
    )
    # A portfolio not yet adopted: no definition to read, and its former bars stay named.
    monkeypatch.setattr(
        "alpaca_connectors.portfolios.signal_definitions.signal_definitions_by_uids",
        lambda uids: {},
    )
    monkeypatch.setattr(
        "alpaca_connectors.market_data.configurations.portfolio_bar_configurations",
        lambda uids: {},
    )

    (response,) = service._responses([row])

    assert response.scheduled is False
    assert response.job_uid == PORTFOLIO_JOB_UID
    assert response.job.schedule_expression == "0 2 * * *"
    assert response.latest_run_status is None


def test_configurations_store_the_scheduled_flag_but_no_job_link() -> None:
    from alpaca_connectors.portfolios.configurations import (
        AlpacaPortfolioConfiguration,
        AlpacaPortfolioConfigurationTable,
    )

    columns = AlpacaPortfolioConfigurationTable.__table__.columns
    scheduled = columns["scheduled"]
    assert scheduled.nullable is False
    assert scheduled.default.arg is True
    assert str(scheduled.server_default.arg) == "true"
    # The retired per-configuration Job link did not move to the one table (ADR 0027).
    assert "job_uid" not in columns
    assert "job_uid" not in AlpacaPortfolioConfiguration.model_fields
    assert "scheduled" in AlpacaPortfolioConfiguration.model_fields

    revision = PROJECT_ROOT.joinpath(
        "src/alpaca_connectors/migrations/versions/alpaca_connectors/"
        "0016_add_portfolio_scheduled_flag.py"
    ).read_text()
    assert 'down_revision: Union[str, Sequence[str], None] = "0015"' in revision
    assert "server_default=sa.true()" in revision


def _job_calls(path: Path) -> list[str]:
    """Calls that create a Job or write its settings: `<...Job>.create(...)`, `<...job>.patch(...)`."""
    found = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        receiver = node.func.value
        name = (
            receiver.id
            if isinstance(receiver, ast.Name)
            else receiver.attr
            if isinstance(receiver, ast.Attribute)
            else ""
        )
        creates = node.func.attr == "create" and name.endswith("Job")
        patches = node.func.attr in {"patch", "patch_by_uid"} and name.lower().endswith("job")
        if creates or patches:
            found.append(f"{path.relative_to(PROJECT_ROOT)}:{node.lineno}")
    return found


def test_no_code_creates_jobs_or_writes_their_schedules() -> None:
    sources = [
        path for root in ("src", "api") for path in PROJECT_ROOT.joinpath(root).rglob("*.py")
    ]
    assert sources
    assert [call for path in sources for call in _job_calls(path)] == []
    for path in sources:
        assert "create_schedule" not in path.read_text(encoding="utf-8"), path


def test_workflow_declares_one_job_and_one_dispatcher_per_kind_outside_the_steps() -> None:
    workflow = yaml.safe_load((PROJECT_ROOT / WORKFLOW_PATH).read_text(encoding="utf-8"))
    resources = {resource["key"]: resource for resource in workflow["resources"]}
    referenced = {
        value
        for step in workflow["execution"]["steps"].values()
        for key, value in step.items()
        if key in {"prepare_image", "run_job", "deploy"}
    }
    # Every Job reads MetaTables and reaches Markets through the Markets API (ms-markets ADR 0047).
    metatables = [
        {"repository": "MetaTables", "policy": "reader"},
        {"repository": "ms-markets-backend", "policy": "reader"},
    ]
    api_entries = resources["alpaca"]["access"]["resources"]

    for kind, expression in (("portfolio", "0 2 * * *"),):
        spec = JOB_SPECS[kind]
        resource = resources[spec.workflow_key]
        dispatcher = resources[spec.dispatcher_workflow_key]
        for key, declared, name, path in (
            (spec.workflow_key, resource, spec.name, spec.execution_path),
            (
                spec.dispatcher_workflow_key,
                dispatcher,
                spec.dispatcher_name,
                spec.dispatcher_execution_path,
            ),
        ):
            assert declared["kind"] == "job"
            assert key not in referenced
            assert declared["spec"]["name"] == name
            assert declared["spec"]["execution_path"] == path
            assert (PROJECT_ROOT / path).is_file()
            assert declared["spec"]["automatic_redeployment"] == {
                "enabled": True,
                "tag_regex": None,
            }
            assert (
                declared["spec"]["cpu_request"],
                declared["spec"]["memory_request"],
                declared["spec"]["max_runtime_seconds"],
                declared["spec"]["spot"],
                # 1 CPU and 1 GiB since 2026-11-26 (jobs.md, "Job Resources").
            ) == ("1", "1", 3600, False)
        # The Job runs only when started; a push changes only the fields a declaration states,
        # so the explicit null and empty list remove the schedule earlier pushes set.
        assert resource["spec"]["task_schedule"] is None
        assert resource["spec"]["scheduled_command_args"] == []
        # A portfolio run first fetches its bars with the account's keys (issue #39).
        assert resource["access"] == {
            "branches": metatables,
            "secrets": [{"name": "ALPACA_CONNECTORS_DATA_KEY", "policy": "value_reader"}],
        }
        # The dispatcher holds the schedule and may only run (and see) the kind's Job.
        assert dispatcher["spec"]["task_schedule"] == {
            "schedule": {"type": "crontab", "expression": expression, "timezone": "UTC"}
        }
        assert dispatcher["spec"]["scheduled_command_args"] == ["--scheduled"]
        assert dispatcher["access"] == {
            "branches": metatables,
            "resources": [{"key": spec.workflow_key, "policy": "runner"}],
        }
        # The API starts and lists the kind's runs and reports the dispatcher's schedule.
        assert {"key": spec.workflow_key, "policy": "runner"} in api_entries
        assert {"key": spec.dispatcher_workflow_key, "policy": "viewer"} in api_entries
    # No other configuration Job is declared any more (ADR 0027).
    assert {key for key in resources if key not in {"alpaca", "alpaca-connectors-agent"}} == {
        "alpaca-connectors-migrate",
        "alpaca-portfolio",
        "alpaca-portfolio-dispatcher",
    }
