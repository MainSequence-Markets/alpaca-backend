from __future__ import annotations

import unittest

from alpaca_connectors.agent_tools import (
    PROJECT_AGENT_TOOLS,
)


def contains_reference(value: object) -> bool:
    if isinstance(value, dict):
        return "$ref" in value or any(contains_reference(item) for item in value.values())
    if isinstance(value, list):
        return any(contains_reference(item) for item in value)
    return False


class ProjectAgentToolTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
