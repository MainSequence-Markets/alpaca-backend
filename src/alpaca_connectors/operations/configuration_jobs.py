"""Workflow-declared Jobs for portfolio configurations (ADR 0013).

`.mainsequence/workflows/alpaca-connectors-api.yaml` declares one Job per configuration kind and
one dispatcher Job per kind; portfolios are the one kind left (ADR 0027). A run of the kind's Job carries ``--configuration-uid <uid>`` and
executes that configuration; the API and the CLI start such runs. The dispatcher holds the daily
schedule: its scheduled run carries ``--scheduled`` and starts one run of the kind's Job for the
whole tick, carrying ``--configuration-uid`` once per scheduled configuration, which runs them all
in one ms-markets ``run_portfolios`` call (ADR 0013, as amended on 2026-11-26). The scheduled run
cannot live on the kind's Job, because starting runs of a Job needs ``runner`` on it and a Job
cannot declare access to itself; the dispatcher declares ``runner`` on the kind's Job. The backend
cannot filter JobRuns by their arguments, so runs map back to every configuration they carry
through ``JobRun.command_args`` over a bounded scan of the Job's newest runs. No code
here creates a Job or changes its schedule: since mainsequence 9.0.2 only a workflow declaration
creates a Job, and a push re-applies its schedule.
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Iterable, Sequence
from typing import Any

from ms_markets_connectors.operations import configuration_jobs as _shared_configuration_jobs
from ms_markets_connectors.operations.configuration_jobs import (
    RUN_SCAN_LIMIT,
    SCHEDULED_ARGUMENT,
    ConfigurationKind,
    _active_configuration_uids,  # noqa: F401
    _start_run,  # noqa: F401
)
from ms_markets_connectors.operations.configuration_jobs import (
    RUNNING_JOB_STATUSES as RUNNING_JOB_STATUSES,
)
from ms_markets_connectors.operations.jobs import ConfigurationJobRun as ConfigurationJobRun
from ms_markets_connectors.operations.jobs import ConfigurationJobSpec as ConfigurationJobSpec
from ms_markets_connectors.operations.jobs import ConfigurationJobState as ConfigurationJobState
from ms_markets_connectors.operations.jobs import (
    ConfigurationJobSubmission as ConfigurationJobSubmission,
)
from ms_markets_connectors.operations.jobs import (
    _configuration_uid_argument,
    _shape_run,  # noqa: F401
)
from ms_markets_connectors.operations.jobs import (
    configuration_command_args as configuration_command_args,
)
from ms_markets_connectors.operations.jobs import (
    configuration_uid_from_command_args as configuration_uid_from_command_args,
)
from ms_markets_connectors.operations.jobs import (
    configuration_uids_from_command_args as configuration_uids_from_command_args,
)

from alpaca_connectors.portfolios.configurations import (
    get_portfolio_configuration,
    scheduled_portfolio_configurations,
)

WORKFLOW_PATH = ".mainsequence/workflows/alpaca-connectors-api.yaml"
PORTFOLIO_JOB_NAME = "Alpaca Portfolio"
ALPACA_PORTFOLIO_EXECUTION_PATH = "src/jobs/run_alpaca_portfolio.py"
PORTFOLIO_DISPATCHER_JOB_NAME = "Alpaca Portfolio Dispatcher"
ALPACA_PORTFOLIO_DISPATCHER_EXECUTION_PATH = "src/jobs/dispatch_alpaca_portfolio.py"
from ms_markets_connectors.operations.jobs import CONFIGURATION_UID_ARGUMENT

# Newest runs read when mapping runs to configurations; the backend lists newest first.


JOB_SPECS: dict[str, ConfigurationJobSpec] = {
    "portfolio": ConfigurationJobSpec(
        "portfolio",
        "alpaca-portfolio",
        PORTFOLIO_JOB_NAME,
        ALPACA_PORTFOLIO_EXECUTION_PATH,
        "alpaca-portfolio-dispatcher",
        PORTFOLIO_DISPATCHER_JOB_NAME,
        ALPACA_PORTFOLIO_DISPATCHER_EXECUTION_PATH,
    ),
}


def _resolve_declared_job(name: str, execution_path: str) -> Any | None:
    from alpaca_connectors.operations.platform_jobs import PlatformJob

    return _shared_configuration_jobs._resolve_declared_job(
        name, execution_path, PlatformJob=PlatformJob
    )


def resolve_configuration_job(kind: ConfigurationKind) -> Any | None:
    return _shared_configuration_jobs.resolve_configuration_job(
        kind, job_specs=JOB_SPECS, resolve_declared_job=_resolve_declared_job
    )


def resolve_dispatcher_job(kind: ConfigurationKind) -> Any | None:
    return _shared_configuration_jobs.resolve_dispatcher_job(
        kind, job_specs=JOB_SPECS, resolve_declared_job=_resolve_declared_job
    )


def require_configuration_job(kind: ConfigurationKind) -> Any:
    return _shared_configuration_jobs.require_configuration_job(
        kind,
        job_specs=JOB_SPECS,
        workflow_path=WORKFLOW_PATH,
        provider_resolve_configuration_job=resolve_configuration_job,
    )


def configuration_job_state(
    kind: ConfigurationKind, configuration_uids: Iterable[Any]
) -> ConfigurationJobState:
    return _shared_configuration_jobs.configuration_job_state(
        kind,
        configuration_uids,
        provider_resolve_configuration_job=resolve_configuration_job,
        provider_resolve_dispatcher_job=resolve_dispatcher_job,
    )


def list_configuration_runs(
    configuration: Any, *, kind: ConfigurationKind, limit: int = 25
) -> list[ConfigurationJobRun]:
    return _shared_configuration_jobs.list_configuration_runs(
        configuration,
        kind=kind,
        limit=limit,
        provider_resolve_configuration_job=resolve_configuration_job,
    )


def list_portfolio_job_runs(
    configuration_uid: Any, *, limit: int = 25
) -> list[ConfigurationJobRun]:
    return _shared_configuration_jobs.list_portfolio_job_runs(
        configuration_uid,
        limit=limit,
        get_portfolio_configuration=get_portfolio_configuration,
        provider_list_configuration_runs=list_configuration_runs,
    )


def get_configuration_job_run(job_run_uid: Any) -> ConfigurationJobRun | None:
    return _shared_configuration_jobs.get_configuration_job_run(
        job_run_uid,
        job_specs=JOB_SPECS,
        provider_resolve_configuration_job=resolve_configuration_job,
    )


def launch_configuration_job(
    configuration: Any, *, kind: ConfigurationKind
) -> ConfigurationJobSubmission:
    return _shared_configuration_jobs.launch_configuration_job(
        configuration, kind=kind, provider_require_configuration_job=require_configuration_job
    )


def require_portfolio_preflight(
    configuration_uid: Any,
    *,
    configuration: Any = None,
    held: Any = None,
) -> None:
    from alpaca_connectors.portfolios.execution import preflight_portfolio_configuration

    return _shared_configuration_jobs.require_portfolio_preflight(
        configuration_uid,
        configuration=configuration,
        held=held,
        preflight_portfolio_configuration=preflight_portfolio_configuration,
    )


def launch_portfolio_job(
    configuration_uid: Any,
    *,
    configuration: Any = None,
    held: Any = None,
) -> ConfigurationJobSubmission:
    return _shared_configuration_jobs.launch_portfolio_job(
        configuration_uid,
        configuration=configuration,
        held=held,
        get_portfolio_configuration=get_portfolio_configuration,
        provider_require_portfolio_preflight=require_portfolio_preflight,
        provider_launch_configuration_job=launch_configuration_job,
    )


def dispatch_scheduled_configurations(kind: ConfigurationKind) -> dict[str, Any]:
    from alpaca_connectors.portfolios.execution import preflight_portfolio_configurations

    return _shared_configuration_jobs.dispatch_scheduled_configurations(
        kind,
        preflight_portfolio_configurations=preflight_portfolio_configurations,
        scheduled_portfolio_configurations=scheduled_portfolio_configurations,
        provider_require_configuration_job=require_configuration_job,
    )


def build_job_argument_parser(kind: ConfigurationKind) -> argparse.ArgumentParser:
    """Arguments of the kind's Job: the configurations to execute, one flag each."""
    spec = JOB_SPECS[kind]
    parser = argparse.ArgumentParser(
        prog=spec.execution_path,
        description=f"Run {kind} configurations as the {spec.name!r} Job.",
    )
    parser.add_argument(
        CONFIGURATION_UID_ARGUMENT,
        dest="configuration_uids",
        action="append",
        type=_configuration_uid_argument,
        required=True,
        help=f"Execute this {kind} configuration; repeat it to run several in one run.",
    )
    return parser


def build_dispatcher_argument_parser(kind: ConfigurationKind) -> argparse.ArgumentParser:
    """Arguments of the kind's dispatcher: its scheduled run's ``--scheduled`` and nothing else."""
    spec = JOB_SPECS[kind]
    parser = argparse.ArgumentParser(
        prog=spec.dispatcher_execution_path,
        description=f"Start one {spec.name!r} run for every scheduled {kind} configuration.",
    )
    parser.add_argument(
        SCHEDULED_ARGUMENT,
        action="store_true",
        required=True,
        help=f"Start one run for every scheduled {kind} configuration (the scheduled run).",
    )
    return parser


def run_dispatcher_job(
    kind: ConfigurationKind, argv: Sequence[str] | None = None
) -> dict[str, Any]:
    """Entry point of the kind's dispatcher Job: the scheduled dispatch."""
    build_dispatcher_argument_parser(kind).parse_args(argv)
    return dispatch_scheduled_configurations(kind)


def run_configuration_job(
    kind: ConfigurationKind, argv: Sequence[str] | None = None
) -> dict[str, Any]:
    """Entry point of the kind's Job: execute the configurations ``--configuration-uid`` selects.

    One configuration runs on its own (``run_portfolio``), as the API and the CLI start it; the
    dispatcher's tick carries several, which run together (``run_portfolios``). The summary's
    ``failed`` lists each one that did not run.
    """
    from alpaca_connectors.portfolios.execution import (
        execute_portfolio_configuration,
        execute_portfolio_configurations,
    )

    args = build_job_argument_parser(kind).parse_args(argv)
    uids = list(dict.fromkeys(args.configuration_uids))
    if len(uids) == 1:
        summary = execute_portfolio_configuration(uids[0]).summary()
        return {**summary, "configuration_uid": uids[0], "job_run_uid": os.getenv("JOB_RUN_UID")}
    return {
        **execute_portfolio_configurations(uids).summary(),
        "job_run_uid": os.getenv("JOB_RUN_UID"),
    }


__all__ = [
    "ALPACA_PORTFOLIO_DISPATCHER_EXECUTION_PATH",
    "ALPACA_PORTFOLIO_EXECUTION_PATH",
    "CONFIGURATION_UID_ARGUMENT",
    "ConfigurationJobRun",
    "ConfigurationJobSpec",
    "ConfigurationJobState",
    "ConfigurationJobSubmission",
    "JOB_SPECS",
    "PORTFOLIO_DISPATCHER_JOB_NAME",
    "PORTFOLIO_JOB_NAME",
    "RUN_SCAN_LIMIT",
    "SCHEDULED_ARGUMENT",
    "WORKFLOW_PATH",
    "build_dispatcher_argument_parser",
    "build_job_argument_parser",
    "configuration_command_args",
    "configuration_job_state",
    "configuration_uid_from_command_args",
    "configuration_uids_from_command_args",
    "dispatch_scheduled_configurations",
    "get_configuration_job_run",
    "launch_configuration_job",
    "launch_portfolio_job",
    "list_configuration_runs",
    "list_portfolio_job_runs",
    "require_configuration_job",
    "require_portfolio_preflight",
    "resolve_configuration_job",
    "resolve_dispatcher_job",
    "run_configuration_job",
    "run_dispatcher_job",
]
