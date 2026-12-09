"""
Characterisation of the zone pysystemtrade's IB client stamps prices in.

The bridge's freshness check (``run_system_afts3.stamp_zone``) assumes that
``ibPriceClient._adjust_ib_time_to_local`` turns a UTC-aware intraday timestamp into a
naive timestamp in the machine's local zone, that a daily bar (no zone) passes through
unchanged, and that ``_ib_timestamp_to_datetime`` stamps a midnight daily bar at 23:00
of its date. These tests pin that behaviour for several machine zones and for winter
and summer instants, so an upstream change to how prices are stamped fails here.

Run this file before any move of AFTS3's pysystemtrade pin (spec section 13 C5).
No IB connection is needed: the client methods are called unbound; the only attribute read from
``self`` is ``_adjust_ib_time_to_local``, which a stand-in supplies.
"""

import datetime
import time
from types import SimpleNamespace

import pandas as pd
import pytest

from afts3_bridge.run_system_afts3 import stamp_zone
from sysbrokers.IB.client.ib_price_client import ibPriceClient

ZONES = ["Asia/Singapore", "America/New_York", "Europe/London"]

# winter, summer, and either side of New York's 2026 DST changes (8 March, 1 November)
INSTANTS = [
    "2026-12-08 21:00",
    "2026-07-15 13:30",
    "2026-03-08 06:59",
    "2026-03-08 07:00",
    "2026-11-01 05:59",
    "2026-11-01 06:00",
]


def _client() -> SimpleNamespace:
    # _ib_timestamp_to_datetime reads only self._adjust_ib_time_to_local
    return SimpleNamespace(
        _adjust_ib_time_to_local=lambda ts: ibPriceClient._adjust_ib_time_to_local(
            None, ts
        )
    )


@pytest.fixture
def set_zone(monkeypatch):
    def _set(zone: str) -> None:
        monkeypatch.setenv("TZ", zone)
        time.tzset()

    yield _set
    monkeypatch.undo()
    time.tzset()


@pytest.mark.parametrize("zone", ZONES)
@pytest.mark.parametrize("instant", INSTANTS)
def test_intraday_stamp_is_naive_local_time_in_stamp_zone(set_zone, zone, instant):
    set_zone(zone)
    ts = pd.Timestamp(instant, tz="UTC")

    stamped = ibPriceClient._adjust_ib_time_to_local(None, ts)

    assert stamped.tzinfo is None
    assert stamped == ts.astimezone(stamp_zone()).replace(tzinfo=None)


def test_the_zone_really_changes(set_zone):
    ts = pd.Timestamp("2026-12-08 21:00", tz="UTC")
    results = {}
    for zone in ZONES:
        set_zone(zone)
        results[zone] = ibPriceClient._adjust_ib_time_to_local(None, ts)

    assert results["Asia/Singapore"] == pd.Timestamp("2026-12-09 05:00")
    assert results["America/New_York"] == pd.Timestamp("2026-12-08 16:00")
    assert results["Europe/London"] == pd.Timestamp("2026-12-08 21:00")


@pytest.mark.parametrize("zone", ZONES)
@pytest.mark.parametrize(
    "daily",
    [datetime.datetime(2026, 12, 8, 0, 0), datetime.date(2026, 12, 8)],
    ids=["naive-datetime", "date"],
)
def test_daily_bar_passes_through_unchanged(set_zone, zone, daily):
    set_zone(zone)

    assert ibPriceClient._adjust_ib_time_to_local(None, daily) is daily


@pytest.mark.parametrize("zone", ZONES)
@pytest.mark.parametrize(
    "daily",
    [datetime.datetime(2026, 12, 8), datetime.date(2026, 12, 8)],
    ids=["midnight-datetime", "date"],
)
def test_midnight_daily_bar_is_stamped_at_2300_of_its_date(set_zone, zone, daily):
    set_zone(zone)

    stamped = ibPriceClient._ib_timestamp_to_datetime(_client(), daily)

    assert stamped == pd.Timestamp("2026-12-08 23:00")


@pytest.mark.parametrize("zone", ZONES)
def test_intraday_timestamp_keeps_its_time_through_ib_timestamp_to_datetime(
    set_zone, zone
):
    set_zone(zone)
    ts = pd.Timestamp("2026-07-15 13:30", tz="UTC")

    stamped = ibPriceClient._ib_timestamp_to_datetime(_client(), ts)

    assert stamped == ts.astimezone(stamp_zone()).replace(tzinfo=None)
