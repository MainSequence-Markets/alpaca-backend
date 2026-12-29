from __future__ import annotations

import unittest
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from alpaca_connectors.api.app.main import app
from alpaca_connectors.api.app.schemas import (
    ProjectConfigurationResponse,
)
from alpaca_connectors.holdings.services import AccountHoldingsRegistryError
from alpaca_connectors.platform_secrets import PlatformSecretAccessError


class ApiAppTests(unittest.TestCase):
    @pytest.fixture(autouse=True)
    def _authenticated_client(self, local_caller) -> None:
        """Call the app as the caller the SDK's local request identity accepts."""
        self.caller = local_caller
        self.client = TestClient(app, headers=local_caller.headers)

    def test_discovery_config_returns_application_contract(self) -> None:
        mocked_response = ProjectConfigurationResponse(
            supported_component_providers=["ishares"],
            migrated_market_data_profiles=["1d/sip/all"],
        )
        with patch(
            "alpaca_connectors.api.app.routers.project_state.get_project_configuration",
            return_value=mocked_response,
        ):
            response = self.client.get("/v1/project-state/configuration")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), mocked_response.model_dump(mode="json"))

    def test_account_registration_rejects_stray_credential_fields_without_echo(self) -> None:
        response = self.client.post(
            "/v1/accounts",
            json={
                "environment": "paper",
                "credentials": {
                    "source": "external",
                    "api_key_secret_name": "ALPACA_API_KEY",
                    "secret_key_secret_name": "ALPACA_SECRET_KEY",
                },
                "api_key": "raw-value-must-not-be-accepted",
            },
        )

        self.assertEqual(response.status_code, 422)
        self.assertNotIn("raw-value-must-not-be-accepted", response.text)

    def test_managed_credential_validation_errors_never_echo_values(self) -> None:
        for credentials in (
            {"source": "managed", "api_key": "PKSAMEVALUE1", "secret_key": "PKSAMEVALUE1"},
            {"source": "managed", "api_key": "PK WITH SPACE", "secret_key": "SKVALUE7788"},
            {
                "source": "managed",
                "api_key": "PKVALUE5566",
                "secret_key": "SKVALUE7788",
                "unexpected": "PKVALUE5566",
            },
            {"source": "managed", "api_key": "PKVALUE5566"},
        ):
            with self.subTest(fields=sorted(credentials)):
                response = self.client.post(
                    "/v1/accounts/registration/preflight",
                    json={"environment": "paper", "credentials": credentials},
                )

                self.assertEqual(response.status_code, 422)
                for value in ("PKSAMEVALUE1", "PK WITH SPACE", "SKVALUE7788", "PKVALUE5566"):
                    self.assertNotIn(value, response.text)
                for error in response.json()["detail"]:
                    self.assertEqual(set(error), {"loc", "msg", "type"})

    def test_rejected_alpaca_credentials_return_a_fixed_client_error(self) -> None:
        from alpaca_connectors.account.credentials import AlpacaCredentialsRejectedError

        with patch(
            "alpaca_connectors.api.app.routers.accounts.preflight_account_registration",
            side_effect=AlpacaCredentialsRejectedError(),
        ):
            response = self.client.post(
                "/v1/accounts/registration/preflight",
                json={
                    "environment": "live",
                    "credentials": {
                        "source": "managed",
                        "api_key": "PKVALUE5566",
                        "secret_key": "SKVALUE7788",
                    },
                },
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.json()["detail"],
            {
                "code": "alpaca_credentials_rejected",
                "message": "Alpaca rejected the supplied credentials.",
                "retryable": False,
            },
        )

    def test_account_patch_routes_credentials_only_when_supplied(self) -> None:
        from alpaca_connectors.account.credentials import (
            AlpacaSecretNames,
            ResolvedAlpacaCredentials,
        )

        registration = {
            "uid": "account-uid",
            "account_uid": "account-uid",
            "unique_identifier": "123__ALPACA_PAPER",
            "account_name": "Renamed",
            "is_paper": True,
            "account_is_active": False,
        }
        cases = (
            ({"account_name": "Renamed", "account_is_active": False}, set()),
            (
                {
                    "credentials": {
                        "source": "managed",
                        "api_key": "PKVALUE5566",
                        "secret_key": "SKVALUE7788",
                    }
                },
                {"credential_values"},
            ),
            (
                {
                    "credentials": {
                        "source": "external",
                        "api_key_secret_name": "NEW_A",
                        "secret_key_secret_name": "NEW_B",
                    }
                },
                {"credential_secret_names"},
            ),
        )
        for body, credential_kwargs in cases:
            with (
                self.subTest(body=sorted(body)),
                patch(
                    "alpaca_connectors.api.app.services.accounts.update_account_registration",
                    return_value=registration,
                ) as update,
            ):
                response = self.client.patch("/v1/accounts/account-uid", json=body)

                self.assertEqual(response.status_code, 200)
                kwargs = update.call_args.kwargs
                self.assertEqual(
                    {"credential_secret_names", "credential_values"} & set(kwargs),
                    credential_kwargs,
                )
                if "credential_values" in kwargs:
                    self.assertIsInstance(kwargs["credential_values"], ResolvedAlpacaCredentials)
                if "credential_secret_names" in kwargs:
                    self.assertEqual(
                        kwargs["credential_secret_names"], AlpacaSecretNames("NEW_A", "NEW_B")
                    )
                self.assertNotIn("PKVALUE5566", response.text)

        response = self.client.patch(
            "/v1/accounts/account-uid",
            json={"api_key_secret_name": "LEGACY_TOP_LEVEL_FIELD"},
        )
        self.assertEqual(response.status_code, 422)

    def test_an_unavailable_key_secret_and_missing_keys_map_to_fixed_errors(self) -> None:
        from alpaca_connectors.account.credentials import AccountCredentialsMissingError
        from metatables import EncryptionError

        cases = (
            (
                EncryptionError(
                    "The Secret ALPACA_CONNECTORS_DATA_KEY cannot be read by this identity.",
                    code="secret_unavailable",
                    secret="ALPACA_CONNECTORS_DATA_KEY",
                ),
                503,
                "credential_key_unavailable",
            ),
            (AccountCredentialsMissingError("account-uid"), 409, "account_credentials_missing"),
        )
        for error, status, code in cases:
            with (
                self.subTest(code=code),
                patch(
                    "alpaca_connectors.api.app.routers.accounts.refresh_account",
                    side_effect=error,
                ),
            ):
                response = self.client.post("/v1/accounts/account-uid/actions/refresh")

                self.assertEqual(response.status_code, status)
                self.assertEqual(response.json()["detail"]["code"], code)
                self.assertEqual(response.json()["detail"]["message"], str(error))

    def test_openapi_declares_credential_values_only_as_write_only_managed_fields(self) -> None:
        schemas = self.client.get("/openapi.json").json()["components"]["schemas"]
        declaring_schemas = {
            schema_name
            for schema_name, schema in schemas.items()
            if {"api_key", "secret_key"} & set(schema.get("properties", {}))
        }

        self.assertEqual(declaring_schemas, {"ManagedAlpacaCredentials"})
        managed = schemas["ManagedAlpacaCredentials"]["properties"]
        for field_name in ("api_key", "secret_key"):
            self.assertEqual(managed[field_name]["format"], "password")
            self.assertTrue(managed[field_name]["writeOnly"])
        response_properties = schemas["AccountResponse"]["properties"]
        self.assertNotIn("api_key", response_properties)
        self.assertNotIn("secret_key", response_properties)
        self.assertNotIn("api_key_fingerprint", response_properties)
        self.assertNotIn("api_key_secret_name", response_properties)
        self.assertIn("credential_source", response_properties)
        self.assertIn("credentials_stored", response_properties)
        self.assertFalse({name for name in schemas if name.startswith("SecretReference")})

    def test_account_registration_rejects_legacy_registry_relaxation(self) -> None:
        response = self.client.post(
            "/v1/accounts",
            json={
                "environment": "paper",
                "credentials": {
                    "source": "external",
                    "api_key_secret_name": "ALPACA_API_KEY",
                    "secret_key_secret_name": "ALPACA_SECRET_KEY",
                },
                "register_missing_assets": False,
            },
        )

        self.assertEqual(response.status_code, 422)

    def test_account_registration_rejects_optional_initial_holdings_flag(self) -> None:
        response = self.client.post(
            "/v1/accounts",
            json={
                "environment": "paper",
                "credentials": {
                    "source": "external",
                    "api_key_secret_name": "ALPACA_API_KEY",
                    "secret_key_secret_name": "ALPACA_SECRET_KEY",
                },
                "capture_initial_holdings": False,
            },
        )

        self.assertEqual(response.status_code, 422)

    def test_account_registration_identity_conflict_exposes_affected_asset(self) -> None:
        message = (
            "Alpaca asset identity mismatch for held position 'AAPL': the position references "
            "asset UUID 11111111-1111-4111-8111-111111111111, but the asset catalog returned "
            "'WRONG' with UUID 33333333-3333-4333-8333-333333333333."
        )
        with patch(
            "alpaca_connectors.api.app.routers.accounts.create_account_registration",
            side_effect=ValueError(message),
        ):
            response = self.client.post(
                "/v1/accounts",
                json={
                    "environment": "paper",
                    "credentials": {
                        "source": "external",
                        "api_key_secret_name": "ALPACA_API_KEY",
                        "secret_key_secret_name": "ALPACA_SECRET_KEY",
                    },
                },
            )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"]["message"], message)

    def test_holdings_registry_failure_returns_exact_assets(self) -> None:
        error = AccountHoldingsRegistryError(
            unresolved_symbols=["AAPL", "USD"],
        )
        with patch(
            "alpaca_connectors.api.app.routers.holdings.capture_holdings", side_effect=error
        ):
            response = self.client.post(
                "/v1/accounts/account-uid/holdings/actions/capture",
                json={},
            )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"]["code"], "action_conflict")
        message = response.json()["detail"]["message"]
        self.assertIn("AAPL, USD", message)
        self.assertIn("No holdings snapshot was written", message)

    def test_secret_access_error_explains_that_visible_secret_value_could_not_be_read(self) -> None:
        message = (
            "Main Sequence Secret 'ALPACA_API_KEY__JOSE_DEV' exists, but this API runtime "
            "could not read its value."
        )
        with patch(
            "alpaca_connectors.api.app.routers.accounts.preflight_account_registration",
            side_effect=PlatformSecretAccessError(message),
        ):
            response = self.client.post(
                "/v1/accounts/registration/preflight",
                json={
                    "environment": "paper",
                    "credentials": {
                        "source": "external",
                        "api_key_secret_name": "ALPACA_API_KEY__JOSE_DEV",
                        "secret_key_secret_name": "ALPACA_SECRET_KEY__JOSE_DEV",
                    },
                },
            )

        self.assertEqual(response.status_code, 502)
        self.assertEqual(
            response.json()["detail"],
            {
                "code": "secret_resolution_failed",
                "message": message,
                "retryable": True,
            },
        )
