"""Offline application weights, one scheduled tick, and a retirement refusal."""

from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from ms_markets_connectors.operations.jobs import configuration_command_args, dispatch_portfolios
from ms_markets_connectors.services.ownership import AccountOwner, OwnerPolicy
from ms_markets_connectors.services.series import PortfolioRunAnswer, PortfolioRunEntry
from ms_markets_connectors.services.transactions import MarketsTransactions
from ms_markets_connectors.services.weights import normalize_observations


@dataclass(frozen=True)
class Configuration:
    uid: str
    account_uid: str
    signal_uid: str
    portfolio_uid: str
    unique_identifier: str


@dataclass(frozen=True)
class Policy:
    configurations: dict[str, Configuration]
    calendar: str = "24/7"
    annualization: int = 365

    def build_configuration(self, configuration_uid):
        # Supply a real Markets strategy, valuation and calendar in an engine run.
        return self.configurations[configuration_uid]


def authorize(config, owner, account):
    if not account or account["uid"] != config.account_uid:
        raise PermissionError
    OwnerPolicy(PermissionError, PermissionError).require_account_owner(account, owner)


def publish(config, owner, account, observations, *, eligible, publish_weights):
    authorize(config, owner, account)
    rows = normalize_observations(observations)
    if any(not weights.keys() <= eligible for weights in rows.values()):
        raise ValueError("Unregistered instrument")
    # Inject services.series.publish_signal_weights in a configured application.
    publish_weights(config.signal_uid, rows, description="Example signal")


def tick(configs, policy, *, run_portfolios, calendar_uid, rebalances, events):
    # Trusted Job input scoped to the authorized configurations for this tick.
    entries = [
        PortfolioRunEntry(policy.build_configuration(c.uid), c.unique_identifier, calendar_uid)
        for c in configs
    ]
    answers = run_portfolios(
        entries, rebalance_output_table=rebalances, event_ledger_output_table=events
    )
    results = {}
    for config, answer in zip(configs, answers, strict=True):
        if not isinstance(answer, BaseException) and (
            answer.portfolio_uid != config.portfolio_uid
            or answer.portfolio_unique_identifier != config.unique_identifier
        ):
            answer = ValueError("Mismatched portfolio")
        results[config.uid] = answer
    return results


def retire(config, owner, account, transactions, end_local):
    authorize(config, owner, account)
    answer = transactions.retire_portfolios([config.portfolio_uid])
    if config.portfolio_uid not in answer.retired:
        return False
    end_local(config.uid)
    return True


if __name__ == "__main__":
    owner = AccountOwner.main_sequence_user(str(uuid4()))
    account = {"uid": str(uuid4()), **owner.column_values()}
    due, other, busy = [
        Configuration(str(uuid4()), account["uid"], str(uuid4()), str(uuid4()), name)
        for name in ("first", "second", "third")
    ]
    policy = Policy({c.uid: c for c in (due, other, busy)})
    send = Mock()
    observations = [{"observed_at": "2026-03-10T00:00:00Z", "weights": {"A": 0.0}}]
    publish(
        policy.build_configuration(due.uid),
        owner,
        account,
        observations,
        eligible={"A"},
        publish_weights=send,
    )
    rows = send.call_args.args[1]
    assert list(rows.values()) == [{"A": 0.0}]
    try:
        publish(
            due,
            owner,
            dict(account, uid=str(uuid4())),
            observations,
            eligible={"A"},
            publish_weights=send,
        )
    except PermissionError:
        pass
    else:
        raise AssertionError("Wrong account accepted")
    send.assert_called_once()

    start = Mock(side_effect=lambda job, uids: (str(uuid4()), configuration_command_args(*uids)))
    job = SimpleNamespace(uid=uuid4())
    result = dispatch_portfolios(
        kind="portfolio",
        job=job,
        configurations=[due, other, busy],
        active={busy.uid},
        preflight_many=lambda configs: {
            c.uid: SimpleNamespace(allowed=True, blockers=[]) for c in configs
        },
        start_run=start,
    )
    start.assert_called_once_with(job, [due.uid, other.uid])
    assert result["skipped"][0]["configuration_uid"] == busy.uid

    answer = PortfolioRunAnswer(due.portfolio_uid, due.unique_identifier, {"values": 1}, True)
    engine = Mock(return_value=[answer, RuntimeError("Missing price")])
    results = tick(
        [due, other],
        policy,
        run_portfolios=engine,
        calendar_uid=str(uuid4()),
        rebalances=Mock(),
        events=Mock(),
    )
    assert results[due.uid].written["values"] == 1
    assert isinstance(results[other.uid], RuntimeError)

    client, end_local = Mock(), Mock()
    registry = MarketsTransactions(lambda: client)
    client.bulk_retire_portfolios.return_value = SimpleNamespace(
        retired=[], failed=[SimpleNamespace(uid=due.portfolio_uid, detail="In use")]
    )
    assert not retire(due, owner, account, registry, end_local)
    end_local.assert_not_called()
    client.bulk_retire_portfolios.return_value = SimpleNamespace(
        retired=[SimpleNamespace(uid=due.portfolio_uid)], failed=[]
    )
    assert retire(due, owner, account, registry, end_local)
    end_local.assert_called_once_with(due.uid)
