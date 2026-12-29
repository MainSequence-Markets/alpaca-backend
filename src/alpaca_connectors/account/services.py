"""Alpaca account registration and refresh services for ms-markets.

Registration accepts credential values a person submitted (``managed``) or the names of two Main
Sequence Secrets to import them from once (``imported``). Either way the keys are stored on the
account's detail row in application-encrypted columns (ADR 0017), and the plaintext never leaves
process memory except into the compiled statement that seals it. Account registration always
resolves held assets and creates the initial holdings snapshot, in one Markets ``registerAccount``
call (ms-markets ADR 0051); later holdings captures remain an independent lifecycle operation.
"""

from __future__ import annotations

import datetime as dt
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any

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
        (lambda: list(client.get_all_positions())) if include_positions else (lambda: []),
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
    """Return whether the canonical cash-currency ``Asset`` already exists."""
    from msm.api.assets import Asset

    return Asset.get_by_unique_identifier(identifier) is not None


def ensure_cash_currency_asset(identifier: str = DEFAULT_CASH_ASSET_IDENTIFIER) -> str:
    """Idempotently ensure one canonical ms-markets currency Asset.

    Cash is an account balance denominated in a shared currency, not an Alpaca catalog asset.
    Consequently this writes only the built-in currency ``AssetType`` and ``Asset`` rows: it never
    creates an ``AlpacaAssetDetails`` or ``CurrencySpot`` row.
    """
    from msm.api.assets import Asset, AssetType
    from msm.constants import ASSET_TYPE_CURRENCY, ASSET_TYPE_CURRENCY_DEFINITION

    currency_identifier = str(identifier).strip().upper()
    if not currency_identifier:
        raise ValueError("A cash currency Asset identifier is required.")
    AssetType.upsert(**ASSET_TYPE_CURRENCY_DEFINITION.as_payload())
    asset = Asset.upsert(
        unique_identifier=currency_identifier,
        asset_type=ASSET_TYPE_CURRENCY,
    )
    return str(asset.unique_identifier)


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
    records = read_alpaca_asset_records(
        trading_client, [_alpaca_lookup_key(position) for position in unknown]
    )
    new_assets: dict[str, Any] = {}
    for position in unknown:
        record = records.get(_alpaca_lookup_key(position))
        if record is None:
            continue
        _validate_alpaca_asset_record_for_position(position=position, alpaca_asset=record)
        identifiers[id(position)] = build_alpaca_unique_identifier(record.alpaca_asset_id)
        new_assets[str(record.alpaca_asset_id)] = record
    return HeldAssetResolution(
        identifiers_by_position_id=identifiers, new_assets=list(new_assets.values())
    )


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
    """Register the Alpaca account and its mandatory initial holdings snapshot.

    Alpaca must accept the credentials, and every non-zero position must resolve by immutable
    Alpaca asset UUID, before anything is written. Then one ``registerAccount`` call (ms-markets
    ADR 0051) writes the Account, every held asset Markets does not know yet, the cash currency
    asset and the holdings snapshot, in one Markets transaction. This project's details rows
    follow: one per new held asset, and the account's, whose keys are sealed by the model's
    encrypted columns in the same upsert as the rest of the row (ADR 0017). Each write is
    idempotent, so a caller that sends the same registration again, or twice at once, succeeds.
    Re-registering an identity that still referenced Main Sequence Secrets from before revision
    0018 replaces them: the managed ones are deleted.

    The existing registration is read once, from this project's details table, right after Alpaca
    has named the account. ``owner`` (ADR 0019) is checked against it before any write: an account
    another owner holds is refused with ``AccountOwnedByAnotherError``. A new registration, or one
    without an owner, records ``owner``; the same owner registers again unchanged. Without
    ``owner`` (the CLI) the recorded owner is left as it is.

    An external person who would become the owner of an account that has none is refused with
    ``AccountInUseError`` while enabled configurations run with its keys (ADR 0022): another
    principal made them, and they would run on the person's keys from then on.
    """
    resolved_credentials, credential_source = resolve_credential_input(credentials)

    # Attach the account runtime (re-entrant per process). Lazy import keeps this module offline.
    from msm.api.accounts import Account
    from msm.repositories.crud import upsert_model

    from alpaca_connectors.holdings.services import (
        register_account_holdings,
        resolve_account_registration_holdings,
    )
    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    runtime = start_markets_engine(models=account_runtime_models())
    context = runtime.context

    trading_client = client or build_alpaca_trading_client(
        credentials=resolved_credentials,
        paper=paper,
    )
    snapshot = read_alpaca_account(trading_client)
    account_model = snapshot.account

    when = snapshot_time or dt.datetime.now(dt.timezone.utc).replace(microsecond=0)
    unique_identifier = build_account_unique_identifier(
        account_number=str(getattr(account_model, "account_number", "")), is_paper=paper
    )
    status = (_enum_str(getattr(account_model, "status", None)) or "").upper()

    from ms_markets_connectors.services.registration import register_snapshot

    existing = _existing_registration(context, unique_identifier)
    account, holdings = register_snapshot(
        existing=existing,
        owner=owner,
        identifier=unique_identifier,
        check_owner=require_owner_may_register,
        in_use=_claimed_account_in_use,
        conflict=AccountInUseError,
        resolve=lambda: resolve_account_registration_holdings(
            trading_client=trading_client,
            positions=snapshot.positions,
            cash=getattr(account_model, "cash", None),
            cash_asset_identifier=cash_asset_identifier,
        ),
        account_values={
            "unique_identifier": unique_identifier,
            "account_name": account_name or unique_identifier,
            "is_paper": paper,
            "account_is_active": status == "ACTIVE",
        },
        register=register_account_holdings,
        upsert_empty=Account.upsert,
        observed_at=when,
    )

    # Detail sidecar row: metadata + current financials + the sealed keys.
    detail_values = build_account_detail_values(
        account=account_model,
        configuration=snapshot.configuration,
        unique_identifier=unique_identifier,
        key_fingerprint=api_key_fingerprint(resolved_credentials.api_key),
        is_paper=paper,
        snapshot_time=when,
        raw_account=snapshot.raw_account,
    )
    detail_values.update(_listing_values(account))
    detail_values.update(
        stored_credential_values(
            resolved_credentials,
            source=credential_source,
            updated_at=when,
            actor_user_uid=actor_user_uid,
        )
    )
    if owner is not None:
        detail_values.update(owner.column_values())
    # On ``account_uid``, so a repeated or concurrent registration of this account updates the
    # same row instead of conflicting.
    upsert_model(
        context,
        model=ProviderAccountDetails,
        values={"account_uid": account.uid, **detail_values},
        conflict_columns=("account_uid",),
    )

    return AlpacaAccountRegistrationResult(
        account_unique_identifier=unique_identifier,
        account_uid=str(account.uid),
        is_paper=paper,
        detail_table=ProviderAccountDetails.__metatable_identifier__,
        holdings_rows=len(holdings.positions),
        credential_source=credential_source,
        registration=_written_registration(account, existing, detail_values),
    )


def _registration_details(context: Any, condition: Any) -> dict[str, Any] | None:
    """One details row matching ``condition``, without the keys (``registration_columns``)."""
    from msm.api.base import operation_result_rows
    from msm.repositories.base import compile_markets_statement, execute_markets_operation
    from sqlalchemy import select

    statement = select(*registration_columns()).where(condition).limit(1)
    rows = operation_result_rows(
        execute_markets_operation(
            compile_markets_statement(statement, context=context, operation="select"),
            context=context,
        )
    )
    return rows[0] if rows else None


def _existing_registration(context: Any, unique_identifier: str) -> dict[str, Any] | None:
    """The details row already recorded for this Alpaca account identity, if any.

    It carries what registration checks, the owner (ADR 0019) and Secret references from before
    revision 0018, so this one read of this project's table is the only one. Markets is read only
    for an external person's claim of an account without a details row
    (``_claimed_account_in_use``).
    """
    return _registration_details(
        context,
        ProviderAccountDetails.__table__.c.account_unique_identifier == unique_identifier,
    )


def _claimed_account_in_use(existing: dict[str, Any] | None, unique_identifier: str) -> bool:
    """Whether enabled configurations run on the account an external person would claim.

    Without a details row the Account can still exist, from a registration removed earlier, and
    configurations can still name it, so Markets is asked for it by identity.
    """
    if existing is not None:
        account_uid = existing.get("account_uid")
    else:
        from msm.api.accounts import Account

        account = Account.get_by_unique_identifier(unique_identifier)
        account_uid = account.uid if account is not None else None
    return account_uid is not None and bool(enabled_account_configurations(account_uid))


@dataclass(frozen=True)
class AccountConfigurations:
    """The enabled configurations that run with one account's keys (ADR 0022)."""

    bar_uids: tuple[str, ...] = ()

    def __bool__(self) -> bool:
        return bool(self.bar_uids)

    def __len__(self) -> int:
        return len(self.bar_uids)


def enabled_account_configurations(account_uid: uuid.UUID | str) -> AccountConfigurations:
    """The bar configurations that run with the account's keys: those still ``enabled``."""
    from alpaca_connectors.market_data.configurations import bar_configurations_for_account

    return AccountConfigurations(
        bar_uids=tuple(
            str(configuration.uid)
            for configuration in bar_configurations_for_account(account_uid)
            if configuration.enabled
        ),
    )


def _written_registration(
    account: Any, existing: dict[str, Any] | None, detail_values: dict[str, Any]
) -> dict[str, Any]:
    """The registration as just written, without the keys: what a registration read answers."""
    from metatables import EncryptedString

    sealed = {
        column.key
        for column in ProviderAccountDetails.__table__.columns
        if isinstance(column.type, EncryptedString)
    }
    detail = {
        **(existing or {}),
        **{key: value for key, value in detail_values.items() if key not in sealed},
        "account_uid": str(account.uid),
        "credentials_stored": True,
    }
    return _registration_row(account.model_dump(mode="json"), detail)


def plan_alpaca_account(
    *,
    credentials: AlpacaCredentialInput,
    paper: bool = True,
    cash_asset_identifier: str = DEFAULT_CASH_ASSET_IDENTIFIER,
    client: Any | None = None,
    asset_resolver: Callable[[Any], str | None] | None = None,
) -> dict[str, Any]:
    """Read-only dry run: resolve the account + holdings without writing anything.

    Attaches the runtime for read-only identity checks. Missing provider-native assets are reported
    as planned registrations; no asset, account, or holdings row is written, and the keys are
    stored only by execution.
    """
    resolved_credentials, credential_source = resolve_credential_input(credentials)

    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    start_markets_engine(models=account_runtime_models())

    trading_client = client or build_alpaca_trading_client(
        credentials=resolved_credentials,
        paper=paper,
    )
    snapshot = read_alpaca_account(trading_client)
    account_model = snapshot.account
    unique_identifier = build_account_unique_identifier(
        account_number=str(getattr(account_model, "account_number", "")), is_paper=paper
    )
    resolution = None
    active_asset_resolver = asset_resolver
    if active_asset_resolver is None:
        resolution = resolve_held_assets(
            trading_client=trading_client, positions=snapshot.positions
        )
        identifiers_by_position_id = resolution.identifiers_by_position_id
        active_asset_resolver = lambda position: identifiers_by_position_id.get(id(position))

    cash_identifier = str(cash_asset_identifier).strip().upper()
    cash_asset_identifiers_to_ensure = (
        [] if cash_asset_exists(cash_identifier) else [cash_identifier]
    )
    rows, unresolved_symbols = build_account_holdings_rows(
        positions=snapshot.positions,
        cash=getattr(account_model, "cash", None),
        resolve_asset=active_asset_resolver,
        currency_identifier=cash_identifier,
    )
    assets_to_register = sorted(
        str(asset.alpaca_asset_id) for asset in (resolution.new_assets if resolution else [])
    )
    return {
        "account_unique_identifier": unique_identifier,
        "account_number": getattr(account_model, "account_number", None),
        "status": _enum_str(getattr(account_model, "status", None)),
        "is_paper": paper,
        "credential_source": credential_source,
        "equity": getattr(account_model, "equity", None),
        "cash": getattr(account_model, "cash", None),
        "would_write_holdings": len(rows),
        "unresolved_symbols": unresolved_symbols,
        "alpaca_asset_ids_to_register": assets_to_register,
        "cash_asset_identifiers_to_ensure": cash_asset_identifiers_to_ensure,
    }


def get_account_registration(account_uid: str) -> dict[str, Any] | None:
    """Return the ms-markets Account merged with its Alpaca detail row.

    The row never carries the encrypted key columns, only the ``credentials_stored`` flag;
    :func:`alpaca_connectors.account.credentials.read_registered_alpaca_credentials` reads the
    keys when an Alpaca client is built.
    """
    from msm.api.accounts import Account

    from alpaca_connectors.markets_api import all_together
    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    runtime = start_markets_engine(models=account_runtime_models())
    # The Markets account and this application's detail row are read together (issue #46).
    account, detail = all_together(
        lambda: Account.get_by_uid(account_uid),
        lambda: _registration_details(
            runtime.context, ProviderAccountDetails.__table__.c.account_uid == account_uid
        ),
    )
    if account is None or detail is None:
        return None
    return _registration_row(account.model_dump(mode="json"), detail)


def get_account_registrations(account_uids: Iterable[str]) -> dict[str, dict[str, Any]]:
    """The registrations of several accounts, keyed by the uid as given (issue #46).

    One details read for all of them (``account_uid IN``) and their Accounts from Markets in
    batches, never a read per account. An account without both is absent, as
    :func:`get_account_registration` answers None for it.
    """
    from msm.api.accounts import Account
    from msm.api.base import operation_result_rows
    from msm.repositories.base import compile_markets_statement, execute_markets_operation
    from sqlalchemy import select

    from alpaca_connectors.markets_api import read_in_batches
    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    requested = {str(uid): str(uuid.UUID(str(uid))) for uid in account_uids}
    runtime = start_markets_engine(models=account_runtime_models())
    details = ProviderAccountDetails.__table__
    statement = select(*registration_columns()).where(
        details.c.account_uid.in_([uuid.UUID(uid) for uid in set(requested.values())])
    )
    rows = operation_result_rows(
        execute_markets_operation(
            compile_markets_statement(statement, context=runtime.context, operation="select"),
            context=runtime.context,
        )
    )
    accounts = {
        str(account.uid): account.model_dump(mode="json")
        for account in read_in_batches(
            lambda batch: Account.filter(uid__in=batch, limit=len(batch)),
            [str(row["account_uid"]) for row in rows],
        )
    }
    registrations = {
        str(row["account_uid"]): _registration_row(accounts[str(row["account_uid"])], row)
        for row in rows
        if str(row["account_uid"]) in accounts
    }
    return {
        given: registrations[canonical]
        for given, canonical in requested.items()
        if canonical in registrations
    }


def _listing_values(account: Any) -> dict[str, Any]:
    """The Markets Account fields copied onto the details row for the listing (revision 0019)."""
    return {
        "account_name": getattr(account, "account_name", None),
        "account_is_active": getattr(account, "account_is_active", None),
    }


def _registration_row(account: dict[str, Any] | None, detail: dict[str, Any]) -> dict[str, Any]:
    """A registration: the Markets Account merged with its Alpaca details row.

    Detail columns win except the listing copies, where the Account's own values are current.
    Without the Account (never expected: the details row cascades with it) the copies stand in.
    """
    account_uid = str(detail.get("account_uid"))
    core = dict(account or {})
    return {
        "unique_identifier": detail.get("account_unique_identifier"),
        **core,
        **detail,
        **{key: core[key] for key in ("account_name", "account_is_active") if key in core},
        "uid": account_uid,
        "account_uid": account_uid,
    }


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
    """Return paginated Alpaca registrations, excluding unrelated ms-markets Accounts.

    Pages, filters, searches and orders on this project's details table, which carries the
    account identifier, paper flag and copies of the Account's name and active flag; the page's
    Accounts are then read from Markets in one batch (ms-markets ADR 0047, decision 4).
    ``owner`` keeps only the registrations recorded for that exact owner pair (ADR 0019), and
    ``uids`` only those accounts (issue #46).
    """
    from msm.api.accounts import Account
    from msm.api.base import operation_result_rows
    from msm.repositories.base import compile_markets_statement, execute_markets_operation
    from sqlalchemy import func, or_, select

    from alpaca_connectors.markets_api import read_in_batches
    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    runtime = start_markets_engine(models=account_runtime_models())
    details = ProviderAccountDetails.__table__
    statement = select(*registration_columns())
    if uids is not None:
        statement = statement.where(
            details.c.account_uid.in_([uuid.UUID(str(uid)) for uid in uids])
        )
    if active is not None:
        statement = statement.where(details.c.account_is_active == active)
    if is_paper is not None:
        statement = statement.where(details.c.is_paper == is_paper)
    if owner is not None:
        statement = statement.where(
            details.c[OWNER_GATEWAY_COLUMN] == owner.gateway_uid,
            details.c[OWNER_USER_COLUMN] == owner.user_uid,
        )
    if search:
        pattern = f"%{search.strip()}%"
        statement = statement.where(
            or_(
                details.c.account_name.ilike(pattern),
                details.c.account_unique_identifier.ilike(pattern),
            )
        )
    count_statement = select(func.count().label("count")).select_from(statement.subquery())
    descending = ordering.startswith("-")
    ordering_key = ordering.removeprefix("-")
    ordering_columns = {
        "account_name": details.c.account_name,
        "unique_identifier": details.c.account_unique_identifier,
    }
    if ordering_key not in ordering_columns:
        raise ValueError(f"Unsupported account ordering {ordering!r}.")
    ordering_column = ordering_columns[ordering_key]
    ordering_expression = ordering_column.desc() if descending else ordering_column.asc()
    page_statement = statement.order_by(ordering_expression, details.c.account_uid.asc())
    page_statement = page_statement.limit(limit).offset(offset)
    page_operation = compile_markets_statement(
        page_statement,
        context=runtime.context,
        operation="select",
    )
    count_operation = compile_markets_statement(
        count_statement,
        context=runtime.context,
        operation="select",
    )
    detail_rows = operation_result_rows(
        execute_markets_operation(page_operation, context=runtime.context)
    )
    count_rows = operation_result_rows(
        execute_markets_operation(count_operation, context=runtime.context)
    )
    total = int(count_rows[0].get("count", 0)) if count_rows else 0
    accounts = {
        str(account.uid): account.model_dump(mode="json")
        for account in read_in_batches(
            lambda batch: Account.filter(uid__in=batch, limit=len(batch)),
            [str(row["account_uid"]) for row in detail_rows],
        )
    }
    registrations = [
        _registration_row(accounts.get(str(row["account_uid"])), row) for row in detail_rows
    ]
    return registrations, total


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
    from msm.api.accounts import Account
    from msm.repositories.crud import update_model

    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    if credential_values is not None and credential_secret_names is not None:
        raise ValueError("Provide either credential values or Secret names, not both.")
    current = get_account_registration(account_uid)
    if current is None:
        raise LookupError(f"Alpaca account registration {account_uid!s} does not exist.")
    runtime = start_markets_engine(models=account_runtime_models())
    account_values = {
        key: value
        for key, value in {
            "account_name": account_name,
            "account_is_active": account_is_active,
        }.items()
        if value is not None
    }
    if account_values:
        account = Account.update(account_uid, account_values)
        update_model(
            runtime.context,
            model=ProviderAccountDetails,
            uid=account_uid,
            values=_listing_values(account),
        )

    credential_input: AlpacaCredentialInput | None = credential_values or credential_secret_names
    if credential_input is not None:
        credentials, credential_source = resolve_credential_input(credential_input)
        _require_registered_alpaca_account(credentials, current)
        write_stored_credentials(
            runtime.context,
            account_uid=account_uid,
            values=stored_credential_values(
                credentials,
                source=credential_source,
                updated_at=dt.datetime.now(dt.timezone.utc).replace(microsecond=0),
                actor_user_uid=actor_user_uid,
            ),
        )

    updated = get_account_registration(account_uid)
    if updated is None:
        raise RuntimeError("Updated account registration could not be read back.")
    return updated


def remove_account_keys(account_uid: str, *, actor_user_uid: str | None = None) -> dict[str, Any]:
    """Clear the account's keys; its owner, account, history, portfolios and feeds stay.

    Nothing is disabled or blocked: a run without keys fails with the ordinary error until the
    owner registers keys again (ADR 0028, decision 8).
    """
    from alpaca_connectors.account.credentials import (
        cleared_credential_values,
        write_stored_credentials,
    )
    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    current = get_account_registration(account_uid)
    if current is None:
        raise LookupError(f"Alpaca account registration {account_uid!s} does not exist.")
    runtime = start_markets_engine(models=account_runtime_models())
    write_stored_credentials(
        runtime.context,
        account_uid=account_uid,
        values=cleared_credential_values(
            updated_at=dt.datetime.now(dt.timezone.utc).replace(microsecond=0),
            actor_user_uid=actor_user_uid,
        ),
    )
    return {"account_uid": str(account_uid), "keys_removed": True}


def remove_accounts_keys(
    account_uids: Iterable[str], *, actor_user_uid: str | None = None
) -> list[dict[str, Any]]:
    """Clear the keys of several accounts in one update statement (issue #46).

    What :func:`remove_account_keys` does for one account; the caller has read the selected
    registrations already (``get_account_registrations``), so nothing is read again here.
    """
    from msm.repositories.base import compile_markets_statement, execute_markets_operation
    from sqlalchemy import update

    from alpaca_connectors.account.credentials import cleared_credential_values
    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    selected = [str(uid) for uid in account_uids]
    runtime = start_markets_engine(models=account_runtime_models())
    table = ProviderAccountDetails.__table__
    values = cleared_credential_values(
        updated_at=dt.datetime.now(dt.timezone.utc).replace(microsecond=0),
        actor_user_uid=actor_user_uid,
    )
    statement = (
        update(ProviderAccountDetails)
        .where(table.c.account_uid.in_([uuid.UUID(uid) for uid in dict.fromkeys(selected)]))
        .values({getattr(ProviderAccountDetails, key): value for key, value in values.items()})
    )
    execute_markets_operation(
        compile_markets_statement(statement, context=runtime.context, operation="update"),
        context=runtime.context,
    )
    return [{"account_uid": uid, "keys_removed": True} for uid in selected]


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
    """Refresh account metadata and balances without creating a holdings snapshot."""
    from msm.api.accounts import Account
    from msm.repositories.crud import update_model

    from alpaca_connectors.runtime import account_runtime_models, start_markets_engine

    registration = get_account_registration(account_uid)
    if registration is None:
        raise LookupError(f"Alpaca account registration {account_uid!s} does not exist.")
    active_client = client or build_registered_account_client(registration)
    snapshot = read_alpaca_account(active_client, include_positions=False)
    if str(getattr(snapshot.account, "id", "")) != str(registration["alpaca_account_id"]):
        raise ValueError(
            "The stored keys resolve to a different Alpaca account than the registered row."
        )
    runtime = start_markets_engine(models=account_runtime_models())
    status = (_enum_str(getattr(snapshot.account, "status", None)) or "").upper()
    account = Account.update(account_uid, account_is_active=(status == "ACTIVE"))
    values = build_account_detail_values(
        account=snapshot.account,
        configuration=snapshot.configuration,
        unique_identifier=str(registration["unique_identifier"]),
        key_fingerprint=str(registration["api_key_fingerprint"]),
        is_paper=bool(registration["is_paper"]),
        snapshot_time=dt.datetime.now(dt.timezone.utc).replace(microsecond=0),
        raw_account=snapshot.raw_account,
    )
    values.update(_listing_values(account))
    update_model(
        runtime.context,
        model=ProviderAccountDetails,
        uid=account_uid,
        values=values,
    )
    refreshed = get_account_registration(account_uid)
    if refreshed is None:
        raise RuntimeError("Refreshed account registration could not be read back.")
    return refreshed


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
