"""Alpaca account registration and refresh services for ms-markets.

Registration accepts credential values a person submitted (``managed``) or the names of two Main
Sequence Secrets to import them from once (``imported``). Either way the keys are stored on the
account's detail row in application-encrypted columns (ADR 0017), and the plaintext never leaves
process memory except into the compiled statement that seals it. Account registration always
resolves held assets and creates the initial holdings snapshot. Nonempty reports use
``registerAccount`` (ms-markets ADR 0051). Flat accounts get a verified empty holdings set.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

from ms_markets_connectors.services import accounts as _shared_accounts
from ms_markets_connectors.services.accounts import (
    AccountConfigurations,
    _listing_values,
    _registration_row,  # noqa: F401
)
from ms_markets_connectors.services.holdings import publish_flat

from alpaca_connectors.account import (
    api_key_fingerprint,
    build_account_unique_identifier,
)
from alpaca_connectors.account.credentials import (
    AlpacaCredentialInput,
    AlpacaSecretNames,
    ResolvedAlpacaCredentials,
    build_alpaca_trading_client,
    read_alpaca_account_or_reject,
    registration_columns,
    resolve_credential_input,
    resolve_registered_alpaca_credentials,
    stored_credential_values,
    write_stored_credentials,
)
from alpaca_connectors.account.ownership import (
    OWNER_GATEWAY_COLUMN,
    OWNER_USER_COLUMN,
    AccountInUseError,
    AccountOwner,
    require_owner_may_register,
)
from alpaca_connectors.account.provider_account_details import (
    ACCOUNT_BALANCE_NUMERIC_COLUMNS,
    ProviderAccountDetails,
)
from alpaca_connectors.holdings import DEFAULT_CASH_ASSET_IDENTIFIER, build_account_holdings_rows
from alpaca_connectors.provider_identity import VENUE

# Detail-table boolean/string/int metadata fields read straight off the TradeAccount (typed).
_ACCOUNT_FLAG_FIELDS = (
    "pattern_day_trader",
    "shorting_enabled",
    "trading_blocked",
    "transfers_blocked",
    "account_blocked",
    "trade_suspended_by_user",
)
_ACCOUNT_CONFIG_FIELDS = (
    "dtbp_check",
    "pdt_check",
    "fractional_trading",
    "max_margin_multiplier",
    "no_shorting",
    "suspend_trade",
    "trade_confirm_email",
    "max_options_trading_level",
)


@dataclass(frozen=True)
class AlpacaAccountSnapshot:
    """Bundled Alpaca account read used by the registration flow."""

    account: Any  # alpaca.trading.models.TradeAccount
    configuration: Any | None  # AccountConfiguration | None
    positions: list[Any]  # list[Position]
    raw_account: dict[str, Any] | None  # full raw GET /v2/account dict (has the docs-only fields)


@dataclass(frozen=True)
class AlpacaAccountRegistrationResult:
    account_unique_identifier: str
    account_uid: str
    is_paper: bool
    detail_table: str
    holdings_rows: int
    credential_source: str
    unresolved_symbols: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    # The registration as written (the Account merged with its details row, never the keys), so
    # a caller answers from it instead of reading it back.
    registration: dict[str, Any] = field(default_factory=dict)


# --------------------------------------------------------------------------------------------------
# value helpers (pure)
# --------------------------------------------------------------------------------------------------
def _enum_str(value: Any) -> str | None:
    if value is None:
        return None
    return value.value if hasattr(value, "value") else str(value)


def _to_decimal(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _to_int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (ValueError, TypeError):
        return None


def _raw_or_attr(raw: dict[str, Any] | None, account: Any, name: str) -> Any:
    """Prefer the raw account dict (has the live-only fields), fall back to the typed model."""
    if raw is not None and name in raw:
        return raw.get(name)
    return getattr(account, name, None)


def build_account_balance_values(
    *,
    account: Any,
    raw_account: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Map a TradeAccount (+ raw dict) to the current numeric financial column values.

    Prefers the raw account dict (it carries the six live-API-only fields), falling back to the
    typed model. Returns the ``ACCOUNT_BALANCE_NUMERIC_COLUMNS`` plus ``daytrade_count`` /
    ``balance_asof`` — all written onto the ``ProviderAccountDetails`` row.
    """
    values: dict[str, Any] = {}
    for column in ACCOUNT_BALANCE_NUMERIC_COLUMNS:
        values[column] = _to_decimal(_raw_or_attr(raw_account, account, column))
    values["daytrade_count"] = _to_int(_raw_or_attr(raw_account, account, "daytrade_count"))
    values["balance_asof"] = _raw_or_attr(raw_account, account, "balance_asof")
    return values


def build_account_detail_values(
    *,
    account: Any,
    configuration: Any | None,
    unique_identifier: str,
    key_fingerprint: str,
    is_paper: bool,
    snapshot_time: dt.datetime | None = None,
    raw_account: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Map a TradeAccount + AccountConfiguration to ``ProviderAccountDetails`` column values.

    Includes the static metadata, the account configuration, **and** the current financials
    (cash/equity/buying-power/margin/…) — the latter are refreshed on each register, not stored as a
    time series. Per-position data is written separately as account holdings, and the keys
    themselves by :func:`stored_credential_values`.
    """
    values: dict[str, Any] = {
        "account_unique_identifier": unique_identifier,
        "alpaca_account_id": str(getattr(account, "id", "")),
        "account_number": getattr(account, "account_number", None),
        "api_key_fingerprint": key_fingerprint,
        "is_paper": is_paper,
        "snapshot_time": snapshot_time,
        "status": _enum_str(getattr(account, "status", None)),
        "crypto_status": _enum_str(getattr(account, "crypto_status", None)),
        "currency": getattr(account, "currency", None),
        "multiplier": getattr(account, "multiplier", None),
        "options_approved_level": _to_int(getattr(account, "options_approved_level", None)),
        "options_trading_level": _to_int(getattr(account, "options_trading_level", None)),
        "created_at": getattr(account, "created_at", None),
    }
    for flag in _ACCOUNT_FLAG_FIELDS:
        values[flag] = getattr(account, flag, None)
    for cfg_field in _ACCOUNT_CONFIG_FIELDS:
        raw_value = getattr(configuration, cfg_field, None) if configuration is not None else None
        if cfg_field in ("dtbp_check", "pdt_check", "trade_confirm_email"):
            values[cfg_field] = _enum_str(raw_value)
        elif cfg_field == "max_options_trading_level":
            values[cfg_field] = _to_int(raw_value)
        else:
            values[cfg_field] = raw_value

    # current financials onto the same row
    values.update(build_account_balance_values(account=account, raw_account=raw_account))

    values["raw_account_payload"] = {
        "account": raw_account,
        "configuration": (
            configuration.model_dump(mode="json") if hasattr(configuration, "model_dump") else None
        ),
    }
    return values


# --------------------------------------------------------------------------------------------------
# authenticated Alpaca read
# --------------------------------------------------------------------------------------------------
def _safe_raw_get(client: Any, path: str) -> dict[str, Any] | None:
    try:
        result = client.get(path)
    except Exception:
        return None
    return result if isinstance(result, dict) else None


def read_alpaca_account(
    client: Any,
    *,
    include_positions: bool = True,
    include_details: bool = True,
) -> AlpacaAccountSnapshot:
    """Fetch account state, optionally including the independently managed positions state.

    The reads do not depend on each other and run together. ``include_details=False`` leaves
    out the account configuration and the raw account, which only the registration and its
    refresh use: a holdings capture needs the account and its positions alone.
    """
    from alpaca_connectors.markets_api import all_together

    def configuration_or_none() -> Any:
        try:
            return client.get_account_configurations()
        except Exception:
            return None

    reads = [
        lambda: read_alpaca_account_or_reject(client),
        client.get_all_positions if include_positions else (lambda: []),
    ]
    if include_details:
        reads += [configuration_or_none, lambda: _safe_raw_get(client, "/account")]
    account, positions, *details = all_together(*reads)
    configuration, raw_account = details if details else (None, None)
    return AlpacaAccountSnapshot(
        account=account,
        configuration=configuration,
        positions=positions,
        raw_account=raw_account,
    )


# --------------------------------------------------------------------------------------------------
# asset resolve-or-register (real default; injectable for tests)
# --------------------------------------------------------------------------------------------------
def cash_asset_exists(identifier: str) -> bool:
    return _shared_accounts.cash_asset_exists(identifier)


def ensure_cash_currency_asset(identifier: str = DEFAULT_CASH_ASSET_IDENTIFIER) -> str:
    return _shared_accounts.ensure_cash_currency_asset(identifier)


def canonical_identifier_for_position(position: Any) -> str | None:
    """Return the Alpaca UUID carried by a position.

    This is the canonical catalog identity for non-crypto assets. Alpaca crypto positions can carry
    a position UUID that differs from the Asset catalog UUID, so crypto must be resolved through
    :func:`resolve_alpaca_asset_record_for_position` before building an Asset identifier.
    """
    from alpaca_connectors.assets.alpaca_asset_details import build_alpaca_unique_identifier

    asset_id = getattr(position, "asset_id", None) or getattr(position, "id", None)
    if asset_id is None:
        return None
    try:
        return build_alpaca_unique_identifier(asset_id)
    except (TypeError, ValueError):
        return None


def _normalized_alpaca_symbol(value: Any) -> str:
    return str(value or "").strip().upper().replace("/", "")


CRYPTO_ASSET_CLASSES = frozenset({"crypto", "crypto_perp"})


def read_alpaca_asset_record(trading_client: Any, lookup_key: str) -> Any | None:
    from alpaca_connectors.assets.alpaca_us_equities import read_alpaca_asset_record as read

    return read(trading_client, lookup_key)


def read_alpaca_asset_records(trading_client: Any, lookup_keys: list[str]) -> dict[str, Any]:
    from alpaca_connectors.assets.alpaca_us_equities import read_alpaca_asset_records as read

    return read(trading_client, lookup_keys)


def _is_crypto(position: Any) -> bool:
    return (_enum_str(getattr(position, "asset_class", None)) or "").lower() in CRYPTO_ASSET_CLASSES


def _alpaca_lookup_key(position: Any) -> str:
    """What Alpaca's ``GET /assets/{symbol_or_asset_id}`` finds the held asset by.

    A crypto position can carry a position UUID that is not its asset's, so it is read by symbol.
    """
    if _is_crypto(position):
        return str(getattr(position, "symbol", "") or "")
    return str(getattr(position, "asset_id", None) or getattr(position, "id", None))


def resolve_alpaca_asset_record_for_position(
    *,
    trading_client: Any,
    position: Any,
):
    """Return the authoritative Alpaca asset record for one held position."""
    held_symbol = str(getattr(position, "symbol", "") or "unknown")
    alpaca_asset = read_alpaca_asset_record(trading_client, _alpaca_lookup_key(position))
    if alpaca_asset is None:
        raise LookupError(f"Alpaca does not know the held asset {held_symbol!r}.")
    _validate_alpaca_asset_record_for_position(position=position, alpaca_asset=alpaca_asset)
    return alpaca_asset


def _validate_alpaca_asset_record_for_position(*, position: Any, alpaca_asset: Any) -> None:
    """Validate one locally matched provider catalog row against a held position."""
    from alpaca_connectors.assets.alpaca_asset_details import normalize_alpaca_asset_id

    held_asset_id = normalize_alpaca_asset_id(
        getattr(position, "asset_id", None) or getattr(position, "id", None)
    )
    held_symbol = str(getattr(position, "symbol", "") or "unknown")
    asset_class = (_enum_str(getattr(position, "asset_class", None)) or "").lower()
    is_crypto = asset_class in {"crypto", "crypto_perp"}

    if is_crypto:
        if _normalized_alpaca_symbol(alpaca_asset.symbol) != _normalized_alpaca_symbol(held_symbol):
            raise ValueError(
                "Alpaca asset identity mismatch for held crypto position "
                f"{held_symbol!r} with position UUID {held_asset_id}: the asset catalog returned "
                f"{alpaca_asset.symbol!r} with UUID {alpaca_asset.alpaca_asset_id}."
            )
    elif alpaca_asset.alpaca_asset_id != held_asset_id:
        raise ValueError(
            "Alpaca asset identity mismatch for held position "
            f"{held_symbol!r}: the position references asset UUID {held_asset_id}, but the "
            f"asset catalog returned {alpaca_asset.symbol!r} with UUID "
            f"{alpaca_asset.alpaca_asset_id}."
        )


@dataclass(frozen=True)
class HeldAssetResolution:
    """Each held position's canonical asset identifier, and the held assets new to this project.

    ``identifiers_by_position_id`` maps ``id(position)`` to ``ALPACA::<alpaca_asset_id>``;
    ``new_assets`` are the Alpaca records of the held assets this project's details table has no
    row for, the only ones Alpaca is asked about.
    """

    identifiers_by_position_id: dict[int, str]
    new_assets: list[Any]


def _described_held_assets(positions: list[Any]) -> tuple[set[str], dict[str, str]]:
    """The held assets this project already describes, in one read of its details table.

    Returns the described Alpaca asset ids of the non-crypto positions, and the described crypto
    assets' Alpaca ids by normalized symbol (crypto is matched by symbol; see
    :func:`canonical_identifier_for_position`).
    """
    from msm.api.base import operation_result_rows
    from msm.repositories.base import compile_markets_statement, execute_markets_operation
    from sqlalchemy import or_, select

    from alpaca_connectors.assets.alpaca_asset_details import (
        AlpacaAssetDetailsTable,
        normalize_alpaca_asset_id,
    )
    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    asset_ids = sorted(
        {
            normalize_alpaca_asset_id(getattr(p, "asset_id", None) or getattr(p, "id", None))
            for p in positions
            if not _is_crypto(p)
        },
        key=str,
    )
    holds_crypto = any(_is_crypto(position) for position in positions)
    if not asset_ids and not holds_crypto:
        return set(), {}
    details = AlpacaAssetDetailsTable.__table__.c
    conditions = []
    if asset_ids:
        conditions.append(details.alpaca_asset_id.in_(asset_ids))
    if holds_crypto:
        conditions.append(details.asset_class.in_(sorted(CRYPTO_ASSET_CLASSES)))
    runtime = start_markets_engine(models=account_runtime_models())
    statement = select(details.alpaca_asset_id, details.symbol, details.asset_class).where(
        or_(*conditions)
    )
    rows = operation_result_rows(
        execute_markets_operation(
            compile_markets_statement(statement, context=runtime.context, operation="select"),
            context=runtime.context,
        )
    )
    described_ids: set[str] = set()
    crypto_by_symbol: dict[str, str] = {}
    for row in rows:
        alpaca_asset_id = str(normalize_alpaca_asset_id(row["alpaca_asset_id"]))
        if str(row.get("asset_class") or "").lower() in CRYPTO_ASSET_CLASSES:
            crypto_by_symbol[_normalized_alpaca_symbol(row.get("symbol"))] = alpaca_asset_id
        else:
            described_ids.add(alpaca_asset_id)
    return described_ids, crypto_by_symbol


def resolve_held_assets(*, trading_client: Any, positions: list[Any]) -> HeldAssetResolution:
    """Resolve every held position to its canonical asset identifier, writing nothing.

    One read of this project's details table finds the held assets it already describes; Alpaca
    is asked only about the others, one ``GET /assets/{id}`` each, concurrently (Alpaca has no read
    of several assets by id). Alpaca's whole asset list is never read. A position Alpaca does not
    know is left out of the answer, so the caller reports it unresolved.
    """
    from alpaca_connectors.assets.alpaca_asset_details import (
        build_alpaca_unique_identifier,
        normalize_alpaca_asset_id,
    )

    held = [p for p in positions if canonical_identifier_for_position(p) is not None]
    if not held:
        return HeldAssetResolution(identifiers_by_position_id={}, new_assets=[])
    described_ids, crypto_by_symbol = _described_held_assets(held)
    identifiers: dict[int, str] = {}
    unknown: list[Any] = []
    for position in held:
        if _is_crypto(position):
            alpaca_asset_id = crypto_by_symbol.get(
                _normalized_alpaca_symbol(getattr(position, "symbol", None))
            )
        else:
            held_id = str(
                normalize_alpaca_asset_id(
                    getattr(position, "asset_id", None) or getattr(position, "id", None)
                )
            )
            alpaca_asset_id = held_id if held_id in described_ids else None
        if alpaca_asset_id is None:
            unknown.append(position)
        else:
            identifiers[id(position)] = build_alpaca_unique_identifier(alpaca_asset_id)
    found, new_assets = _shared_accounts.resolve_unknown_positions(
        unknown,
        venue=VENUE,
        lookup_key=_alpaca_lookup_key,
        read=lambda keys: read_alpaca_asset_records(trading_client, keys),
        validate=lambda position, record: _validate_alpaca_asset_record_for_position(
            position=position, alpaca_asset=record
        ),
        identifier=build_alpaca_unique_identifier,
    )
    identifiers.update(found)
    return HeldAssetResolution(identifiers_by_position_id=identifiers, new_assets=new_assets)


# --------------------------------------------------------------------------------------------------
# registration entrypoint
# --------------------------------------------------------------------------------------------------
def register_alpaca_account(
    *,
    credentials: AlpacaCredentialInput,
    paper: bool = True,
    account_name: str | None = None,
    actor_user_uid: str | None = None,
    owner: AccountOwner | None = None,
    snapshot_time: dt.datetime | None = None,
    cash_asset_identifier: str = DEFAULT_CASH_ASSET_IDENTIFIER,
    client: Any | None = None,
) -> AlpacaAccountRegistrationResult:
    from alpaca_connectors.holdings.services import (
        register_account_holdings,
        resolve_account_registration_holdings,
    )
    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    resolved, source = resolve_credential_input(credentials)
    runtime = start_markets_engine(models=account_runtime_models())
    trading_client = client or build_alpaca_trading_client(credentials=resolved, paper=paper)

    def save_details(account, snapshot, identifier, when, public_fields):
        from msm.repositories.crud import upsert_model

        details = build_account_detail_values(
            account=snapshot.account,
            configuration=snapshot.configuration,
            unique_identifier=identifier,
            key_fingerprint=api_key_fingerprint(resolved.api_key),
            is_paper=paper,
            snapshot_time=when,
            raw_account=snapshot.raw_account,
        )
        details.update(public_fields)
        private = stored_credential_values(
            resolved, source=source, updated_at=when, actor_user_uid=actor_user_uid
        )
        upsert_model(
            runtime.context,
            model=ProviderAccountDetails,
            values={"account_uid": account.uid, **details, **private},
            conflict_columns=("account_uid",),
        )
        # Only the public credential metadata belongs in the registration response.
        for key in (
            "credential_source",
            "credentials_updated_at",
            "credentials_updated_by_user_uid",
            "api_key_fingerprint",
        ):
            if key in private:
                details[key] = private[key]
        return details

    return _shared_accounts.register_account(
        trading_client=trading_client,
        credential_source=source,
        context=runtime.context,
        detail_table=ProviderAccountDetails.__metatable_identifier__,
        paper=paper,
        account_name=account_name,
        owner=owner,
        snapshot_time=snapshot_time,
        cash_asset_identifier=cash_asset_identifier,
        ports=_shared_accounts.RegisterAccountPorts(
            save_details=save_details,
            publish_flat=publish_flat,
            register_account_holdings=register_account_holdings,
            resolve_account_registration_holdings=resolve_account_registration_holdings,
            AccountInUseError=AccountInUseError,
            AccountRegistrationResultType=AlpacaAccountRegistrationResult,
            enum_str=_enum_str,
            build_account_unique_identifier=build_account_unique_identifier,
            read_account=read_alpaca_account,
            require_owner_may_register=require_owner_may_register,
            existing_registration=_existing_registration,
            written_registration=_written_registration,
            claimed_account_in_use=_claimed_account_in_use,
        ),
    )


def _registration_details(context: Any, condition: Any) -> dict[str, Any] | None:
    return _shared_accounts._registration_details(
        context, condition, registration_columns=registration_columns
    )


def _existing_registration(context: Any, unique_identifier: str) -> dict[str, Any] | None:
    return _shared_accounts._existing_registration(
        context,
        unique_identifier,
        ProviderAccountDetails=ProviderAccountDetails,
        registration_details=_registration_details,
    )


def _claimed_account_in_use(existing: dict[str, Any] | None, unique_identifier: str) -> bool:
    return _shared_accounts._claimed_account_in_use(
        existing,
        unique_identifier,
        provider_enabled_account_configurations=enabled_account_configurations,
    )


def enabled_account_configurations(account_uid: uuid.UUID | str) -> AccountConfigurations:
    from alpaca_connectors.market_data.configurations import bar_configurations_for_account

    return _shared_accounts.enabled_account_configurations(
        account_uid, bar_configurations_for_account=bar_configurations_for_account
    )


def _written_registration(
    account: Any, existing: dict[str, Any] | None, detail_values: dict[str, Any]
) -> dict[str, Any]:
    return _shared_accounts._written_registration(
        account, existing, detail_values, ProviderAccountDetails=ProviderAccountDetails
    )


def plan_alpaca_account(
    *,
    credentials: AlpacaCredentialInput,
    paper: bool = True,
    cash_asset_identifier: str = DEFAULT_CASH_ASSET_IDENTIFIER,
    client: Any | None = None,
    asset_resolver: Callable[[Any], str | None] | None = None,
) -> dict[str, Any]:
    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    resolved, source = resolve_credential_input(credentials)
    start_markets_engine(models=account_runtime_models())
    trading_client = client or build_alpaca_trading_client(credentials=resolved, paper=paper)

    return _shared_accounts.plan_account(
        trading_client=trading_client,
        credential_source=source,
        paper=paper,
        cash_asset_identifier=cash_asset_identifier,
        asset_resolver=asset_resolver,
        enum_str=_enum_str,
        build_account_holdings_rows=build_account_holdings_rows,
        build_account_unique_identifier=build_account_unique_identifier,
        read_account=read_alpaca_account,
        provider_resolve_held_assets=resolve_held_assets,
        provider_cash_asset_exists=cash_asset_exists,
        venue=VENUE,
    )


def get_account_registration(account_uid: str) -> dict[str, Any] | None:
    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    return _shared_accounts.get_account_registration(
        account_uid,
        account_runtime_models=account_runtime_models,
        start_markets_engine=start_markets_engine,
        ProviderAccountDetails=ProviderAccountDetails,
        registration_details=_registration_details,
    )


def get_account_registrations(account_uids: Iterable[str]) -> dict[str, dict[str, Any]]:
    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    return _shared_accounts.get_account_registrations(
        account_uids,
        account_runtime_models=account_runtime_models,
        start_markets_engine=start_markets_engine,
        ProviderAccountDetails=ProviderAccountDetails,
        registration_columns=registration_columns,
    )


def list_account_registrations(
    *,
    limit: int = 25,
    offset: int = 0,
    search: str | None = None,
    active: bool | None = None,
    is_paper: bool | None = None,
    ordering: str = "account_name",
    owner: AccountOwner | None = None,
    uids: Iterable[str] | None = None,
) -> tuple[list[dict[str, Any]], int]:
    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    return _shared_accounts.list_account_registrations(
        limit=limit,
        offset=offset,
        search=search,
        active=active,
        is_paper=is_paper,
        ordering=ordering,
        owner=owner,
        uids=uids,
        ports=_shared_accounts.ListAccountRegistrationsPorts(
            account_runtime_models=account_runtime_models,
            start_markets_engine=start_markets_engine,
            owner_gateway_column=OWNER_GATEWAY_COLUMN,
            owner_user_column=OWNER_USER_COLUMN,
            ProviderAccountDetails=ProviderAccountDetails,
            registration_columns=registration_columns,
        ),
    )


def backfill_account_listing_fields(*, execute: bool = False) -> dict[str, Any]:
    """Copy each registration's Account name and active flag onto its details row.

    One-off after revision 0019 (docs/operations/markets-api-boundary.md): rows registered
    before it have null copies, which the listing's active filter, search and ordering read.
    Reads every registration, its Accounts in batches through Markets, and updates only rows
    whose copies differ. Dry run unless ``execute``.
    """
    from msm.api.accounts import Account
    from msm.api.base import operation_result_rows
    from msm.repositories.base import compile_markets_statement, execute_markets_operation
    from sqlalchemy import case, select, update

    from alpaca_connectors.markets_api import read_in_batches
    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    runtime = start_markets_engine(models=account_runtime_models())
    details = ProviderAccountDetails.__table__
    rows = operation_result_rows(
        execute_markets_operation(
            compile_markets_statement(
                select(details.c.account_uid, details.c.account_name, details.c.account_is_active),
                context=runtime.context,
                operation="select",
            ),
            context=runtime.context,
        )
    )
    accounts = {
        str(account.uid): account
        for account in read_in_batches(
            lambda batch: Account.filter(uid__in=batch, limit=len(batch)),
            [str(row["account_uid"]) for row in rows],
        )
    }
    changes = [
        (str(row["account_uid"]), _listing_values(accounts[str(row["account_uid"])]))
        for row in rows
        if str(row["account_uid"]) in accounts
        and (row.get("account_name"), row.get("account_is_active"))
        != tuple(_listing_values(accounts[str(row["account_uid"])]).values())
    ]
    missing = sorted(
        str(row["account_uid"]) for row in rows if str(row["account_uid"]) not in accounts
    )
    if execute and changes:
        # One statement for every changed row: each column takes its value by account uid.
        by_uid = {uuid.UUID(account_uid): values for account_uid, values in changes}
        statement = (
            update(details)
            .where(details.c.account_uid.in_(list(by_uid)))
            .values(
                {
                    column: case(
                        {uid: values[column] for uid, values in by_uid.items()},
                        value=details.c.account_uid,
                    )
                    for column in ("account_name", "account_is_active")
                }
            )
        )
        execute_markets_operation(
            compile_markets_statement(statement, context=runtime.context, operation="update"),
            context=runtime.context,
        )
    return {
        "executed": execute,
        "registrations": len(rows),
        "updated" if execute else "would_update": [account_uid for account_uid, _ in changes],
        "accounts_missing_in_markets": missing,
    }


def _require_registered_alpaca_account(
    credentials: ResolvedAlpacaCredentials,
    registration: dict[str, Any],
) -> None:
    """Reject credentials that do not authenticate as the registered Alpaca account."""
    candidate_client = build_alpaca_trading_client(
        credentials=credentials,
        paper=bool(registration["is_paper"]),
    )
    candidate_account = read_alpaca_account_or_reject(candidate_client)
    if str(getattr(candidate_account, "id", "")) != str(registration["alpaca_account_id"]):
        raise ValueError(
            "The supplied credentials resolve to a different Alpaca account than the "
            "registered row."
        )


def update_account_registration(
    account_uid: str,
    *,
    account_name: str | None = None,
    credential_values: ResolvedAlpacaCredentials | None = None,
    credential_secret_names: AlpacaSecretNames | None = None,
    account_is_active: bool | None = None,
    actor_user_uid: str | None = None,
) -> dict[str, Any]:
    """Update mutable account registration fields; paper/live identity is immutable.

    Name and active-flag changes never read or validate credentials. ``credential_values`` rotates
    the stored keys to the submitted values; ``credential_secret_names`` imports them once from
    two Main Sequence Secrets. Either change must authenticate as the registered Alpaca account
    before anything is written, and the new keys replace whatever the registration held, Secret
    references from before revision 0018 included.
    """
    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    if credential_values is not None and credential_secret_names is not None:
        raise ValueError("Provide either credential values or Secret names, not both.")
    credential_input = credential_values or credential_secret_names

    def rotate(context, current):
        credentials, source = resolve_credential_input(credential_input)
        _require_registered_alpaca_account(credentials, current)
        write_stored_credentials(
            context,
            account_uid=account_uid,
            values=stored_credential_values(
                credentials,
                source=source,
                updated_at=dt.datetime.now(dt.timezone.utc).replace(microsecond=0),
                actor_user_uid=actor_user_uid,
            ),
        )

    return _shared_accounts.update_registration(
        account_uid,
        account_name=account_name,
        account_is_active=account_is_active,
        venue=VENUE,
        registration=get_account_registration,
        start=lambda: start_markets_engine(models=account_runtime_models()),
        details=ProviderAccountDetails,
        listing_values=_listing_values,
        rotate=rotate if credential_input is not None else None,
    )


def remove_account_keys(account_uid: str, *, actor_user_uid: str | None = None) -> dict[str, Any]:
    from alpaca_connectors.account.credentials import (
        cleared_credential_values,
        write_stored_credentials,
    )
    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    return _shared_accounts.remove_account_keys(
        account_uid,
        actor_user_uid=actor_user_uid,
        cleared_credential_values=cleared_credential_values,
        write_stored_credentials=write_stored_credentials,
        account_runtime_models=account_runtime_models,
        start_markets_engine=start_markets_engine,
        provider_get_account_registration=get_account_registration,
        venue=VENUE,
    )


def remove_accounts_keys(
    account_uids: Iterable[str], *, actor_user_uid: str | None = None
) -> list[dict[str, Any]]:
    from alpaca_connectors.account.credentials import cleared_credential_values
    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    return _shared_accounts.remove_accounts_keys(
        account_uids,
        actor_user_uid=actor_user_uid,
        cleared_credential_values=cleared_credential_values,
        account_runtime_models=account_runtime_models,
        start_markets_engine=start_markets_engine,
        ProviderAccountDetails=ProviderAccountDetails,
    )


def build_registered_account_client(registration: dict[str, Any]):
    credentials = resolve_registered_alpaca_credentials(registration)
    return build_alpaca_trading_client(
        credentials=credentials,
        paper=bool(registration["is_paper"]),
    )


def refresh_alpaca_account(
    account_uid: str,
    *,
    client: Any | None = None,
) -> dict[str, Any]:
    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    return _shared_accounts.refresh_account(
        account_uid,
        client=client,
        account_runtime_models=account_runtime_models,
        start_markets_engine=start_markets_engine,
        ProviderAccountDetails=ProviderAccountDetails,
        enum_str=_enum_str,
        provider_build_account_detail_values=build_account_detail_values,
        provider_build_registered_account_client=build_registered_account_client,
        read_account=read_alpaca_account,
        provider_get_account_registration=get_account_registration,
        venue=VENUE,
    )


__all__ = [
    "AccountConfigurations",
    "AlpacaAccountRegistrationResult",
    "AlpacaAccountSnapshot",
    "backfill_account_listing_fields",
    "build_account_balance_values",
    "build_account_detail_values",
    "build_alpaca_trading_client",
    "build_registered_account_client",
    "canonical_identifier_for_position",
    "cash_asset_exists",
    "enabled_account_configurations",
    "ensure_cash_currency_asset",
    "get_account_registration",
    "get_account_registrations",
    "list_account_registrations",
    "plan_alpaca_account",
    "read_alpaca_account",
    "refresh_alpaca_account",
    "remove_account_keys",
    "remove_accounts_keys",
    "register_alpaca_account",
    "resolve_alpaca_asset_record_for_position",
    "read_alpaca_asset_record",
    "read_alpaca_asset_records",
    "resolve_held_assets",
    "HeldAssetResolution",
    "update_account_registration",
]
