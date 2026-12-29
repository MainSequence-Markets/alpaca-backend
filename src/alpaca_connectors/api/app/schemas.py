from __future__ import annotations

import datetime as dt
from typing import Annotated, Any, Literal

from mainsequence_command_center import (
    BulkActionExecutionRequest,
    BulkActionExplicitSelection,
    ObservableOperation,
    OperationError,
    OperationStep,
)
from ms_markets_connectors.contracts.orders import (
    OrderBatchSubmitRequest as OrderBatchSubmitRequest,
)
from ms_markets_connectors.contracts.orders import OrderLegRequest as OrderLegRequest
from ms_markets_connectors.contracts.resources import (
    CanonicalPortfolioDetailResponse,
    ConfigurationJobResponse,
    PortfolioJobRunAcceptedResponse,
    PortfolioLinkedBarsResponse,
    PortfolioLinkedRebalanceResponse,
    PortfolioProvidedWeightsResponse,
    PublishedWeightsResponse,
)
from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator


def _normalize_symbol_list(values: list[str] | None) -> list[str] | None:
    if values is None:
        return None
    normalized = [value.strip().upper() for value in values if value and value.strip()]
    return list(dict.fromkeys(normalized)) or None


API_VERSION = "0.1.42"


class ProjectConfigurationResponse(BaseModel):
    api_version: str = API_VERSION
    migrated_market_data_profiles: list[str]
    organization_environment_uid: str | None = None
    organization_environment_name: str | None = None
    agent_uid: str | None = Field(
        default=None,
        description=(
            "This branch's deployed Alpaca Agent, found when the request arrives; null when it is "
            "not available. When set, organization_environment_uid is that Agent's Environment."
        ),
    )
    request_user_uid: str | None = None
    registered_account_count: int = 0
    has_registered_account: bool = False
    market_data_dataset_count: int = 0
    market_data_datasets: list[dict[str, Any]] = Field(default_factory=list)


class AssetRegistrationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    account_uid: str = Field(
        min_length=1,
        description=(
            "Registered Alpaca Account UID whose stored keys are used for provider access."
        ),
    )
    symbols: list[str] = Field(
        min_length=1,
        description="Exact symbols to resolve against Alpaca without component extraction.",
        examples=[["AAPL", "MSFT", "NVDA"]],
    )
    timeout: float = Field(
        default=30.0,
        gt=0,
        le=300.0,
        description="HTTP timeout in seconds for Alpaca and optional enrichment requests.",
    )

    @model_validator(mode="after")
    def validate_scope(self) -> "AssetRegistrationRequest":
        self.account_uid = self.account_uid.strip()
        if not self.account_uid:
            raise ValueError("account_uid is required.")
        self.symbols = _normalize_symbol_list(self.symbols) or []
        if not self.symbols:
            raise ValueError("At least one exact symbol must be provided.")
        return self


class AssetRegistrationDiscoveryResponse(BaseModel):
    request: AssetRegistrationRequest
    plan_summary: dict[str, Any]
    resolution_summary: dict[str, Any]
    can_register: bool
    missing_symbols_from_alpaca: list[str]
    missing_symbols_to_register: list[str]
    openfigi_unmatched_symbols: list[str]
    warnings_by_symbol: dict[str, str]


class RegisteredAssetResponse(BaseModel):
    """One asset a registration answers for, with what a caller needs next (issue #46)."""

    symbol: str = Field(description="Alpaca symbol of the asset.")
    uid: str = Field(description="Main Sequence asset UID.")
    unique_identifier: str = Field(description="Canonical identifier, ALPACA::<alpaca_asset_id>.")
    alpaca_asset_id: str = Field(description="Immutable Alpaca asset UUID.")
    name: str | None = Field(default=None, description="Alpaca asset name.")
    tradable: bool | None = Field(default=None, description="Whether Alpaca lets it trade.")
    fractionable: bool | None = Field(
        default=None, description="Whether Alpaca accepts fractional quantities of it."
    )


class AssetRegistrationExecuteResponse(BaseModel):
    request: AssetRegistrationRequest
    plan_summary: dict[str, Any]
    resolution_summary: dict[str, Any]
    assets_by_symbol: dict[str, str]
    registered_assets: list[RegisteredAssetResponse] = Field(
        default_factory=list,
        description=(
            "Every asset the registration answers for, registered now or before, with its uid, "
            "canonical identifier, name and trading flags, so no per-asset read is needed."
        ),
    )
    existing_asset_uids_by_symbol: dict[str, str]
    created_asset_uids_by_symbol: dict[str, str]
    not_registered_missing_alpaca_symbols: list[str]
    openfigi_unmatched_symbols: list[str]
    warnings_by_symbol: dict[str, str]


class AssetRegistrationOperationStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["plan", "execute"]
    request: AssetRegistrationRequest


class AssetRegistrationStepResponse(OperationStep):
    """Alpaca schema name for the shared observable-operation step."""


class AssetRegistrationOperationError(OperationError):
    """Alpaca schema name for the shared observable-operation error."""


class AssetRegistrationOperationResponse(
    ObservableOperation[AssetRegistrationRequest, dict[str, Any]]
):
    action: Literal["plan", "execute"]
    steps: list[AssetRegistrationStepResponse]
    error: AssetRegistrationOperationError | None = None


class ManagedAlpacaCredentials(BaseModel):
    """Credential values the API stores encrypted on the account row (ADR 0017).

    Both values are write-only: they are never returned, logged, or echoed in validation errors.
    """

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    source: Literal["managed"]
    api_key: SecretStr = Field(description="Alpaca API key ID. Write-only.")
    secret_key: SecretStr = Field(description="Alpaca secret key. Write-only.")

    @model_validator(mode="after")
    def validate_values(self) -> "ManagedAlpacaCredentials":
        from alpaca_connectors.account.credentials import submitted_alpaca_credentials

        submitted_alpaca_credentials(
            api_key=self.api_key.get_secret_value(),
            secret_key=self.secret_key.get_secret_value(),
        )
        return self


class ExternalAlpacaCredentials(BaseModel):
    """Existing Main Sequence Secrets to import the keys from, once; the names are not kept."""

    model_config = ConfigDict(extra="forbid")

    source: Literal["external"]
    api_key_secret_name: str = Field(min_length=1, max_length=255)
    secret_key_secret_name: str = Field(min_length=1, max_length=255)


AlpacaCredentials = Annotated[
    ManagedAlpacaCredentials | ExternalAlpacaCredentials,
    Field(discriminator="source"),
]


KEY_REQUEST_UID_DESCRIPTION = (
    "The account key request this submission completes (ADR 0015). Only the person the request "
    "belongs to may submit it, while it is pending."
)


class AccountRegistrationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    account_name: str | None = Field(default=None, max_length=255)
    environment: Literal["paper", "live"] = "paper"
    credentials: AlpacaCredentials
    key_request_uid: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description=KEY_REQUEST_UID_DESCRIPTION,
    )


class AccountUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    account_name: str | None = Field(default=None, min_length=1, max_length=255)
    account_is_active: bool | None = None
    credentials: AlpacaCredentials | None = Field(
        default=None,
        description="Replacement credentials; omitted for name or active-state changes.",
    )
    key_request_uid: str | None = Field(
        default=None,
        min_length=1,
        max_length=64,
        description=KEY_REQUEST_UID_DESCRIPTION,
    )

    @model_validator(mode="after")
    def require_change(self) -> "AccountUpdateRequest":
        if all(
            getattr(self, field_name) is None
            for field_name in self.__class__.model_fields
            if field_name != "key_request_uid"
        ):
            raise ValueError("At least one mutable account field must be provided.")
        if self.key_request_uid is not None and self.credentials is None:
            raise ValueError("A key request is completed only by submitting credentials.")
        return self


class AccountSecretNameRegistrationRequest(BaseModel):
    """Agent-facing registration importing keys from Secrets by name; never values."""

    model_config = ConfigDict(extra="forbid")

    account_name: str | None = Field(default=None, max_length=255)
    environment: Literal["paper", "live"] = "paper"
    api_key_secret_name: str = Field(min_length=1, max_length=255)
    secret_key_secret_name: str = Field(min_length=1, max_length=255)


class AccountSecretNameUpdateRequest(BaseModel):
    """Agent-facing account update; keys change only by importing both Secrets by name."""

    model_config = ConfigDict(extra="forbid")

    account_name: str | None = Field(default=None, min_length=1, max_length=255)
    api_key_secret_name: str | None = Field(default=None, min_length=1, max_length=255)
    secret_key_secret_name: str | None = Field(default=None, min_length=1, max_length=255)
    account_is_active: bool | None = None

    @model_validator(mode="after")
    def require_change(self) -> "AccountSecretNameUpdateRequest":
        if all(getattr(self, field_name) is None for field_name in self.__class__.model_fields):
            raise ValueError("At least one mutable account field must be provided.")
        if (self.api_key_secret_name is None) != (self.secret_key_secret_name is None):
            raise ValueError("Importing keys needs both Secret names.")
        return self


class AccountKeyRequestResponse(BaseModel):
    """A request for the signed-in person to enter Alpaca keys on the site (ADR 0015)."""

    model_config = ConfigDict(extra="forbid")

    uid: str
    action: Literal["register", "rotate"]
    account_name: str | None
    environment: Literal["paper", "live"]
    account_uid: str | None
    status: Literal["pending", "completed", "cancelled", "expired"]
    created_at: str
    expires_at: str
    completed_at: str | None


class AccountKeyRequestCollectionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[AccountKeyRequestResponse]


class BulkSelection(BulkActionExplicitSelection):
    """Alpaca actions currently support explicit string UID selection only."""

    uids: list[str] = Field(min_length=1)


class BulkActionRequest(BulkActionExecutionRequest):
    selection: BulkSelection
    options: dict[str, Any] = Field(default_factory=dict)


class BarConfigurationCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=255)
    description: str | None = None
    enabled: bool = True
    scheduled: bool = Field(
        default=True,
        description=(
            "Include the configuration in the daily bars update; an unscheduled one still "
            "runs on demand while enabled."
        ),
    )
    account_uid: str = Field(
        description=(
            "The account the feed belongs to and runs with; the feed is deleted with it. A "
            "portfolio's own configuration is created with the portfolio instead (ADR 0028)."
        )
    )
    asset_source: Literal["assets", "account_holdings", "portfolios"]
    asset_uids: list[str] = Field(default_factory=list)
    frequency_id: str
    feed: str
    adjustment: str

    @model_validator(mode="after")
    def validate_source(self) -> "BarConfigurationCreateRequest":
        if self.asset_source == "assets" and not self.asset_uids:
            raise ValueError("assets source requires asset_uids.")
        if self.asset_source in {"account_holdings", "portfolios"} and self.asset_uids:
            raise ValueError(f"{self.asset_source} source forbids asset_uids.")
        return self


CONFIGURATION_JOBS_WORKFLOW_PATH = ".mainsequence/workflows/alpaca-connectors-api.yaml"
WORKFLOW_OWNED_JOB_SETTINGS = (
    f"Job schedule and compute are declared in {CONFIGURATION_JOBS_WORKFLOW_PATH} (ADR 0013); "
    "`scheduled` decides whether the Job's scheduled run includes this configuration."
)
# Settings of the former one-Job-per-configuration design: a nested `job` and the flat schedule
# and compute fields.
RETIRED_JOB_SETTING_FIELDS = frozenset(
    {
        "job",
        "schedule_type",
        "schedule_every",
        "schedule_period",
        "schedule_expression",
        "schedule_timezone",
        "schedule_start_time",
        "cpu_request",
        "memory_request",
        "max_runtime_seconds",
        "spot",
    }
)


class _ConfigurationRequest(BaseModel):
    """Reject the retired per-configuration Job settings with a message naming the workflow, and
    a valuation column ms-markets could not trade at."""

    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="after")
    def refuse_unobserved_valuation_column(self) -> Any:
        column = getattr(self, "valuation_column", None)
        if column is not None:
            from alpaca_connectors.portfolios.configurations import valuation_column_value

            valuation_column_value(column)
        return self

    @model_validator(mode="before")
    @classmethod
    def reject_job_settings(cls, data: Any) -> Any:
        if isinstance(data, dict):
            retired = sorted(RETIRED_JOB_SETTING_FIELDS.intersection(data))
            if retired:
                raise ValueError(f"{', '.join(retired)}: {WORKFLOW_OWNED_JOB_SETTINGS}")
            if "enabled" in data:
                raise ValueError(f"`enabled` is now `scheduled`. {WORKFLOW_OWNED_JOB_SETTINGS}")
        return data


class PortfolioRebalanceConfigurationCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=255)
    description: str | None = None
    strategy: Literal["calendar_event_signal", "immediate_signal"] = "calendar_event_signal"
    calendar_identifier: str = Field(default="NYSE", min_length=1, max_length=255)
    session_label: str = Field(default="regular", min_length=1, max_length=64)
    rebalance_event: Literal["market_open", "market_close"] = "market_close"
    event_offset_seconds: int = Field(
        default=0,
        description=(
            "Offset from the persisted session event. Zero means the actual exchange event time; "
            "negative values run before it and positive values after it."
        ),
    )
    rebalance_cadence: Literal["every_session", "weekly"] = "every_session"
    rebalance_weekday: int = Field(
        default=0,
        ge=0,
        le=6,
        description="Calendar-local weekday used only for weekly cadence; Monday is 0.",
    )


class WeightsObservationRequest(BaseModel):
    """One observation: the whole set of weights at one time (ADR 0024)."""

    model_config = ConfigDict(extra="forbid")

    observed_at: dt.datetime = Field(description="Time of the observation, with a timezone.")
    weights: dict[str, float] = Field(
        description=(
            "Weight per asset unique identifier (ALPACA::<uuid>), stored as given. An asset the "
            "previous observation held and this one leaves out is held at zero."
        ),
    )


class InlinePortfolioBarsConfigurationRequest(BaseModel):
    """The account and bar profile of a portfolio created by ADR 0024's route.

    The portfolio belongs to ``account_uid`` and gets its own bars configuration with this
    profile (ADR 0028).
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=255)
    description: str | None = None
    account_uid: str = Field(min_length=1)
    frequency_id: str = "1d"
    feed: str = "sip"
    adjustment: str = "all"
    scheduled: bool = True


class PortfolioBarsProfileRequest(BaseModel):
    """The bar profile of the portfolio's own bars configuration (ADR 0028, decision 4)."""

    model_config = ConfigDict(extra="forbid")

    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None
    frequency_id: str = "1d"
    feed: str = "sip"
    adjustment: str = "all"
    enabled: bool = True
    scheduled: bool = True


class PortfolioCreateRequest(_ConfigurationRequest):
    """Create a portfolio of an account that follows one of the account's signals (ADR 0028)."""

    name: str = Field(min_length=1, max_length=255)
    description: str | None = None
    account_uid: str = Field(
        min_length=1, description="The account the portfolio belongs to; only its owner creates it."
    )
    signal_definition_uid: str = Field(
        min_length=1, description="A signal definition of the same account, which it follows."
    )
    rebalance_configuration_uid: str = Field(min_length=1)
    bars: PortfolioBarsProfileRequest = Field(default_factory=PortfolioBarsProfileRequest)
    upsample_frequency_id: Literal["1d"] = "1d"
    intraday_bar_interpolation_rule: Literal["ffill"] = "ffill"
    valuation_column: str = Field(default="close", min_length=1, max_length=64)
    valuation_maximum_staleness_seconds: int = Field(default=86_400, gt=0)
    fail_on_missing_prices: bool = True
    commission_fee: float = Field(default=0.00018, ge=0)
    scheduled: bool = True


class ProvidedWeightsPortfolioCreateRequest(_ConfigurationRequest):
    """Create a portfolio from weights the caller provides (ADR 0024's route).

    The portfolio belongs to the account of the bars configuration given inline or named, and
    follows a signal definition of its own whose key is its configuration UID (ADR 0028).
    """

    name: str = Field(min_length=1, max_length=255)
    description: str | None = None
    key: str | None = Field(
        default=None,
        min_length=1,
        max_length=255,
        description=(
            "Makes the create repeatable (issue #43): unique in the account of the bars "
            "configuration. A key the account already used answers that portfolio with created "
            "false, creates nothing and ignores the observations."
        ),
    )
    run: bool = Field(
        default=False,
        description=(
            "Start the portfolio's first run with the create; the answer carries it, or why it "
            "did not start, which never fails the create (issue #43)."
        ),
    )
    bars_configuration_uid: str | None = Field(default=None, min_length=1)
    bars_configuration: InlinePortfolioBarsConfigurationRequest | None = None
    rebalance_configuration_uid: str | None = Field(default=None, min_length=1)
    rebalance_configuration: PortfolioRebalanceConfigurationCreateRequest | None = Field(
        default=None,
        description=(
            "A new rebalance configuration, created with the portfolio, in place of "
            "rebalance_configuration_uid: strategy immediate_signal trades to each set of weights, "
            "calendar_event_signal at the configured calendar events, both at the next observed "
            "price while the market is open."
        ),
    )
    upsample_frequency_id: Literal["1d"] = "1d"
    intraday_bar_interpolation_rule: Literal["ffill"] = "ffill"
    valuation_column: str = Field(default="close", min_length=1, max_length=64)
    valuation_maximum_staleness_seconds: int = Field(default=86_400, gt=0)
    fail_on_missing_prices: bool = True
    commission_fee: float = Field(default=0.00018, ge=0)
    scheduled: bool = True
    observations: list[WeightsObservationRequest] = Field(min_length=1)

    @model_validator(mode="after")
    def one_bars_configuration(self) -> "ProvidedWeightsPortfolioCreateRequest":
        if (self.bars_configuration_uid is None) == (self.bars_configuration is None):
            raise ValueError("Give either bars_configuration_uid or bars_configuration.")
        if (self.rebalance_configuration_uid is None) == (self.rebalance_configuration is None):
            raise ValueError("Give either rebalance_configuration_uid or rebalance_configuration.")
        return self


class PortfolioWeightsRequest(BaseModel):
    """New weights for a signal: one observation or several."""

    model_config = ConfigDict(extra="forbid")

    observations: list[WeightsObservationRequest] = Field(min_length=1)


class PortfolioConfigurationUpdateRequest(_ConfigurationRequest):
    name: str | None = Field(default=None, min_length=1, max_length=255)
    description: str | None = None
    rebalance_configuration_uid: str | None = None
    upsample_frequency_id: Literal["1d"] | None = None
    intraday_bar_interpolation_rule: Literal["ffill"] | None = None
    valuation_column: str | None = Field(default=None, min_length=1, max_length=64)
    valuation_maximum_staleness_seconds: int | None = Field(default=None, gt=0)
    fail_on_missing_prices: bool | None = None
    commission_fee: float | None = Field(default=None, ge=0)
    scheduled: bool | None = None

    @model_validator(mode="after")
    def require_change(self) -> "PortfolioConfigurationUpdateRequest":
        if not self.model_fields_set:
            raise ValueError("At least one portfolio configuration field must be provided.")
        return self


class PortfolioConfigurationResponse(BaseModel):
    """A portfolio configuration and the shared portfolio Job; the Job is null before a push."""

    model_config = ConfigDict(extra="forbid")

    uid: str
    name: str
    description: str | None
    account_uid: str | None = Field(
        default=None,
        description="The account the portfolio belongs to; null only before it is adopted.",
    )
    signal_definition_uid: str | None = Field(
        default=None, description="The account's signal definition the portfolio follows."
    )
    key: str | None = Field(
        default=None,
        description=(
            "Its signal definition's key, unique in the account: the key a provided-weights "
            "create was given, else the configuration UID (issue #43)."
        ),
    )
    adopted: bool = Field(
        default=True,
        description=(
            "False for a portfolio created before accounts owned portfolios whose owner does not "
            "own its bars' account; it works as before, on its own signal and the bars feed it "
            "names."
        ),
    )
    signal_uid: str
    bars_configuration_uid: str | None = Field(
        default=None,
        description=(
            "The portfolio's own bars configuration, or the one a portfolio not yet adopted named."
        ),
    )
    rebalance_configuration_uid: str
    rebalance_strategy: Literal["calendar_event_signal", "immediate_signal"]
    portfolio_uid: str | None
    scheduled: bool
    job_uid: str | None
    upsample_frequency_id: Literal["1d"]
    intraday_bar_interpolation_rule: Literal["ffill"]
    valuation_column: str
    valuation_maximum_staleness_seconds: int
    fail_on_missing_prices: bool
    commission_fee: float
    job: ConfigurationJobResponse | None
    latest_run_status: str | None = None
    latest_run_at: dt.datetime | None = None
    created_at: dt.datetime
    updated_at: dt.datetime


class PortfolioConfigurationDetailResponse(PortfolioConfigurationResponse):
    """Resolved detail projection used only after one portfolio is selected."""

    first_rebalance_at: dt.datetime | None = Field(
        default=None,
        description=(
            "When the portfolio's first rebalance is, the first one after its first weights: it "
            "has weights from then (issue #48). Null when the calendar has none in the search "
            "window."
        ),
    )
    first_rebalance_recorded: bool = Field(
        default=False, description="Whether a portfolio run has recorded the first rebalance."
    )
    weights_effective_at: dt.datetime | None = Field(
        default=None,
        description=(
            "The rebalance at which the latest weights given take effect; until then the "
            "portfolio holds the previous ones. Null when the calendar has none in the search "
            "window."
        ),
    )
    weights_effective_recorded: bool = Field(
        default=False, description="Whether a portfolio run has recorded that rebalance."
    )
    provided_weights: PortfolioProvidedWeightsResponse
    linked_bars: PortfolioLinkedBarsResponse
    linked_rebalance: PortfolioLinkedRebalanceResponse
    canonical_portfolio: CanonicalPortfolioDetailResponse


class ProvidedWeightsPortfolioCreateResponse(BaseModel):
    """The created portfolio, its `Portfolio` row and the weights it was given."""

    model_config = ConfigDict(extra="forbid")

    configuration: PortfolioConfigurationResponse
    portfolio_uid: str
    portfolio_unique_identifier: str
    created: bool = Field(
        default=True,
        description="False when the key was already used: this is that portfolio (issue #43).",
    )
    bars_configuration_created: bool
    rebalance_configuration_created: bool = False
    first_rebalance_at: dt.datetime | None = Field(
        default=None,
        description=(
            "When the portfolio's first rebalance is, the first one after its first weights: it "
            "has weights from then (issue #48). Null when the calendar has none in the search "
            "window."
        ),
    )
    first_rebalance_recorded: bool = Field(
        default=False,
        description="Whether a portfolio run has recorded the first rebalance.",
    )
    weights: PublishedWeightsResponse | None = Field(
        default=None, description="The weights published; null when created is false."
    )
    run: PortfolioJobRunAcceptedResponse | None = Field(
        default=None,
        description="The first run the create started, as actions/run answers it (run: true).",
    )
    run_error: str | None = Field(
        default=None,
        description="Why the asked first run did not start; the scheduled run covers it.",
    )


class PortfolioCreateResponse(BaseModel):
    """The created portfolio, its `Portfolio` row and its own bars configuration."""

    model_config = ConfigDict(extra="forbid")

    configuration: PortfolioConfigurationResponse
    portfolio_uid: str
    portfolio_unique_identifier: str
    bars_configuration_uid: str
