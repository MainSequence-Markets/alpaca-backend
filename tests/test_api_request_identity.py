"""The deployment entry point and credential routes use verified request identity."""

from __future__ import annotations

import runpy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import yaml
from fastapi.testclient import TestClient

from alpaca_connectors.api.app import main as api_main
from alpaca_connectors.api.app.main import create_app

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".mainsequence/workflows/alpaca-connectors-api.yaml"
# The platform launcher and the SDK treat a process with any of these set as hosted.
OTHER_UID = "66666666-6666-4666-8666-666666666666"
REGISTRATION = {
    "uid": "account-uid",
    "account_uid": "account-uid",
    "unique_identifier": "123__ALPACA_PAPER",
    "account_name": "Paper",
    "is_paper": True,
    "account_is_active": True,
    "credential_source": "imported",
}
EXTERNAL_CREDENTIALS = {
    "source": "external",
    "api_key_secret_name": "ALPACA_API_KEY",
    "secret_key_secret_name": "ALPACA_SECRET_KEY",
}


@pytest.fixture(params=["local", "hosted"])
def callers(request: pytest.FixtureRequest) -> SimpleNamespace:
    """Two distinct verified callers in the requested mode."""

    if request.param == "local":
        local = request.getfixturevalue("local_caller")
        return SimpleNamespace(
            mode="local",
            uid=local.uid,
            headers=lambda: local.headers,
            other_uid=local.other_uid,
            other_headers=lambda: local.other_headers,
        )
    hosted = request.getfixturevalue("hosted_caller")
    return SimpleNamespace(
        mode="hosted",
        uid=hosted.uid,
        headers=hosted.headers,
        other_uid=OTHER_UID,
        other_headers=lambda: hosted.headers(user=OTHER_UID),
    )


def test_the_workflow_declares_no_public_ingress() -> None:
    resources = yaml.safe_load(WORKFLOW.read_text())["resources"]
    api = next(resource for resource in resources if resource["kind"] == "fastapi")

    assert api["spec"]["source_path"] == "api/app/main.py"
    assert not api["spec"].get("public_ingress")


def test_the_deployed_entry_point_serves_the_application_with_request_identity() -> None:
    deployed = runpy.run_path(str(ROOT / "api/app/main.py"))["app"]

    assert deployed is api_main.app
    assert deployed.state.mainsequence_request_identity["installed"] is True
    modules = [middleware.cls.__module__ for middleware in deployed.user_middleware]
    assert modules.count("mainsequence.server.fastapi") == 1


def test_account_writes_record_the_verified_caller_as_credential_author(callers) -> None:
    with (
        patch(
            "alpaca_connectors.api.app.routers.accounts.create_account_registration",
            return_value=REGISTRATION,
        ) as create,
        patch(
            "alpaca_connectors.api.app.routers.accounts.update_account",
            return_value=REGISTRATION,
        ) as update,
    ):
        client = TestClient(create_app())
        created = client.post(
            "/v1/accounts",
            json={"environment": "paper", "credentials": EXTERNAL_CREDENTIALS},
            headers=callers.headers(),
        )
        updated = client.patch(
            "/v1/accounts/account-uid",
            json={"credentials": EXTERNAL_CREDENTIALS},
            headers=callers.other_headers(),
        )
        anonymous = client.post(
            "/v1/accounts", json={"environment": "paper", "credentials": EXTERNAL_CREDENTIALS}
        )

    assert (created.status_code, updated.status_code, anonymous.status_code) == (201, 200, 401)
    assert create.call_count == 1
    assert create.call_args.kwargs["actor_user_uid"] == callers.uid
    assert update.call_args.kwargs["actor_user_uid"] == callers.other_uid
