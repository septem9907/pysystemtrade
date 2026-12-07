"""
Tests of the wall-clock freshness check: the New York session a store should reach at
a given time, the date that session's close carries in the zone pysystemtrade stamps
IB's intraday bars in, and each instrument's last adjusted-price stamp against it.
"""

import datetime
import zoneinfo

import pandas as pd
import pytest
from dateutil import tz

from afts3_bridge.targets import (
    AFTS3TargetsError,
    check_price_stamps_fresh,
    expected_session_date,
    expected_stamp_date,
)

NEW_YORK = "America/New_York"
CUTOFF = "17:00"
SINGAPORE = zoneinfo.ZoneInfo("Asia/Singapore")
# December dates are on New York standard time (UTC-5), July dates on daylight
# saving time (UTC-4); 2026-12-04 is a Friday
FRIDAY = datetime.date(2026, 12, 4)
SATURDAY = datetime.date(2026, 12, 5)
MONDAY = datetime.date(2026, 12, 7)
TUESDAY = datetime.date(2026, 12, 8)
WEDNESDAY = datetime.date(2026, 12, 9)


def new_york(*args) -> datetime.datetime:
    return datetime.datetime(*args, tzinfo=zoneinfo.ZoneInfo(NEW_YORK))


def utc(*args) -> datetime.datetime:
    return datetime.datetime(*args, tzinfo=datetime.timezone.utc)


def session_at(now: datetime.datetime) -> datetime.date:
    return expected_session_date(now, NEW_YORK, CUTOFF)


def stamp_date(session: datetime.date, stamp_zone) -> datetime.date:
    return expected_stamp_date(session, NEW_YORK, CUTOFF, stamp_zone)


def stamps(**last_stamps) -> dict:
    return {code: pd.Timestamp(stamp) for code, stamp in last_stamps.items()}


def test_expected_session_after_cutoff_is_today():
    assert session_at(new_york(2026, 12, 8, 17, 0)) == TUESDAY
    assert session_at(new_york(2026, 12, 8, 23, 59)) == TUESDAY
    # 02:30 UTC on Wednesday is 21:30 on Tuesday in New York
    assert session_at(utc(2026, 12, 9, 2, 30)) == TUESDAY
    assert session_at(new_york(2026, 12, 4, 18, 0)) == FRIDAY


def test_expected_session_before_cutoff_is_previous_business_day():
    assert session_at(new_york(2026, 12, 8, 16, 59, 59)) == MONDAY
    assert session_at(new_york(2026, 12, 8, 0, 0)) == MONDAY
    # 21:59 UTC on Tuesday is 16:59 in New York: the UTC date is not the one used
    assert session_at(utc(2026, 12, 8, 21, 59)) == MONDAY


def test_expected_session_weekend_is_friday():
    for now in (
        new_york(2026, 12, 5, 9, 0),
        new_york(2026, 12, 5, 18, 0),
        new_york(2026, 12, 6, 23, 0),
    ):
        assert session_at(now) == FRIDAY


def test_expected_session_monday_before_cutoff_is_friday():
    assert session_at(new_york(2026, 12, 7, 9, 30)) == FRIDAY
    assert session_at(new_york(2026, 12, 7, 17, 0)) == MONDAY


def test_expected_session_follows_daylight_saving():
    # 21:30 UTC on a Tuesday: 17:30 in New York in July, 16:30 in December
    assert session_at(utc(2026, 7, 7, 21, 30)) == datetime.date(2026, 7, 7)
    assert session_at(utc(2026, 12, 8, 21, 30)) == MONDAY
    # A time given in another zone is converted, not read as New York time
    berlin = zoneinfo.ZoneInfo("Europe/Berlin")
    assert session_at(datetime.datetime(2026, 12, 8, 23, 0, tzinfo=berlin)) == TUESDAY


@pytest.mark.parametrize(
    "now", [datetime.datetime(2026, 12, 8, 22, 0), datetime.date(2026, 12, 8)]
)
def test_expected_session_refuses_naive_now(now):
    with pytest.raises(AFTS3TargetsError) as excinfo:
        session_at(now)
    assert "time zone" in str(excinfo.value)
    assert "2026" in str(excinfo.value)


@pytest.mark.parametrize(
    "timezone", ["America/NewYork", "Mars/Olympus", "", "America", None, 5]
)
def test_expected_session_refuses_bad_timezone(timezone):
    with pytest.raises(AFTS3TargetsError) as excinfo:
        expected_session_date(utc(2026, 12, 8, 22, 0), timezone, CUTOFF)
    assert "price_date_timezone" in str(excinfo.value)
    assert repr(timezone) in str(excinfo.value)


@pytest.mark.parametrize(
    "cutoff",
    [
        "5pm",
        "17",
        "1700",
        "7:00",
        "17:00:00",
        " 17:00",
        "17:00\n",
        "24:00",
        "17:60",
        "",
        "١٧:٠٠",  # Arabic-Indic digits
        True,  # what YAML makes of an unquoted yes
        None,  # an empty value in YAML
        1020,  # what YAML makes of an unquoted 17:00
        17.0,
    ],
)
def test_expected_session_refuses_bad_cutoff(cutoff):
    with pytest.raises(AFTS3TargetsError) as excinfo:
        expected_session_date(utc(2026, 12, 8, 22, 0), NEW_YORK, cutoff)
    message = str(excinfo.value)
    assert "price_date_cutoff" in message
    assert repr(cutoff) in message
    # The YAML hint only where YAML read a number or nothing
    if cutoff is None:
        assert "null" in message
    elif type(cutoff) in (int, float):
        assert "YAML read a number" in message and "1020" in message
    else:
        assert "YAML" not in message


def test_expected_session_accepts_other_cutoffs():
    assert expected_session_date(new_york(2026, 12, 8, 0, 0), NEW_YORK, "00:00") == (
        TUESDAY
    )
    assert expected_session_date(new_york(2026, 12, 8, 23, 58), NEW_YORK, "23:59") == (
        MONDAY
    )
    chicago_close = new_york(2026, 12, 8, 17, 0)  # 16:00 in Chicago
    assert expected_session_date(chicago_close, "America/Chicago", "16:00") == TUESDAY


def test_expected_stamp_date_in_singapore_is_the_next_day():
    # Tuesday 17:00 New York is Wednesday 06:00 in Singapore, where pysystemtrade
    # stamps the session's afternoon bars on Wednesday
    assert stamp_date(TUESDAY, SINGAPORE) == WEDNESDAY
    # Friday's session closes on Saturday in Singapore
    assert stamp_date(FRIDAY, SINGAPORE) == SATURDAY
    # dateutil zones, the kind tz.tzlocal() is, work as zoneinfo ones do
    assert stamp_date(TUESDAY, tz.gettz("Asia/Singapore")) == WEDNESDAY


def test_expected_stamp_date_in_and_near_new_york_is_the_session_date():
    for zone in ("America/New_York", "America/Chicago", "Europe/London", "UTC"):
        assert stamp_date(TUESDAY, zoneinfo.ZoneInfo(zone)) == TUESDAY
        assert stamp_date(FRIDAY, zoneinfo.ZoneInfo(zone)) == FRIDAY


def test_expected_stamp_date_follows_daylight_saving():
    # 17:00 in New York is 22:00 UTC in December and 21:00 UTC in July; the last hour
    # before midnight in Europe/Athens (UTC+2 in winter, UTC+3 in summer)
    athens = zoneinfo.ZoneInfo("Europe/Athens")
    assert stamp_date(TUESDAY, athens) == WEDNESDAY  # 00:00 Wednesday
    july = datetime.date(2026, 7, 7)
    assert stamp_date(july, athens) == july + datetime.timedelta(days=1)
    london = zoneinfo.ZoneInfo("Europe/London")
    # 2026-03-10: New York on daylight saving time, London not yet
    march = datetime.date(2026, 3, 10)
    assert stamp_date(march, london) == march


@pytest.mark.parametrize("stamp_zone", [None, "Asia/Singapore", 8])
def test_expected_stamp_date_refuses_a_stamp_zone_that_is_not_a_tzinfo(stamp_zone):
    with pytest.raises(AFTS3TargetsError) as excinfo:
        stamp_date(TUESDAY, stamp_zone)
    assert repr(stamp_zone) in str(excinfo.value)


def test_check_price_stamps_fresh_refuses_old_stamps():
    last = stamps(
        SP500_micro="2026-12-09 05:00",
        US10="2026-12-08 23:00",
        GAS_US="2026-12-05 05:00",  # Saturday: Friday's session in Singapore
    )
    with pytest.raises(AFTS3TargetsError) as excinfo:
        check_price_stamps_fresh(last, WEDNESDAY, 0)
    message = str(excinfo.value)
    assert (
        "US10: last adjusted-price stamp 2026-12-08 23:00:00 is 1 business day before"
        in message
    )
    assert (
        "GAS_US: last adjusted-price stamp 2026-12-05 05:00:00 is 2 business days "
        "before" in message
    )
    assert message.count("expected stamp date 2026-12-09") == 2
    assert "SP500_micro" not in message

    with pytest.raises(AFTS3TargetsError) as excinfo:
        check_price_stamps_fresh(last, WEDNESDAY, 1)
    assert "GAS_US" in str(excinfo.value)
    assert "US10" not in str(excinfo.value)


def test_check_price_stamps_fresh_accepts_expected_and_later_and_gives_the_ages():
    last = stamps(SP500_micro="2026-12-09 05:00", US10="2026-12-10 01:00")
    assert check_price_stamps_fresh(last, WEDNESDAY, 0) == dict(SP500_micro=0, US10=-1)
    one_old = stamps(US10="2026-12-08 23:00")
    assert check_price_stamps_fresh(one_old, WEDNESDAY, 1) == dict(US10=1)


def test_check_price_stamps_fresh_age_counts_business_days():
    # Friday's last stamp on Monday is one business day old, not three calendar days;
    # a Saturday stamp (Friday's session in Singapore) is none before Monday
    assert check_price_stamps_fresh(stamps(US10="2026-12-04 23:00"), MONDAY, 1) == (
        dict(US10=1)
    )
    with pytest.raises(AFTS3TargetsError) as excinfo:
        check_price_stamps_fresh(stamps(US10="2026-12-04 23:00"), MONDAY, 0)
    assert "1 business day before" in str(excinfo.value)
    assert check_price_stamps_fresh(stamps(US10="2026-12-05 05:00"), SATURDAY, 0) == (
        dict(US10=0)
    )
    assert check_price_stamps_fresh(stamps(US10="2026-12-05 05:00"), TUESDAY, 1) == (
        dict(US10=1)
    )


@pytest.mark.parametrize("max_age", [-1, 1.5, 1.0, True, "1", None])
def test_check_price_stamps_fresh_refuses_an_unusable_age(max_age):
    with pytest.raises(AFTS3TargetsError) as excinfo:
        check_price_stamps_fresh(stamps(US10="2026-12-09 05:00"), WEDNESDAY, max_age)
    assert "max_price_age_business_days" in str(excinfo.value)
    assert repr(max_age) in str(excinfo.value)
