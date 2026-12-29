from __future__ import annotations

import re
import unittest
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from mainsequence_command_center import (
    BulkActionExecutionRequest,
    BulkActionPreflightResponse,
    ObservableOperation,
    ResourceDiscovery,
)
from mainsequence_command_center import ResourceCollection as MarketsResourceCollection
from mainsequence_command_center.fastapi import api_http_error as markets_api_http_error
from ms_markets_connectors.contracts.resources import (
    AccountResponse,
    BarConfigurationUpdateAcceptedResponse,
    JobRunStatusResponse,
    ResourceCollection,
    ResourceDiscoveryResponse,
)
from starlette.routing import Match

from alpaca_connectors.api.app.main import app
from alpaca_connectors.api.app.schemas import (
    AssetRegistrationOperationResponse,
    AssetRegistrationRequest,
    BulkActionRequest,
    ProjectConfigurationResponse,
)
from alpaca_connectors.holdings.services import AccountHoldingsRegistryError
from alpaca_connectors.platform_secrets import PlatformSecretAccessError


def _discovery_paths() -> list[str]:
    """GET path for every discovery route, with placeholder path parameters."""
    return [
        route.path_format.format(
            **{name: name.replace("_", "-") for name in route.param_convertors}
        )
        for route in app.routes
        if isinstance(route, APIRoute) and route.path.endswith("/discovery")
    ]


def _matches_registered_route(method: str, path: str) -> bool:
    """Whether the app would dispatch ``method path`` to one of its registered routes."""
    scope = {"type": "http", "method": method, "path": path}
    return any(route.matches(scope)[0] is Match.FULL for route in app.routes)


class ApiAppTests(unittest.TestCase):
    @pytest.fixture(autouse=True)
    def _authenticated_client(self, local_caller) -> None:
        """Call the app as the caller the SDK's local request identity accepts."""
        self.caller = local_caller
        self.client = TestClient(app, headers=local_caller.headers)

    def test_health(self) -> None:
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "ok"})

    def test_schema_visible_api_routes_declare_response_models(self) -> None:
        visible_api_routes = [
            route
            for route in app.routes
            if isinstance(route, APIRoute)
            and route.include_in_schema
            and (route.path == "/health" or route.path.startswith("/v1/"))
        ]
        missing_response_models = [
            f"{','.join(sorted(route.methods or []))} {route.path}"
            for route in visible_api_routes
            if route.response_model is None
        ]

        self.assertEqual(missing_response_models, [])

    def test_http_contract_machinery_comes_from_ms_markets(self) -> None:
        from alpaca_connectors.api.app import errors

        self.assertTrue(issubclass(ResourceCollection, MarketsResourceCollection))
        self.assertTrue(issubclass(ResourceDiscoveryResponse, ResourceDiscovery))
        self.assertTrue(issubclass(BulkActionRequest, BulkActionExecutionRequest))
        self.assertTrue(issubclass(AssetRegistrationOperationResponse, ObservableOperation))
        self.assertIs(errors.markets_api_http_error, markets_api_http_error)

        shared_preflight_paths = {
            route.path
            for route in app.routes
            if isinstance(route, APIRoute) and route.response_model is BulkActionPreflightResponse
        }
        self.assertEqual(
            shared_preflight_paths,
            {
                "/v1/accounts/actions/remove-keys/preflight",
                "/v1/accounts/actions/capture-holdings/preflight",
                "/v1/accounts/{account_uid}/holdings/actions/capture/preflight",
                "/v1/accounts/{account_uid}/orders/actions/submit/preflight",
            },
        )

    def test_api_is_organized_by_current_capabilities(self) -> None:
        visible_paths = {
            route.path
            for route in app.routes
            if isinstance(route, APIRoute) and route.include_in_schema
        }

        expected_capability_roots = {
            "/v1/accounts",
            "/v1/accounts/actions/capture-holdings",
            "/v1/accounts/{account_uid}/holdings",
            "/v1/accounts/{account_uid}/holdings/latest",
            "/v1/accounts/{account_uid}/orders",
            "/v1/assets",
            "/v1/assets/registration/operations",
            "/v1/assets/registration/operations/{operation_uid}",
            "/v1/market-data/datasets",
            "/v1/market-data/bar-configurations",
            "/v1/operations/job-runs/{job_run_uid}",
            "/v1/accounts/{account_uid}/actions/sync",
            "/v1/operations/{operation_uid}",
            "/v1/portfolio-configurations",
            "/v1/portfolio-configurations/provided-weights",
            "/v1/portfolio-configurations/{configuration_uid}/weights",
            "/v1/portfolio-rebalance-configurations",
        }
        self.assertTrue(expected_capability_roots.issubset(visible_paths))

    def test_capability_catalog_contains_domain_capabilities_without_connections(self) -> None:
        response = self.client.get("/v1/project-state/capabilities")

        self.assertEqual(response.status_code, 200)
        capability_keys = [item["key"] for item in response.json()["capabilities"]]
        self.assertEqual(
            capability_keys,
            [
                "project_state",
                "assets",
                "market_data",
                "accounts",
                "holdings",
                "execution",
                "portfolios",
                "operations",
            ],
        )
        self.assertNotIn("connections", capability_keys)

    def test_asset_registration_operation_start_returns_pollable_status(self) -> None:
        now = datetime.now(UTC)
        operation = AssetRegistrationOperationResponse(
            operation_uid="11111111-1111-4111-8111-111111111111",
            action="plan",
            status="queued",
            current_step=None,
            steps=[
                {
                    "key": "prepare_scope",
                    "label": "Prepare registration scope",
                    "status": "pending",
                }
            ],
            request=AssetRegistrationRequest(account_uid="account-uid", symbols=["AAPL"]),
            result=None,
            error=None,
            created_at=now,
            started_at=None,
            updated_at=now,
            completed_at=None,
        )
        with (
            patch(
                "alpaca_connectors.api.app.routers.assets.start_asset_registration_operation",
                return_value=operation,
            ),
            patch(
                "alpaca_connectors.api.app.routers.assets.run_asset_registration_operation"
            ) as run_operation,
        ):
            response = self.client.post(
                "/v1/assets/registration/operations",
                json={
                    "action": "plan",
                    "request": {"account_uid": "account-uid", "symbols": ["AAPL"]},
                },
            )

        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json()["operation_uid"], operation.operation_uid)
        self.assertEqual(response.json()["status"], "queued")
        self.assertEqual(response.json()["poll_after_ms"], 500)
        run_operation.assert_called_once()

    def test_asset_registration_operation_poll_is_never_cached(self) -> None:
        now = datetime.now(UTC)
        operation = AssetRegistrationOperationResponse(
            operation_uid="11111111-1111-4111-8111-111111111111",
            action="plan",
            status="running",
            current_step="prepare_scope",
            steps=[
                {
                    "key": "prepare_scope",
                    "label": "Prepare registration scope",
                    "status": "running",
                    "started_at": now,
                }
            ],
            request=AssetRegistrationRequest(account_uid="account-uid", symbols=["AAPL"]),
            result=None,
            error=None,
            created_at=now,
            started_at=now,
            updated_at=now,
            completed_at=None,
        )
        with patch(
            "alpaca_connectors.api.app.routers.assets.get_asset_registration_operation_status",
            return_value=operation,
        ) as get_status:
            response = self.client.get(
                f"/v1/assets/registration/operations/{operation.operation_uid}"
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.json()["current_step"], "prepare_scope")
        get_status.assert_called_once_with(operation.operation_uid, owner_uid=self.caller.uid)

    def test_asset_registration_requires_a_registered_account_uid(self) -> None:
        response = self.client.post(
            "/v1/assets/registration/operations",
            json={"action": "plan", "request": {"symbols": ["AAPL"]}},
        )

        self.assertEqual(response.status_code, 422)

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

    def test_bar_configuration_update_submits_job_and_returns_poll_url(self) -> None:
        configuration_uid = "11111111-1111-4111-8111-111111111111"
        job_run_uid = "33333333-3333-4333-8333-333333333333"
        accepted = BarConfigurationUpdateAcceptedResponse(
            configuration_uid=configuration_uid,
            job_uid="22222222-2222-4222-8222-222222222222",
            job_run_uid=job_run_uid,
            status="PENDING",
            status_url=f"/v1/operations/job-runs/{job_run_uid}",
        )
        with (
            patch(
                "alpaca_connectors.api.app.routers.bar_configurations.submit_configuration_update",
                return_value=accepted,
            ) as submit,
            patch("alpaca_connectors.market_data.execute_market_data_update") as execute,
        ):
            response = self.client.post(
                f"/v1/market-data/bar-configurations/{configuration_uid}/actions/update",
                json={},
            )

        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json(), accepted.model_dump(mode="json"))
        submit.assert_called_once_with(configuration_uid)
        execute.assert_not_called()

    def test_bar_configuration_update_rejects_runtime_overrides(self) -> None:
        response = self.client.post(
            "/v1/market-data/bar-configurations/"
            "11111111-1111-4111-8111-111111111111/actions/update",
            json={"force_update": False, "dataset_uid": "not-allowed"},
        )

        self.assertEqual(response.status_code, 422)

    def test_job_run_status_is_pollable_and_never_cached(self) -> None:
        job_run_uid = "33333333-3333-4333-8333-333333333333"
        status = JobRunStatusResponse(
            uid=job_run_uid,
            job_uid="22222222-2222-4222-8222-222222222222",
            job_name="Alpaca Bars Update",
            configuration_uid="11111111-1111-4111-8111-111111111111",
            status="RUNNING",
            execution_start=datetime.now(UTC),
            execution_end=None,
            commit_hash="abc123",
            runtime_image_uid="44444444-4444-4444-8444-444444444444",
            runtime_image_digest="sha256:123",
            command_args=[
                "--configuration-uid",
                "11111111-1111-4111-8111-111111111111",
            ],
            logs_url="https://logs.example/run",
            error=None,
        )
        with patch(
            "alpaca_connectors.api.app.routers.operations.get_job_run",
            return_value=status,
        ) as get_status:
            response = self.client.get(f"/v1/operations/job-runs/{job_run_uid}")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["cache-control"], "no-store")
        self.assertEqual(response.json(), status.model_dump(mode="json"))
        get_status.assert_called_once_with(job_run_uid)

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

    def test_managed_registration_passes_values_only_to_the_account_service(self) -> None:
        from alpaca_connectors.account.credentials import ResolvedAlpacaCredentials

        registration = {
            "uid": "account-uid",
            "account_uid": "account-uid",
            "unique_identifier": "123__ALPACA_PAPER",
            "account_name": "Paper",
            "is_paper": True,
            "account_is_active": True,
            "credential_source": "managed",
            "credentials_stored": True,
            "api_key_fingerprint": "fingerprint",
        }
        with (
            patch(
                "alpaca_connectors.api.app.services.accounts.register_alpaca_account",
                return_value=SimpleNamespace(account_uid="account-uid", registration=registration),
            ) as register,
            patch(
                "alpaca_connectors.api.app.services.accounts.get_account_registration",
            ) as read_back,
        ):
            response = self.client.post(
                "/v1/accounts",
                json={
                    "account_name": "Paper",
                    "environment": "paper",
                    "credentials": {
                        "source": "managed",
                        "api_key": " PKVALUE5566 ",
                        "secret_key": "SKVALUE7788",
                    },
                },
            )

        self.assertEqual(response.status_code, 201)
        # The answer is what the registration wrote; it is not read back.
        read_back.assert_not_called()
        credentials = register.call_args.kwargs["credentials"]
        self.assertIsInstance(credentials, ResolvedAlpacaCredentials)
        self.assertEqual(credentials.api_key, "PKVALUE5566")
        self.assertEqual(register.call_args.kwargs["actor_user_uid"], self.caller.uid)
        self.assertEqual(response.json()["credential_source"], "managed")
        self.assertTrue(response.json()["credentials_stored"])
        self.assertNotIn("PKVALUE5566", response.text)
        self.assertNotIn("SKVALUE7788", response.text)
        self.assertNotIn("fingerprint", response.text)
        self.assertNotIn("api_key", response.json())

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

    def test_the_secret_reference_picker_route_is_gone(self) -> None:
        # Keys are stored encrypted on the account (ADR 0017); nothing lists Secrets any more,
        # so the path only reaches the account lookup, which does not know it.
        with patch(
            "alpaca_connectors.api.app.routers.accounts.get_account", return_value=None
        ) as get_account:
            response = self.client.get("/v1/accounts/secret-references")

        self.assertEqual(response.status_code, 404)
        get_account.assert_called_once_with("secret-references")
        self.assertNotIn(
            "/v1/accounts/secret-references",
            [route.path for route in app.routes if isinstance(route, APIRoute)],
        )

    def test_account_response_drops_internal_payload_fingerprint_and_keys(self) -> None:
        response = AccountResponse.model_validate(
            {
                "uid": "account-uid",
                "account_uid": "account-uid",
                "unique_identifier": "123__ALPACA_PAPER",
                "account_name": "Paper",
                "is_paper": True,
                "account_is_active": True,
                "credential_source": "imported",
                "credentials_stored": True,
                "api_key": "mt1.test.envelope",
                "secret_key": "PLAINTEXT-MUST-NOT-PASS",
                "api_key_secret_name": "LEGACY_NAME",
                "api_key_fingerprint": "fingerprint",
                "raw_account_payload": {"account_number": "123"},
            }
        ).model_dump(mode="json")

        self.assertNotIn("raw_account_payload", response)
        self.assertNotIn("api_key_fingerprint", response)
        self.assertNotIn("api_key", response)
        self.assertNotIn("secret_key", response)
        self.assertNotIn("api_key_secret_name", response)
        self.assertEqual(response["credential_source"], "imported")
        self.assertTrue(response["credentials_stored"])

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

    def test_collection_pagination_requires_aligned_offset(self) -> None:
        response = self.client.get("/v1/assets?limit=25&offset=1")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["detail"]["code"], "invalid_request")

    def test_collection_ordering_rejects_unknown_field(self) -> None:
        response = self.client.get("/v1/assets?ordering=not_a_field")
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["detail"]["code"], "invalid_request")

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

    def test_holdings_bulk_action_rejects_registry_relaxation_option(self) -> None:
        response = self.client.post(
            "/v1/accounts/actions/capture-holdings",
            json={
                "selection": {"mode": "explicit", "uids": ["account-uid"]},
                "options": {"register_missing_assets": "false"},
            },
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["detail"]["code"], "invalid_request")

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

    def test_direct_holdings_capture_rejects_legacy_registry_relaxation(self) -> None:
        response = self.client.post(
            "/v1/accounts/account-uid/holdings/actions/capture",
            json={"register_missing_assets": False},
        )

        self.assertEqual(response.status_code, 422)

    def test_holdings_list_can_scope_to_the_latest_account_snapshot(self) -> None:
        collection = {
            "items": [],
            "pageInfo": {
                "pageIndex": 0,
                "pageSize": 25,
                "totalItems": 0,
                "hasNextPage": False,
                "hasPreviousPage": False,
            },
        }
        with patch(
            "alpaca_connectors.api.app.routers.holdings.list_holdings",
            return_value=collection,
        ) as list_holdings:
            response = self.client.get("/v1/accounts/account-uid/holdings/latest?limit=25&offset=0")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(list_holdings.call_args.kwargs["latest_only"])
        self.assertEqual(list_holdings.call_args.args[0], "account-uid")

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

    def test_unhandled_api_errors_use_sanitized_fallback(self) -> None:
        private_message = "provider exception containing private context"
        safe_client = TestClient(app, headers=self.caller.headers, raise_server_exceptions=False)
        with patch(
            "alpaca_connectors.api.app.routers.accounts.get_account",
            side_effect=RuntimeError(private_message),
        ):
            response = safe_client.get("/v1/accounts/account-uid")

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["detail"]["code"], "dependency_unavailable")
        self.assertNotIn(private_message, response.text)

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

    def test_discovery_uses_installed_command_center_contract_shape(self) -> None:
        response = self.client.get("/v1/portfolio-configurations/discovery")
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["contract"], "command-center.resource_discovery@v1")
        self.assertEqual(payload["resource"]["identity"], {"fields": ["uid"]})
        self.assertIn("controls", payload["list"])
        self.assertIn("columns", payload["list"])
        self.assertIsInstance(payload["bulk_actions"], list)
        self.assertEqual(
            response.headers["cache-control"],
            "private, max-age=0, must-revalidate",
        )
        self.assertIn("authorization", response.headers["vary"].lower())
        self.assertTrue(response.headers["etag"].startswith('"'))
        ResourceDiscovery.model_validate(payload)

    def test_every_discovery_payload_obeys_manifest_column_and_action_constraints(self) -> None:
        for path in _discovery_paths():
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                payload = response.json()
                controls = payload["list"]["controls"]
                filter_keys = {item["key"] for item in controls["filters"]}
                for item in controls["filters"]:
                    self.assertIn(item["type"], {"text", "boolean", "select"})
                    if item["type"] == "select":
                        self.assertTrue(item.get("options"))
                ordering_keys = set(controls["ordering"])
                for column in payload["list"]["columns"]:
                    self.assertRegex(column["id"], re.compile(r"^[a-z][a-z0-9-]*$"))
                    self.assertIn("value_path", column)
                    self.assertIn("data_type", column)
                    if "sortable_key" in column:
                        self.assertIn(column["sortable_key"], ordering_keys)
                    if "filter_key" in column:
                        self.assertIn(column["filter_key"], filter_keys)
                # Command Center sends execute and preflight requests to these exact paths
                # with the action method; they are not resolved against the discovery path.
                unrouted_endpoints = [
                    f"{action['method']} {endpoint}"
                    for action in payload["bulk_actions"]
                    for endpoint in (action["endpoint"], action.get("preflight_endpoint"))
                    if endpoint is not None
                    and not _matches_registered_route(action["method"], endpoint)
                ]
                self.assertEqual(unrouted_endpoints, [])

    def test_bar_configuration_discovery_names_every_asset_source(self) -> None:
        response = self.client.get("/v1/market-data/bar-configurations/discovery")

        self.assertEqual(response.status_code, 200)
        filters = response.json()["list"]["controls"]["filters"]
        asset_source = next(item for item in filters if item["key"] == "asset_source")
        self.assertEqual(
            sorted(option["value"] for option in asset_source["options"]),
            ["account_holdings", "assets", "portfolios"],
        )

    def test_portfolio_discovery_names_portfolios(self) -> None:
        resource = self.client.get("/v1/portfolio-configurations/discovery").json()["resource"]

        self.assertEqual(
            (resource["id"], resource["label"]), ("alpaca-portfolio-configurations", "Portfolios")
        )

    def test_discovery_columns_name_what_each_resource_belongs_to(self) -> None:
        # ADR 0028: the site renders these columns by their ids; discovery is the column contract.
        expected = {
            "/v1/accounts/discovery": {"credentials-stored"},
            "/v1/portfolio-configurations/discovery": {"account-uid", "signal-definition-uid"},
            "/v1/market-data/bar-configurations/discovery": {
                "account-uid",
                "portfolio-configuration-uid",
            },
            "/v1/signal-definitions/discovery": {"account-uid"},
        }
        for path, column_ids in expected.items():
            with self.subTest(path=path):
                columns = self.client.get(path).json()["list"]["columns"]
                self.assertLessEqual(column_ids, {column["id"] for column in columns})
        bars = self.client.get("/v1/market-data/bar-configurations/discovery").json()
        filters = {item["key"]: item["type"] for item in bars["list"]["controls"]["filters"]}
        self.assertEqual(filters["portfolio_owned"], "boolean")

    def test_bar_configurations_filter_and_show_the_scheduled_flag(self) -> None:
        discovery = self.client.get("/v1/market-data/bar-configurations/discovery").json()
        filters = discovery["list"]["controls"]["filters"]
        self.assertIn("scheduled", [item["key"] for item in filters])
        self.assertIn("scheduled", [column["id"] for column in discovery["list"]["columns"]])

        from ms_markets_connectors.fastapi.resources import collection_response

        empty = collection_response(items=[], total=0, limit=25, offset=0)
        with patch(
            "alpaca_connectors.api.app.routers.bar_configurations.list_configurations",
            return_value=empty,
        ) as listed:
            response = self.client.get("/v1/market-data/bar-configurations?scheduled=false")

        self.assertEqual(response.status_code, 200)
        self.assertIs(listed.call_args.kwargs["scheduled"], False)

    def test_asset_name_discovery_column_has_generic_renderer_metadata(self) -> None:
        response = self.client.get("/v1/assets/discovery")

        self.assertEqual(response.status_code, 200)
        name_column = next(
            column for column in response.json()["list"]["columns"] if column["id"] == "name"
        )
        self.assertEqual(name_column["value_path"], "name")
        self.assertEqual(name_column["data_type"], "text")
        asset_type_column = next(
            column for column in response.json()["list"]["columns"] if column["id"] == "asset-type"
        )
        self.assertEqual(asset_type_column["value_path"], "asset_type")
        self.assertEqual(asset_type_column["data_type"], "text")


def test_a_refused_request_shape_logs_the_field_and_limit_but_not_the_value(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A dependency's 422 names the field and limit in the log (issue #40), never the value."""
    import json
    import logging

    import requests

    from alpaca_connectors.api.app.errors import api_http_error, upstream_failure
    from mainsequence.client.exceptions import ApiError, raise_for_response

    response = requests.Response()
    response.status_code = 422
    response.url = "https://metatables.example.test/meta-tables/execute-operation/"
    response.request = requests.Request("POST", response.url).prepare()
    response._content = json.dumps(
        {
            "detail": [
                {
                    "type": "less_than_equal",
                    "loc": ["body", "limits", "max_rows"],
                    "msg": "Input should be less than or equal to 10000",
                    "input": 123456,
                    "ctx": {"le": 10000},
                }
            ]
        }
    ).encode()
    with pytest.raises(ApiError) as refused:
        raise_for_response(response)

    refusal = "body.limits.max_rows: Input should be less than or equal to 10000 (less_than_equal)"
    found = upstream_failure(refused.value)
    assert found["upstream_refusal"] == refusal
    assert "123456" not in str(found)

    with caplog.at_level(logging.ERROR, logger="alpaca_connectors.api.app.errors"):
        api_http_error(refused.value)
    message = caplog.records[-1].getMessage()
    assert message == (
        "Unhandled API dependency failure: POST /meta-tables/execute-operation/ "
        f"answered 422 (ApiError): {refusal}"
    )
