"""Registration and Agent credential workflows respect existing account ownership."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from conftest import CALLER_UID
from test_account_ownership import (  # noqa: F401  (``vouching`` is a fixture)
    EXTERNAL_CREDENTIALS,
    PERSON,
    _register,
    baggage,
    registration,
    vouching,
)

from alpaca_connectors.account.ownership import (
    AccountInUseError,
    AccountOwner,
)

CALLER = AccountOwner.main_sequence_user(CALLER_UID)
ACCOUNT_UID = "account-uid"
BAR_SERVICES = "alpaca_connectors.api.app.services.bar_configurations"
BAR_BODY = {
    "name": "Daily bars",
    "account_uid": ACCOUNT_UID,
    "asset_source": "account_holdings",
    "frequency_id": "1d",
    "feed": "sip",
    "adjustment": "all",
}


@pytest.mark.parametrize("existing", [None, registration(None)], ids=["new", "unowned"])
def test_an_external_person_cannot_claim_an_account_that_configurations_run_on(existing) -> None:
    result = _register(PERSON, existing, in_use=True)
    assert isinstance(result.error, AccountInUseError)
    assert "configurations" in str(result.error)
    result.claimed_in_use.assert_called_once_with(existing, "010203ABCD__ALPACA_PAPER")
    # Refused before any Markets or detail write, like another owner's account (ADR 0019).
    result.resolve_holdings.assert_not_called()
    result.register_holdings.assert_not_called()
    result.upsert_model.assert_not_called()


@pytest.mark.parametrize(
    ("owner", "existing"),
    [(PERSON, registration(PERSON)), (CALLER, registration(None)), (None, registration(None))],
    ids=["the-owner-again", "main-sequence-user", "cli"],
)
def test_other_registrations_never_ask_about_configurations(owner, existing) -> None:
    result = _register(owner, existing, in_use=True)
    assert result.error is None
    result.claimed_in_use.assert_not_called()
    result.upsert_model.assert_called_once()


def test_a_claim_of_an_account_in_use_answers_409_naming_nothing(vouching) -> None:
    with patch(
        "alpaca_connectors.api.app.routers.accounts.create_account_registration",
        side_effect=AccountInUseError(),
    ):
        answer = vouching.client.post(
            "/v1/accounts",
            json={"environment": "paper", "credentials": EXTERNAL_CREDENTIALS},
            headers=vouching.headers(**baggage()),
        )
    assert answer.status_code == 409
    assert answer.json()["detail"]["code"] == "account_in_use"


def test_the_agent_configures_removes_keys_and_deletes_for_the_person_it_works_for() -> None:
    from alpaca_connectors import agent_tools

    person = AccountOwner.main_sequence_user("person-uid")
    accounts = "alpaca_connectors.api.app.services.accounts"
    with (
        patch("alpaca_connectors.agent_tools._acting_user_uid", return_value="person-uid"),
        patch(f"{BAR_SERVICES}.create_configuration") as create_bars,
        patch(f"{BAR_SERVICES}.update_configuration") as update_bars,
        patch(f"{accounts}.remove_keys") as remove_keys,
        patch(f"{accounts}.delete_account") as delete,
    ):
        agent_tools.manage_bar_configuration({"operation": "create", "request": BAR_BODY})
        agent_tools.manage_bar_configuration(
            {"operation": "update", "configuration_uid": "b", "request": {"name": "Renamed"}}
        )
        agent_tools.manage_account({"operation": "remove_keys", "account_uid": ACCOUNT_UID})
        with pytest.raises(ValueError):
            agent_tools.manage_account({"operation": "delete", "account_uid": ACCOUNT_UID})
        agent_tools.manage_account(
            {
                "operation": "delete",
                "account_uid": ACCOUNT_UID,
                "confirmation": "DELETE account-uid",
            }
        )
    for call in (create_bars, update_bars, remove_keys, delete):
        assert call.call_args.kwargs["owner"] == person
    delete.assert_called_once()
