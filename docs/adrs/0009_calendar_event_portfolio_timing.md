# ADR: Calendar-Event Portfolio Timing And Valuation Ownership

## Status

Accepted

Amended on 2026-11-18 for
[issue #39](https://github.com/MainSequence-Markets/alpaca-connectors/issues/39): a portfolio run
first runs its bars configuration's update, so a run started right after new weights has the new
assets' prices. The rest of execution is as below.

Amended on 2026-11-18 for
[issue #41](https://github.com/MainSequence-Markets/alpaca-connectors/issues/41): a rebalance
configuration chooses its strategy, `calendar_event_signal` as below or `immediate_signal`.
`immediate_signal` is ms-markets' `ImmediateSignal` as released, executing each signal observation
at its original timestamp with no calendar-event dependency, not the relabelled implementation
this ADR removed: a portfolio created with weights an application provides has weights from its
first run, instead of none until its first calendar event. Valuation is unchanged: portfolio values
stay at the valuation source's timestamps. Revision 0031 widens the strategy check, and the
provided-weights create can give its rebalance configuration inline.

## Context

The first portfolio implementation used `ImmediateSignal`, relabeled daily valuation observations
to calendar closes in a connector-owned `PortfoliosDataNode` subclass, and widened the initial
valuation read through another local override. That mixed signal observation time, portfolio
execution time, and valuation time. It could also leave midnight observations in canonical
portfolio history.

`ms-markets` 1.0.13 provides the required temporal architecture: persisted
`PortfolioCalendarEvents`, `CalendarEventSignal`, `PortfolioRebalance`, bounded
`ValuationAlignmentPolicy`, and canonical `PortfolioWeights` and `PortfoliosDataNode` behavior.

## Decision

The connector requires `ms-markets>=1.0.14` and `mainsequence>=8.1.8`, and uses the released
pipeline directly:

```text
Persisted Calendar ─> PortfolioCalendarEvents ─┐
ETF Weight Signal ─────────────────────────────┴> CalendarEventSignal
                                                └> PortfolioRebalance
                                                   └> PortfolioWeights

Alpaca Bars ─> persistent InterpolatedPrices ─────┐
PortfolioWeights ─────────────────────────────────┴> PortfoliosDataNode
```

The Rebalance Configuration owns economic execution timing:

- canonical calendar identifier;
- session label;
- market-open or market-close event;
- signed event offset in seconds;
- every-session or weekly cadence; and
- calendar-local weekday for weekly cadence.

The Portfolio Configuration owns valuation behavior: valuation column, maximum permitted price
staleness, missing-value policy, interpolation settings, and commission fee. The Main Sequence Job
continues to own only operational schedule and compute settings. A Job schedule determines when a
calculation is attempted; it does not define the historical market timestamp at which a rebalance
is recorded.

At each eligible persisted calendar event, `CalendarEventSignal` selects the latest signal
observation at or before that event. The signal timestamp remains the provider observation time and
is not rewritten. The executed weights use the configured calendar event timestamp. Actual stored
session boundaries, including early closes and timezone transitions, are authoritative.

Valuation alignment may select the latest known price at a real portfolio observation only within
the configured maximum staleness. It never creates timestamps or extends the output to the current
time. Persistent `InterpolatedPrices` remains a required input because it defines the valuation
series used by the portfolio; bounded alignment is a separate validity check. Every asset in the
interpolation scope carries the Rebalance Configuration's calendar identifier explicitly. A bare
asset identifier would default to a `24/7` calendar in ms-markets and would incorrectly materialize
daily observations at 23:59 UTC instead of the configured exchange session event.

Existing connector Rebalance Configuration rows are migrated to NYSE regular-session market close,
zero offset, every session. The local timestamp-remapping and initial-lookback subclasses are
deleted. Existing legacy midnight portfolio observations are historical data and require the
released ms-markets timestamp-repair workflow before they should be treated as canonical history.

The first integration against 1.0.7 exposed an upstream `timedelta` serialization defect during
PortfolioWeights hashing. [MainSequenceMarkets issue
5](https://github.com/MainSequence-Markets/MainSequenceMarkets/issues/5) was fixed in 1.0.8 by
requiring Main Sequence SDK 8.1.7, which canonically serializes duration-bearing updater
configuration. Version 1.0.10 retained that runtime fix and repaired set-based seed reads for
multi-dimensional signal storage. Version 1.0.11 normalizes time-index and timestamp columns to
nanosecond UTC before publication, preventing values such as `open_time` from being serialized
with the wrong datetime unit. Version 1.0.12 scopes strict valuation coverage to assets that are
actually held or cross a real entry/exit boundary: a zero-to-zero signal constituent no longer
requires a fresh price, while entries and liquidations still do. Version 1.0.13 makes
`asset_identifier` the canonical interpolation-scope key and removes out-of-range seed weights
before enforcing unique `(time_index, asset_identifier)` coordinates. The connector uses Main
Sequence SDK 8.1.8 and upgrades both lower bounds together before repairing and replaying legacy
rows.

## Consequences

- signal observation, rebalance execution, and valuation timestamps have separate owners;
- a signal observed after the configured close becomes eligible at the next configured event;
- a portfolio has no weights before its first configured event at or after its first signal
  observation; a run before it succeeds and its summary gives the event's time (amended for
  issue #41). The configuration, the provided-weights create, the weights route and the run
  history answer that time, and when the latest weights take effect, as fields, and a sync whose
  portfolios only wait for it defers its allocation instead of failing (amended for issue #48);
- early closes are represented by their actual persisted close times;
- Job crontab timezone cannot change portfolio economic timestamps;
- no connector code monkeypatches or subclasses canonical ms-markets portfolio valuation logic;
- `PortfolioRebalanceStateStorage`, `PortfolioWeightsStorage`, and `PortfoliosStorage` are distinct
  stages that can be inspected independently; and
- `ImmediateSignal` is no longer exposed by this connector workflow (superseded by the issue #41
  amendment: it is exposed again, as released by ms-markets, as `immediate_signal`).

## Acceptance Criteria

- Rebalance Configuration CRUD round-trips every calendar-event field.
- Portfolio Configuration CRUD round-trips bounded valuation-alignment fields and stores no Job
  schedule values.
- Execution explicitly updates interpolation, calendar events, rebalance state, weights, and
  portfolio valuation without rerunning signal extraction or raw bars. (Amended for issue #39:
  it first runs its bars configuration's update.)
- New weights use persisted market-event timestamps and new portfolio values use valuation-source
  timestamps; neither uses midnight normalization.
- The project migration upgrades existing configuration rows without losing their Job or Portfolio
  relationships.
