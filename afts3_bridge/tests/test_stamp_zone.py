"""
Tests of the stamp-zone check: one time zone, the private config's price_stamp_timezone,
for every pysystemtrade process on this machine. pysystemtrade stamps IB's intraday bars
in the local zone of the process that writes them (test_stamp_zone_characterisation), so
a price update and a hook in different zones would date the same bar differently.

No test connects to IB or MongoDB: the config is pysystemtrade's Config, built from a
dict or read from a private config in a temporary folder, and no dataBlob is built.
"""

import datetime
import time
import zoneinfo

import pandas as pd
import pytest
from dateutil import tz

from syscore.exceptions import missingData
from sysdata.config.configdata import Config
from sysdata.config.production_config import get_production_config

from afts3_bridge import run_system_afts3
from afts3_bridge.targets import (
    AFTS3TargetsError,
    stamp_instants,
    stamp_zone_check_instants,
    stamp_zone_problem,
)

UTC = datetime.timezone.utc
NEW_YORK = zoneinfo.ZoneInfo("America/New_York")
SINGAPORE = zoneinfo.ZoneInfo("Asia/Singapore")
LONDON = zoneinfo.ZoneInfo("Europe/London")
# UTC-5 all year: New York's offset in winter, an hour off it in summer
PANAMA = zoneinfo.ZoneInfo("America/Panama")
REFUSED = "Stamp-zone check refused: "
# What every refusal ends with: how to put the process in the configured zone
WHAT_TO_DO = (
    "every pysystemtrade process on this machine must run in the zone "
    "price_stamp_timezone names",
    "TZ=",
    "docs/runbooks/pst-daily-cycle.md",
)

# Monday 2 November 2026, 19:00 in New York, the day after New York left daylight
# saving time (1 November): UTC-5 there and in Panama
NOW = datetime.datetime(2026, 11, 3, 0, 0, tzinfo=UTC)
# Friday 30 October 2026, 23:00 in New York (UTC-4), the daily bar's stamp: UTC-5 in
# Panama
FRIDAY_STAMP = datetime.datetime(2026, 10, 31, 3, 0, tzinfo=UTC)
WINTER = datetime.datetime(2026, 12, 8, 21, 0, tzinfo=UTC)
SUMMER = datetime.datetime(2026, 7, 15, 13, 30, tzinfo=UTC)
# Either side of New York's 2026 daylight-saving changes (8 March, 1 November)
DST_EDGES = [
    datetime.datetime(2026, 3, 8, 6, 59, tzinfo=UTC),
    datetime.datetime(2026, 3, 8, 7, 0, tzinfo=UTC),
    datetime.datetime(2026, 11, 1, 5, 59, tzinfo=UTC),
    datetime.datetime(2026, 11, 1, 6, 0, tzinfo=UTC),
]


def assert_refusal(problem, *fragments: str):
    assert problem is not None
    assert problem.startswith(REFUSED)
    for fragment in fragments + WHAT_TO_DO:
        assert fragment in problem, (fragment, problem)


@pytest.fixture
def set_zone(monkeypatch):
    # The process's own zone, as launchd, cron or a shell's TZ sets it
    def _set(zone: str) -> None:
        monkeypatch.setenv("TZ", zone)
        time.tzset()

    yield _set
    monkeypatch.undo()
    time.tzset()


def test_a_missing_key_is_refused():
    problem = stamp_zone_problem(None, SINGAPORE, [WINTER])
    assert_refusal(problem, "price_stamp_timezone is not set in the private config")


@pytest.mark.parametrize(
    "configured",
    ["Asia/Singapur", "America", "", " Asia/Singapore", "/etc/localtime", 8, True, []],
    ids=repr,
)
def test_an_unknown_key_is_refused(configured):
    problem = stamp_zone_problem(configured, SINGAPORE, [WINTER])
    assert_refusal(
        problem,
        "price_stamp_timezone %r is not a known time zone" % (configured,),
        "an IANA name",
    )


@pytest.mark.parametrize(
    "configured, local_zone",
    [
        ("Asia/Singapore", SINGAPORE),
        ("America/New_York", NEW_YORK),
        ("Europe/London", LONDON),
        # Other names, the same offsets at every instant: the stamps are the same
        ("Etc/GMT-8", SINGAPORE),
        ("America/Toronto", NEW_YORK),
    ],
)
def test_matching_offsets_pass(configured, local_zone):
    instants = [NOW, FRIDAY_STAMP, WINTER, SUMMER] + DST_EDGES
    assert stamp_zone_problem(configured, local_zone, instants) is None


@pytest.mark.parametrize(
    "zone", ["Asia/Singapore", "America/New_York", "Europe/London"]
)
def test_the_process_s_own_zone_matches_when_it_runs_in_the_configured_one(
    set_zone, zone
):
    set_zone(zone)
    instants = [NOW, FRIDAY_STAMP, WINTER, SUMMER] + DST_EDGES
    assert stamp_zone_problem(zone, tz.tzlocal(), instants) is None
    assert stamp_zone_problem(zone, run_system_afts3.stamp_zone(), instants) is None


@pytest.mark.parametrize(
    "configured, local_zone, local_offset, configured_offset",
    [
        ("Asia/Singapore", LONDON, "UTC+0000", "UTC+0800"),
        ("Asia/Singapore", zoneinfo.ZoneInfo("UTC"), "UTC+0000", "UTC+0800"),
        ("America/New_York", SINGAPORE, "UTC+0800", "UTC-0500"),
        ("Europe/London", NEW_YORK, "UTC-0500", "UTC+0000"),
    ],
)
def test_an_offset_differing_now_is_refused(
    configured, local_zone, local_offset, configured_offset
):
    problem = stamp_zone_problem(configured, local_zone, [WINTER])
    assert_refusal(
        problem,
        "the process's local time zone is not price_stamp_timezone %r" % configured,
        "at 2026-12-08 21:00:00 UTC the process's local zone is %s" % local_offset,
        "and %s is %s" % (configured, configured_offset),
    )


def test_a_process_under_cron_s_utc_is_refused(set_zone):
    # launchd and cron start processes without the login shell's zone
    set_zone("UTC")
    problem = stamp_zone_problem("Asia/Singapore", run_system_afts3.stamp_zone(), [NOW])
    assert_refusal(problem, "the process's local zone is UTC+0000 (UTC)")


def test_an_offset_differing_only_at_a_stamp_s_date_across_daylight_saving_is_refused():
    # Panama keeps New York's winter offset all year: the offsets agree at the time
    # now, the Monday after New York's change, and differ at Friday's stamp, before it
    assert stamp_zone_problem("America/New_York", PANAMA, [NOW]) is None

    problem = stamp_zone_problem("America/New_York", PANAMA, [NOW, FRIDAY_STAMP])
    assert_refusal(
        problem,
        "at 2026-10-31 03:00:00 UTC the process's local zone is UTC-0500 (EST) and "
        "America/New_York is UTC-0400 (EDT); offsets differ at 1 of 2 instants checked",
    )
    # Only the instant that differs is named
    assert "2026-11-03" not in problem


def test_the_first_differing_instant_and_the_count_are_named():
    # Readable over hundreds of instants: the first that differs, and how many do
    problem = stamp_zone_problem(
        "America/New_York", PANAMA, [WINTER, SUMMER, FRIDAY_STAMP, SUMMER]
    )
    assert_refusal(
        problem,
        "at 2026-07-15 13:30:00 UTC the process's local zone is UTC-0500 (EST) and "
        "America/New_York is UTC-0400 (EDT); offsets differ at 2 of 3 instants checked",
    )
    assert "2026-10-31" not in problem
    assert problem.count(" the process's local zone is ") == 1


# The hook's clock in the hook and guarded-entry tests: Friday 4 December 2026, New
# York on standard time (UTC-5, as Panama all year)
CHECK_NOW = datetime.datetime(2026, 12, 4, 22, 35, 12, tzinfo=UTC)


def test_stamp_zone_check_instants_span_400_days_either_side_of_now():
    instants = stamp_zone_check_instants(CHECK_NOW)
    # The time now first, then 00:00 UTC of every day from 400 days before to 400
    # days after its UTC date
    assert instants[0] == CHECK_NOW
    midnights = instants[1:]
    assert midnights[0] == datetime.datetime(2025, 10, 30, tzinfo=UTC)
    assert midnights[-1] == datetime.datetime(2028, 1, 8, tzinfo=UTC)
    assert len(midnights) == 801
    assert len(instants) == 802
    assert all(
        later - earlier == datetime.timedelta(days=1)
        for earlier, later in zip(midnights, midnights[1:])
    )
    assert all(instant.utcoffset() == datetime.timedelta(0) for instant in midnights)
    assert all(instant.time() == datetime.time(0) for instant in midnights)


def test_stamp_zone_check_instants_reads_the_utc_date_of_now():
    # 20:00 on 3 November in New York is already 4 November in UTC
    now = datetime.datetime(2026, 11, 3, 20, 0, tzinfo=NEW_YORK)
    instants = stamp_zone_check_instants(now)
    assert instants[0] == now
    assert instants[1] == datetime.datetime(2025, 9, 30, tzinfo=UTC)
    assert instants[-1] == datetime.datetime(2027, 12, 9, tzinfo=UTC)


def test_stamp_zone_check_instants_lists_a_midnight_now_once():
    now = datetime.datetime(2026, 11, 3, tzinfo=UTC)
    instants = stamp_zone_check_instants(now)
    assert instants[0] == now
    assert len(instants) == 801
    assert len(set(instants)) == 801


@pytest.mark.parametrize(
    "now", [datetime.datetime(2026, 12, 4, 22, 35), pd.NaT, None], ids=repr
)
def test_stamp_zone_check_instants_refuses_a_time_now_without_a_zone(now):
    with pytest.raises(AFTS3TargetsError) as excinfo:
        stamp_zone_check_instants(now)
    assert_refusal(str(excinfo.value), "the time now %r has no time zone" % (now,))


def test_stamp_zone_check_instants_refuses_a_time_now_at_the_calendar_s_end():
    # 400 days after the last representable date does not exist: a clock this wrong
    # refuses
    now = datetime.datetime.max.replace(tzinfo=UTC)
    with pytest.raises(AFTS3TargetsError) as excinfo:
        stamp_zone_check_instants(now)
    assert_refusal(
        str(excinfo.value),
        "could not list the days around the time now",
        "OverflowError",
    )


def test_other_daylight_saving_rules_are_refused_with_the_same_offset_now():
    # Panama has New York's offset now, in December, but not in New York's summers
    # within 400 days
    assert stamp_zone_problem("America/New_York", PANAMA, [CHECK_NOW]) is None

    problem = stamp_zone_problem(
        "America/New_York", PANAMA, stamp_zone_check_instants(CHECK_NOW)
    )
    assert_refusal(
        problem,
        "the process's local time zone is not price_stamp_timezone 'America/New_York': "
        "at 2025-10-30 00:00:00 UTC the process's local zone is UTC-0500 (EST) and "
        "America/New_York is UTC-0400 (EDT); offsets differ at 480 of 802 instants "
        "checked",
    )


def test_singapore_matches_singapore_over_the_window(set_zone):
    set_zone("Asia/Singapore")
    instants = stamp_zone_check_instants(CHECK_NOW)
    assert (
        stamp_zone_problem("Asia/Singapore", run_system_afts3.stamp_zone(), instants)
        is None
    )


@pytest.mark.parametrize(
    "now",
    [
        datetime.datetime(2026, 3, 8, 6, 59, tzinfo=UTC),
        datetime.datetime(2026, 3, 8, 7, 0, tzinfo=UTC),
        datetime.datetime(2026, 11, 1, 5, 59, tzinfo=UTC),
        datetime.datetime(2026, 11, 1, 6, 0, tzinfo=UTC),
    ],
    ids=["before_march", "after_march", "before_november", "after_november"],
)
def test_new_york_matches_new_york_across_both_2026_changes(set_zone, now):
    # The process's own zone under TZ, as pysystemtrade's IB client reads it
    set_zone("America/New_York")
    instants = stamp_zone_check_instants(now)
    assert (
        stamp_zone_problem("America/New_York", run_system_afts3.stamp_zone(), instants)
        is None
    )


@pytest.mark.parametrize(
    "instants, fragment",
    [
        ([datetime.datetime(2026, 12, 8, 21, 0)], "has no time zone"),
        ([WINTER, pd.Timestamp("2026-12-08 21:00")], "has no time zone"),
        ([pd.NaT], "has no time zone"),
        ([datetime.date(2026, 12, 8)], "has no time zone"),
        ([None], "has no time zone"),
        ([], "no time to compare the zones at"),
        (None, "no time to compare the zones at"),
    ],
    ids=repr,
)
def test_an_instant_without_a_zone_is_refused(instants, fragment):
    assert_refusal(stamp_zone_problem("Asia/Singapore", SINGAPORE, instants), fragment)


@pytest.mark.parametrize("local_zone", [None, "Asia/Singapore", 8], ids=repr)
def test_a_local_zone_that_is_not_a_time_zone_is_refused(local_zone):
    assert_refusal(
        stamp_zone_problem("Asia/Singapore", local_zone, [WINTER]),
        "is not a time zone",
    )


class BrokenZone(datetime.tzinfo):
    """A local zone whose offset cannot be computed"""

    def utcoffset(self, dt):
        raise OSError("localtime failed")

    def dst(self, dt):
        raise OSError("localtime failed")

    def tzname(self, dt):
        return None

    def fromutc(self, dt):
        raise OSError("localtime failed")


class NoOffsetZone(datetime.tzinfo):
    """A local zone that gives no offset"""

    def utcoffset(self, dt):
        return None

    def dst(self, dt):
        return None

    def tzname(self, dt):
        return None

    def fromutc(self, dt):
        return dt.replace(tzinfo=self)


@pytest.mark.parametrize("local_zone", [BrokenZone(), NoOffsetZone()], ids=repr)
def test_an_offset_that_cannot_be_computed_is_refused(local_zone):
    assert_refusal(
        stamp_zone_problem("Asia/Singapore", local_zone, [WINTER]),
        "could not compare the UTC offsets at 2026-12-08 21:00:00 UTC",
    )


def test_an_instant_outside_the_calendar_is_refused():
    # The last representable time, an hour west of UTC: in UTC it is past year 9999
    instant = datetime.datetime.max.replace(
        tzinfo=datetime.timezone(-datetime.timedelta(hours=1))
    )
    assert_refusal(
        stamp_zone_problem("Asia/Singapore", SINGAPORE, [instant]),
        "could not compare the UTC offsets at datetime.datetime(9999, 12, 31",
        "OverflowError",
    )


def test_stamp_instants_reads_a_stamp_in_the_configured_zone():
    # As stored: naive, the wall-clock time of the zone it was written in
    assert stamp_instants(pd.Timestamp("2026-10-30 23:00"), "America/New_York") == [
        FRIDAY_STAMP
    ]
    assert stamp_instants(datetime.datetime(2026, 12, 9, 5, 0), "Asia/Singapore") == [
        datetime.datetime(2026, 12, 8, 21, 0, tzinfo=UTC)
    ]


@pytest.mark.parametrize(
    "stamp, instants",
    [
        # 01:30 happens twice on 1 November in New York: EDT, then EST
        ("2026-11-01 01:30", ["2026-11-01 05:30", "2026-11-01 06:30"]),
        # 02:30 never happens on 8 March in New York: both offsets are read
        ("2026-03-08 02:30", ["2026-03-08 06:30", "2026-03-08 07:30"]),
    ],
    ids=["repeated", "skipped"],
)
def test_stamp_instants_gives_both_instants_across_a_daylight_saving_change(
    stamp, instants
):
    assert stamp_instants(pd.Timestamp(stamp), "America/New_York") == [
        pd.Timestamp(instant, tz="UTC").to_pydatetime() for instant in instants
    ]


@pytest.mark.parametrize(
    "stamp",
    [
        pd.Timestamp("2026-10-30 23:00", tz="UTC"),
        datetime.datetime(2026, 10, 30, 23, 0, tzinfo=UTC),
        pd.NaT,
        None,
        "2026-10-30 23:00",
        datetime.date(2026, 10, 30),
    ],
    ids=repr,
)
def test_stamp_instants_refuses_a_stamp_that_is_not_a_naive_time(stamp):
    with pytest.raises(AFTS3TargetsError, match="is not a time without a zone"):
        stamp_instants(stamp, "America/New_York")


def test_stamp_instants_refuses_an_unknown_zone():
    with pytest.raises(AFTS3TargetsError, match="is not a known time zone"):
        stamp_instants(pd.Timestamp("2026-10-30 23:00"), "America/NewYork")


def config_with(**entries) -> Config:
    return Config(dict(broker_account="DU0000001", **entries))


def test_require_stamp_zone_returns_the_configured_zone(monkeypatch):
    monkeypatch.setattr(run_system_afts3, "stamp_zone", lambda: NEW_YORK)
    config = config_with(price_stamp_timezone="America/New_York")
    assert (
        run_system_afts3.require_stamp_zone(lambda: config, [NOW, FRIDAY_STAMP])
        == "America/New_York"
    )


@pytest.mark.parametrize(
    "config, local_zone, fragment",
    [
        (config_with(), NEW_YORK, "is not set in the private config"),
        (
            config_with(price_stamp_timezone=None),
            NEW_YORK,
            "is not set in the private config",
        ),
        (
            config_with(price_stamp_timezone="America/NewYork"),
            NEW_YORK,
            "is not a known time zone",
        ),
        (
            config_with(price_stamp_timezone="America/New_York"),
            PANAMA,
            "at 2026-10-31 03:00:00 UTC",
        ),
    ],
    ids=["missing", "empty", "unknown", "panama"],
)
def test_require_stamp_zone_refuses(monkeypatch, config, local_zone, fragment):
    # The local zone through run_system_afts3.stamp_zone, the hook's one definition
    monkeypatch.setattr(run_system_afts3, "stamp_zone", lambda: local_zone)
    with pytest.raises(AFTS3TargetsError) as excinfo:
        run_system_afts3.require_stamp_zone(lambda: config, [NOW, FRIDAY_STAMP])
    assert_refusal(str(excinfo.value), fragment)


def test_require_stamp_zone_refuses_a_config_that_cannot_be_read(monkeypatch):
    monkeypatch.setattr(run_system_afts3, "stamp_zone", lambda: NEW_YORK)

    def unreadable():
        raise AttributeError("'NoneType' object has no attribute 'keys'")

    with pytest.raises(AFTS3TargetsError) as excinfo:
        run_system_afts3.require_stamp_zone(unreadable, [NOW])
    assert_refusal(
        str(excinfo.value),
        "could not read price_stamp_timezone from pysystemtrade's config "
        "(AttributeError: 'NoneType' object has no attribute 'keys')",
    )


def test_require_stamp_zone_refuses_a_local_zone_that_cannot_be_read(monkeypatch):
    def broken():
        raise OSError("no zone")

    monkeypatch.setattr(run_system_afts3, "stamp_zone", broken)
    config = config_with(price_stamp_timezone="America/New_York")
    with pytest.raises(AFTS3TargetsError) as excinfo:
        run_system_afts3.require_stamp_zone(lambda: config, [NOW])
    assert_refusal(
        str(excinfo.value), "could not read the process's local zone (OSError: no zone)"
    )


@pytest.fixture
def private_config_dir(tmp_path, monkeypatch):
    # pysystemtrade's own loader on a private config in a temporary folder; its cached
    # config is reset before and after, so no other test sees this one
    monkeypatch.setenv("PYSYS_PRIVATE_CONFIG_DIR", str(tmp_path))
    Config.reset()
    yield tmp_path
    Config.reset()


@pytest.mark.parametrize(
    "private_yaml, expected",
    [
        ("broker_account: DU0000001\n", None),
        ("price_stamp_timezone:\n", None),
        ("price_stamp_timezone: Asia/Singapore\n", "Asia/Singapore"),
    ],
    ids=["missing", "empty", "set"],
)
def test_the_key_has_no_default_at_the_pin(private_config_dir, private_yaml, expected):
    # defaults.yaml has no price_stamp_timezone: missing from the private config, the
    # production config has none and get_element raises missingData
    (private_config_dir / "private_config.yaml").write_text(private_yaml)
    config = get_production_config()
    if expected is None and "price_stamp_timezone" not in private_yaml:
        with pytest.raises(missingData):
            config.get_element("price_stamp_timezone")
    assert run_system_afts3.configured_price_stamp_timezone(config) == expected


@pytest.mark.parametrize(
    "private_yaml",
    ["", "- Asia/Singapore\n", "Asia/Singapore\n"],
    ids=["empty_file", "a_list", "a_string"],
)
def test_an_unreadable_private_config_is_refused(
    private_config_dir, monkeypatch, private_yaml
):
    # pysystemtrade's loader raises on a private config that is not a mapping
    (private_config_dir / "private_config.yaml").write_text(private_yaml)
    monkeypatch.setattr(run_system_afts3, "stamp_zone", lambda: SINGAPORE)
    with pytest.raises(AFTS3TargetsError) as excinfo:
        run_system_afts3.require_stamp_zone(get_production_config, [NOW])
    assert_refusal(
        str(excinfo.value),
        "could not read price_stamp_timezone from pysystemtrade's config",
    )


def test_a_missing_private_config_is_refused(private_config_dir, monkeypatch):
    # No private_config.yaml: pysystemtrade falls back to its defaults, which have no
    # price_stamp_timezone
    monkeypatch.setattr(run_system_afts3, "stamp_zone", lambda: SINGAPORE)
    with pytest.raises(AFTS3TargetsError) as excinfo:
        run_system_afts3.require_stamp_zone(get_production_config, [NOW])
    assert_refusal(str(excinfo.value), "is not set in the private config")
