"""Signal weights, portfolio weights and portfolio values are Markets' published series (ADR 0031).

This application reaches them only through the ``markets_api`` composites over the ms-markets
recipes (ms-markets ADR 0060), faked here at that boundary, and never through a table of its own.
"""

from __future__ import annotations

import ast
import datetime as dt
import functools
from pathlib import Path

import pandas as pd

SRC = Path(__file__).resolve().parents[1] / "src" / "alpaca_connectors"
AT = dt.datetime(2026, 11, 18, 21, tzinfo=dt.UTC)


def _weights_frame(rows):
    """``weights_as_of``'s answer: indexed by time, portfolio and asset, a ``weight`` column."""
    if not rows:
        return pd.DataFrame()
    return pd.DataFrame(
        rows, columns=["time_index", "portfolio_identifier", "asset_identifier", "weight"]
    ).set_index(["time_index", "portfolio_identifier", "asset_identifier"])


def test_the_sync_sizes_with_the_weights_markets_answers(recipes) -> None:
    from alpaca_connectors.holdings.allocation import read_portfolio_weights

    recipes.answer("weights_as_of", _weights_frame([(AT, "P1", "ALPACA::a", 1.0)]))
    assert read_portfolio_weights(["P1", "P1", "P2"], at=AT) == {"P1": {"ALPACA::a": 1.0}}
    assert recipes.calls == [("weights_as_of", {"portfolio_identifiers": ["P1", "P2"], "at": AT})]
    # Nothing to read, no call.
    assert read_portfolio_weights([], at=AT) == {}
    assert len(recipes.calls) == 1


def test_an_account_delete_removes_only_the_private_ledger_and_rebalance_state(recipes) -> None:
    from alpaca_connectors.account.deletion import delete_portfolio_series
    from alpaca_connectors.instances import (
        AlpacaPortfolioEventLedgerStorage,
        AlpacaPortfolioRebalanceStateStorage,
    )

    recipes.answer("delete_private_series", {})
    delete_portfolio_series(["ALPACA_PORTFOLIO__A"])
    # Markets deletes the portfolio's weights and values with the Portfolio (ADR 0031).
    assert recipes.calls == [
        (
            "delete_private_series",
            {
                # The ledger first: it and the rebalance state reference the Portfolio.
                "tables": [AlpacaPortfolioEventLedgerStorage, AlpacaPortfolioRebalanceStateStorage],
                "portfolios": ["ALPACA_PORTFOLIO__A"],
            },
        )
    ]


# ------------------------------------------------------------------------------------------------
# Nothing else reaches the published series
# ------------------------------------------------------------------------------------------------
_RETIRED_INSTANCES = {
    "AlpacaSignalWeightsStorage",
    "AlpacaPortfolioWeightsStorage",
    "AlpacaPortfoliosStorage",
}


@functools.cache
def _python_files() -> list[tuple[str, ast.Module]]:
    return [
        (path.relative_to(SRC).as_posix(), ast.parse(path.read_text()))
        for path in sorted(SRC.rglob("*.py"))
        if not path.relative_to(SRC).as_posix().startswith("migrations/versions/")
    ]


def _names(tree: ast.Module) -> list[tuple[int, str]]:
    """Every name a module uses, reads an attribute of, or imports, with its line."""
    found: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            found.append((node.lineno, node.id))
        elif isinstance(node, ast.Attribute):
            found.append((node.lineno, node.attr))
        elif isinstance(node, ast.alias):
            found.append((node.lineno, node.name))
        elif isinstance(node, ast.ImportFrom):
            found.append((node.lineno, node.module or ""))
    return found


def test_the_three_series_instances_are_gone() -> None:
    """Revision 0033 dropped them; only the revisions name their tables (ADR 0031)."""
    from alpaca_connectors.migrations import all_project_metatable_models

    violations = [
        f"{relative}:{line} {name}"
        for relative, tree in _python_files()
        for line, name in _names(tree)
        if name in _RETIRED_INSTANCES
    ]
    assert violations == [], violations
    names = {model.__table__.name for model in all_project_metatable_models()}
    assert (
        not {
            "alpaca_connectors__signalweightsts__main",
            "alpaca_connectors__portfolioweightsts__main",
            "alpaca_connectors__portfoliosts__main",
        }
        & names
    )


def test_only_the_markets_api_composites_call_the_recipes() -> None:
    series = {"SignalWeightsSeries", "PortfolioWeightsSeries", "PortfolioValuesSeries"}
    violations = [
        f"{relative}:{line} {name}"
        for relative, tree in _python_files()
        if relative != "markets_api.py"
        for line, name in _names(tree)
        if name.startswith("msm_portfolios.recipes") or name in series
    ]
    assert violations == [], violations


def test_nothing_registers_with_or_shares_to_markets() -> None:
    """Decision 3: no catalog registration, no second namespace, no access or move tooling."""
    forbidden = {
        "PortfolioDatasets",
        "msm_portfolios.api.datasets",
        "register_portfolio_datasets",
        "register_signal_dataset",
        "share_with_markets",
        "MARKETS_INSTANCES_NAMESPACE",
        "__metatable_namespaces__",
        "grant_markets_access",
        "markets_instances_report",
        "SeriesHistoryPublish",
        "TableSeriesMove",
        "PortfolioSeriesMove",
        "SignalSeriesMove",
    }
    violations = [
        f"{relative}:{line} {name}"
        for relative, tree in _python_files()
        for line, name in _names(tree)
        if name in forbidden
    ]
    assert violations == [], violations
    for removed in (
        "operations/markets_access.py",
        "portfolios/datasets.py",
        "portfolios/signal_history.py",
        "operations/instance_backfill.py",
        "cli/instances.py",
    ):
        assert not (SRC / removed).exists(), removed
