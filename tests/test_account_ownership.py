"""Account owners vouched for by trusted applications (ADR 0019).

The API is called through the SDK's real local request identity (``local_caller``), which also
attaches the request's ``baggage`` header to the OpenTelemetry context once the caller is
verified. ``CALLER_UID`` is the vouching caller on the allow-list; ``OTHER_CALLER_UID`` is not.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import yaml
from conftest import CALLER_UID, OTHER_CALLER_UID
from fastapi.testclient import TestClient
from test_account_services import (
    EXTERNAL_NAMES,
    StubTradingClient,
    _imported,
    _markets_account,
    _registration_holdings,
    _stub_account,
)

from alpaca_connectors.account.ownership import (
    AccountInUseError,
    AccountOwnedByAnotherError,
    AccountOwner,
)
from alpaca_connectors.account.services import register_alpaca_account
from alpaca_connectors.api.app.caller_context import (
    VOUCHING_CALLERS_ENV,
    parse_vouching_callers,
)
from alpaca_connectors.api.app.identity import acting_owner
from alpaca_connectors.api.app.main import create_app

ROOT = Path(__file__).resolve().parents[1]
GATEWAY_UID = "77777777-7777-4777-8777-777777777777"
PERSON_ID = "person-0001"
OTHER_PERSON_ID = "person-0002"
SEGMENT = "acme"
GATEWAY_KEY = f"mainsequence.{SEGMENT}.external_user_gateway"
USER_KEY = f"mainsequence.{SEGMENT}.external_user_uid"
PERSON = AccountOwner(gateway_uid=GATEWAY_UID, user_uid=PERSON_ID)
ALLOW_LIST = json.dumps(
    [{"caller_uid": CALLER_UID, "segment": SEGMENT, "gateway_uids": [GATEWAY_UID]}]
)
EXTERNAL_CREDENTIALS = {
    "source": "external",
    "api_key_secret_name": "ALPACA_API_KEY",
    "secret_key_secret_name": "ALPACA_SECRET_KEY",
}


def baggage(gateway: str | None = GATEWAY_UID, person: str | None = PERSON_ID) -> dict[str, str]:
    members = [
        f"{key}={value}" for key, value in ((GATEWAY_KEY, gateway), (USER_KEY, person)) if value
    ]
    return {"baggage": ",".join(members)} if members else {}


def registration(owner: AccountOwner | None, uid: str = "account-uid") -> dict[str, Any]:
    return {
        "uid": uid,
        "account_uid": uid,
        "unique_identifier": "123__ALPACA_PAPER",
        "account_name": "Paper",
        "is_paper": True,
        "account_is_active": True,
        **(owner.column_values() if owner else {}),
    }


@pytest.fixture
def vouching(monkeypatch: pytest.MonkeyPatch, local_caller) -> SimpleNamespace:
    """The local caller is on the allow-list for one gateway; the other local caller is not."""
    monkeypatch.setenv(VOUCHING_CALLERS_ENV, ALLOW_LIST)
    app = create_app()

    @app.get("/test/acting-owner")
    def probe() -> dict[str, str]:
        owner = acting_owner()
        return {"gateway_uid": owner.gateway_uid, "user_uid": owner.user_uid}

    return SimpleNamespace(
        client=TestClient(app),
        headers=lambda **extra: {**local_caller.headers, **extra},
        other_headers=lambda **extra: {**local_caller.other_headers, **extra},
    )


def test_the_workflow_declares_an_empty_allow_list() -> None:
    workflow = yaml.safe_load(
        (ROOT / ".mainsequence/workflows/alpaca-connectors-api.yaml").read_text()
    )
    [api] = [resource for resource in workflow["resources"] if resource["key"] == "alpaca"]
    env = {item["name"]: item["value"] for item in api["spec"]["env_vars"]}
    assert parse_vouching_callers(env[VOUCHING_CALLERS_ENV]) == {}


def _register(owner: AccountOwner | None, existing: dict[str, Any] | None, *, in_use: bool = False):
    """Register through the real service; ``in_use`` is whether configurations run on it."""
    runtime = SimpleNamespace(context=SimpleNamespace())
    client = StubTradingClient(_stub_account(), [], raw={"cash": "1000.50"})
    with (
        patch("alpaca_connectors.runtime.start_markets_engine", return_value=runtime),
        patch("msm.repositories.crud.upsert_model") as upsert_model,
        _imported(),
        patch(
            "alpaca_connectors.account.services._existing_registration", return_value=existing
        ) as read_existing,
        patch(
            "alpaca_connectors.holdings.services.resolve_account_registration_holdings",
            return_value=_registration_holdings("USD"),
        ) as resolve_holdings,
        patch(
            "alpaca_connectors.holdings.services.register_account_holdings",
            return_value=SimpleNamespace(account=_markets_account()),
        ) as register_holdings,
        patch(
            "alpaca_connectors.account.services._claimed_account_in_use", return_value=in_use
        ) as claimed_in_use,
    ):
        error = None
        try:
            register_alpaca_account(
                credentials=EXTERNAL_NAMES, client=client, actor_user_uid=CALLER_UID, owner=owner
            )
        except (AccountOwnedByAnotherError, AccountInUseError) as exc:
            error = exc
    return SimpleNamespace(
        error=error,
        claimed_in_use=claimed_in_use,
        upsert_model=upsert_model,
        read_existing=read_existing,
        resolve_holdings=resolve_holdings,
        register_holdings=register_holdings,
        runtime=runtime,
    )


def test_registering_another_owners_account_writes_nothing() -> None:
    result = _register(AccountOwner.main_sequence_user(CALLER_UID), registration(PERSON))
    assert isinstance(result.error, AccountOwnedByAnotherError)
    result.read_existing.assert_called_once_with(result.runtime.context, "010203ABCD__ALPACA_PAPER")
    result.resolve_holdings.assert_not_called()
    result.register_holdings.assert_not_called()
    result.upsert_model.assert_not_called()


@pytest.mark.parametrize(
    "existing", [None, registration(None), registration(PERSON)], ids=["new", "legacy", "same"]
)
def test_a_registration_records_its_owner(existing) -> None:
    result = _register(PERSON, existing)
    assert result.error is None
    values = result.upsert_model.call_args.kwargs["values"]
    assert (values["owner_gateway_uid"], values["owner_user_uid"]) == (GATEWAY_UID, PERSON_ID)
    # The vouching caller stays the Main Sequence author of the keys.
    assert values["credentials_updated_by_user_uid"] == CALLER_UID


def test_a_registration_without_an_owner_leaves_the_recorded_owner_alone() -> None:
    result = _register(None, registration(PERSON))
    assert result.error is None
    # Read once all the same: the same row carries Secret references from before revision 0018.
    result.read_existing.assert_called_once()
    values = result.upsert_model.call_args.kwargs["values"]
    assert "owner_gateway_uid" not in values
    assert "owner_user_uid" not in values


def test_the_api_registers_the_account_for_the_vouched_person(vouching) -> None:
    with patch(
        "alpaca_connectors.api.app.routers.accounts.create_account_registration",
        return_value=registration(PERSON),
    ) as create:
        answer = vouching.client.post(
            "/v1/accounts",
            json={"environment": "paper", "credentials": EXTERNAL_CREDENTIALS},
            headers=vouching.headers(**baggage()),
        )
    assert answer.status_code == 201
    assert create.call_args.kwargs["owner"] == PERSON
    assert create.call_args.kwargs["actor_user_uid"] == CALLER_UID
    assert answer.json()["owner"] == {"gateway_uid": GATEWAY_UID, "user_uid": PERSON_ID}


def test_a_main_sequence_users_registration_is_owned_by_that_user(vouching) -> None:
    with patch(
        "alpaca_connectors.api.app.routers.accounts.create_account_registration",
        return_value=registration(AccountOwner.main_sequence_user(OTHER_CALLER_UID)),
    ) as create:
        vouching.client.post(
            "/v1/accounts",
            json={"environment": "paper", "credentials": EXTERNAL_CREDENTIALS},
            headers=vouching.other_headers(**baggage()),
        )
    assert create.call_args.kwargs["owner"] == AccountOwner.main_sequence_user(OTHER_CALLER_UID)
    assert not create.call_args.kwargs["owner"].is_external


def test_another_owners_account_answers_409(vouching) -> None:
    with patch(
        "alpaca_connectors.api.app.routers.accounts.create_account_registration",
        side_effect=AccountOwnedByAnotherError(),
    ):
        answer = vouching.client.post(
            "/v1/accounts",
            json={"environment": "paper", "credentials": EXTERNAL_CREDENTIALS},
            headers=vouching.headers(**baggage()),
        )
    assert answer.status_code == 409
    assert answer.json()["detail"]["code"] == "account_owned_by_another"


def test_an_external_person_cannot_complete_a_key_request(vouching) -> None:
    with patch("alpaca_connectors.api.app.routers.accounts.create_account_registration") as create:
        answer = vouching.client.post(
            "/v1/accounts",
            json={
                "environment": "paper",
                "credentials": EXTERNAL_CREDENTIALS,
                "key_request_uid": "key-request",
            },
            headers=vouching.headers(**baggage()),
        )
    assert answer.status_code == 400
    assert answer.json()["detail"]["code"] == "caller_context_invalid"
    create.assert_not_called()


def test_the_agent_registers_for_the_person_it_works_for() -> None:
    from alpaca_connectors import agent_tools

    with (
        patch("alpaca_connectors.agent_tools._acting_user_uid", return_value="person-uid"),
        patch(
            "alpaca_connectors.api.app.services.accounts.create_account_registration",
            return_value=registration(None),
        ) as create,
    ):
        agent_tools.manage_account(
            {
                "operation": "create",
                "request": {
                    "environment": "paper",
                    "api_key_secret_name": "ALPACA_API_KEY",
                    "secret_key_secret_name": "ALPACA_SECRET_KEY",
                },
            }
        )
    assert create.call_args.kwargs["owner"] == AccountOwner.main_sequence_user("person-uid")


def _revision():
    path = (
        ROOT
        / "src/alpaca_connectors/migrations/versions/alpaca_connectors/0022_add_account_owner.py"
    )
    spec = importlib.util.spec_from_file_location("revision_0022", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_revision_0022_adds_the_owner_and_backfills_it_from_the_key_author() -> None:
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.schema import CreateIndex

    from alpaca_connectors.account.provider_account_details import ProviderAccountDetails

    revision = _revision()
    assert (revision.revision, revision.down_revision) == ("0022", "0021")
    [model_index] = [
        index
        for index in ProviderAccountDetails.__table__.indexes
        if [column.name for column in index.columns] == ["owner_gateway_uid", "owner_user_uid"]
    ]
    compiled = str(CreateIndex(model_index).compile(dialect=postgresql.dialect()))
    assert revision.OWNER_INDEX in compiled

    op = MagicMock()
    with patch.object(revision, "op", op):
        revision.upgrade()
    added = {call.args[1].name: call.args[1].type.length for call in op.add_column.call_args_list}
    assert added == {"owner_gateway_uid": 64, "owner_user_uid": 255}
    op.create_index.assert_called_once_with(
        revision.OWNER_INDEX, revision.TABLE_NAME, ["owner_gateway_uid", "owner_user_uid"]
    )
    [backfill] = op.execute.call_args_list
    sql = str(backfill.args[0])
    assert "owner_gateway_uid = credentials_updated_by_user_uid" in sql
    assert "owner_user_uid = credentials_updated_by_user_uid" in sql
    assert "credentials_updated_by_user_uid IS NOT NULL" in sql

    op = MagicMock()
    with patch.object(revision, "op", op):
        revision.downgrade()
    assert [call.args[1] for call in op.drop_column.call_args_list] == [
        "owner_user_uid",
        "owner_gateway_uid",
    ]
