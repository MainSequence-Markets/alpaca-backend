"""Who owns a registered Alpaca account (ADR 0019).

An owner is a person pair ``(gateway_uid, user_uid)``. A Main Sequence user is ``(uid, uid)``. An
external person, one of a gateway application's people who is not a Main Sequence user, is
``(gateway workload User UID, the gateway's opaque person id)``; the two values always differ, so
an external person is never reported as a Main Sequence user.

The owner is set by the first registration and never changed by a rotation, a rename or an
active-state change. Registering an Alpaca account that another owner holds is refused.

Configurations run with an account's keys, so an owned account is configured only by its owner,
and an external person never claims an account without an owner while configurations that another
principal made would run on it (ADR 0022).
"""

from __future__ import annotations

from ms_markets_connectors.services.ownership import (
    OWNER_GATEWAY_COLUMN,
    OWNER_USER_COLUMN,
    AccountOwner,
    OwnerPolicy,
    is_claim_by_external_person,
    registered_owner,
)


class AccountOwnedByAnotherError(Exception):
    """The Alpaca account is already registered to a different owner."""

    def __init__(self) -> None:
        # Never names the owner: the caller proves only that it holds the account's keys.
        super().__init__("This Alpaca account is registered to another owner.")


class AccountWithoutOwnerError(Exception):
    """Nobody creates what belongs to an account without an owner (ADR 0028, decision 3)."""

    def __init__(self) -> None:
        super().__init__(
            "This Alpaca account has no owner; it takes one at its next key registration."
        )


class AccountInUseError(Exception):
    """An external person's registration would claim an account that configurations run on."""

    def __init__(self) -> None:
        # Never names the configurations: another principal made them (ADR 0022).
        super().__init__(
            "This Alpaca account has no owner and enabled configurations run with its keys, so "
            "it cannot be registered for an external person until they are disabled."
        )


_policy = OwnerPolicy(AccountOwnedByAnotherError, AccountWithoutOwnerError)
require_owner_may_register = _policy.require_owner_may_register
require_owner_may_configure = _policy.require_owner_may_configure
require_account_owner = _policy.require_account_owner

__all__ = [
    "OWNER_GATEWAY_COLUMN",
    "OWNER_USER_COLUMN",
    "AccountInUseError",
    "AccountOwnedByAnotherError",
    "AccountOwner",
    "AccountWithoutOwnerError",
    "is_claim_by_external_person",
    "registered_owner",
    "require_account_owner",
    "require_owner_may_configure",
    "require_owner_may_register",
]
