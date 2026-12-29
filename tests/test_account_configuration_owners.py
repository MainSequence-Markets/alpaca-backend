"""Only an account's owner acts on what belongs to the account (ADR 0028, decisions 3 and 8).

- Only the owner creates or changes the account's bars feeds; nobody acts on an account without an
  owner until it takes one at its next key registration (ADR 0019 section 8).
- Removing keys clears them and keeps everything else (the service is covered in
  ``test_account_services.AccountKeyRemovalTests``); deleting an account is a separate action,
  with an exact confirmation.
- An external person never claims an account without an owner while enabled configurations,
  which another principal made, run with its keys.

The API is called through the SDK's real local request identity, as in
``test_account_ownership``: ``vouching.headers()`` is a Main Sequence caller, and
``vouching.headers(**baggage())`` the external person it vouches for.
"""

from __future__ import annotations

from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from conftest import CALLER_UID
from test_account_ownership import (  # noqa: F401  (``vouching`` is a fixture)
    EXTERNAL_CREDENTIALS,
    GATEWAY_UID,
    OTHER_PERSON_ID,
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
from alpaca_connectors.account.services import (
    AccountConfigurations,
    _claimed_account_in_use,
    enabled_account_configurations,
)

CALLER = AccountOwner.main_sequence_user(CALLER_UID)
ANOTHER_USER = AccountOwner.main_sequence_user("99999999-9999-4999-8999-999999999999")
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


class Reached(TypeError):
    """Raised by a stubbed configuration service: the owner check let the call through.

    The API answers it ``400``, apart from a refusal's ``409`` and another person's ``404``.
    """

    def __init__(self) -> None:
        super().__init__("reached the configuration service")


# ------------------------------------------------------------------------------------------------
# The rules
# ------------------------------------------------------------------------------------------------
def test_only_enabled_configurations_run_with_an_account() -> None:
    bars = [
        SimpleNamespace(uid="b-on", enabled=True),
        SimpleNamespace(uid="b-off", enabled=False),
    ]
    with patch(
        "alpaca_connectors.market_data.configurations.bar_configurations_for_account",
        return_value=bars,
    ) as read_bars:
        found = enabled_account_configurations(ACCOUNT_UID)
    read_bars.assert_called_once_with(ACCOUNT_UID)
    assert found == AccountConfigurations(bar_uids=("b-on",))
    assert found and len(found) == 1
    assert not AccountConfigurations(bar_uids=())


# ------------------------------------------------------------------------------------------------
# An external person's claim
# ------------------------------------------------------------------------------------------------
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


def test_a_claim_reads_the_existing_rows_account_or_asks_markets_by_identity() -> None:
    reads = "alpaca_connectors.account.services.enabled_account_configurations"
    in_use = AccountConfigurations(bar_uids=("b-on",))
    with (
        patch(reads, return_value=in_use) as configurations,
        patch("msm.api.accounts.Account") as markets_account,
    ):
        assert _claimed_account_in_use(registration(None, uid="row-account"), "ID")
        configurations.assert_called_once_with("row-account")
        markets_account.get_by_unique_identifier.assert_not_called()

        # A registration removed earlier leaves the Account, and configurations can name it.
        configurations.reset_mock()
        markets_account.get_by_unique_identifier.return_value = SimpleNamespace(uid="old-account")
        assert _claimed_account_in_use(None, "ID")
        markets_account.get_by_unique_identifier.assert_called_once_with("ID")
        configurations.assert_called_once_with("old-account")

        configurations.reset_mock()
        markets_account.get_by_unique_identifier.return_value = None
        assert not _claimed_account_in_use(None, "ID")
        configurations.assert_not_called()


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


# ------------------------------------------------------------------------------------------------
# Configurations on an owned account
# ------------------------------------------------------------------------------------------------
def _configuration_calls(client, headers) -> dict[str, int]:
    """Each write that makes a configuration run with ``account-uid``'s keys."""
    bars = "/v1/market-data/bar-configurations"
    return {
        "bars create": client.post(bars, json=BAR_BODY, headers=headers).status_code,
        "bars update": client.patch(
            f"{bars}/bars-uid", json={"name": "Renamed"}, headers=headers
        ).status_code,
    }


def _configured_account(owner: AccountOwner | None):
    """The account is owned by ``owner``; a bars feed of it already exists."""
    configured = SimpleNamespace(account_uid=ACCOUNT_UID, portfolio_configuration_uid=None)
    return (
        patch(
            "alpaca_connectors.api.app.services.accounts.get_account_registration",
            return_value=registration(owner, uid=ACCOUNT_UID),
        ),
        patch(f"{BAR_SERVICES}.get_bar_configuration", return_value=configured),
        patch(f"{BAR_SERVICES}.create_bar_configuration", side_effect=Reached()),
        patch(f"{BAR_SERVICES}.update_bar_configuration", side_effect=Reached()),
    )


def _call(vouching, owner: AccountOwner | None, headers) -> tuple[dict[str, int], list]:
    with ExitStack() as stack:
        _, _, *services = [stack.enter_context(item) for item in _configured_account(owner)]
        answers = _configuration_calls(vouching.client, headers)
    return answers, services


def test_a_main_sequence_user_cannot_configure_another_owners_account(vouching) -> None:
    for owner in (PERSON, ANOTHER_USER):
        answers, services = _call(vouching, owner, vouching.headers())
        assert set(answers.values()) == {409}, (owner, answers)
        for service in services:
            service.assert_not_called()


def test_only_the_owner_configures_the_accounts_feeds(vouching) -> None:
    for owner, headers in (
        (CALLER, vouching.headers()),
        (PERSON, vouching.headers(**baggage())),
    ):
        answers, services = _call(vouching, owner, headers)
        assert set(answers.values()) == {400}, (owner, answers)
        for service in services:
            service.assert_called_once()


def test_an_account_without_an_owner_stays_open_to_bars_feeds(vouching) -> None:
    # ADR 0022, kept by ADR 0028 as amended on 2026-11-18: nothing that worked before is blocked.
    answers, services = _call(vouching, None, vouching.headers())
    assert set(answers.values()) == {400}, answers
    for service in services:
        service.assert_called_once()


def test_an_owner_refusal_names_the_code_not_the_owner(vouching) -> None:
    read, *_ = _configured_account(PERSON)
    with read:
        answer = vouching.client.post(
            "/v1/market-data/bar-configurations", json=BAR_BODY, headers=vouching.headers()
        )
    assert answer.json()["detail"]["code"] == "account_owned_by_another"
    assert GATEWAY_UID not in answer.text


def test_an_external_person_reaches_no_other_persons_configurations(vouching) -> None:
    # An update that names no account checks the configuration's own account (ADR 0022).
    others = AccountOwner(gateway_uid=GATEWAY_UID, user_uid=OTHER_PERSON_ID)
    answers, services = _call(vouching, others, vouching.headers(**baggage()))
    assert set(answers.values()) == {404}, answers
    for service in services:
        service.assert_not_called()


# ------------------------------------------------------------------------------------------------
# Removing keys and deleting an account
# ------------------------------------------------------------------------------------------------
def test_removing_keys_disables_nothing_and_warns_of_nothing(vouching) -> None:
    selection = {"selection": {"mode": "explicit", "uids": [ACCOUNT_UID]}, "options": {}}
    with patch(
        "alpaca_connectors.api.app.services.accounts.get_account_registrations",
        return_value={ACCOUNT_UID: registration(CALLER)},
    ) as read:
        answer = vouching.client.post(
            "/v1/accounts/actions/remove-keys/preflight",
            json=selection,
            headers=vouching.headers(),
        )
    body = answer.json()
    assert answer.status_code == 200
    assert body["allowed"] is True
    assert body["blockers"] == []
    assert body["warnings"] == []
    read.assert_called_once_with([ACCOUNT_UID])


def test_only_the_owner_removes_the_keys(vouching) -> None:
    removed = {"account_uid": ACCOUNT_UID, "keys_removed": True}
    external, user = vouching.headers(**baggage()), vouching.headers()
    for owner, headers, expected in (
        (PERSON, external, 200),
        (CALLER, user, 200),
        # An external person reaches only their own accounts (ADR 0019).
        (ANOTHER_USER, external, 404),
        (None, external, 404),
        (ANOTHER_USER, user, 409),
        (None, user, 409),
    ):
        with (
            patch(
                "alpaca_connectors.api.app.services.accounts.get_account_registration",
                return_value=registration(owner),
            ),
            patch(
                "alpaca_connectors.account.services.remove_account_keys", return_value=removed
            ) as remove,
        ):
            answer = vouching.client.post(
                f"/v1/accounts/{ACCOUNT_UID}/actions/remove-keys", headers=headers
            )
        assert answer.status_code == expected, (owner, answer.text)
        assert remove.called is (expected == 200)


def test_deleting_an_account_takes_the_exact_confirmation(vouching) -> None:
    deleted = SimpleNamespace(summary=lambda: {"account_uid": ACCOUNT_UID, "deleted": True})
    with (
        patch(
            "alpaca_connectors.api.app.services.accounts.get_account_registration",
            return_value=registration(PERSON),
        ),
        patch("alpaca_connectors.account.deletion.delete_account", return_value=deleted) as delete,
    ):
        refused = vouching.client.delete(
            f"/v1/accounts/{ACCOUNT_UID}", headers=vouching.headers(**baggage())
        )
        wrong = vouching.client.delete(
            f"/v1/accounts/{ACCOUNT_UID}",
            params={"confirm": "DELETE another"},
            headers=vouching.headers(**baggage()),
        )
        answer = vouching.client.delete(
            f"/v1/accounts/{ACCOUNT_UID}",
            params={"confirm": f"DELETE {ACCOUNT_UID}"},
            headers=vouching.headers(**baggage()),
        )
    assert refused.status_code == 422
    assert wrong.status_code == 400
    assert answer.status_code == 200
    assert answer.json()["deleted"] is True
    # The registration read for the owner check is the delete's: it is not read again (#46).
    delete.assert_called_once_with(ACCOUNT_UID, registration=registration(PERSON))


# ------------------------------------------------------------------------------------------------
# The Agent
# ------------------------------------------------------------------------------------------------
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


def test_the_cli_dry_runs_change_nothing(capsys) -> None:
    from argparse import Namespace

    from alpaca_connectors.cli.account import (
        run_account_delete_command,
        run_account_remove_keys_command,
    )

    services = "alpaca_connectors.account.services"
    preflight = SimpleNamespace(summary=lambda: {"allowed": True, "portfolio_count": 2})
    with (
        patch(f"{services}.get_account_registration", return_value=registration(None)),
        patch(f"{services}.remove_account_keys") as remove,
        patch(
            "alpaca_connectors.account.deletion.preflight_account_delete", return_value=preflight
        ),
        patch("alpaca_connectors.account.deletion.delete_account") as delete,
    ):
        dry = Namespace(account_uid=ACCOUNT_UID, execute=False)
        assert run_account_remove_keys_command(dry) == 0
        assert run_account_delete_command(dry) == 0
    remove.assert_not_called()
    delete.assert_not_called()
    printed = capsys.readouterr().out
    assert "stored keys will be removed" in printed
    assert '"portfolio_count": 2' in printed
