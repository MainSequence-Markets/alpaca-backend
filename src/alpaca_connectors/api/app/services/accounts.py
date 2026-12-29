"""API shaping for reusable account services."""

from __future__ import annotations

import logging
from collections.abc import Iterable

from mainsequence_command_center.fastapi import not_found
from ms_markets_connectors.contracts.resources import AccountResponse
from ms_markets_connectors.fastapi.resources import collection_response

from alpaca_connectors.account.ownership import (
    AccountOwner,
    registered_owner,
    require_owner_may_configure,
)
from alpaca_connectors.account.services import (
    get_account_registration,
    get_account_registrations,
    list_account_registrations,
    plan_alpaca_account,
    refresh_alpaca_account,
    register_alpaca_account,
    update_account_registration,
)

from ..schemas import (
    AccountRegistrationRequest,
    AccountSecretNameRegistrationRequest,
    AccountSecretNameUpdateRequest,
    AccountUpdateRequest,
    ManagedAlpacaCredentials,
)

logger = logging.getLogger(__name__)

RegistrationRequest = AccountRegistrationRequest | AccountSecretNameRegistrationRequest
UpdateRequest = AccountUpdateRequest | AccountSecretNameUpdateRequest


def _credential_input(request: RegistrationRequest):
    """Translate a registration request into the domain credential input."""
    from alpaca_connectors.account.credentials import (
        AlpacaSecretNames,
        submitted_alpaca_credentials,
    )

    credentials = (
        request.credentials if isinstance(request, AccountRegistrationRequest) else request
    )
    if isinstance(credentials, ManagedAlpacaCredentials):
        return submitted_alpaca_credentials(
            api_key=credentials.api_key.get_secret_value(),
            secret_key=credentials.secret_key.get_secret_value(),
        )
    return AlpacaSecretNames(
        api_key_secret_name=credentials.api_key_secret_name,
        secret_key_secret_name=credentials.secret_key_secret_name,
    )


def list_accounts(
    *,
    limit: int,
    offset: int,
    search: str | None,
    active: bool | None,
    is_paper: bool | None,
    ordering: str,
    owner: AccountOwner | None = None,
    uids: list[str] | None = None,
):
    items, total = list_account_registrations(
        limit=limit,
        offset=offset,
        search=search,
        active=active,
        is_paper=is_paper,
        ordering=ordering,
        owner=owner,
        uids=uids,
    )
    safe_items = [AccountResponse.model_validate(item) for item in items]
    return collection_response(items=safe_items, total=total, limit=limit, offset=offset)


def preflight_account_registration(request: RegistrationRequest) -> dict:
    return plan_alpaca_account(
        credentials=_credential_input(request),
        paper=request.environment == "paper",
    )


def _key_request_uid(request: RegistrationRequest | UpdateRequest) -> str | None:
    return getattr(request, "key_request_uid", None)


def _require_key_request_submitter(actor_user_uid: str | None) -> str:
    if not actor_user_uid:
        raise LookupError("Account key requests are submitted only by the person they belong to.")
    return actor_user_uid


def create_account_registration(
    request: RegistrationRequest,
    *,
    actor_user_uid: str | None = None,
    owner: AccountOwner | None = None,
) -> AccountResponse:
    from alpaca_connectors.account.key_requests import (
        complete_account_key_request,
        require_pending_account_key_request,
    )

    key_request = None
    if key_request_uid := _key_request_uid(request):
        # Checked before Alpaca is called or any Secret is written (ADR 0015).
        key_request = require_pending_account_key_request(
            key_request_uid,
            requester_uid=_require_key_request_submitter(actor_user_uid),
            action="register",
            environment=request.environment,
        )
    result = register_alpaca_account(
        credentials=_credential_input(request),
        paper=request.environment == "paper",
        account_name=request.account_name or (key_request.account_name if key_request else None),
        actor_user_uid=actor_user_uid,
        owner=owner,
    )
    if key_request is not None:
        complete_account_key_request(key_request.uid, account_uid=result.account_uid)
    # Answered from what the registration wrote; it is not read back.
    return AccountResponse.model_validate(result.registration)


def require_account_access(account_uid: str, owner: AccountOwner) -> None:
    """Answer 404 unless an external person's call names that person's own account (ADR 0019).

    Calls for a Main Sequence user are unchanged and read nothing here: whose account they may
    use is the calling application's decision (ADR 0016 decision 7). An account the external
    person does not own gets the same answer as a missing one, before Alpaca is called.
    """
    if not owner.is_external:
        return
    if registered_owner(get_account_registration(account_uid)) != owner:
        raise not_found("Account registration not found.")


def require_owner_may_configure_account(account_uid: str, owner: AccountOwner) -> None:
    """Refuse a configuration that would run with another owner's keys (ADR 0022).

    An external person reaches only their own accounts (``404``, ADR 0019 section 6). Anyone else
    configuring an account that another owner holds gets ``409 account_owned_by_another``; an
    account without an owner stays open to every caller, and a missing one is left for the
    configuration service to report.
    """
    require_account_access(account_uid, owner)
    if not owner.is_external:
        require_owner_may_configure(get_account_registration(account_uid), owner)


def require_account_owned_by(account_uid: object, owner: AccountOwner) -> None:
    """Only the account's owner creates or changes what belongs to it (ADR 0028, decision 3).

    An external person reaches only their own accounts (``404``, ADR 0019 section 6); anyone else
    gets ``409 account_owned_by_another`` for another owner's account, ``409
    account_without_owner`` for one without an owner, and ``404`` for a missing one.
    """
    _require_registration_owned_by(get_account_registration(str(account_uid)), owner)


def _require_registration_owned_by(registration: dict | None, owner: AccountOwner) -> None:
    """``require_account_owned_by`` on a registration already read (one read, issue #46)."""
    from alpaca_connectors.account.ownership import require_account_owner

    # An external person's call reaches only their own account (ADR 0019), like a missing one.
    if registration is None or (owner.is_external and registered_owner(registration) != owner):
        raise not_found("Account registration not found.")
    require_account_owner(registration, owner)


def require_accounts_access(account_uids: Iterable[str], owner: AccountOwner) -> None:
    """``require_account_access`` for several accounts, with one read of them all (issue #46)."""
    if not owner.is_external:
        return
    selected = list(account_uids)
    registrations = get_account_registrations(selected)
    if any(registered_owner(registrations.get(uid)) != owner for uid in selected):
        raise not_found("Account registration not found.")


def accessible_account_registrations(
    account_uids: Iterable[str], owner: AccountOwner
) -> dict[str, dict]:
    """The registrations of several accounts, read once, after ``require_accounts_access``.

    One read serves both the access check and the work that follows; an account that does not
    exist is absent.
    """
    selected = list(account_uids)
    registrations = get_account_registrations(selected)
    if owner.is_external and any(
        registered_owner(registrations.get(uid)) != owner for uid in selected
    ):
        raise not_found("Account registration not found.")
    return registrations


def require_accounts_owned_by(account_uids: Iterable[str], owner: AccountOwner) -> list[str]:
    """``require_account_owned_by`` for several accounts with one read; answers the missing ones.

    An account that does not exist is returned, not refused, for the bulk preflight to report;
    every other selected account must be the owner's (ADR 0028, decision 3).
    """
    selected = list(account_uids)
    registrations = get_account_registrations(selected)
    missing = [uid for uid in selected if uid not in registrations]
    for uid in selected:
        if uid in registrations:
            _require_registration_owned_by(registrations[uid], owner)
    return missing


def require_path_account_access(account_uid: str) -> None:
    """Route dependency for the routes under ``/v1/accounts/{account_uid}/``."""
    require_named_account_access(account_uid)


def require_named_account_access(account_uid: str | None) -> None:
    """Check an account a request names in its body or options, when it names one."""
    from ..identity import acting_owner

    if account_uid is not None:
        require_account_access(str(account_uid).strip(), acting_owner())


def log_account_action(
    action: str,
    *,
    owner: AccountOwner,
    account_uid: str | None,
    error_code: str | None = None,
) -> None:
    """Record who an account action was for; the owner pair is public, keys never appear.

    A failed action adds its public error code, never its message or exception.
    """
    extra = {
        "account_uid": account_uid,
        "owner_gateway_uid": owner.gateway_uid,
        "owner_user_uid": owner.user_uid,
    }
    if error_code is not None:
        extra["error_code"] = error_code
    logger.info("Account %s.", action, extra=extra)


def get_account(account_uid: str) -> AccountResponse | None:
    row = get_account_registration(account_uid)
    return AccountResponse.model_validate(row) if row else None


def update_account(
    account_uid: str,
    request: UpdateRequest,
    *,
    actor_user_uid: str | None = None,
) -> AccountResponse:
    from alpaca_connectors.account.credentials import (
        AlpacaSecretNames,
        submitted_alpaca_credentials,
    )
    from alpaca_connectors.account.key_requests import (
        complete_account_key_request,
        require_pending_account_key_request,
    )

    key_request = None
    if key_request_uid := _key_request_uid(request):
        key_request = require_pending_account_key_request(
            key_request_uid,
            requester_uid=_require_key_request_submitter(actor_user_uid),
            action="rotate",
            account_uid=account_uid,
        )
    changes = {
        "account_name": request.account_name,
        "account_is_active": request.account_is_active,
    }
    if isinstance(request, AccountSecretNameUpdateRequest):
        if request.api_key_secret_name is not None:
            changes["credential_secret_names"] = AlpacaSecretNames(
                api_key_secret_name=request.api_key_secret_name,
                secret_key_secret_name=request.secret_key_secret_name,
            )
    elif isinstance(request.credentials, ManagedAlpacaCredentials):
        changes["credential_values"] = submitted_alpaca_credentials(
            api_key=request.credentials.api_key.get_secret_value(),
            secret_key=request.credentials.secret_key.get_secret_value(),
        )
    elif request.credentials is not None:
        changes["credential_secret_names"] = AlpacaSecretNames(
            api_key_secret_name=request.credentials.api_key_secret_name,
            secret_key_secret_name=request.credentials.secret_key_secret_name,
        )
    row = update_account_registration(
        account_uid,
        actor_user_uid=actor_user_uid,
        **{key: value for key, value in changes.items() if value is not None},
    )
    if key_request is not None:
        complete_account_key_request(key_request.uid, account_uid=account_uid)
    return AccountResponse.model_validate(row)


def refresh_account(account_uid: str) -> AccountResponse:
    return AccountResponse.model_validate(refresh_alpaca_account(account_uid))


def remove_keys(account_uid: str, *, owner: AccountOwner) -> dict:
    """Clear the account's keys for its owner; everything else stays (ADR 0028, decision 8)."""
    from alpaca_connectors.account.services import remove_account_keys

    require_account_owned_by(account_uid, owner)
    return remove_account_keys(account_uid, actor_user_uid=owner.user_uid)


def remove_keys_of_accounts(account_uids: Iterable[str], *, owner: AccountOwner) -> list[dict]:
    """Clear the keys of accounts ``require_accounts_owned_by`` cleared, in one statement."""
    from alpaca_connectors.account.services import remove_accounts_keys

    return remove_accounts_keys(account_uids, actor_user_uid=owner.user_uid)


def preflight_delete(account_uid: str, *, owner: AccountOwner) -> dict:
    """What deleting the account would delete, and what refuses it; nothing changes."""
    from alpaca_connectors.account.deletion import preflight_account_delete

    require_account_owned_by(account_uid, owner)
    return preflight_account_delete(account_uid).summary()


def delete_account(account_uid: str, *, owner: AccountOwner) -> dict:
    """Delete the account and everything that belongs to it, for its owner (decision 8).

    The registration read for the owner check serves the delete too (issue #46).
    """
    from alpaca_connectors.account.deletion import delete_account as delete_whole_account

    registration = get_account_registration(str(account_uid))
    _require_registration_owned_by(registration, owner)
    return delete_whole_account(account_uid, registration=registration).summary()


__all__ = [
    "create_account_registration",
    "delete_account",
    "get_account",
    "list_accounts",
    "log_account_action",
    "preflight_account_registration",
    "preflight_delete",
    "refresh_account",
    "remove_keys",
    "remove_keys_of_accounts",
    "require_account_access",
    "require_account_owned_by",
    "require_accounts_access",
    "require_accounts_owned_by",
    "require_named_account_access",
    "require_owner_may_configure_account",
    "require_path_account_access",
    "update_account",
]
