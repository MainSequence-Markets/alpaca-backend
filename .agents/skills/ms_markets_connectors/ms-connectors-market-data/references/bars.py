"""One UTC hourly profile. Every hour in the requested window needs a final bar."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from ms_markets_connectors.operations.jobs import configuration_command_args, dispatch_bars
from ms_markets_connectors.providers import Instrument, Provider
from ms_markets_connectors.services.bars import validate_configuration_scope

HOUR = timedelta(hours=1)
FIELDS = ("open", "high", "low", "close", "volume")


class Hourly:
    def __init__(self, feed):
        self.feed = feed

    def bars(self, instruments, *, start, end):
        if start.utcoffset() is None or end.utcoffset() is None or start >= end:
            raise ValueError("Expected an aware, increasing window")
        start, end = start.astimezone(UTC), end.astimezone(UTC)
        if start.minute or start.second or start.microsecond:
            raise ValueError("Start must be on the UTC hour")
        for asset in instruments:
            symbol = asset.price_identifier
            if not symbol or symbol not in self.feed:
                raise LookupError("Missing pricing feed")
            seen = set()
            for opened, values in self.feed[symbol]:
                if opened.utcoffset() is None:
                    raise ValueError("Missing time zone")
                opened = opened.astimezone(UTC)
                closed = opened + HOUR
                if opened < start or closed > end:
                    continue
                if (opened - start) % HOUR:
                    raise ValueError("Off-grid candle")
                seen.add(closed)
                o, h, low, c, volume = map(Decimal, values)
                if not all(x.is_finite() for x in (o, h, low, c, volume)):
                    raise ValueError("Nonfinite candle")
                if not (0 < low <= min(o, c) <= max(o, c) <= h and volume >= 0):
                    raise ValueError("Invalid candle")
                yield {
                    "time_index": closed,
                    "asset_identifier": asset.identifier,
                    "open": o,
                    "high": h,
                    "low": low,
                    "close": c,
                    "volume": volume,
                }
            if len(seen) != (end - start) // HOUR:
                raise ValueError("Missing complete hour")


def update(uid, *, load, sink, start, end):
    # load resolves the authorized provider and the membership for this run.
    source, asset_uids, provider, identifiers = load(uid, start, end)
    validate_configuration_scope(asset_source=source, asset_uids=asset_uids)
    resolved = provider.catalog.resolve(identifiers)
    if set(resolved) != set(identifiers):
        raise LookupError("Missing instrument")
    instruments = list(resolved.values())
    added = 0
    with sink:  # SQLite rolls back the window on a conflict or incomplete coverage.
        sink.execute(
            "CREATE TABLE IF NOT EXISTS hourly (closed TEXT, asset TEXT, "
            "o TEXT, h TEXT, l TEXT, c TEXT, v TEXT, PRIMARY KEY(closed, asset))"
        )
        for row in provider.prices.bars(instruments, start=start, end=end):
            key = row["time_index"].isoformat(), row["asset_identifier"]
            values = tuple(row[name] for name in FIELDS)
            inserted = sink.execute(
                "INSERT INTO hourly VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING",
                (*key, *map(str, values)),
            )
            if inserted.rowcount:
                added += 1
                continue
            previous = sink.execute(
                "SELECT o, h, l, c, v FROM hourly WHERE closed=? AND asset=?", key
            ).fetchone()
            if tuple(map(Decimal, previous)) != values:
                raise ValueError("Conflicting final bar")
    return added


class Catalog:
    def __init__(self, names):
        self.names = names

    def resolve(self, identifiers):
        return {
            key: Instrument(key, key, price_identifier="feed-" + key)
            for key in identifiers
            if key in self.names
        }


if __name__ == "__main__":
    uid, busy = str(uuid4()), str(uuid4())
    start = datetime(2026, 1, 1, tzinfo=UTC)
    end = start + HOUR + HOUR / 2
    candles = [(t, ("2", "3", "1", "2.5", "10")) for t in (start, start + HOUR)]
    feed = {"feed-A": candles, "feed-B": candles}
    members = ["A"]

    def load(uid, start, end):
        provider = Provider(catalog=Catalog(["A", "B"]), prices=Hourly(feed))
        return "account_holdings", None, provider, list(members)

    with closing(sqlite3.connect(":memory:")) as sink:
        assert update(uid, load=load, sink=sink, start=start, end=end) == 1
        members.append("B")
        assert update(uid, load=load, sink=sink, start=start, end=end) == 1
        assert update(uid, load=load, sink=sink, start=start, end=end) == 0
        # A's second hour is staged before the bad B feed is detected.
        conflict = (start, ("2", "3", "1", "2.6", "10"))
        for invalid in [candles[:1], [conflict, candles[1]]]:
            feed["feed-B"] = invalid
            try:
                update(uid, load=load, sink=sink, start=start, end=start + 2 * HOUR)
            except ValueError:
                pass
            else:
                raise AssertionError("Expected failed window")
            assert sink.execute("SELECT COUNT(*) FROM hourly").fetchone() == (2,)
    launched = []

    def start_run(job, selected):
        launched.append(configuration_command_args(selected))
        return SimpleNamespace(job_run_uid=str(uuid4()))

    result = dispatch_bars(
        job=SimpleNamespace(uid=uuid4()), selected=[uid, busy], active={busy}, start_run=start_run
    )
    assert launched == [["--configuration-uid", uid]]
    assert result["skipped"][0]["configuration_uid"] == busy
