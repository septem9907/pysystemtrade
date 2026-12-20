"""
Tests for the guarded entry point of the price update and the order processes (the
stamp-zone check, FR-I12, and the band-age and position checks of spec section 6.7). No
test connects to IB or MongoDB: the config of the stamp-zone check, the dataBlobs of the
guard and of the two checks, the guard, the checks, the logger and the resolver are
fakes, the tests of the real checks use test_band_age's and test_position_integrity's
worlds, every test fails if it reaches a default dataBlob factory or a socket, and the
test that resolves the real paths at the pin blocks every socket connection.
"""

import datetime
import inspect
import json
import socket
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
from afts3_bridge.tests import test_band_age, test_position_integrity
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
# The processes that trade the bands run_systems wrote: checked for band age, then for
# the positions the trades are measured from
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
    "Gateway session is on paper accounts only, no AFTS3 band is older than its "
    "session's cutoff, every position file can be read and strategy and contract "
    "positions agree; starting "
)
PASS_FIRST_CYCLE_START = (
    "PASS: the local time zone matches price_stamp_timezone America/New_York, the "
    "Gateway session is on paper accounts only, no AFTS3 band is older than its "
    "session's cutoff and there is no position file yet (first cycle); starting "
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
POSITION_REFUSAL = (
    "Position check refused: afts3_trend_carry US10 in strategy_positions could not be "
    "read (ArrowInvalid: …)"
)
# The clock run_guarded reads, through run_system_afts3.utc_now
NOW_UTC = datetime.datetime(2026, 12, 4, 22, 35, 12, tzinfo=datetime.timezone.utc)
ZONE_STEP = ["config"]
GUARD_STEP = ["factory", "guard", "close"]
BAND_AGE_STEP = ["band factory", "band age", "band close"]
POSITION_STEP = ["position factory", "positions", "position close"]


def pass_line(process: str) -> str:
    start = PASS_BANDS_START if process in BAND_AGE_PROCESSES else PASS_START
    return start + process


class FakeBlob:
    """
    A dataBlob of main's (the guard's, the band-age check's or the position check's):
    main only builds it, hands it to its check and closes it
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
        position_problem=None,
        position_error=None,
        position_files=("afts3_trend_carry US10 in strategy_positions",),
        position_files_error=None,
        position_setup_error=None,
        position_close_error=None,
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
        self.position_blob = FakeBlob(
            self, prefix="position ", close_error=position_close_error
        )
        self.blob_closed_when_the_process_ran = None
        self.band_blob_closed_when_the_process_ran = None
        self.position_blob_closed_when_the_process_ran = None
        self.band_age_clock = []
        self._refuse = refuse
        self._guard_error = guard_error
        self._process_error = process_error
        self._band_problem = band_problem
        self._band_error = band_error
        self._band_setup_error = band_setup_error
        self._position_problem = position_problem
        self._position_error = position_error
        self._position_files = list(position_files)
        self._position_files_error = position_files_error
        self._position_setup_error = position_setup_error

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

    def position_data_factory(self):
        self.events.append("position factory")
        if self._position_setup_error is not None:
            raise self._position_setup_error
        return self.position_blob

    def positions(self, data):
        assert data is self.position_blob
        self.events.append("positions")
        if self._position_error is not None:
            raise self._position_error
        return self._position_problem

    def position_files(self, data):
        assert data is self.position_blob and not data.closed
        if self._position_files_error is not None:
            raise self._position_files_error
        return self._position_files

    def resolve(self, path):
        self.events.append(("resolve", path))
        return self.process

    def process(self):
        self.events.append("process")
        self.blob_closed_when_the_process_ran = self.blob.closed
        self.band_blob_closed_when_the_process_ran = self.band_blob.closed
        self.position_blob_closed_when_the_process_ran = self.position_blob.closed
        print("process output")
        if self._process_error is not None:
            raise self._process_error

    def all_criticals(self) -> list:
        logs = [self.blob.log, self.band_blob.log, self.position_blob.log]
        return [
            msg for log in logs + list(self.logs.values()) for msg in log.criticals()
        ]


@pytest.fixture(autouse=True)
def reached(monkeypatch):
    # What a test reached and never may: a dataBlob of run_guarded's default factories
    # (pysystemtrade's databases on this machine) or a socket. Recorded and checked when
    # the test ends, since main turns the exception of a factory into a refusal
    seen = []

    def no_data_blob(**kwargs):
        seen.append(kwargs)
        raise AssertionError("a default factory built a real dataBlob (%s)" % kwargs)

    def blocked(self, address, *args, **kwargs):
        seen.append(address)
        raise AssertionError("a test tried to connect to %r" % (address,))

    monkeypatch.setattr(run_guarded, "dataBlob", no_data_blob)
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket.socket, "connect_ex", blocked)
    yield seen
    assert seen == []


@pytest.fixture
def make_world(monkeypatch):
    def make(**kwargs) -> World:
        world = World(**kwargs)
        monkeypatch.setattr(run_guarded, "require_paper_account", world.guard)
        monkeypatch.setattr(run_guarded, "stale_band_problem", world.band_age)
        monkeypatch.setattr(run_guarded, "position_integrity_problem", world.positions)
        monkeypatch.setattr(run_guarded, "position_files", world.position_files)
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
        position_data_factory=world.position_data_factory,
        config_factory=world.config_factory,
    )


def zone_config() -> Config:
    return Config(dict(price_stamp_timezone=STAMP_TIMEZONE))


@pytest.mark.parametrize("process", PROCESS_NAMES)
def test_guarded_refuses_and_runs_nothing(make_world, capsys, process):
    world = make_world(refuse=True)
    assert run(world, [process]) == 1

    # Neither resolved nor run, and no band-age or position check; the guard's blob is
    # still closed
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

    # Config only: no guard dataBlob (no IB connection), no band-age or position check,
    # nothing resolved or run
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
    # band-age and position checks; until the owner confirms the rule, the guard refuses
    # it too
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
            position_data_factory=no_position_data,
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

    # stamp zone, guard, then band age and positions for the processes that trade bands,
    # then the process
    checks = BAND_AGE_STEP + POSITION_STEP if process in BAND_AGE_PROCESSES else []
    assert world.events == ZONE_STEP + GUARD_STEP + checks + [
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

    # After the guard passed; no position check, neither resolved nor run; the check's
    # blob is closed
    assert world.events == ZONE_STEP + GUARD_STEP + BAND_AGE_STEP
    assert world.band_blob.closed
    out = capsys.readouterr().out
    assert out.splitlines() == ["FAIL: " + BAND_REFUSAL]
    assert "PASS" not in out
    # Logged as critical (an email) on the check's own blob
    assert world.band_blob.log.criticals() == [BAND_REFUSAL]
    assert world.band_age_clock == [NOW_UTC]


@pytest.mark.parametrize("process", BAND_AGE_PROCESSES)
def test_guarded_position_refusal_runs_nothing(make_world, capsys, process):
    # The files are listed for the PASS line only, so an error there cannot replace the
    # reason
    world = make_world(
        position_problem=POSITION_REFUSAL,
        position_files_error=RuntimeError("the files were listed"),
    )
    assert run(world, [process]) == 1

    # After the band-age check passed; neither resolved nor run; the check's blob is
    # closed
    assert world.events == ZONE_STEP + GUARD_STEP + BAND_AGE_STEP + POSITION_STEP
    assert world.position_blob.closed
    assert capsys.readouterr().out.splitlines() == ["FAIL: " + POSITION_REFUSAL]
    # One critical (an email), on the check's own blob
    assert world.position_blob.log.messages == [("critical", POSITION_REFUSAL)]
    assert world.all_criticals() == [POSITION_REFUSAL]


@pytest.mark.parametrize("process", BAND_AGE_PROCESSES)
def test_guarded_pass_line_says_that_no_position_file_exists(
    make_world, capsys, process
):
    # Lost position folders look like the first cycle: the line must not say that the
    # position files are good
    world = make_world(position_files=[])
    assert run(world, [process]) == 0

    assert capsys.readouterr().out.splitlines() == [
        PASS_FIRST_CYCLE_START + process,
        "process output",
    ]
    assert world.all_criticals() == []


@pytest.mark.parametrize("process", BAND_AGE_PROCESSES)
@pytest.mark.parametrize("failing", ["position_error", "position_files_error"])
def test_guarded_an_unexpected_position_error_refuses(
    make_world, capsys, process, failing
):
    world = make_world(**{failing: RuntimeError("bug in the check")})
    assert run(world, [process]) == 1

    assert world.events == ZONE_STEP + GUARD_STEP + BAND_AGE_STEP + POSITION_STEP
    assert world.position_blob.closed
    [line] = capsys.readouterr().out.splitlines()
    assert line.startswith(
        "FAIL: Position check refused: the check failed (RuntimeError: bug in the "
        "check). "
    )
    assert "step 9 of the AFTS3 runbook docs/runbooks/pst-daily-cycle.md" in line
    assert world.all_criticals() == [line[len("FAIL: ") :]]


@pytest.mark.parametrize("process", BAND_AGE_PROCESSES)
def test_guarded_position_setup_failure_exits_1(make_world, capsys, process):
    world = make_world(position_setup_error=RuntimeError("no MongoDB"))
    assert run(world, [process]) == 1

    assert world.events == ZONE_STEP + GUARD_STEP + BAND_AGE_STEP + ["position factory"]
    refusal = (
        "could not set up pysystemtrade's data for the position check (RuntimeError: "
        "no MongoDB)"
    )
    assert capsys.readouterr().out.splitlines() == ["FAIL: " + refusal]
    # There is no dataBlob to log on yet
    assert list(world.logs) == ["AFTS3-Position-Check"]
    assert world.all_criticals() == [refusal]


@pytest.mark.parametrize(
    "position_problem", [None, POSITION_REFUSAL], ids=["pass", "refuse"]
)
def test_guarded_a_failed_position_close_keeps_the_verdict(
    make_world, capsys, position_problem
):
    world = make_world(
        position_problem=position_problem,
        position_close_error=RuntimeError("store handle not released"),
    )
    process = "update_strategy_orders"
    assert run(world, [process]) == (0 if position_problem is None else 1)

    captured = capsys.readouterr()
    assert "store handle not released" in captured.err
    if position_problem is None:
        assert captured.out.splitlines()[0] == pass_line(process)
        assert world.events[-1] == "process"
    else:
        assert captured.out.splitlines() == ["FAIL: " + POSITION_REFUSAL]
        assert "process" not in world.events


@pytest.mark.parametrize("process", NOT_BAND_AGE_PROCESSES)
def test_guarded_processes_that_trade_no_band_are_not_checked_for_band_age(
    make_world, capsys, process
):
    # The stack handler sends the orders already on the stack; the price update
    # writes prices. The position check is for the order generators only, too
    world = make_world(
        band_problem=BAND_REFUSAL,
        band_setup_error=RuntimeError("x"),
        position_problem=POSITION_REFUSAL,
        position_setup_error=RuntimeError("y"),
    )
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
def test_guarded_order_is_zone_then_guard_then_band_age_then_positions_then_process(
    make_world, capsys, process
):
    world = make_world()
    assert run(world, [process]) == 0

    events = world.events
    # The zone, from the config alone, before the guard's dataBlob is built
    assert events.index("config") < events.index("factory")
    assert events.index("guard") < events.index("band age")
    assert events.index("band age") < events.index("positions")
    assert events.index("positions") < events.index(
        ("resolve", EXPECTED_PROCESSES[process])
    )
    # Each step's blob is closed before the next step opens its own
    assert events.index("close") < events.index("band factory")
    assert events.index("band close") < events.index("position factory")
    assert events.index("position close") < events.index("process")
    assert world.blob_closed_when_the_process_ran is True
    assert world.band_blob_closed_when_the_process_ran is True
    assert world.position_blob_closed_when_the_process_ran is True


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
def test_guarded_uses_the_band_age_check(
    band_world, position_world, capsys, written_at, exit_code
):
    # The real guard on a fake Gateway session and the real checks, on a band store and
    # on a position store without a file (the first cycle)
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
            position_data_factory=lambda: position_world.data,
            config_factory=zone_config,
        )
        == exit_code
    )
    assert paper.closed
    assert band_world.data.closed == 1
    out = capsys.readouterr().out.splitlines()
    if exit_code == 0:
        assert resolved == [EXPECTED_PROCESSES[process]]
        assert out == [PASS_FIRST_CYCLE_START + process]
    else:
        assert resolved == []
        assert len(out) == 1
        assert out[0].startswith(
            "FAIL: Band-age check refused: afts3_trend_carry: GAS_US band dated "
            "2026-12-08 17:30:00, before the cutoff"
        )
        assert band_world.data.log.criticals() == [out[0][len("FAIL: ") :]]


@pytest.fixture
def position_world(tmp_path) -> test_position_integrity.World:
    world = test_position_integrity.World(tmp_path / "positions")
    yield world
    assert world.data.refused == []


def truncated(world: test_position_integrity.World):
    world.cut_in_half("strategy_positions", "afts3_trend_carry US10")


def disagreeing(world: test_position_integrity.World):
    world.contract(3, contract=test_position_integrity.JUNE)


@pytest.mark.parametrize(
    "harm, fragment",
    [
        (None, None),
        (truncated, "afts3_trend_carry US10 in strategy_positions could not be read"),
        (disagreeing, "US10 (strategies 7, contracts 10)"),
    ],
    ids=["good", "truncated", "disagreeing"],
)
@pytest.mark.parametrize("process", BAND_AGE_PROCESSES)
def test_guarded_uses_the_position_check(
    band_world, position_world, monkeypatch, capsys, process, harm, fragment
):
    # Fresh bands, the real checks, and pysystemtrade's own position classes
    band_world.write_bands("2026-12-09 17:30:00")
    position_world.strategy(7)
    position_world.contract(7)
    if harm is not None:
        harm(position_world)
    other_logs = {}
    monkeypatch.setattr(
        run_guarded,
        "get_logger",
        lambda name: other_logs.setdefault(name, FakeLog()),
    )
    started = []
    assert run_guarded.main(
        [process],
        data_factory=lambda: FakeData(PAPER, [PAPER]),
        resolve=lambda path: lambda: started.append(path),
        band_age_data_factory=lambda: band_world.data,
        position_data_factory=lambda: position_world.data,
        config_factory=zone_config,
    ) == (0 if harm is None else 1)

    [line] = capsys.readouterr().out.splitlines()
    # The check's blob and pysystemtrade's classes on it share this log
    criticals = position_world.data.log.criticals()
    if harm is None:
        assert started == [EXPECTED_PROCESSES[process]]
        assert line == pass_line(process)
        assert criticals == []
    else:
        assert started == []
        assert line.startswith("FAIL: Position check refused: ")
        assert fragment in line
        assert criticals == [line[len("FAIL: ") :]]
    assert band_world.data.log.criticals() == []
    assert other_logs == {}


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


def no_position_data():
    raise AssertionError("the position check ran")


def test_guarded_default_factories_are_seen_by_the_fixture(make_world, capsys, reached):
    # Each default builds a dataBlob of its own, and a test that falls through to one
    # fails at its end, whatever main makes of the exception
    for factory in (
        run_guarded.guard_data_blob,
        run_guarded.band_age_data_blob,
        run_guarded.position_data_blob,
    ):
        with pytest.raises(AssertionError, match="a default factory built"):
            factory()
    assert reached == [
        dict(log_name="AFTS3-Run-Guarded"),
        dict(log_name="AFTS3-Band-Age"),
        dict(log_name="AFTS3-Position-Check"),
    ]
    reached.clear()

    # main refuses, so exit 1 alone would not show the fall-through
    world = make_world()
    assert (
        run_guarded.main(
            ["update_strategy_orders"],
            data_factory=world.data_factory,
            resolve=world.resolve,
            band_age_data_factory=world.band_data_factory,
            config_factory=world.config_factory,
        )
        == 1
    )
    assert reached == [dict(log_name="AFTS3-Position-Check")]
    assert "process" not in world.events
    reached.clear()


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
            position_data_factory=no_position_data,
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
            position_data_factory=no_position_data,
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
            position_data_factory=world.position_data_factory,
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
    # The guard and the two checks each run on a dataBlob of their own, not one a caller
    # passes in
    assert main_parameters["data_factory"].default is run_guarded.guard_data_blob
    assert (
        main_parameters["band_age_data_factory"].default
        is run_guarded.band_age_data_blob
    )
    assert (
        main_parameters["position_data_factory"].default
        is run_guarded.position_data_blob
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
