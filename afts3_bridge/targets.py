"""
The AFTS3 target-positions file (schema afts3.targets/1) as the run_systems hook sees it

AFTS3's 'afts3 pst positions' writes the file; the hook runs that command in the AFTS3
checkout and checks the file again here before any optimal position is written. Nothing
here imports AFTS3: the strategy's instruments come from its YAML config, read as a file.
"""

import datetime
import hashlib
import json
import math
import re
import shlex
import subprocess
import zoneinfo
from pathlib import Path
from typing import NamedTuple

import numpy as np
import yaml

TARGETS_SCHEMA = "afts3.targets/1"
BASE_CURRENCY = "USD"
REQUIRED_KEYS = (
    "schema",
    "strategy_config",
    "config_sha256",
    "afts3_commit",
    "pysystemtrade_commit",
    "created_utc",
    "capital",
    "base_currency",
    "instruments",
)
NUMBER_FIELDS = ("price", "optimal", "lower", "upper")
AUDIT_FILE_SUFFIX = "_afts3_targets.json"
PARTIAL_AUDIT_FILE_SUFFIX = "_afts3_targets.partial.json"
PRICE_RELATIVE_TOLERANCE = 1e-9
STDERR_TAIL_LINES = 20
# The private-config key naming the zone pysystemtrade stamps prices in on this machine
PRICE_STAMP_TIMEZONE = "price_stamp_timezone"
# A process's zone is checked at the time now and at 00:00 UTC of every day this many
# days either side, so other daylight-saving rules are seen whatever the season
STAMP_ZONE_CHECK_DAYS = 400
STAMP_ZONE_WHAT_TO_DO = (
    "pysystemtrade stamps IB's bars in the local time zone of the process that writes "
    "them, and the bridge reads the stamps in its own, so every pysystemtrade process "
    "on this machine must run in the zone price_stamp_timezone names: start it with "
    "TZ unset on a machine set to that zone, or with TZ=<that zone>. Change "
    "price_stamp_timezone only when the machine's own zone changes for good, and ask "
    "first: the stamps already stored are in the old zone. See 'The stamp zone' in the "
    "AFTS3 runbook docs/runbooks/pst-daily-cycle.md"
)

_ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_CUTOFF = re.compile(r"[0-9]{2}:[0-9]{2}")
_UTC_FORMAT = "%Y-%m-%d %H:%M:%S UTC"


class AFTS3TargetsError(Exception):
    pass


class strategyConfigFile(NamedTuple):
    instruments: list[str]
    sha256: str


def targets_command(
    afts3_root: str, config: str, store: str, capital: float, out: str
) -> list[str]:
    # float() first: numpy 2 would repr a float64 as 'np.float64(...)'
    return [
        "uv",
        "run",
        "--project",
        afts3_root,
        "afts3",
        "pst",
        "positions",
        config,
        "--store",
        store,
        "--capital",
        repr(float(capital)),
        "--out",
        out,
    ]


def run_targets_command(
    command: list[str], afts3_root: str, timeout_seconds: float
) -> None:
    """
    Run AFTS3 in its own checkout; raise AFTS3TargetsError unless it exits 0
    """
    try:
        result = subprocess.run(
            command,
            cwd=afts3_root,
            timeout=timeout_seconds,
            capture_output=True,
            text=True,
            check=False,
        )
    except subprocess.TimeoutExpired as e:
        raise AFTS3TargetsError(
            "AFTS3 timed out after %s seconds: %s; last lines of stderr:\n%s"
            % (timeout_seconds, shlex.join(command), stderr_tail(e.stderr))
        ) from e
    except OSError as e:
        raise AFTS3TargetsError(
            "AFTS3 could not start (%s: %s): %s"
            % (type(e).__name__, e, shlex.join(command))
        ) from e

    if result.returncode != 0:
        raise AFTS3TargetsError(
            "AFTS3 exited with code %d: %s; last lines of stderr:\n%s"
            % (result.returncode, shlex.join(command), stderr_tail(result.stderr))
        )


def stderr_tail(stderr, lines: int = STDERR_TAIL_LINES) -> str:
    # TimeoutExpired carries bytes even when the run asked for text
    if stderr is None:
        return "(none)"
    if isinstance(stderr, bytes):
        stderr = stderr.decode("utf-8", errors="replace")
    tail = stderr.strip().splitlines()[-lines:]
    if len(tail) == 0:
        return "(empty)"
    return "\n".join(tail)


def read_targets_file(path) -> dict:
    try:
        with open(path) as targets_file:
            doc = json.load(targets_file)
    except FileNotFoundError:
        raise AFTS3TargetsError("AFTS3 wrote no targets file %s" % path) from None
    except ValueError as e:
        raise AFTS3TargetsError(
            "targets file %s is not valid JSON: %s" % (path, e)
        ) from e
    except OSError as e:
        raise AFTS3TargetsError("could not read targets file %s: %s" % (path, e)) from e

    if not isinstance(doc, dict):
        raise AFTS3TargetsError("targets file %s is not a JSON object" % path)

    return doc


def read_hook_strategy_config(
    afts3_root: str, afts3_config_filename: str
) -> strategyConfigFile:
    """
    The AFTS3 config the hook runs AFTS3 with, as read_strategy_config reads it, once
    afts3_root is known to be absolute
    """
    # uv run --project keeps the caller's working directory, so AFTS3 runs with
    # cwd=afts3_root and that must not depend on where pysystemtrade runs
    if not Path(afts3_root).is_absolute():
        raise AFTS3TargetsError("afts3_root %r is not an absolute path" % (afts3_root,))

    return read_strategy_config(afts3_root, afts3_config_filename)


def read_strategy_config(
    afts3_root: str, afts3_config_filename: str
) -> strategyConfigFile:
    """
    The AFTS3 strategy config's instrument codes ('instruments' keys, sorted) and the
    SHA-256 of its bytes, which AFTS3 writes into the targets file as config_sha256
    """
    path = Path(afts3_root, afts3_config_filename)
    try:
        config_bytes = path.read_bytes()
        config = yaml.safe_load(config_bytes)
    except (OSError, yaml.YAMLError) as e:
        raise AFTS3TargetsError(
            "could not read the AFTS3 config %s (%s: %s)" % (path, type(e).__name__, e)
        ) from e

    instruments = config.get("instruments") if isinstance(config, dict) else None
    if not isinstance(instruments, dict) or len(instruments) == 0:
        raise AFTS3TargetsError(
            "the AFTS3 config %s has no 'instruments' mapping" % path
        )

    return strategyConfigFile(
        instruments=sorted(str(code) for code in instruments),
        sha256=hashlib.sha256(config_bytes).hexdigest(),
    )


def validate_targets_for_strategy(
    doc: dict, instruments: list[str], latest_price_dates: dict
) -> None:
    """
    Raise AFTS3TargetsError, naming every problem, unless the targets file is safe to
    trade on: schema afts3.targets/1 in USD, exactly the strategy's instruments, finite
    numbers with lower <= upper, and each price_date equal to pysystemtrade's latest
    daily adjusted-price date for that instrument (latest_price_dates)
    """
    problems = _file_problems(doc)
    if len(problems) == 0:
        problems = _instrument_problems(doc["instruments"], instruments)
        problems += [
            problem
            for code in sorted(instruments)
            if code in doc["instruments"]
            for problem in _target_problems(
                code, doc["instruments"][code], latest_price_dates.get(code)
            )
        ]

    if len(problems) > 0:
        raise AFTS3TargetsError("targets file refused: %s" % "; ".join(problems))


def check_targets_capital(doc: dict, capital: float) -> None:
    # The value round-trips exactly through repr on the command line and JSON
    if doc["capital"] != float(capital):
        raise AFTS3TargetsError(
            "targets file capital %r is not the strategy capital %r"
            % (doc["capital"], float(capital))
        )


def check_targets_config_sha256(doc: dict, config_sha256: str) -> None:
    # Proves the file was computed from the config the instruments were read from
    if doc["config_sha256"] != config_sha256:
        raise AFTS3TargetsError(
            "targets file config_sha256 %r is not the SHA-256 %s of the AFTS3 config"
            % (doc["config_sha256"], config_sha256)
        )


def check_targets_prices(doc: dict, latest_prices: dict) -> None:
    """
    Raise unless each instrument's price is pysystemtrade's latest daily adjusted
    price (latest_prices), the price on price_date once the dates have been checked
    """
    problems = [
        "%s: price %r is not pysystemtrade's adjusted price %r on %s"
        % (code, target["price"], latest_prices.get(code), target["price_date"])
        for code, target in sorted(doc["instruments"].items())
        if code not in latest_prices
        or not math.isclose(
            target["price"],
            latest_prices[code],
            rel_tol=PRICE_RELATIVE_TOLERANCE,
            abs_tol=0.0,
        )
    ]
    if len(problems) > 0:
        raise AFTS3TargetsError("targets file refused: %s" % "; ".join(problems))


def price_date_zone(timezone: str) -> zoneinfo.ZoneInfo:
    zone = _known_zone(timezone)
    if zone is None:
        raise AFTS3TargetsError(
            "price_date_timezone %r is not a known time zone (an IANA name such as "
            "'America/New_York')" % (timezone,)
        )

    return zone


def price_stamp_zone(timezone: str) -> zoneinfo.ZoneInfo:
    zone = _known_zone(timezone)
    if zone is None:
        raise AFTS3TargetsError(
            "price_stamp_timezone %r is not a known time zone (an IANA name, the "
            "machine's own zone, such as 'Asia/Singapore')" % (timezone,)
        )

    return zone


def _known_zone(timezone) -> zoneinfo.ZoneInfo | None:
    try:
        if not isinstance(timezone, str):
            raise ValueError
        return zoneinfo.ZoneInfo(timezone)
    except (zoneinfo.ZoneInfoNotFoundError, ValueError, OSError):
        # OSError: a key naming a directory of the time zone database, eg 'America'
        return None


def stamp_zone_problem(configured, local_zone, instants) -> str | None:
    """
    Why a pysystemtrade process must not write or read price stamps: the private
    config's price_stamp_timezone (configured; None when it is not set) is not a known
    time zone, or its UTC offset differs from the process's local zone (local_zone, as
    run_system_afts3.stamp_zone reads it) at any of instants (aware). None when the
    offsets agree at every one. Two zones that agree at an instant stamp a bar of that
    instant alike, so only the offsets are compared
    """
    reason = _stamp_zone_reason(configured, local_zone, instants)
    if reason is None:
        return None

    return stamp_zone_refusal(reason)


def stamp_zone_refusal(reason: str) -> str:
    return "Stamp-zone check refused: %s. %s" % (reason, STAMP_ZONE_WHAT_TO_DO)


def _stamp_zone_reason(configured, local_zone, instants) -> str | None:
    if configured is None:
        return "price_stamp_timezone is not set in the private config"
    try:
        zone = price_stamp_zone(configured)
    except AFTS3TargetsError as e:
        return str(e)
    if not isinstance(local_zone, datetime.tzinfo):
        return "the process's local zone %r is not a time zone" % (local_zone,)

    try:
        instants = list(instants)
    except TypeError:
        instants = []
    if len(instants) == 0:
        return "no time to compare the zones at"

    checked = set()
    first_difference = None
    differing = 0
    for instant in instants:
        if not _is_aware(instant):
            return "the time %r has no time zone" % (instant,)
        at = repr(instant)
        try:
            in_utc = instant.astimezone(datetime.timezone.utc)
            at = in_utc.strftime(_UTC_FORMAT)
            if in_utc in checked:
                continue
            checked.add(in_utc)
            in_local_zone = instant.astimezone(local_zone)
            in_configured_zone = instant.astimezone(zone)
            local_offset = in_local_zone.utcoffset()
            configured_offset = in_configured_zone.utcoffset()
            if local_offset is None or configured_offset is None:
                raise ValueError("no UTC offset")
        except Exception as e:
            return "could not compare the UTC offsets at %s (%s: %s)" % (
                at,
                type(e).__name__,
                e,
            )
        if local_offset != configured_offset:
            differing += 1
            if first_difference is None:
                first_difference = (
                    "at %s the process's local zone is UTC%s (%s) and %s is UTC%s (%s)"
                    % (
                        at,
                        in_local_zone.strftime("%z"),
                        in_local_zone.tzname(),
                        configured,
                        in_configured_zone.strftime("%z"),
                        in_configured_zone.tzname(),
                    )
                )

    if differing == 0:
        return None

    # The first instant only: a window of hundreds of days would bury the reason
    return (
        "the process's local time zone is not price_stamp_timezone %r: %s; offsets "
        "differ at %d of %d instants checked"
        % (configured, first_difference, differing, len(checked))
    )


def stamp_zone_check_instants(now: datetime.datetime) -> list[datetime.datetime]:
    """
    The instants a process's zone is checked at against price_stamp_timezone: the time
    now (aware), then 00:00 UTC of every day from STAMP_ZONE_CHECK_DAYS days before its
    UTC date to as many after. A zone with the key's offset today but other
    daylight-saving rules differs at some of them, whatever the season
    """
    if not _is_aware(now):
        raise AFTS3TargetsError(
            stamp_zone_refusal("the time now %r has no time zone" % (now,))
        )
    try:
        today = now.astimezone(datetime.timezone.utc).date()
        midnights = [
            datetime.datetime.combine(
                today + datetime.timedelta(days=days),
                datetime.time(0),
                tzinfo=datetime.timezone.utc,
            )
            for days in range(-STAMP_ZONE_CHECK_DAYS, STAMP_ZONE_CHECK_DAYS + 1)
        ]
    except (OverflowError, ValueError) as e:
        raise AFTS3TargetsError(
            stamp_zone_refusal(
                "could not list the days around the time now %r (%s: %s)"
                % (now, type(e).__name__, e)
            )
        ) from e

    return [now] + [midnight for midnight in midnights if midnight != now]


def _is_aware(instant) -> bool:
    # pandas' NaT is a datetime whose utcoffset raises
    if not isinstance(instant, datetime.datetime):
        return False
    try:
        return isinstance(instant.utcoffset(), datetime.timedelta)
    except ValueError:
        return False


def stamp_instants(stamp, timezone: str) -> list[datetime.datetime]:
    """
    The instants (UTC) a price stamp as pysystemtrade stores it, a time without a zone,
    stands for when read in timezone: one, or two for a time a daylight-saving change
    there repeats or skips
    """
    zone = price_stamp_zone(timezone)
    if (
        not isinstance(stamp, datetime.datetime)
        or stamp != stamp
        or stamp.tzinfo is not None
    ):
        # stamp != stamp: pandas' NaT
        raise AFTS3TargetsError(
            "the price stamp %r is not a time without a zone, as pysystemtrade stores "
            "it" % (stamp,)
        )
    if hasattr(stamp, "to_pydatetime"):
        stamp = stamp.to_pydatetime(warn=False)

    return sorted(
        {
            stamp.replace(tzinfo=zone, fold=fold).astimezone(datetime.timezone.utc)
            for fold in (0, 1)
        }
    )


def price_date_cutoff_time(cutoff: str) -> datetime.time:
    if isinstance(cutoff, str) and _CUTOFF.fullmatch(cutoff) is not None:
        hour, minute = int(cutoff[:2]), int(cutoff[3:])
        if hour < 24 and minute < 60:
            return datetime.time(hour, minute)

    if cutoff is None:
        hint = '; it is empty (null) in YAML: give it as "17:00"'
    elif type(cutoff) in (int, float):
        hint = (
            '; YAML read a number: quote it, as in "17:00" (unquoted, YAML reads '
            "17:00 as 1020)"
        )
    else:
        hint = ""
    raise AFTS3TargetsError(
        "price_date_cutoff %r is not a 24-hour time 'HH:MM'%s" % (cutoff, hint)
    )


def max_price_age(max_age_business_days) -> int:
    # bool is an int in Python; a quoted number in YAML is text and is refused too
    if (
        isinstance(max_age_business_days, bool)
        or not isinstance(max_age_business_days, int)
        or max_age_business_days < 0
    ):
        raise AFTS3TargetsError(
            "max_price_age_business_days %r is not a whole number of business days, "
            "0 or more" % (max_age_business_days,)
        )

    return max_age_business_days


def expected_session_date(
    now: datetime.datetime, timezone: str, cutoff: str
) -> datetime.date:
    """
    The session a store should reach at the time now: the date in timezone if it is
    Monday to Friday and the cutoff ('HH:MM', 24-hour) has passed, otherwise the last
    Monday to Friday before it. No holiday calendar: on an exchange holiday the store
    has no new price, so a check against this session refuses
    """
    if not isinstance(now, datetime.datetime) or now.utcoffset() is None:
        raise AFTS3TargetsError("the time now %r has no time zone" % (now,))
    local = now.astimezone(price_date_zone(timezone))
    cutoff_time = price_date_cutoff_time(cutoff)

    if local.weekday() < 5 and local.time() >= cutoff_time:
        return local.date()

    expected = local.date() - datetime.timedelta(days=1)
    while expected.weekday() >= 5:
        expected -= datetime.timedelta(days=1)

    return expected


def expected_stamp_date(
    session: datetime.date, timezone: str, cutoff: str, stamp_zone: datetime.tzinfo
) -> datetime.date:
    """
    The date the session's cutoff falls on in stamp_zone, the zone pysystemtrade's
    price stamps are in. pysystemtrade stamps IB's intraday bars in the machine's
    local time: at a 17:00 New York cutoff, the cutoff carries the next local date
    on a machine 7 h or more ahead of New York, and a session's afternoon bars carry
    it on a machine 8 h or more ahead (this Mac, Singapore: 12-13 h)
    """
    if not isinstance(stamp_zone, datetime.tzinfo):
        raise AFTS3TargetsError("the stamp zone %r is not a time zone" % (stamp_zone,))
    session_cutoff = datetime.datetime.combine(
        session, price_date_cutoff_time(cutoff), tzinfo=price_date_zone(timezone)
    )

    return session_cutoff.astimezone(stamp_zone).date()


def check_price_stamps_fresh(
    last_stamps: dict, expected: datetime.date, max_age_business_days: int
) -> dict:
    """
    Raise unless each instrument's last adjusted-price stamp (last_stamps, as stored)
    is dated at most max_age_business_days business days (Monday to Friday) before the
    expected stamp date; a later stamp passes. Returns each instrument's age in
    business days, negative for a later stamp.

    Limits at a 17:00 New York cutoff: dates only, so a run during the session, or
    after a session cut short, can pass (update prices and run after the close); a
    machine 7 h to under 8 h ahead of New York refuses a fresh store, and a store of
    daily bars only is refused on a machine 7 h or more ahead, both loud
    """
    max_age = max_price_age(max_age_business_days)
    ages = {
        code: int(np.busday_count(stamp.date(), expected))
        for code, stamp in sorted(last_stamps.items())
    }
    problems = [
        "%s: last adjusted-price stamp %s is %s before the expected stamp date %s"
        % (code, last_stamps[code], business_days(age), expected.isoformat())
        for code, age in ages.items()
        if age > max_age
    ]
    if len(problems) > 0:
        raise AFTS3TargetsError(
            "stale prices, older than max_price_age_business_days %d allows: %s"
            % (max_age, "; ".join(problems))
        )

    return ages


def business_days(count: int) -> str:
    return "%d business day%s" % (count, "" if count == 1 else "s")


def targets_created_utc(doc: dict) -> datetime.datetime:
    created = doc.get("created_utc")
    try:
        created_utc = datetime.datetime.fromisoformat(created)
    except (TypeError, ValueError):
        raise AFTS3TargetsError(
            "created_utc %r is not an ISO time" % (created,)
        ) from None
    if created_utc.tzinfo is None:
        raise AFTS3TargetsError("created_utc %r has no time zone" % (created,))

    return created_utc.astimezone(datetime.timezone.utc)


def audit_file_name(doc: dict) -> str:
    # eg 20261205_210512_afts3_targets.json, so names sort by creation time
    return targets_created_utc(doc).strftime("%Y%m%d_%H%M%S") + AUDIT_FILE_SUFFIX


def partial_audit_file_name(audit_filename: str) -> str:
    # The report reads *_afts3_targets.json only, so a partial file is never shown
    # as the strategy's band
    return audit_filename[: -len(AUDIT_FILE_SUFFIX)] + PARTIAL_AUDIT_FILE_SUFFIX


def _file_problems(doc: dict) -> list[str]:
    missing = [key for key in REQUIRED_KEYS if key not in doc]
    if len(missing) > 0:
        return ["missing keys %s" % ", ".join(missing)]

    problems = []
    if doc["schema"] != TARGETS_SCHEMA:
        problems.append("schema %r is not %r" % (doc["schema"], TARGETS_SCHEMA))
    if doc["base_currency"] != BASE_CURRENCY:
        problems.append(
            "base_currency %r is not %r" % (doc["base_currency"], BASE_CURRENCY)
        )
    if not _is_finite_number(doc["capital"]) or doc["capital"] <= 0:
        problems.append("capital %r is not a positive number" % (doc["capital"],))
    try:
        targets_created_utc(doc)
    except AFTS3TargetsError as e:
        problems.append(str(e))
    if not isinstance(doc["instruments"], dict) or len(doc["instruments"]) == 0:
        problems.append("instruments is not a non-empty mapping")

    return problems


def _instrument_problems(in_file: dict, instruments: list[str]) -> list[str]:
    problems = []
    if len(instruments) == 0:
        problems.append("the strategy has no instruments")
    missing = sorted(set(instruments) - set(in_file))
    if len(missing) > 0:
        problems.append("instruments missing from the file: %s" % ", ".join(missing))
    extra = sorted(set(in_file) - set(instruments))
    if len(extra) > 0:
        problems.append("instruments not in the strategy config: %s" % ", ".join(extra))

    return problems


def _target_problems(code: str, target, latest_price_date) -> list[str]:
    if not isinstance(target, dict):
        return ["%s: not a mapping" % code]

    missing = [key for key in ("price_date",) + NUMBER_FIELDS if key not in target]
    if len(missing) > 0:
        return ["%s: missing %s" % (code, ", ".join(missing))]

    problems = [
        "%s: %s %r is not a finite number" % (code, field, target[field])
        for field in NUMBER_FIELDS
        if not _is_finite_number(target[field])
    ]
    if len(problems) == 0 and target["lower"] > target["upper"]:
        problems.append(
            "%s: lower %r is above upper %r" % (code, target["lower"], target["upper"])
        )

    price_date = target["price_date"]
    if not isinstance(price_date, str) or _ISO_DATE.match(price_date) is None:
        problems.append("%s: price_date %r is not YYYY-MM-DD" % (code, price_date))
    elif latest_price_date is None:
        problems.append("%s: no pysystemtrade price date to check against" % code)
    elif price_date != latest_price_date.isoformat():
        problems.append(
            "%s: price_date %s is not pysystemtrade's latest adjusted-price date %s"
            % (code, price_date, latest_price_date.isoformat())
        )

    return problems


def _is_finite_number(value) -> bool:
    # bool is an int in Python, but true/false in the file is not a number
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return math.isfinite(value)
