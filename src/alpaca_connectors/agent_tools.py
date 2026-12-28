"""Structured project tools the Alpaca Agent uses through the API's MCP server.

`alpaca_connectors.api.app.mcp_server` serves this catalog at the API's `/mcp` endpoint (ADR 0015), so
every call runs inside the API's verified request identity. The handlers deliberately reuse the
same application-service layer as the REST routes and contain no second copy of the connector's
business logic.
"""

from __future__ import annotations

import copy
import datetime as dt
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel

from alpaca_connectors.api.app.schemas import (
    AccountSecretNameRegistrationRequest,
    AccountSecretNameUpdateRequest,
    AssetRegistrationRequest,
    BarConfigurationCreateRequest,
    BarConfigurationResolveRequest,
    BarConfigurationUpdateRequest,
    PortfolioConfigurationUpdateRequest,
    PortfolioRebalanceConfigurationCreateRequest,
    PortfolioRebalanceConfigurationUpdateRequest,
)

ToolHandler = Callable[[Mapping[str, Any]], Any]
ExecutionMode = Literal["parallel", "sequential"]


@dataclass(frozen=True, slots=True)
class ProjectAgentTool:
    """One Tau-visible tool backed by a synchronous project service."""

    name: str
    label: str
    description: str
    parameters: dict[str, Any]
    execution_mode: ExecutionMode
    handler: ToolHandler


def _inline_model_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Return a self-contained JSON schema suitable for nesting in a tool case."""

    schema = model.model_json_schema()
    definitions = schema.pop("$defs", {})

    def resolve(value: Any) -> Any:
        if isinstance(value, list):
            return [resolve(item) for item in value]
        if not isinstance(value, dict):
            return value
        reference = value.get("$ref")
        if isinstance(reference, str) and reference.startswith("#/$defs/"):
            key = reference.removeprefix("#/$defs/")
            if key not in definitions:
                raise ValueError(f"Unresolved Pydantic schema reference: {reference}")
            replacement = resolve(copy.deepcopy(definitions[key]))
            siblings = {key: item for key, item in value.items() if key != "$ref"}
            if siblings:
                replacement = {**replacement, **resolve(siblings)}
            return replacement
        return {key: resolve(item) for key, item in value.items()}

    return resolve(schema)


def _operation_case(
    operation: str,
    *,
    properties: Mapping[str, Mapping[str, Any]] | None = None,
    required: tuple[str, ...] = (),
) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "operation": {"type": "string", "const": operation},
            **dict(properties or {}),
        },
        "required": ["operation", *required],
        "additionalProperties": False,
    }


def _operations(*cases: dict[str, Any]) -> dict[str, Any]:
    # MCP requires an object input schema at the root, even for discriminated operations.
    return {"type": "object", "oneOf": list(cases)}


def _string(description: str) -> dict[str, Any]:
    return {"type": "string", "minLength": 1, "description": description}


def _uid(label: str) -> dict[str, Any]:
    return _string(f"Public UID of the {label} in the current Organization Environment.")


def _confirmation() -> dict[str, Any]:
    return _string("Exact destructive confirmation text: DELETE <uid>.")


def _page_properties(*, maximum: int = 100) -> dict[str, dict[str, Any]]:
    return {
        "limit": {"type": "integer", "minimum": 1, "maximum": maximum, "default": 25},
        "offset": {"type": "integer", "minimum": 0, "default": 0},
    }


def _request(model: type[BaseModel], description: str) -> dict[str, Any]:
    schema = _inline_model_schema(model)
    schema["description"] = description
    return schema


def _operation(arguments: Mapping[str, Any], allowed: set[str]) -> str:
    operation = str(arguments.get("operation") or "").strip()
    if operation not in allowed:
        choices = ", ".join(sorted(allowed))
        raise ValueError(f"operation must be one of: {choices}.")
    return operation


def _required_text(arguments: Mapping[str, Any], key: str) -> str:
    value = arguments.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be a non-empty string.")
    return value.strip()


def _optional_text(arguments: Mapping[str, Any], key: str) -> str | None:
    value = arguments.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be a non-empty string when supplied.")
    return value.strip()


def _integer(
    arguments: Mapping[str, Any],
    key: str,
    *,
    default: int,
    minimum: int,
    maximum: int,
) -> int:
    value = arguments.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError(f"{key} must be an integer between {minimum} and {maximum}.")
    return value


def _uids(arguments: Mapping[str, Any]) -> list[str] | None:
    """The ``uids`` a list filters on: one call for several UIDs, not a get per UID (#46)."""
    values = arguments.get("uids")
    if values is None:
        return None
    try:
        return [str(uuid.UUID(value)) for value in values]
    except (AttributeError, TypeError, ValueError) as exc:
        raise ValueError("uids must be a list of UIDs.") from exc


def _page(arguments: Mapping[str, Any], *, maximum: int = 100) -> tuple[int, int]:
    limit = _integer(arguments, "limit", default=25, minimum=1, maximum=maximum)
    offset = _integer(arguments, "offset", default=0, minimum=0, maximum=2_147_483_647)
    if offset % limit:
        raise ValueError("offset must be an exact multiple of limit.")
    return limit, offset


def _request_model(arguments: Mapping[str, Any], model: type[BaseModel]) -> BaseModel:
    raw = arguments.get("request")
    if not isinstance(raw, Mapping):
        raise ValueError("request must be an object.")
    return model.model_validate(dict(raw))


def _datetime(value: Any, *, key: str) -> dt.datetime | None:
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        return value
    if not isinstance(value, str):
        raise ValueError(f"{key} must be an ISO-8601 datetime string.")
    try:
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{key} must be an ISO-8601 datetime string.") from exc


def _require_found(value: Any, *, label: str, uid: str) -> Any:
    if value is None:
        raise LookupError(f"{label} {uid} does not exist.")
    return value


def _confirm_delete(arguments: Mapping[str, Any], uid: str) -> None:
    expected = f"DELETE {uid}"
    if arguments.get("confirmation") != expected:
        raise ValueError(f"confirmation must exactly equal {expected!r}.")


def project_state(_: Mapping[str, Any]) -> dict[str, Any]:
    from alpaca_connectors.api.app.capabilities import capability_summaries
    from alpaca_connectors.api.app.services.project_state import get_project_configuration

    configuration = get_project_configuration()
    return {
        "configuration": configuration,
        "capabilities": capability_summaries(),
    }


def query_assets(arguments: Mapping[str, Any]) -> Any:
    from alpaca_connectors.api.app.services.assets import get_asset_resource, list_asset_resources

    operation = _operation(arguments, {"get", "list"})
    if operation == "get":
        asset_uid = _required_text(arguments, "asset_uid")
        return _require_found(
            get_asset_resource(asset_uid),
            label="Asset",
            uid=asset_uid,
        )
    limit, offset = _page(arguments)
    return list_asset_resources(
        limit=limit,
        offset=offset,
        search=_optional_text(arguments, "search"),
        ordering=str(arguments.get("ordering") or "ticker"),
        category_uid=_optional_text(arguments, "category_uid"),
        uids=_uids(arguments),
    )


def register_assets(arguments: Mapping[str, Any]) -> Any:
    from alpaca_connectors.api.app.services.assets import (
        build_asset_registration_discovery,
        execute_asset_registration,
    )

    operation = _operation(arguments, {"execute", "plan"})
    request = _request_model(arguments, AssetRegistrationRequest)
    if operation == "plan":
        return build_asset_registration_discovery(request)
    return execute_asset_registration(request)


def query_accounts(arguments: Mapping[str, Any]) -> Any:
    from alpaca_connectors.api.app.services.accounts import get_account, list_accounts
    from alpaca_connectors.api.app.services.holdings import get_holdings_snapshot, list_holdings

    operation = _operation(
        arguments,
        {"get", "holdings", "holdings_snapshot", "list"},
    )
    if operation == "get":
        account_uid = _required_text(arguments, "account_uid")
        return _require_found(get_account(account_uid), label="Account", uid=account_uid)
    if operation == "holdings_snapshot":
        account_uid = _required_text(arguments, "account_uid")
        holdings_set_uid = _required_text(arguments, "holdings_set_uid")
        return _require_found(
            get_holdings_snapshot(account_uid, holdings_set_uid),
            label="Holdings snapshot",
            uid=holdings_set_uid,
        )
    if operation == "holdings":
        limit, offset = _page(arguments)
        return list_holdings(
            _required_text(arguments, "account_uid"),
            limit=limit,
            offset=offset,
            as_of=_datetime(arguments.get("as_of"), key="as_of"),
            latest_only=bool(arguments.get("latest_only", True)),
            asset_identifiers=list(arguments.get("asset_identifiers") or []) or None,
            ordering=str(arguments.get("ordering") or "-time_index"),
        )
    limit, offset = _page(arguments)
    return list_accounts(
        limit=limit,
        offset=offset,
        search=_optional_text(arguments, "search"),
        active=arguments.get("active"),
        is_paper=arguments.get("is_paper"),
        ordering=str(arguments.get("ordering") or "account_name"),
        uids=_uids(arguments),
    )


def manage_account(arguments: Mapping[str, Any]) -> Any:
    from alpaca_connectors.api.app.services.accounts import (
        create_account_registration,
        delete_account,
        preflight_account_registration,
        preflight_delete,
        refresh_account,
        remove_keys,
        update_account,
    )
    from alpaca_connectors.api.app.services.holdings import capture_holdings, preflight_holdings

    operation = _operation(
        arguments,
        {
            "capture_holdings",
            "create",
            "delete",
            "plan_create",
            "plan_delete",
            "refresh",
            "remove_keys",
            "update",
        },
    )
    if operation in {"create", "plan_create"}:
        request = _request_model(arguments, AccountSecretNameRegistrationRequest)
        if operation == "plan_create":
            return preflight_account_registration(request)
        return create_account_registration(
            request,
            actor_user_uid=_acting_user_uid(),
            owner=_acting_owner(),
        )
    account_uid = _required_text(arguments, "account_uid")
    if operation == "update":
        return update_account(
            account_uid,
            _request_model(arguments, AccountSecretNameUpdateRequest),
            actor_user_uid=_acting_user_uid(),
        )
    if operation == "refresh":
        return refresh_account(account_uid)
    if operation == "capture_holdings":
        preflight = preflight_holdings(account_uid)
        if not preflight.get("allowed", False):
            blockers = "; ".join(preflight.get("blockers") or ["Account is not ready."])
            raise ValueError(blockers)
        return capture_holdings(account_uid)
    if operation == "remove_keys":
        # Only the keys go; the owner, the account and all it owns stay (ADR 0028).
        return remove_keys(account_uid, owner=_acting_owner())
    if operation == "plan_delete":
        return preflight_delete(account_uid, owner=_acting_owner())
    _confirm_delete(arguments, account_uid)
    # The account and everything it owns are deleted; refused while another account holds one of
    # its portfolios (ADR 0028, decision 8).
    return delete_account(account_uid, owner=_acting_owner())


def _acting_owner():
    """The Main Sequence person the Agent works for, who owns what it registers and configures.

    The MCP tools never read caller context (ADR 0019).
    """
    from alpaca_connectors.account.ownership import AccountOwner

    return AccountOwner.main_sequence_user(_acting_user_uid())


def _acting_user_uid() -> str:
    """The person the call works for, or the verified caller (raises 401 outside a request)."""
    from alpaca_connectors.api.app.identity import acting_user_uid

    return acting_user_uid()


def account_key_request(arguments: Mapping[str, Any]) -> Any:
    from alpaca_connectors.api.app.services.account_key_requests import (
        cancel_own_key_request,
        own_key_request,
        start_registration_key_request,
        start_rotation_key_request,
    )

    operation = _operation(
        arguments,
        {"cancel", "start_registration", "start_rotation", "status"},
    )
    # The request belongs to the person the call works for; never to a UID in the arguments.
    requester_uid = _acting_user_uid()
    if operation == "start_registration":
        environment = str(arguments.get("environment") or "paper")
        if environment not in {"paper", "live"}:
            raise ValueError("environment must be paper or live.")
        return start_registration_key_request(
            requester_uid=requester_uid,
            environment=environment,
            account_name=_optional_text(arguments, "account_name"),
        )
    if operation == "start_rotation":
        return start_rotation_key_request(
            requester_uid=requester_uid,
            account_uid=_required_text(arguments, "account_uid"),
        )
    key_request_uid = _required_text(arguments, "key_request_uid")
    if operation == "status":
        return own_key_request(key_request_uid, requester_uid=requester_uid)
    return cancel_own_key_request(key_request_uid, requester_uid=requester_uid)


def query_bar_configurations(arguments: Mapping[str, Any]) -> Any:
    from alpaca_connectors.api.app.services.bar_configurations import (
        get_configuration,
        list_configurations,
        resolve_configuration,
    )
    from alpaca_connectors.api.app.services.market_data import (
        get_dataset,
        list_datasets,
        list_observations,
    )

    operation = _operation(
        arguments,
        {"dataset", "datasets", "get", "list", "observations", "resolve"},
    )
    if operation == "get":
        configuration_uid = _required_text(arguments, "configuration_uid")
        return _require_found(
            get_configuration(configuration_uid),
            label="Bar configuration",
            uid=configuration_uid,
        )
    if operation == "resolve":
        return resolve_configuration(
            _required_text(arguments, "configuration_uid"),
            BarConfigurationResolveRequest(
                hash_namespace=_optional_text(arguments, "hash_namespace")
            ),
        )
    if operation == "dataset":
        dataset_uid = _required_text(arguments, "dataset_uid")
        return _require_found(get_dataset(dataset_uid), label="Dataset", uid=dataset_uid)
    if operation == "observations":
        limit, offset = _page(arguments, maximum=1_000)
        return list_observations(
            _required_text(arguments, "dataset_uid"),
            asset_uids=list(arguments.get("asset_uids") or []) or None,
            asset_identifiers=list(arguments.get("asset_identifiers") or []) or None,
            start=_datetime(arguments.get("start"), key="start"),
            end=_datetime(arguments.get("end"), key="end"),
            ordering=str(arguments.get("ordering") or "-time_index"),
            limit=limit,
            offset=offset,
        )
    limit, offset = _page(arguments)
    if operation == "datasets":
        return list_datasets(
            limit=limit,
            offset=offset,
            ordering=str(arguments.get("ordering") or "frequency_id"),
        )
    return list_configurations(
        limit=limit,
        offset=offset,
        search=_optional_text(arguments, "search"),
        enabled=arguments.get("enabled"),
        scheduled=arguments.get("scheduled"),
        asset_source=_optional_text(arguments, "asset_source"),
        ordering=str(arguments.get("ordering") or "name"),
        uids=_uids(arguments),
    )


def manage_bar_configuration(arguments: Mapping[str, Any]) -> Any:
    from alpaca_connectors.api.app.services.bar_configurations import (
        create_configuration,
        delete_configuration,
        submit_configuration_update,
        update_configuration,
    )

    operation = _operation(arguments, {"create", "delete", "run", "update"})
    if operation == "create":
        return create_configuration(
            _request_model(arguments, BarConfigurationCreateRequest),
            owner=_acting_owner(),
        )
    configuration_uid = _required_text(arguments, "configuration_uid")
    if operation == "update":
        return update_configuration(
            configuration_uid,
            _request_model(arguments, BarConfigurationUpdateRequest),
            owner=_acting_owner(),
        )
    if operation == "run":
        return submit_configuration_update(configuration_uid)
    _confirm_delete(arguments, configuration_uid)
    return delete_configuration(configuration_uid)


def query_rebalance_configurations(arguments: Mapping[str, Any]) -> Any:
    from alpaca_connectors.api.app.services.portfolio_configurations import (
        get_rebalance,
        list_rebalances,
    )

    operation = _operation(arguments, {"get", "list"})
    if operation == "get":
        configuration_uid = _required_text(arguments, "configuration_uid")
        return _require_found(
            get_rebalance(configuration_uid),
            label="Rebalance configuration",
            uid=configuration_uid,
        )
    limit, offset = _page(arguments)
    return list_rebalances(
        limit=limit,
        offset=offset,
        search=_optional_text(arguments, "search"),
        ordering=str(arguments.get("ordering") or "name"),
        uids=_uids(arguments),
    )


def manage_rebalance_configuration(arguments: Mapping[str, Any]) -> Any:
    from alpaca_connectors.api.app.services.portfolio_configurations import (
        create_rebalance,
        delete_rebalance,
        update_rebalance,
    )

    operation = _operation(arguments, {"create", "delete", "update"})
    if operation == "create":
        return create_rebalance(
            _request_model(arguments, PortfolioRebalanceConfigurationCreateRequest)
        )
    configuration_uid = _required_text(arguments, "configuration_uid")
    if operation == "update":
        return update_rebalance(
            configuration_uid,
            _request_model(arguments, PortfolioRebalanceConfigurationUpdateRequest),
        )
    _confirm_delete(arguments, configuration_uid)
    return delete_rebalance(configuration_uid)


def query_portfolios(arguments: Mapping[str, Any]) -> Any:
    from alpaca_connectors.api.app.services.portfolio_configurations import (
        configuration_runs,
        get_configuration_detail,
        list_configurations,
    )

    operation = _operation(arguments, {"get", "list", "runs"})
    if operation == "get":
        configuration_uid = _required_text(arguments, "configuration_uid")
        return _require_found(
            get_configuration_detail(
                configuration_uid,
                observation_limit=_integer(
                    arguments,
                    "observation_limit",
                    default=2_500,
                    minimum=1,
                    maximum=5_000,
                ),
            ),
            label="Portfolio configuration",
            uid=configuration_uid,
        )
    if operation == "runs":
        return configuration_runs(
            _required_text(arguments, "configuration_uid"),
            limit=_integer(arguments, "limit", default=25, minimum=1, maximum=100),
        )
    limit, offset = _page(arguments)
    return list_configurations(
        limit=limit,
        offset=offset,
        search=_optional_text(arguments, "search"),
        account_uid=_optional_text(arguments, "account_uid"),
        signal_definition_uid=_optional_text(arguments, "signal_definition_uid"),
        ordering=str(arguments.get("ordering") or "name"),
        uids=_uids(arguments),
    )


def manage_portfolio(arguments: Mapping[str, Any]) -> Any:
    """Run, pause, resume or end a portfolio; none is created here (ADR 0024, ADR 0027).

    Pausing, resuming and ending are the portfolio owner's: a call that works for anyone else is
    refused with ``portfolio_owned_by_another``.
    """
    from alpaca_connectors.api.app.services.portfolio_configurations import (
        delete_configuration,
        run_configuration,
        update_configuration,
    )

    operation = _operation(arguments, {"delete", "pause", "resume", "run"})
    configuration_uid = _required_text(arguments, "configuration_uid")
    if operation == "run":
        return run_configuration(configuration_uid)
    if operation in {"pause", "resume"}:
        return update_configuration(
            configuration_uid,
            PortfolioConfigurationUpdateRequest(scheduled=operation == "resume"),
            owner=_acting_owner,
        )
    _confirm_delete(arguments, configuration_uid)
    return delete_configuration(configuration_uid, owner=_acting_owner)


def get_job_run_status(arguments: Mapping[str, Any]) -> Any:
    from alpaca_connectors.api.app.services.operations import get_job_run

    job_run_uid = _required_text(arguments, "job_run_uid")
    return _require_found(get_job_run(job_run_uid), label="JobRun", uid=job_run_uid)


PAGE = _page_properties()
SEARCH = {"search": {"type": "string"}}
ORDERING = {"ordering": {"type": "string"}}
ASSET_ORDERING = {
    "ordering": {
        "type": "string",
        "enum": ["ticker", "-ticker", "alpaca_asset_id", "-alpaca_asset_id"],
    }
}
ACCOUNT_BOOLEAN_FILTERS = {
    "active": {"type": "boolean"},
    "is_paper": {"type": "boolean"},
}
UIDS = {
    "uids": {
        "type": "array",
        "items": {"type": "string", "format": "uuid"},
        "description": "Only these UIDs: one list call instead of a get per UID.",
    }
}


PROJECT_AGENT_TOOLS: tuple[ProjectAgentTool, ...] = (
    ProjectAgentTool(
        name="alpaca_project_state",
        label="Inspect Alpaca Project State",
        description=(
            "Read the implemented Alpaca Connectors capability catalog and current runtime "
            "configuration for this CodeRepositoryBranch."
        ),
        parameters={"type": "object", "properties": {}, "additionalProperties": False},
        execution_mode="parallel",
        handler=project_state,
    ),
    ProjectAgentTool(
        name="alpaca_query_assets",
        label="Query Alpaca Assets",
        description="List or retrieve registered canonical Alpaca-backed Assets.",
        parameters=_operations(
            _operation_case(
                "list",
                properties={
                    **PAGE,
                    **SEARCH,
                    **ASSET_ORDERING,
                    **UIDS,
                    "category_uid": _uid("AssetCategory"),
                },
            ),
            _operation_case(
                "get", properties={"asset_uid": _uid("Asset")}, required=("asset_uid",)
            ),
        ),
        execution_mode="parallel",
        handler=query_assets,
    ),
    ProjectAgentTool(
        name="alpaca_register_assets",
        label="Register Alpaca Assets",
        description=(
            "Plan or execute exact-symbol Alpaca asset registration through one registered "
            "account. Secret values are never accepted."
        ),
        parameters=_operations(
            _operation_case(
                "plan",
                properties={
                    "request": _request(
                        AssetRegistrationRequest,
                        "Exact asset-registration request using a registered Account UID.",
                    )
                },
                required=("request",),
            ),
            _operation_case(
                "execute",
                properties={
                    "request": _request(
                        AssetRegistrationRequest,
                        "Exact asset-registration request using a registered Account UID.",
                    )
                },
                required=("request",),
            ),
        ),
        execution_mode="sequential",
        handler=register_assets,
    ),
    ProjectAgentTool(
        name="alpaca_query_accounts",
        label="Query Alpaca Accounts",
        description=(
            "List or retrieve registered Alpaca accounts and account holdings. Holdings are "
            "queried only for the selected account. Responses never carry key values."
        ),
        parameters=_operations(
            _operation_case(
                "list",
                properties={**PAGE, **SEARCH, **ORDERING, **ACCOUNT_BOOLEAN_FILTERS, **UIDS},
            ),
            _operation_case(
                "get",
                properties={"account_uid": _uid("Account")},
                required=("account_uid",),
            ),
            _operation_case(
                "holdings",
                properties={
                    "account_uid": _uid("Account"),
                    **PAGE,
                    "as_of": {"type": "string", "format": "date-time"},
                    "latest_only": {"type": "boolean", "default": True},
                    "asset_identifiers": {"type": "array", "items": {"type": "string"}},
                    **ORDERING,
                },
                required=("account_uid",),
            ),
            _operation_case(
                "holdings_snapshot",
                properties={
                    "account_uid": _uid("Account"),
                    "holdings_set_uid": _uid("holdings set"),
                },
                required=("account_uid", "holdings_set_uid"),
            ),
        ),
        execution_mode="parallel",
        handler=query_accounts,
    ),
    ProjectAgentTool(
        name="alpaca_manage_account",
        label="Manage Alpaca Account",
        description=(
            "Plan, create, update or refresh an Alpaca account, capture its holdings, remove its "
            "keys, or plan and run its deletion. Creation accepts Main Sequence Secret names "
            "only: the keys are imported once from those Secrets and stored encrypted on the "
            "account, and creation always performs the connector's mandatory initial asset "
            "registration and holdings capture. Never ask a user for Alpaca key values; to "
            "register an account or replace keys from values the person holds, use "
            "alpaca_account_key_request so the person enters them on the Alpaca site. Only the "
            "account's owner removes its keys or deletes it. remove_keys clears the stored keys "
            "and keeps the owner, the account, its history, portfolios and configurations; runs "
            "fail until keys return. delete deletes the account and everything it owns: its "
            "portfolios, bars feeds, signals and its whole history; plan_delete first says what "
            "would be deleted and what refuses it, and delete is refused while another account "
            "currently holds one of its portfolios."
        ),
        parameters=_operations(
            *[
                _operation_case(
                    operation,
                    properties={
                        "request": _request(
                            AccountSecretNameRegistrationRequest,
                            "Account registration naming the Secrets to import the keys from, "
                            "never credential values.",
                        )
                    },
                    required=("request",),
                )
                for operation in ("plan_create", "create")
            ],
            _operation_case(
                "update",
                properties={
                    "account_uid": _uid("Account"),
                    "request": _request(
                        AccountSecretNameUpdateRequest,
                        "Mutable Account fields; keys change only by importing both Secrets by "
                        "name.",
                    ),
                },
                required=("account_uid", "request"),
            ),
            _operation_case(
                "refresh",
                properties={"account_uid": _uid("Account")},
                required=("account_uid",),
            ),
            _operation_case(
                "capture_holdings",
                properties={"account_uid": _uid("Account")},
                required=("account_uid",),
            ),
            _operation_case(
                "remove_keys",
                properties={"account_uid": _uid("Account")},
                required=("account_uid",),
            ),
            _operation_case(
                "plan_delete",
                properties={"account_uid": _uid("Account")},
                required=("account_uid",),
            ),
            _operation_case(
                "delete",
                properties={"account_uid": _uid("Account"), "confirmation": _confirmation()},
                required=("account_uid", "confirmation"),
            ),
        ),
        execution_mode="sequential",
        handler=manage_account,
    ),
    ProjectAgentTool(
        name="alpaca_account_key_request",
        label="Request Alpaca Keys On The Site",
        description=(
            "Register an Alpaca account, or replace a registered account's keys, from API keys "
            "the person holds, without the keys entering this conversation. start_registration "
            "or start_rotation creates a pending request for the person this call works for and "
            "returns the Alpaca site link and instructions to give them; the person enters the "
            "keys on the site, which sends them to the API to store encrypted. status reports "
            "pending, completed (with the account UID), cancelled, or expired; cancel withdraws "
            "a pending request. This tool never accepts key values."
        ),
        parameters=_operations(
            _operation_case(
                "start_registration",
                properties={
                    "environment": {
                        "type": "string",
                        "enum": ["paper", "live"],
                        "default": "paper",
                        "description": "Alpaca environment the keys belong to.",
                    },
                    "account_name": {
                        "type": "string",
                        "minLength": 1,
                        "maxLength": 255,
                        "description": "Optional display name for the new account.",
                    },
                },
            ),
            _operation_case(
                "start_rotation",
                properties={"account_uid": _uid("Account")},
                required=("account_uid",),
            ),
            *[
                _operation_case(
                    operation,
                    properties={"key_request_uid": _uid("account key request")},
                    required=("key_request_uid",),
                )
                for operation in ("status", "cancel")
            ],
        ),
        execution_mode="sequential",
        handler=account_key_request,
    ),
    ProjectAgentTool(
        name="alpaca_query_bar_configurations",
        label="Query Alpaca Bar Configurations",
        description=(
            "Read stored bar configurations, resolve their current asset scope, and query migrated "
            "Alpaca bar datasets and bounded observations."
        ),
        parameters=_operations(
            _operation_case(
                "list",
                properties={
                    **PAGE,
                    **SEARCH,
                    **ORDERING,
                    **UIDS,
                    "enabled": {"type": "boolean"},
                    "scheduled": {"type": "boolean"},
                    "asset_source": {
                        "type": "string",
                        "enum": ["assets", "account_holdings", "portfolios"],
                    },
                },
            ),
            _operation_case(
                "get",
                properties={"configuration_uid": _uid("bar configuration")},
                required=("configuration_uid",),
            ),
            _operation_case(
                "resolve",
                properties={
                    "configuration_uid": _uid("bar configuration"),
                    "hash_namespace": {"type": "string", "minLength": 1},
                },
                required=("configuration_uid",),
            ),
            _operation_case("datasets", properties={**PAGE, **ORDERING}),
            _operation_case(
                "dataset",
                properties={"dataset_uid": _uid("market-data dataset")},
                required=("dataset_uid",),
            ),
            _operation_case(
                "observations",
                properties={
                    "dataset_uid": _uid("market-data dataset"),
                    **_page_properties(maximum=1_000),
                    "asset_uids": {"type": "array", "items": {"type": "string"}},
                    "asset_identifiers": {"type": "array", "items": {"type": "string"}},
                    "start": {"type": "string", "format": "date-time"},
                    "end": {"type": "string", "format": "date-time"},
                    **ORDERING,
                },
                required=("dataset_uid",),
            ),
        ),
        execution_mode="parallel",
        handler=query_bar_configurations,
    ),
    ProjectAgentTool(
        name="alpaca_manage_bar_configuration",
        label="Manage Alpaca Bar Configuration",
        description=(
            "Create, update, delete, or submit the dedicated Job for a stored Alpaca bar "
            "configuration. The asset scope and dataset are resolved from the configuration. "
            "`scheduled` includes it in the daily bars update; an unscheduled configuration "
            "still runs on demand while enabled. An Account that has an owner is configured "
            "only for that owner."
        ),
        parameters=_operations(
            _operation_case(
                "create",
                properties={
                    "request": _request(BarConfigurationCreateRequest, "New bar configuration.")
                },
                required=("request",),
            ),
            _operation_case(
                "update",
                properties={
                    "configuration_uid": _uid("bar configuration"),
                    "request": _request(
                        BarConfigurationUpdateRequest,
                        "Mutable bar-configuration fields, including scheduled.",
                    ),
                },
                required=("configuration_uid", "request"),
            ),
            _operation_case(
                "run",
                properties={"configuration_uid": _uid("bar configuration")},
                required=("configuration_uid",),
            ),
            _operation_case(
                "delete",
                properties={
                    "configuration_uid": _uid("bar configuration"),
                    "confirmation": _confirmation(),
                },
                required=("configuration_uid", "confirmation"),
            ),
        ),
        execution_mode="sequential",
        handler=manage_bar_configuration,
    ),
    ProjectAgentTool(
        name="alpaca_query_rebalance_configurations",
        label="Query Rebalance Configurations",
        description="List or retrieve immediate-signal and calendar-event rebalance configurations.",
        parameters=_operations(
            _operation_case("list", properties={**PAGE, **SEARCH, **ORDERING, **UIDS}),
            _operation_case(
                "get",
                properties={"configuration_uid": _uid("rebalance configuration")},
                required=("configuration_uid",),
            ),
        ),
        execution_mode="parallel",
        handler=query_rebalance_configurations,
    ),
    ProjectAgentTool(
        name="alpaca_manage_rebalance_configuration",
        label="Manage Rebalance Configuration",
        description=(
            "Create, update, or delete immediate-signal and calendar-event rebalance "
            "configurations. For immediate_signal, use the calendar and session only. "
            "Event, offset, cadence and weekday apply to calendar_event_signal."
        ),
        parameters=_operations(
            _operation_case(
                "create",
                properties={
                    "request": _request(
                        PortfolioRebalanceConfigurationCreateRequest,
                        "New immediate_signal or calendar_event_signal rebalance configuration.",
                    )
                },
                required=("request",),
            ),
            _operation_case(
                "update",
                properties={
                    "configuration_uid": _uid("rebalance configuration"),
                    "request": _request(
                        PortfolioRebalanceConfigurationUpdateRequest,
                        "Mutable rebalance fields.",
                    ),
                },
                required=("configuration_uid", "request"),
            ),
            _operation_case(
                "delete",
                properties={
                    "configuration_uid": _uid("rebalance configuration"),
                    "confirmation": _confirmation(),
                },
                required=("configuration_uid", "confirmation"),
            ),
        ),
        execution_mode="sequential",
        handler=manage_rebalance_configuration,
    ),
    ProjectAgentTool(
        name="alpaca_query_portfolios",
        label="Query Portfolios",
        description=(
            "Read analytical portfolio configurations built from the weights an application "
            "provides, with their linked bars and rebalance details, provided-weights summary, "
            "historical performance, statistics, and their runs of the shared portfolio Job."
        ),
        parameters=_operations(
            _operation_case(
                "list",
                properties={
                    **PAGE,
                    **SEARCH,
                    **ORDERING,
                    **UIDS,
                    "account_uid": _uid("Account"),
                    "signal_definition_uid": _uid("signal definition"),
                },
            ),
            _operation_case(
                "get",
                properties={
                    "configuration_uid": _uid("portfolio configuration"),
                    "observation_limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 5_000,
                        "default": 2_500,
                    },
                },
                required=("configuration_uid",),
            ),
            _operation_case(
                "runs",
                properties={
                    "configuration_uid": _uid("portfolio configuration"),
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 25},
                },
                required=("configuration_uid",),
            ),
        ),
        execution_mode="parallel",
        handler=query_portfolios,
    ),
    ProjectAgentTool(
        name="alpaca_manage_portfolio",
        label="Manage Portfolio",
        description=(
            "Run, pause, resume, or delete an analytical portfolio configuration; no portfolio "
            "is created here. The shared portfolio Job declared in the workflow runs it, and "
            "pausing leaves it out of that Job's daily scheduled run. Pausing, resuming and "
            "deleting are done only for the portfolio's owner. Deleting it retires its portfolio "
            "first, which is refused while an account's target names it."
        ),
        parameters=_operations(
            *[
                _operation_case(
                    operation,
                    properties={"configuration_uid": _uid("portfolio configuration")},
                    required=("configuration_uid",),
                )
                for operation in ("run", "pause", "resume")
            ],
            _operation_case(
                "delete",
                properties={
                    "configuration_uid": _uid("portfolio configuration"),
                    "confirmation": _confirmation(),
                },
                required=("configuration_uid", "confirmation"),
            ),
        ),
        execution_mode="sequential",
        handler=manage_portfolio,
    ),
    ProjectAgentTool(
        name="alpaca_get_job_run_status",
        label="Get Alpaca JobRun Status",
        description=(
            "Read one branch-owned Alpaca bars or portfolio JobRun status and its sanitized "
            "failure summary."
        ),
        parameters={
            "type": "object",
            "properties": {"job_run_uid": _uid("JobRun")},
            "required": ["job_run_uid"],
            "additionalProperties": False,
        },
        execution_mode="parallel",
        handler=get_job_run_status,
    ),
)


PROJECT_AGENT_TOOL_NAMES = tuple(tool.name for tool in PROJECT_AGENT_TOOLS)


__all__ = [
    "PROJECT_AGENT_TOOLS",
    "PROJECT_AGENT_TOOL_NAMES",
    "ProjectAgentTool",
]
