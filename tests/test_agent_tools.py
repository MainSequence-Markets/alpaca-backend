from __future__ import annotations

import unittest
from unittest import mock

from alpaca_connectors.agent_tools import (
    PROJECT_AGENT_TOOLS,
    query_assets,
)


def contains_reference(value: object) -> bool:
    if isinstance(value, dict):
        return "$ref" in value or any(contains_reference(item) for item in value.values())
    if isinstance(value, list):
        return any(contains_reference(item) for item in value)
    return False


class ProjectAgentToolTests(unittest.TestCase):
    def test_every_tool_has_a_self_contained_strict_schema(self) -> None:
        for tool in PROJECT_AGENT_TOOLS:
            with self.subTest(tool=tool.name):
                self.assertTrue(tool.label)
                self.assertTrue(tool.description)
                self.assertIsInstance(tool.parameters, dict)
                self.assertFalse(contains_reference(tool.parameters))
                if "oneOf" in tool.parameters:
                    cases = tool.parameters["oneOf"]
                    self.assertGreaterEqual(len(cases), 2)
                    for case in cases:
                        self.assertIs(case["additionalProperties"], False)
                        self.assertIn("operation", case["required"])
                        self.assertIn("const", case["properties"]["operation"])
                else:
                    self.assertIs(tool.parameters["additionalProperties"], False)

    def test_bar_configuration_tools_carry_the_scheduled_flag(self) -> None:
        tools = {tool.name: tool for tool in PROJECT_AGENT_TOOLS}

        def case(tool_name: str, operation: str) -> dict:
            return next(
                item
                for item in tools[tool_name].parameters["oneOf"]
                if item["properties"]["operation"]["const"] == operation
            )

        listing = case("alpaca_query_bar_configurations", "list")
        self.assertEqual(listing["properties"]["scheduled"], {"type": "boolean"})
        for operation in ("create", "update"):
            with self.subTest(operation=operation):
                request = case("alpaca_manage_bar_configuration", operation)["properties"][
                    "request"
                ]
                self.assertIn("scheduled", request["properties"])

    def test_read_tools_are_parallel_and_mutations_are_sequential(self) -> None:
        for tool in PROJECT_AGENT_TOOLS:
            with self.subTest(tool=tool.name):
                expected = (
                    "parallel"
                    if tool.name.startswith(("alpaca_query_", "alpaca_get_"))
                    or tool.name == "alpaca_project_state"
                    else "sequential"
                )
                self.assertEqual(tool.execution_mode, expected)

    def test_account_tool_does_not_accept_secret_values_or_environment(self) -> None:
        account_tool = next(
            tool for tool in PROJECT_AGENT_TOOLS if tool.name == "alpaca_manage_account"
        )
        serialized = str(account_tool.parameters).lower()
        self.assertNotIn("organization_environment_uid", serialized)
        self.assertNotIn("api_key_value", serialized)
        self.assertNotIn("secret_key_value", serialized)
        self.assertIn("api_key_secret_name", serialized)
        self.assertIn("secret_key_secret_name", serialized)

        def property_names(schema: object) -> set[str]:
            if isinstance(schema, dict):
                names = set(schema.get("properties", {})) if "properties" in schema else set()
                for value in schema.values():
                    names |= property_names(value)
                return names
            if isinstance(schema, list):
                return set().union(*(property_names(item) for item in schema))
            return set()

        # Agent sessions persist tool inputs, so the managed credential shape is HTTP-only.
        names = property_names(account_tool.parameters)
        self.assertNotIn("api_key", names)
        self.assertNotIn("secret_key", names)
        self.assertNotIn("credentials", names)

    def test_delete_cases_require_exact_confirmation_argument(self) -> None:
        for tool in PROJECT_AGENT_TOOLS:
            cases = tool.parameters.get("oneOf", [])
            delete_cases = [
                case
                for case in cases
                if case["properties"]["operation"]["const"].startswith("delete")
            ]
            for case in delete_cases:
                with self.subTest(tool=tool.name, operation=case["properties"]["operation"]):
                    self.assertIn("confirmation", case["required"])
                    self.assertEqual(
                        case["properties"]["confirmation"]["description"],
                        "Exact destructive confirmation text: DELETE <uid>.",
                    )

    def test_asset_list_defaults_to_an_ordering_the_asset_list_accepts(self) -> None:
        with mock.patch(
            "alpaca_connectors.api.app.services.assets.list_asset_resources"
        ) as list_asset_resources:
            query_assets({"operation": "list"})

        self.assertEqual(list_asset_resources.call_args.kwargs["ordering"], "ticker")

    def test_asset_list_schema_names_the_accepted_orderings(self) -> None:
        tool = next(tool for tool in PROJECT_AGENT_TOOLS if tool.name == "alpaca_query_assets")
        list_case = next(
            case
            for case in tool.parameters["oneOf"]
            if case["properties"]["operation"]["const"] == "list"
        )

        self.assertEqual(
            list_case["properties"]["ordering"]["enum"],
            ["ticker", "-ticker", "alpaca_asset_id", "-alpaca_asset_id"],
        )


if __name__ == "__main__":
    unittest.main()
