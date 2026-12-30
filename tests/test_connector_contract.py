"""Compare the release surface to the pre-extraction snapshot."""

from fastapi.testclient import TestClient
from ms_markets_connectors.client import ConnectorClient
from ms_markets_connectors.testing import assert_surface

from alpaca_connectors.agent_tools import PROJECT_AGENT_TOOL_NAMES
from alpaca_connectors.api.app.main import app
from alpaca_connectors.cli.main import build_parser


def test_published_surface():
    assert_surface("alpaca", app, build_parser(), PROJECT_AGENT_TOOL_NAMES)


def test_client_can_discover_capabilities(local_caller):
    catalog = ConnectorClient(TestClient(app, headers=local_caller.headers)).capabilities()
    actions = catalog.accounts
    assert actions.registration and actions.rotate and actions.remove_keys and actions.delete
    assert actions.bulk_capture and actions.bulk_remove_keys
    assert actions.key_requests
    assert not actions.recover


def test_configuration_and_openapi_report_package_version():
    import tomllib
    from pathlib import Path

    version = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())["project"][
        "version"
    ]
    schema = app.openapi()
    assert schema["info"]["version"] == version
    assert (
        schema["components"]["schemas"]["ProjectConfigurationResponse"]["properties"][
            "api_version"
        ]["default"]
        == version
    )
