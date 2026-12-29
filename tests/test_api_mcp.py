"""The MCP server exposes only reviewed business skills and protects credential inputs."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from alpaca_connectors.agent_tools import PROJECT_AGENT_TOOLS

MCP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
SUBMITTED_SECRET = "SECRET-LOOKING-VALUE-9911"
SKILLS_ROOT = Path(__file__).resolve().parents[1] / ".tau/skills"
SKILL_NAMES = {
    "alpaca-account-workflow",
    "alpaca-asset-registration",
    "alpaca-portfolios",
    "alpaca-stock-bars",
}


@pytest.fixture
def mcp_client() -> Iterator[TestClient]:
    """The application with its lifespan running, which starts the MCP session manager.

    Hosted callers make the process look like a deployment, so the lifespan's Markets API start is
    replaced too: no test reaches the platform.
    """
    from alpaca_connectors.api.app.main import create_app

    with (
        patch("alpaca_connectors.dependencies.prewarm_dependencies"),
        patch("alpaca_connectors.runtime.start_markets_engine"),
    ):
        with TestClient(create_app()) as client:
            yield client


def rpc(client: TestClient, method: str, params: dict, headers: dict[str, str]):
    return client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
        headers={**MCP_HEADERS, **headers},
    )


def call_tool(client: TestClient, name: str, arguments: dict, headers: dict[str, str]):
    response = rpc(client, "tools/call", {"name": name, "arguments": arguments}, headers)
    assert response.status_code == 200
    result = response.json()["result"]
    return result, json.loads(result["content"][0]["text"])


def test_mcp_publishes_only_four_business_skills_with_exact_source_bytes(
    local_caller, mcp_client
) -> None:
    response = rpc(mcp_client, "skills/list", {}, local_caller.headers)
    assert response.status_code == 200
    skills = response.json()["result"]["skills"]
    assert {skill["frontmatter"]["name"] for skill in skills} == SKILL_NAMES
    assert len(skills) == 4
    resources = rpc(mcp_client, "resources/list", {}, local_caller.headers).json()["result"]
    assert {resource["uri"] for resource in resources["resources"]} == {
        f"skill://{name}/SKILL.md" for name in SKILL_NAMES
    }

    for skill in skills:
        name = skill["frontmatter"]["name"]
        uri = f"skill://{name}/SKILL.md"
        payload = (SKILLS_ROOT / name / "SKILL.md").read_bytes()
        assert skill["uri"] == uri
        assert skill["resources"] == [
            {
                "uri": uri,
                "digest": "sha256:" + hashlib.sha256(payload).hexdigest(),
                "size": len(payload),
            }
        ]
        manifest = rpc(mcp_client, "skills/get", {"uri": uri}, local_caller.headers)
        assert manifest.json()["result"]["skill"] == skill
        content = rpc(mcp_client, "resources/read", {"uri": uri}, local_caller.headers)
        assert content.json()["result"]["contents"][0]["text"].encode("utf-8") == payload


@pytest.mark.parametrize(
    "uri",
    [
        "skill://mainsequence/maintenance/code_repository_maintenance/SKILL.md",
        "skill://mainsequence_platform/agents/code_repository_to_agent/SKILL.md",
        "skill://ms_tau_sdk/tau_project_customization/SKILL.md",
        "skill://metatables/metatables-meta-tables/SKILL.md",
        "skill://alpaca-account-workflow/../../../.agents/skills/mainsequence/PINNED_FROM.txt",
        "skill://alpaca-account-workflow/../../SYSTEM.md",
    ],
)
@pytest.mark.parametrize("method", ["skills/get", "resources/read"])
def test_mcp_does_not_serve_private_skill_files(local_caller, mcp_client, method, uri) -> None:
    response = rpc(mcp_client, method, {"uri": uri}, local_caller.headers)
    assert response.status_code == 200
    assert "error" in response.json()
    assert "result" not in response.json()


def test_published_skills_resolve_independently_of_the_working_directory(
    local_caller, monkeypatch, tmp_path
) -> None:
    from alpaca_connectors.api.app.main import create_app

    monkeypatch.chdir(tmp_path)
    with patch("alpaca_connectors.runtime.start_markets_engine"):
        with TestClient(create_app()) as client:
            result = rpc(client, "skills/list", {}, local_caller.headers).json()["result"]
    assert {skill["frontmatter"]["name"] for skill in result["skills"]} == SKILL_NAMES


def test_mcp_tool_errors_never_echo_the_arguments(local_caller, mcp_client) -> None:
    schema_error, schema_body = call_tool(
        mcp_client,
        "alpaca_account_key_request",
        {"operation": "start_registration", "environment": SUBMITTED_SECRET},
        local_caller.headers,
    )
    handler_error, handler_body = call_tool(
        mcp_client,
        "alpaca_manage_account",
        {
            "operation": "create",
            "request": {
                "environment": "paper",
                "api_key_secret_name": SUBMITTED_SECRET,
                "secret_key_secret_name": "",
            },
        },
        local_caller.headers,
    )

    assert schema_error["isError"] is True
    assert schema_body["code"] == "invalid_request"
    assert handler_error["isError"] is True
    for result in (schema_error, handler_error):
        assert SUBMITTED_SECRET not in json.dumps(result)


def test_no_mcp_tool_accepts_alpaca_key_values() -> None:
    def property_names(schema: object) -> set[str]:
        if isinstance(schema, dict):
            names = set(schema.get("properties", {})) if "properties" in schema else set()
            return names.union(*(property_names(value) for value in schema.values()))
        if isinstance(schema, list):
            return set().union(*(property_names(item) for item in schema))
        return set()

    names = set().union(*(property_names(tool.parameters) for tool in PROJECT_AGENT_TOOLS))
    assert not {"api_key", "secret_key", "credentials"} & names
