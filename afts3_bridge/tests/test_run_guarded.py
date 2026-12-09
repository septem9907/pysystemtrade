"""
Tests for the guarded entry point of the price update and the order processes (the
stamp-zone check, FR-I12, and the band-age check of spec section 6.7). No test connects
to IB or MongoDB: the config of the stamp-zone check, the dataBlobs of the guard and of
the band-age check, the guard, the check, the logger and the resolver are fakes, the
tests of the real check use test_band_age's world, and the test that resolves the real
paths at the pin blocks every socket connection.
"""

import datetime
import inspect
import json
import subprocess
import sys
import zoneinfo
from pathlib import Path

import pytest

from syscore.objects import resolve_function
from sysdata.config.configdata import Config
from sysdata.config.production_config import get_production_config

from afts3_bridge import paper_guard, run_guarded, run_system_afts3
from afts3_bridge.paper_guard import PaperAccountError
from afts3_bridge.tests import test_band_age
from afts3_bridge.tests.test_paper_guard import (
    LIVE_LIKE,
    PAPER,
    FakeData,
    FakeLog,
)

CHECKOUT_ROOT = Path(__file__).resolve().parents[2]

# The scheduled and runbook processes that write price stamps or create or send
# orders, with their functions at the pin; the stack handler is the bridge's, which
# repeats the guard while it runs
EXPECTED_PROCESSES = {
    "update_historical_prices": "sysproduction.update_historical_prices.update_historical_prices",
    "update_strategy_orders": "sysproduction.update_strategy_orders.update_strategy_orders",
    "run_strategy_order_generator": "sysproduction.run_strategy_order_generator.run_strategy_order_generator",
    "run_stack_handler": "afts3_bridge.guarded_stack_handler.run_stack_handler",
}
PROCESS_NAMES = sorted(EXPECTED_PROCESSES)
# The processes that trade the bands run_systems wrote: checked for band age
BAND_AGE_PROCESSES = ["run_strategy_order_generator", "update_strategy_orders"]
NOT_BAND_AGE_PROCESSES = ["run_stack_handler", "update_historical_prices"]

# price_stamp_timezone in the fake private config, and the process's local zone
STAMP_TIMEZONE = "America/New_York"
NEW_YORK = zoneinfo.ZoneInfo(STAMP_TIMEZONE)
SINGAPORE = zoneinfo.ZoneInfo("Asia/Singapore")
# UTC-5 all year: New York's offset in winter, an hour off it in summer
PANAMA = zoneinfo.ZoneInfo("America/Panama")
PASS_START = (
    "PASS: the local time zone matches price_stamp_timezone America/New_York and the "
    "Gateway session is on paper accounts only; starting "
)
PASS_BANDS_START = (
    "PASS: the local time zone matches price_stamp_timezone America/New_York, the "
    "Gateway session is on paper accounts only and no AFTS3 band is older than its "
    "session's cutoff; starting "
)
ZONE_REFUSED = "Stamp-zone check refused: "
REFUSAL = (
    "Paper-account guard refused: not a paper account by the rule (prefixes DU): "
    "U*******"
)
BAND_REFUSAL = (
    "Band-age check refused: afts3_trend_carry: US10 has no band (the cutoff of "
    "session 2026-12-04 …)"
)
# The clock run_guarded reads, through run_system_afts3.utc_now
NOW_UTC = datetime.datetime(2026, 12, 4, 22, 35, 12, tzinfo=datetime.timezone.utc)
ZONE_STEP = ["config"]
GUARD_STEP = ["factory", "guard", "close"]
BAND_AGE_STEP = ["band factory", "band age", "band close"]


def pass_line(process: str) -> str:
    start = PASS_BANDS_START if process in BAND_AGE_PROCESSES else PASS_START
    return start + process


class FakeBlob:
    """
    A dataBlob of main's (the guard's or the band-age check's): main only builds it,
    hands it to its check and closes it
    """

    def __init__(self, world, prefix="", close_error=None):
        self._world = world
        self._prefix = prefix
        self._close_error = close_error
        self.log = FakeLog()
        self.closed = False

    def close(self):
        self._world.events.append(self._prefix + "close")
        if self._close_error is not None:
            raise self._close_error
        self.closed = True


class World:
    """The fakes main is given, recording in order what main does with them"""

    def __init__(
        self,
        refuse=False,
        guard_error=None,
        close_error=None,
        process_error=None,
        band_problem=None,
        band_error=None,
        band_setup_error=None,
        band_close_error=None,
        configured=STAMP_TIMEZONE,
        stamp_zone=NEW_YORK,
        config_error=None,
    ):
        self.events = []
        # The private config as pysystemtrade reads it; KeyError leaves the key out
        entries = dict(broker_account="DU0000001")
        if configured is not KeyError:
            entries["price_stamp_timezone"] = configured
        self.config = Config(entries)
        self.stamp_zone = stamp_zone
        self._config_error = config_error
        self.logs = {}
        self.blob = FakeBlob(self, close_error=close_error)
        self.band_blob = FakeBlob(self, prefix="band ", close_error=band_close_error)
        self.blob_closed_when_the_process_ran = None
        self.band_blob_closed_when_the_process_ran = None
        self.band_age_clock = []
        self._refuse = refuse
        self._guard_error = guard_error
        self._process_error = process_error
        self._band_problem = band_problem
        self._band_error = band_error
        self._band_setup_error = band_setup_error

    def config_factory(self):
        self.events.append("config")
        if self._config_error is not None:
            raise self._config_error
        return self.config

    def get_logger(self, name):
        return self.logs.setdefault(name, FakeLog())

    def data_factory(self):
        self.events.append("factory")
        return self.blob

    def guard(self, data):
        assert data is self.blob
        self.events.append("guard")
        if self._guard_error is not None:
            raise self._guard_error
        if self._refuse:
            raise PaperAccountError(REFUSAL)

    def band_data_factory(self):
        self.events.append("band factory")
        if self._band_setup_error is not None:
            raise self._band_setup_error
        return self.band_blob

    def band_age(self, data, now):
        assert data is self.band_blob
        self.events.append("band age")
        self.band_age_clock.append(now)
        if self._band_error is not None:
            raise self._band_error
        return self._band_problem

    def resolve(self, path):
        self.events.append(("resolve", path))
        return self.process

    def process(self):
        self.events.append("process")
        self.blob_closed_when_the_process_ran = self.blob.closed
        self.band_blob_closed_when_the_process_ran = self.band_blob.closed
        print("process output")
        if self._process_error is not None:
            raise self._process_error


@pytest.fixture
def make_world(monkeypatch):
    def make(**kwargs) -> World:
        world = World(**kwargs)
        monkeypatch.setattr(run_guarded, "require_paper_account", world.guard)
        monkeypatch.setattr(run_guarded, "stale_band_problem", world.band_age)
        monkeypatch.setattr(run_system_afts3, "utc_now", lambda: NOW_UTC)
        monkeypatch.setattr(run_system_afts3, "stamp_zone", lambda: world.stamp_zone)
        monkeypatch.setattr(run_guarded, "get_logger", world.get_logger)
        return world

    return make


def run(world: World, argv) -> int:
    return run_guarded.main(
        argv,
        data_factory=world.data_factory,
        resolve=world.resolve,
        band_age_data_factory=world.band_data_factory,
        config_factory=world.config_factory,
    )


def zone_config() -> Config:
    return Config(dict(price_stamp_timezone=STAMP_TIMEZONE))


@pytest.mark.parametrize("process", PROCESS_NAMES)
def test_guarded_refuses_and_runs_nothing(make_world, capsys, process):
    world = make_world(refuse=True)
    assert run(world, [process]) == 1

    # Neither resolved nor run, and no band-age check; the guard's blob is still closed
    assert world.events == ZONE_STEP + GUARD_STEP
    out = capsys.readouterr().out
    assert out.splitlines() == ["FAIL: " + REFUSAL]
    assert "PASS" not in out
    assert "process output" not in out


ZONE_CASES = dict(
    argnames="world_kwargs, fragment",
    argvalues=[
        (
            dict(configured=KeyError),
            "price_stamp_timezone is not set in the private config",
        ),
        (
            dict(configured=None),
            "price_stamp_timezone is not set in the private config",
        ),
        (
            dict(configured="America/NewYork"),
            "price_stamp_timezone 'America/NewYork' is not a known time zone",
        ),
        (
            dict(stamp_zone=SINGAPORE),
            "the process's local time zone is not price_stamp_timezone "
            "'America/New_York': at 2026-12-04 22:35:12 UTC the process's local zone "
            "is UTC+0800 (+08) and America/New_York is UTC-0500 (EST); offsets differ "
            "at 802 of 802 instants checked",
        ),
        (
            # New York's offset now, in December, not in its summers within 400 days
            dict(stamp_zone=PANAMA),
            "the process's local time zone is not price_stamp_timezone "
            "'America/New_York': at 2025-10-30 00:00:00 UTC the process's local zone "
            "is UTC-0500 (EST) and America/New_York is UTC-0400 (EDT); offsets differ "
            "at 480 of 802 instants checked",
        ),
        (
            dict(config_error=AttributeError("'list' object has no attribute 'keys'")),
            "could not read price_stamp_timezone from pysystemtrade's config "
            "(AttributeError: 'list' object has no attribute 'keys')",
        ),
    ],
    ids=["missing", "empty", "unknown", "other_zone", "panama", "unreadable_config"],
)


@pytest.mark.parametrize("process", PROCESS_NAMES)
@pytest.mark.parametrize(**ZONE_CASES)
def test_guarded_stamp_zone_refusal_runs_nothing(
    make_world, capsys, process, world_kwargs, fragment
):
    world = make_world(**world_kwargs)
    assert run(world, [process]) == 1

    # Config only: no guard dataBlob (no IB connection), no band-age check, nothing
    # resolved or run
    assert world.events == ZONE_STEP
    out = capsys.readouterr().out
    [line] = out.splitlines()
    assert line.startswith("FAIL: " + ZONE_REFUSED)
    assert fragment in line
    assert "TZ=" in line
    assert "PASS" not in out
    # Logged as critical (an email), on the guard's log name
    assert list(world.logs) == ["AFTS3-Run-Guarded"]
    assert world.logs["AFTS3-Run-Guarded"].criticals() == [line[len("FAIL: ") :]]


@pytest.mark.parametrize(
    "now, first_differing, count",
    [
        (NOW_UTC, "2025-10-30 00:00:00", 480),
        # 400 days before 1 February 2027 is 28 December 2025, New York winter time
        (
            datetime.datetime(2027, 2, 1, 12, 0, tzinfo=datetime.UTC),
            "2026-03-09 00:00:00",
            476,
        ),
    ],
    ids=["december_2026", "february_2027"],
)
def test_guarded_stamp_zone_window_follows_the_hook_s_clock(
    make_world, monkeypatch, capsys, now, first_differing, count
):
    # Panama has New York's winter offset at both times now; the days checked run
    # from 400 days before the hook's clock to 400 days after it
    world = make_world(stamp_zone=PANAMA)
    monkeypatch.setattr(run_system_afts3, "utc_now", lambda: now)
    assert run(world, ["run_stack_handler"]) == 1

    assert world.events == ZONE_STEP
    [line] = capsys.readouterr().out.splitlines()
    assert (
        "at %s UTC the process's local zone is UTC-0500 (EST) and America/New_York is "
        "UTC-0400 (EDT); offsets differ at %d of 802 instants checked"
        % (first_differing, count)
    ) in line


def test_guarded_stamp_zone_passes_in_the_configured_zone_all_year(make_world, capsys):
    # America/Toronto keeps New York's rules: every instant checked agrees
    world = make_world(stamp_zone=zoneinfo.ZoneInfo("America/Toronto"))
    assert run(world, ["run_stack_handler"]) == 0
    assert capsys.readouterr().out.splitlines()[0] == PASS_START + "run_stack_handler"


@pytest.mark.parametrize(
    "rule, exit_code", [((), 1), (("DU",), 0)], ids=["unconfirmed", "confirmed"]
)
def test_guarded_price_update_needs_the_paper_account_rule(
    monkeypatch, capsys, rule, exit_code
):
    # The price update runs after the stamp zone and the real guard, without the
    # band-age check; until the owner confirms the rule, the guard refuses it too
    monkeypatch.setattr(paper_guard, "PAPER_ACCOUNT_PREFIXES", rule)
    monkeypatch.setattr(run_system_afts3, "stamp_zone", lambda: NEW_YORK)
    resolved = []

    def resolve(path):
        resolved.append(path)
        return lambda: None

    paper = FakeData(PAPER, [PAPER])
    process = "update_historical_prices"
    assert (
        run_guarded.main(
            [process],
            data_factory=lambda: paper,
            resolve=resolve,
            band_age_data_factory=no_band_age_data,
            config_factory=zone_config,
        )
        == exit_code
    )
    assert paper.closed
    out = capsys.readouterr().out.splitlines()
    if exit_code == 0:
        assert resolved == [EXPECTED_PROCESSES[process]]
        assert out == [PASS_START + process]
    else:
        assert resolved == []
        assert out[-1].startswith(
            "FAIL: Paper-account guard refused: the paper-account rule is unconfirmed"
        )


@pytest.mark.parametrize("process", PROCESS_NAMES)
def test_guarded_runs_the_process_after_a_pass(make_world, capsys, process):
    world = make_world()
    assert run(world, [process]) == 0

    # stamp zone, guard, then band age for the processes that trade bands, then the
    # process
    band_age_step = BAND_AGE_STEP if process in BAND_AGE_PROCESSES else []
    assert world.events == ZONE_STEP + GUARD_STEP + band_age_step + [
        ("resolve", EXPECTED_PROCESSES[process]),
        "process",
    ]
    assert capsys.readouterr().out.splitlines() == [
        pass_line(process),
        "process output",
    ]


@pytest.mark.parametrize("process", BAND_AGE_PROCESSES)
def test_guarded_band_age_refusal_runs_nothing(make_world, capsys, process):
    world = make_world(band_problem=BAND_REFUSAL)
    assert run(world, [process]) == 1

    # After the guard passed; neither resolved nor run; the check's blob is closed
    assert world.events == ZONE_STEP + GUARD_STEP + BAND_AGE_STEP
    assert world.band_blob.closed
    out = capsys.readouterr().out
    assert out.splitlines() == ["FAIL: " + BAND_REFUSAL]
    assert "PASS" not in out
    # Logged as critical (an email) on the check's own blob
    assert world.band_blob.log.criticals() == [BAND_REFUSAL]
    assert world.band_age_clock == [NOW_UTC]


@pytest.mark.parametrize("process", NOT_BAND_AGE_PROCESSES)
def test_guarded_processes_that_trade_no_band_are_not_checked_for_band_age(
    make_world, capsys, process
):
    # The stack handler sends the orders already on the stack; the price update
    # writes prices
    world = make_world(band_problem=BAND_REFUSAL, band_setup_error=RuntimeError("x"))
    assert run(world, [process]) == 0

    assert world.events == ZONE_STEP + GUARD_STEP + [
        ("resolve", EXPECTED_PROCESSES[process]),
        "process",
    ]
    assert capsys.readouterr().out.splitlines()[0] == PASS_START + process


def test_guarded_band_age_processes():
    assert sorted(run_guarded.BAND_AGE_PROCESSES) == BAND_AGE_PROCESSES
    assert sorted(BAND_AGE_PROCESSES + NOT_BAND_AGE_PROCESSES) == PROCESS_NAMES


@pytest.mark.parametrize("process", BAND_AGE_PROCESSES)
def test_guarded_order_is_zone_then_guard_then_band_age_then_process(
    make_world, capsys, process
):
    world = make_world()
    assert run(world, [process]) == 0

    events = world.events
    # The zone, from the config alone, before the guard's dataBlob is built
    assert events.index("config") < events.index("factory")
    assert events.index("guard") < events.index("band age")
    assert events.index("band age") < events.index(
        ("resolve", EXPECTED_PROCESSES[process])
    )
    # Each step's blob is closed before the next step opens its own
    assert events.index("close") < events.index("band factory")
    assert events.index("band close") < events.index("process")
    assert world.blob_closed_when_the_process_ran is True
    assert world.band_blob_closed_when_the_process_ran is True


@pytest.mark.parametrize("process", BAND_AGE_PROCESSES)
def test_guarded_band_age_setup_failure_exits_1(make_world, capsys, process):
    world = make_world(band_setup_error=RuntimeError("no MongoDB"))
    assert run(world, [process]) == 1

    assert world.events == ZONE_STEP + GUARD_STEP + ["band factory"]
    assert capsys.readouterr().out.splitlines() == [
        "FAIL: could not set up pysystemtrade's data for the band-age check "
        "(RuntimeError: no MongoDB)"
    ]


@pytest.mark.parametrize("band_problem", [None, BAND_REFUSAL], ids=["pass", "refuse"])
def test_guarded_a_failed_band_age_close_keeps_the_verdict(
    make_world, capsys, band_problem
):
    world = make_world(
        band_problem=band_problem,
        band_close_error=RuntimeError("store handle not released"),
    )
    process = "update_strategy_orders"
    assert run(world, [process]) == (0 if band_problem is None else 1)

    captured = capsys.readouterr()
    assert "store handle not released" in captured.err
    if band_problem is None:
        assert captured.out.splitlines()[0] == pass_line(process)
        assert world.events[-1] == "process"
    else:
        assert captured.out.splitlines() == ["FAIL: " + BAND_REFUSAL]
        assert world.events == ZONE_STEP + GUARD_STEP + BAND_AGE_STEP


def test_guarded_an_unexpected_band_age_error_runs_nothing(make_world, capsys):
    world = make_world(band_error=RuntimeError("bug in the check"))
    with pytest.raises(RuntimeError, match="bug in the check"):
        run(world, ["run_strategy_order_generator"])

    assert world.events == ZONE_STEP + GUARD_STEP + BAND_AGE_STEP
    assert "PASS" not in capsys.readouterr().out


@pytest.fixture
def band_world(tmp_path, monkeypatch) -> test_band_age.World:
    world = test_band_age.World(tmp_path, monkeypatch)
    # Wednesday 19:00 New York, after the cutoff
    monkeypatch.setattr(
        run_system_afts3, "utc_now", lambda: test_band_age.NOW.astimezone(datetime.UTC)
    )
    monkeypatch.setattr(paper_guard, "PAPER_ACCOUNT_PREFIXES", ("DU",))
    return world


@pytest.mark.parametrize(
    "written_at, exit_code",
    [("2026-12-09 17:30:00", 0), ("2026-12-08 17:30:00", 1)],
    ids=["fresh", "a-day-old"],
)
def test_guarded_uses_the_band_age_check(band_world, capsys, written_at, exit_code):
    # The real guard on a fake Gateway session and the real check on a band store
    band_world.write_bands(written_at)
    resolved = []

    def resolve(path):
        resolved.append(path)
        return lambda: None

    paper = FakeData(PAPER, [PAPER])
    process = "run_strategy_order_generator"
    assert (
        run_guarded.main(
            [process],
            data_factory=lambda: paper,
            resolve=resolve,
            band_age_data_factory=lambda: band_world.data,
            config_factory=zone_config,
        )
        == exit_code
    )
    assert paper.closed
    assert band_world.data.closed == 1
    out = capsys.readouterr().out.splitlines()
    if exit_code == 0:
        assert resolved == [EXPECTED_PROCESSES[process]]
        assert out == [pass_line(process)]
    else:
        assert resolved == []
        assert len(out) == 1
        assert out[0].startswith(
            "FAIL: Band-age check refused: afts3_trend_carry: GAS_US band dated "
            "2026-12-08 17:30:00, before the cutoff"
        )
        assert band_world.data.log.criticals() == [out[0][len("FAIL: ") :]]


@pytest.mark.parametrize("resolved", [None, "not a function"], ids=repr)
def test_guarded_a_path_that_resolves_to_no_function_runs_nothing(
    make_world, capsys, resolved
):
    # resolve_function returns None for a missing attribute: PASS "starting" must not
    # be printed before a TypeError
    world = make_world()
    world.process = resolved
    assert run(world, ["run_stack_handler"]) == 1

    path = EXPECTED_PROCESSES["run_stack_handler"]
    assert world.events == ["config", "factory", "guard", "close", ("resolve", path)]
    out = capsys.readouterr().out
    assert out.splitlines() == [
        "FAIL: %s does not resolve to a function (%r): nothing started"
        % (path, resolved)
    ]


def test_guarded_lets_the_process_exceptions_propagate(make_world, capsys):
    world = make_world(process_error=RuntimeError("stack handler stopped"))
    with pytest.raises(RuntimeError, match="stack handler stopped"):
        run(world, ["run_stack_handler"])

    assert world.events[-1] == "process"
    assert capsys.readouterr().out.splitlines()[0] == PASS_START + "run_stack_handler"


def test_guarded_closes_the_guard_blob_before_the_process(make_world, capsys):
    # The close releases the guard's IB client id before the process takes its own
    world = make_world()
    assert run(world, ["run_stack_handler"]) == 0
    assert world.blob_closed_when_the_process_ran is True

    # A failed close does not change the guard's verdict: a warning, then the process
    world = make_world(close_error=RuntimeError("client id not released"))
    assert run(world, ["run_stack_handler"]) == 0
    assert world.events[-3:] == [
        "close",
        ("resolve", EXPECTED_PROCESSES["run_stack_handler"]),
        "process",
    ]
    captured = capsys.readouterr()
    assert "client id not released" in captured.err
    assert PASS_START + "run_stack_handler" in captured.out.splitlines()


def test_guarded_an_unexpected_guard_error_runs_nothing(make_world, capsys):
    world = make_world(guard_error=RuntimeError("log handler failed"))
    with pytest.raises(RuntimeError, match="log handler failed"):
        run(world, ["run_stack_handler"])

    assert world.events == ["config", "factory", "guard", "close"]
    assert "PASS" not in capsys.readouterr().out


def no_band_age_data():
    # Never the default (a real dataBlob): a test of a process without band age fails
    # here instead of reaching pysystemtrade's databases
    raise AssertionError("the band-age check ran")


def test_guarded_uses_the_paper_account_guard(monkeypatch, capsys):
    # The real guard on a fake Gateway session: refused, then passed
    monkeypatch.setattr(paper_guard, "PAPER_ACCOUNT_PREFIXES", ("DU",))
    monkeypatch.setattr(run_system_afts3, "stamp_zone", lambda: NEW_YORK)
    resolved = []

    def resolve(path):
        resolved.append(path)
        return lambda: None

    live = FakeData(LIVE_LIKE, [LIVE_LIKE])
    assert (
        run_guarded.main(
            ["run_stack_handler"],
            data_factory=lambda: live,
            resolve=resolve,
            band_age_data_factory=no_band_age_data,
            config_factory=zone_config,
        )
        == 1
    )
    assert resolved == []
    assert live.closed
    assert len(live.log.criticals()) == 1
    out = capsys.readouterr().out
    assert out.splitlines()[-1].startswith("FAIL: Paper-account guard refused: ")
    assert LIVE_LIKE not in out

    paper = FakeData(PAPER, [PAPER])
    assert (
        run_guarded.main(
            ["run_stack_handler"],
            data_factory=lambda: paper,
            resolve=resolve,
            band_age_data_factory=no_band_age_data,
            config_factory=zone_config,
        )
        == 0
    )
    assert resolved == [EXPECTED_PROCESSES["run_stack_handler"]]
    assert paper.closed
    assert capsys.readouterr().out.splitlines() == [PASS_START + "run_stack_handler"]


@pytest.mark.parametrize(
    "argv",
    [
        ["update_system_backtests"],
        ["interactive_order_stack"],
        ["Run_Stack_Handler"],
        ["sysproduction.run_stack_handler.run_stack_handler"],
    ],
    ids=repr,
)
def test_guarded_unknown_process_exits_1(make_world, capsys, argv):
    world = make_world()
    assert run(world, argv) == 1

    assert world.events == []
    captured = capsys.readouterr()
    assert "invalid choice" in captured.err
    assert "PASS" not in captured.out


@pytest.mark.parametrize(
    "argv",
    [
        ["--help"],
        ["-h"],
        ["run_stack_handler", "--help"],
        [],
        ["run_stack_handler", "update_strategy_orders"],
        ["--no-such-option", "run_stack_handler"],
    ],
    ids=repr,
)
def test_guarded_help_exits_1(make_world, capsys, argv):
    # Exit 0 must mean the guard passed and the process ran: help and usage errors exit 1
    world = make_world()
    assert run(world, argv) == 1

    assert world.events == []
    captured = capsys.readouterr()
    assert "PASS" not in captured.out
    if "--help" in argv or "-h" in argv:
        for process in PROCESS_NAMES:
            assert process in captured.out


def test_guarded_setup_failure_exits_1(make_world, capsys):
    world = make_world()

    def broken_factory():
        world.events.append("factory")
        raise RuntimeError("no MongoDB")

    assert (
        run_guarded.main(
            ["run_stack_handler"],
            data_factory=broken_factory,
            resolve=world.resolve,
            band_age_data_factory=world.band_data_factory,
            config_factory=world.config_factory,
        )
        == 1
    )
    assert world.events == ["config", "factory"]
    out = capsys.readouterr().out
    assert out.splitlines() == [
        "FAIL: could not set up pysystemtrade's data (RuntimeError: no MongoDB)"
    ]


# Run in a fresh interpreter, so every import happens here with sockets blocked
RESOLVE_PROBE = r"""
import inspect, json, socket, threading

attempts = []


def blocked(self, address, *args, **kwargs):
    attempts.append(repr(address))
    raise OSError("connection blocked by the test")


socket.socket.connect = blocked
socket.socket.connect_ex = blocked

from syscore.objects import resolve_function
from afts3_bridge.run_guarded import GUARDED_PROCESSES

resolved = {}
for name, path in GUARDED_PROCESSES.items():
    function = resolve_function(path)
    required = [
        parameter.name
        for parameter in inspect.signature(function).parameters.values()
        if parameter.default is parameter.empty
        and parameter.kind not in (parameter.VAR_POSITIONAL, parameter.VAR_KEYWORD)
    ]
    resolved[name] = dict(
        path="%s.%s" % (function.__module__, function.__qualname__),
        required=required,
    )

threads = [thread.name for thread in threading.enumerate()]
print(json.dumps(dict(resolved=resolved, attempts=attempts, threads=threads)))
"""


def test_guarded_processes_resolve_at_the_pin():
    assert run_guarded.GUARDED_PROCESSES == EXPECTED_PROCESSES
    main_parameters = inspect.signature(run_guarded.main).parameters
    assert main_parameters["resolve"].default is resolve_function
    # The stamp-zone check reads the config the process reads (dataBlob.config), and
    # no dataBlob
    assert main_parameters["config_factory"].default is get_production_config
    # The guard and the band-age check each run on a dataBlob of their own, not one a
    # caller passes in
    assert main_parameters["data_factory"].default is run_guarded.guard_data_blob
    assert (
        main_parameters["band_age_data_factory"].default
        is run_guarded.band_age_data_blob
    )

    done = subprocess.run(
        [sys.executable, "-c", RESOLVE_PROBE],
        cwd=CHECKOUT_ROOT,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert done.returncode == 0, done.stderr
    probe = json.loads(done.stdout.splitlines()[-1])

    # Each name resolves to its own function, which main calls without arguments
    assert probe["resolved"] == {
        name: dict(path=path, required=[]) for name, path in EXPECTED_PROCESSES.items()
    }
    for name, path in EXPECTED_PROCESSES.items():
        assert path.rsplit(".", 1)[1] == name

    # Importing the process modules opens no connection and starts no client thread
    assert probe["attempts"] == []
    assert probe["threads"] == ["MainThread"]
