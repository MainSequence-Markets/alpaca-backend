"""Project State API routes."""

from __future__ import annotations

from fastapi import APIRouter
from ms_markets_connectors.contracts.explorer import AccountCapabilities, ExplorerCatalog
from ms_markets_connectors.contracts.resources import HealthResponse

from ..capabilities import capability_features, capability_summaries
from ..identity import acting_user_uid
from ..schemas import ProjectConfigurationResponse
from ..services import get_project_configuration

router = APIRouter(tags=["Project State"])


@router.get(
    "/health",
    response_model=HealthResponse,
    summary="API health",
    description="Return a minimal health payload for the Alpaca Connectors API.",
)
def health() -> HealthResponse:
    return HealthResponse(status="ok")


@router.get(
    "/v1/project-state/capabilities",
    response_model=ExplorerCatalog,
    summary="Implemented capabilities",
    description="Return the repository capabilities and their currently available surfaces.",
)
def capabilities() -> ExplorerCatalog:
    return ExplorerCatalog(
        capabilities=capability_summaries(),
        features=capability_features(),
        accounts=AccountCapabilities.managed(key_requests=True, bulk=True),
    )


@router.get(
    "/v1/project-state/configuration",
    response_model=ProjectConfigurationResponse,
    summary="Runtime application configuration",
    description="Return live account, Agent, and migrated dataset catalog state.",
)
def configuration() -> ProjectConfigurationResponse:
    return get_project_configuration(request_user_uid=acting_user_uid())
