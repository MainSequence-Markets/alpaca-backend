"""Authenticated sync routes. Run this file to check discovery with a fake caller."""

import os
from unittest.mock import Mock, patch
from uuid import UUID, uuid4

from fastapi import FastAPI
from mainsequence.client import User
from mainsequence.server.fastapi import install_request_identity
from mainsequence_command_center.fastapi import dependency_unavailable, not_found

from ms_markets_connectors.contracts.account_sync import (
    ACCOUNT_SYNC_PATH,
    OPERATION_PATH,
    AccountSyncOperation,
)
from ms_markets_connectors.contracts.resources import CapabilityCatalogResponse, CapabilitySummary
from ms_markets_connectors.fastapi.sync import sync_request
from ms_markets_connectors.services.ownership import AccountOwner


def acting_owner():
    user = User.get_requester() or User.get_logged_user()
    return AccountOwner.main_sequence_user(user.uid)


class LocalTransport:
    """Only for TestClient. In-process ASGI requests have no network timeout."""

    def __init__(self, session):
        self.session = session

    def request(self, method, path, *, timeout, **kwargs):
        return self.session.request(method, path, **kwargs)


def create_app(service):
    app = FastAPI()
    summary = CapabilitySummary(
        key="accounts",
        name="Accounts",
        purpose="Capture registered accounts",
        contents=["holdings"],
        actions=["sync"],
        surfaces=["api"],
        availability="partial",
    )

    @app.get("/v1/project-state/capabilities")
    def capabilities() -> CapabilityCatalogResponse:
        return CapabilityCatalogResponse(
            capabilities=[summary],
            features=[{"id": summary.key, "status": summary.availability}],
        )

    @app.post(ACCOUNT_SYNC_PATH)
    def capture(account_uid: UUID) -> AccountSyncOperation:
        owner = acting_owner()
        return sync_request(
            str(account_uid),
            owner=owner,
            require_account_access=service.require_access,  # raises a safe HTTP error
            get_account_registration=lambda uid: service.registration(uid, owner),
            sync_account=service.sync,  # (uid, *, owner, registration)
            api_http_error=lambda exc: dependency_unavailable(),
            log_account_action=service.audit,
        )

    @app.get(OPERATION_PATH)
    def read(operation_uid: UUID) -> AccountSyncOperation:
        operation = service.get(str(operation_uid), acting_owner())
        if operation is None:
            raise not_found("Operation not found.")
        return operation

    install_request_identity(app)
    return app


if __name__ == "__main__":
    from fastapi.testclient import TestClient

    from ms_markets_connectors.client import ConnectorClient

    # Synthetic local identity. Leave the SDK middleware installed.
    user = Mock(status_code=200)
    user.json.return_value = {"uid": str(uuid4())}
    with (
        patch.dict(os.environ, {"MAINSEQUENCE_ENDPOINT": "https://identity.invalid"}),
        patch("requests.get", return_value=user),
        TestClient(create_app(Mock())) as session,
    ):
        assert session.get("/v1/project-state/capabilities").status_code == 401
        session.headers.update({"Authorization": "Bearer synthetic"})
        assert ConnectorClient(LocalTransport(session)).capabilities().features[0].id == "accounts"
