from __future__ import annotations

import socket
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from requests import ConnectionError as RequestsConnectionError

from alpaca_connectors.api.app.schemas import (
    AssetRegistrationRequest,
)
from alpaca_connectors.api.app.services.assets import (
    build_asset_registration_discovery,
    run_asset_registration_operation,
)
from alpaca_connectors.operations.asset_registration import (
    fail_asset_registration_operation,
    registration_steps,
)


class AssetRegistrationOperationTests(unittest.TestCase):
    def test_plan_and_execute_steps_match_real_orchestration_boundaries(self) -> None:
        self.assertEqual(
            [step["key"] for step in registration_steps("plan")],
            [
                "prepare_scope",
                "resolve_account",
                "load_alpaca_assets",
                "resolve_alpaca_identities",
                "enrich_openfigi_details",
                "check_existing_assets",
                "finalize_plan",
            ],
        )
        self.assertEqual(
            [step["key"] for step in registration_steps("execute")],
            [
                "prepare_scope",
                "resolve_account",
                "load_alpaca_assets",
                "resolve_alpaca_identities",
                "enrich_openfigi_details",
                "check_existing_assets",
                "register_assets",
                "finalize_result",
            ],
        )

    def test_registration_plan_emits_ordered_step_transitions(self) -> None:
        request = AssetRegistrationRequest(account_uid="account-uid", symbols=["AAPL"])
        plan = SimpleNamespace(
            matches_by_symbol={"AAPL": SimpleNamespace(symbol="AAPL")},
            openfigi_unmatched_symbols=[],
            missing_symbols_from_alpaca=[],
            warnings_by_symbol={},
            summary=lambda: {"requested": 1},
        )
        resolution = SimpleNamespace(
            existing_assets_by_symbol={},
            missing_assets=[SimpleNamespace(symbol="AAPL")],
            summary=lambda: {"missing": 1},
        )
        events: list[tuple[str, str, str | None]] = []

        def build_plan(**kwargs):
            self.assertEqual(kwargs["account_uid"], "account-uid")
            progress = kwargs["progress"]
            progress("resolve_account", "running", "Resolving account.")
            progress("resolve_account", "succeeded", "Resolved account.")
            progress("load_alpaca_assets", "running", "Loading Alpaca catalog.")
            progress("load_alpaca_assets", "succeeded", "Loaded Alpaca catalog.")
            progress("resolve_alpaca_identities", "running", "Resolving Alpaca IDs.")
            progress("resolve_alpaca_identities", "succeeded", "Resolved Alpaca IDs.")
            progress("enrich_openfigi_details", "running", "Enriching OpenFIGI.")
            progress("enrich_openfigi_details", "succeeded", "Enriched OpenFIGI.")
            return plan

        with (
            patch(
                "alpaca_connectors.api.app.services.assets.build_alpaca_us_equity_registration_plan",
                side_effect=build_plan,
            ),
            patch(
                "alpaca_connectors.api.app.services.assets.resolve_alpaca_us_equity_registration_plan",
                return_value=resolution,
            ),
        ):
            result = build_asset_registration_discovery(
                request,
                progress=lambda key, status, message: events.append((key, status, message)),
            )

        self.assertTrue(result.can_register)
        self.assertEqual(
            [(key, status) for key, status, _ in events],
            [
                ("prepare_scope", "running"),
                ("prepare_scope", "succeeded"),
                ("resolve_account", "running"),
                ("resolve_account", "succeeded"),
                ("load_alpaca_assets", "running"),
                ("load_alpaca_assets", "succeeded"),
                ("resolve_alpaca_identities", "running"),
                ("resolve_alpaca_identities", "succeeded"),
                ("enrich_openfigi_details", "running"),
                ("enrich_openfigi_details", "succeeded"),
                ("check_existing_assets", "running"),
                ("check_existing_assets", "succeeded"),
                ("finalize_plan", "running"),
                ("finalize_plan", "succeeded"),
            ],
        )

    def test_failed_worker_reports_credential_dns_failure_before_openfigi(self) -> None:
        request = AssetRegistrationRequest(account_uid="account-uid", symbols=["AAPL"])

        def fail_loading_catalog(_request, **kwargs):
            kwargs["progress"]("resolve_account", "running", "Resolving account credentials.")
            dns_error = socket.gaierror("name resolution failed")
            connection_error = RequestsConnectionError("backend unavailable")
            connection_error.__cause__ = dns_error
            credential_error = RuntimeError(
                "Could not retrieve Main Sequence Secret 'ALPACA_PAPER_API_KEY'."
            )
            credential_error.__cause__ = connection_error
            raise credential_error

        with (
            patch(
                "alpaca_connectors.api.app.services.assets.build_asset_registration_discovery",
                side_effect=fail_loading_catalog,
            ),
            patch("alpaca_connectors.api.app.services.assets.get_asset_registration_operation"),
            patch(
                "alpaca_connectors.api.app.services.assets.set_asset_registration_step"
            ) as set_step,
            patch(
                "alpaca_connectors.api.app.services.assets.fail_asset_registration_operation"
            ) as fail_operation,
        ):
            run_asset_registration_operation(
                "11111111-1111-4111-8111-111111111111",
                action="plan",
                request=request,
            )

        # The failure is written on the row the last progress write answered.
        fail_operation.assert_called_once_with(
            set_step.return_value,
            step_key="resolve_account",
            error={
                "code": "credential_service_dns_failure",
                "message": (
                    "DNS could not resolve the configured Main Sequence backend while "
                    "reading the key Secret that opens the selected account's stored "
                    "credentials. OpenFIGI was not called."
                ),
                "retryable": True,
            },
        )

    def test_failed_step_marks_future_steps_skipped(self) -> None:
        operation = SimpleNamespace(
            uid="11111111-1111-4111-8111-111111111111", steps=registration_steps("execute")
        )
        with (
            patch(
                "alpaca_connectors.operations.asset_registration.AssetRegistrationOperation.update",
                return_value=operation,
            ) as update_operation,
        ):
            fail_asset_registration_operation(
                operation,
                step_key="resolve_alpaca_identities",
                error={
                    "code": "provider_failure",
                    "message": "Provider failed.",
                    "retryable": True,
                },
            )

        steps = update_operation.call_args.args[1]["steps"]

        self.assertEqual(steps[3]["status"], "failed")
        self.assertEqual(steps[3]["message"], "Provider failed.")
        self.assertEqual(steps[4]["status"], "skipped")
        self.assertEqual(steps[5]["status"], "skipped")
        self.assertEqual(steps[6]["status"], "skipped")
        self.assertEqual(steps[7]["status"], "skipped")

    def test_a_run_reads_its_operation_once_and_writes_from_each_answer(self) -> None:
        """Issue #46: one read, then every progress write starts from the previous answer."""
        request = AssetRegistrationRequest(account_uid="account-uid", symbols=["AAPL"])
        first = SimpleNamespace(name="read")
        answers: list[SimpleNamespace] = []

        def set_step(operation, *, step_key, status, message=None):
            answers.append(SimpleNamespace(name=f"{step_key}:{status}", previous=operation))
            return answers[-1]

        def discovery(_request, **kwargs):
            kwargs["progress"]("prepare_scope", "running", None)
            kwargs["progress"]("prepare_scope", "succeeded", None)
            kwargs["progress"]("finalize_plan", "running", None)
            return SimpleNamespace(model_dump=lambda **_: {"can_register": True})

        with (
            patch(
                "alpaca_connectors.api.app.services.assets.get_asset_registration_operation",
                return_value=first,
            ) as read,
            patch(
                "alpaca_connectors.api.app.services.assets.set_asset_registration_step",
                side_effect=set_step,
            ),
            patch(
                "alpaca_connectors.api.app.services.assets.build_asset_registration_discovery",
                side_effect=discovery,
            ),
            patch(
                "alpaca_connectors.api.app.services.assets.complete_asset_registration_operation"
            ) as complete,
        ):
            run_asset_registration_operation(
                "11111111-1111-4111-8111-111111111111", action="plan", request=request
            )

        read.assert_called_once_with("11111111-1111-4111-8111-111111111111")
        self.assertEqual([answer.previous for answer in answers], [first, answers[0], answers[1]])
        complete.assert_called_once_with(answers[-1], result={"can_register": True})


if __name__ == "__main__":
    unittest.main()
