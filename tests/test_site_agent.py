"""The provider Agent card and platform representation match the deployed lookup."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from alpaca_connectors.api.app import site_agent
from alpaca_connectors.api.app.site_agent import SiteAgent, resolve_site_agent
from mainsequence.client.agent_runtime_models import Agent

REPO_ROOT = Path(__file__).resolve().parents[1]
ENVIRONMENT_UID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
BRANCH_UID = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
AGENT_UID = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
RELEASE_UID = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"


@pytest.fixture
def platform(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The SDK context and the Agent listing the lookup reads; nothing reaches a backend."""

    state = SimpleNamespace(
        agents=[],
        filters=[],
        operations=[],
        environment=ENVIRONMENT_UID,
        branch=BRANCH_UID,
        error=None,
    )

    def environment(operation: str) -> str:
        state.operations.append(operation)
        if isinstance(state.environment, Exception):
            raise state.environment
        return state.environment

    def branch(operation: str) -> str:
        state.operations.append(operation)
        return state.branch

    def agents(cls, **filters: object) -> list[SimpleNamespace]:
        state.filters.append(filters)
        if state.error is not None:
            raise state.error
        return list(state.agents)

    monkeypatch.setattr(
        "mainsequence.code_repository_context.resolve_organization_environment_uid", environment
    )
    monkeypatch.setattr(
        "mainsequence.code_repository_context.resolve_code_repository_branch_uid", branch
    )
    monkeypatch.setattr(Agent, "filter", classmethod(agents))
    return state


def test_the_lookup_searches_for_the_name_the_agent_is_deployed_under() -> None:
    card = json.loads((REPO_ROOT / ".agents" / "agent_card.json").read_text(encoding="utf-8"))

    assert site_agent.CARD_PATH == REPO_ROOT / ".agents" / "agent_card.json"
    assert site_agent.agent_card_name() == card["name"] == "Alpaca Agent"


def test_a_platform_agent_read_without_the_retired_runtime_update_is_returned(
    platform: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The platform no longer returns runtime_update; Main Sequence 9.0.30 and earlier required it.
    card = json.loads((REPO_ROOT / ".agents" / "agent_card.json").read_text(encoding="utf-8"))
    read = {
        "uid": AGENT_UID,
        "name": card["name"],
        "description": card["description"],
        "agent_card": card,
        "llm_thinking": "low",
        "repository_branch": "main",
        "organization_environment_uid": ENVIRONMENT_UID,
        "organization_environment_name": "Production",
        "code_repository_branch_uid": BRANCH_UID,
        "runtime_release_uid": RELEASE_UID,
        "orm_class": "Agent",
    }
    monkeypatch.setattr(
        Agent, "filter", classmethod(lambda cls, **filters: [cls.model_validate(read)])
    )

    assert resolve_site_agent() == SiteAgent(
        agent_uid=AGENT_UID, organization_environment_uid=ENVIRONMENT_UID
    )
